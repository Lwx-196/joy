"""Regression tests for ops safeguards: WAL backup, generation budget gate, and local auth guard."""
from __future__ import annotations

import base64
import io
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from backend import ai_generation_adapter, video_generation_adapter
from backend.services import generation_budget, local_auth

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKUP_SCRIPT = REPO_ROOT / "scripts" / "backup_db.py"


def _png_bytes(color: tuple[int, int, int] = (180, 150, 140)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buf, format="PNG")
    return buf.getvalue()


class _FakeHttpResponse:
    def __init__(self, status_code: int = 200, payload: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers: dict[str, str] = {"x-request-id": "req-ops-1"}

    def json(self) -> dict:
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def test_backup_db_wal_online_consistency_and_pruning(tmp_path: Path):
    src_db = tmp_path / "case-workbench.db"
    out_dir = tmp_path / "backups"

    # Keep a live WAL writer connection open with uncheckpointed data.
    writer = sqlite3.connect(src_db)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT)")
    writer.execute("INSERT INTO items (label) VALUES ('wal-committed-row')")
    writer.commit()

    try:
        # Seed 2 older backups to verify --keep 2 prunes down to 2 total.
        out_dir.mkdir(parents=True)
        for old_name in ("case-workbench-20250101-000001-000000.db", "case-workbench-20250101-000002-000000.db"):
            (out_dir / old_name).write_bytes(b"old")

        proc = subprocess.run(
            [sys.executable, str(BACKUP_SCRIPT), "--db", str(src_db), "--out-dir", str(out_dir), "--keep", "2", "--json"],
            check=False,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr
        summary = json.loads(proc.stdout)
        assert summary["ok"] is True
        assert summary["quick_check"] == "ok"
        assert summary["pruned_count"] == 1

        backup_path = Path(summary["backup_path"])
        assert backup_path.is_file()
        check = sqlite3.connect(backup_path)
        try:
            assert check.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            rows = check.execute("SELECT label FROM items").fetchall()
            assert rows == [("wal-committed-row",)]
        finally:
            check.close()
        assert len(list(out_dir.glob("case-workbench-*.db"))) == 2
    finally:
        writer.close()

    missing = subprocess.run(
        [sys.executable, str(BACKUP_SCRIPT), "--db", str(tmp_path / "missing.db"), "--out-dir", str(out_dir)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert missing.returncode != 0


def test_generation_budget_daily_call_limit_and_http_429(client, seed_case, monkeypatch, tmp_path: Path):
    case_dir = tmp_path / "budget-case"
    case_dir.mkdir()
    Image.new("RGB", (32, 32), (180, 160, 150)).save(case_dir / "after.jpg", format="JPEG")
    case_id = seed_case(abs_path=str(case_dir), category="standard_face", template_tier="single")

    monkeypatch.setenv("CASE_WORKBENCH_GEN_DAILY_CALL_LIMIT", "2")
    monkeypatch.setenv("CASE_WORKBENCH_GEN_DAILY_BUDGET_USD", "50")
    monkeypatch.setenv("CASE_WORKBENCH_DIRECT_RETRY_BASE_SEC", "0")
    monkeypatch.setattr(ai_generation_adapter, "SIMULATION_ROOT", tmp_path / "sim")
    monkeypatch.setenv("SMART_RETOUCH_DIRECT_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("SMART_RETOUCH_DIRECT_API_KEY", "test-key")
    monkeypatch.setenv("SMART_RETOUCH_DIRECT_MODEL", "stub-img-model")

    b64_img = base64.b64encode(_png_bytes()).decode("ascii")
    monkeypatch.setattr(
        ai_generation_adapter.requests,
        "post",
        lambda *a, **kw: _FakeHttpResponse(200, {"data": [{"b64_json": b64_img}]}),
    )

    payload = {
        "after_image_path": "after.jpg",
        "subregion_keys": ["tear_trough"],
        "simulation_track": "postop_refine",
        "provider": "direct_images_edits",
        "ai_generation_authorized": True,
    }
    r1 = client.post(f"/api/cases/{case_id}/simulate-after", json=payload)
    r2 = client.post(f"/api/cases/{case_id}/simulate-after", json=payload)
    r3 = client.post(f"/api/cases/{case_id}/simulate-after", json=payload)
    assert r1.status_code == 200 and r1.json()["status"] == "done"
    assert r2.status_code == 200 and r2.json()["status"] == "done"
    assert r3.status_code == 429
    assert r3.json()["limit_type"] == "daily_call_limit"

    budget = client.get("/api/system/budget").json()
    assert budget["call_count"] == 2
    assert budget["blocked_count"] == 1
    assert budget["estimated_cost_usd"] == pytest.approx(0.10, abs=1e-4)


def test_generation_budget_usd_cap_and_video_submit(temp_db, monkeypatch):
    monkeypatch.setenv("CASE_WORKBENCH_GEN_DAILY_CALL_LIMIT", "100")
    monkeypatch.setenv("CASE_WORKBENCH_GEN_DAILY_BUDGET_USD", "0.08")
    monkeypatch.setenv("CASE_WORKBENCH_GEN_IMAGE_EST_USD", "0.05")
    monkeypatch.setenv("CASE_WORKBENCH_GEN_VIDEO_EST_USD", "0.30")
    monkeypatch.setenv("SMART_RETOUCH_DIRECT_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("SMART_RETOUCH_DIRECT_API_KEY", "test-key")

    b64_img = base64.b64encode(_png_bytes()).decode("ascii")
    monkeypatch.setattr(
        ai_generation_adapter.requests,
        "post",
        lambda *a, **kw: _FakeHttpResponse(200, {"data": [{"b64_json": b64_img}]}),
    )

    ai_generation_adapter._direct_post_with_retry(
        endpoint="https://example.invalid/v1/images/generations",
        headers={"Authorization": "Bearer test-key"},
        model_chain=["stub-img"],
        prompt="hello",
        json_mode=True,
    )
    with pytest.raises(generation_budget.BudgetExceededError) as exc_info:
        ai_generation_adapter._direct_post_with_retry(
            endpoint="https://example.invalid/v1/images/generations",
            headers={"Authorization": "Bearer test-key"},
            model_chain=["stub-img"],
            prompt="hello",
            json_mode=True,
        )
    assert exc_info.value.limit_type == "daily_budget_usd"

    with pytest.raises(generation_budget.BudgetExceededError) as vid_exc:
        video_generation_adapter.submit_video_task(prompt="smile")
    assert vid_exc.value.limit_type == "daily_budget_usd"


def test_generation_budget_caps_total_attempts_per_task(temp_db, monkeypatch):
    monkeypatch.setenv("CASE_WORKBENCH_GEN_DAILY_CALL_LIMIT", "100")
    monkeypatch.setenv("CASE_WORKBENCH_GEN_DAILY_BUDGET_USD", "50")
    monkeypatch.setenv("CASE_WORKBENCH_GEN_MAX_ATTEMPTS_PER_TASK", "2")
    monkeypatch.setenv("CASE_WORKBENCH_DIRECT_MAX_RETRIES", "3")
    monkeypatch.setenv("CASE_WORKBENCH_DIRECT_RETRY_BASE_SEC", "0")

    calls = 0

    def _always_503(*a, **kw):
        nonlocal calls
        calls += 1
        return _FakeHttpResponse(503, None, text="busy")

    monkeypatch.setattr(ai_generation_adapter.requests, "post", _always_503)
    with pytest.raises(ai_generation_adapter.DirectProviderError) as exc_info:
        ai_generation_adapter._direct_post_with_retry(
            endpoint="https://example.invalid/v1/images/generations",
            headers={},
            model_chain=["m1", "m2"],
            prompt="hello",
            json_mode=True,
        )
    assert calls == 2
    assert exc_info.value.error_category == "attempt_limit"


def test_local_auth_guard_bind_and_middleware(client, monkeypatch):
    local_auth.validate_bind_security("127.0.0.1", "")
    local_auth.validate_bind_security("localhost", "")
    local_auth.validate_bind_security("::1", "")
    with pytest.raises(RuntimeError):
        local_auth.validate_bind_security("0.0.0.0", "")
    local_auth.validate_bind_security("0.0.0.0", "secret-token")

    # Without token: local TestClient passes, forwarded header blocked with 403.
    monkeypatch.delenv("CASE_WORKBENCH_API_TOKEN", raising=False)
    assert client.get("/api/cases").status_code == 200
    assert client.get("/api/cases", headers={"X-Forwarded-For": "203.0.113.10"}).status_code == 403

    # With token: /healthz stays open; API requires Bearer or X-API-Token.
    monkeypatch.setenv("CASE_WORKBENCH_API_TOKEN", "s3cr3t")
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/cases").status_code == 401
    assert client.get("/api/cases", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/cases", headers={"Authorization": "Bearer s3cr3t"}).status_code == 200
    assert client.get("/api/cases", headers={"X-API-Token": "s3cr3t"}).status_code == 200
