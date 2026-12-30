"""Tests for isolated video generation adapter, runner, and /api/video-runs API."""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest


def _png_data_url() -> str:
    # Valid 1x1 PNG
    raw = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


def _mp4_data_url() -> str:
    # Minimal ftyp box header bytes for upload validation test
    raw = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + (b"\x00" * 64)
    return "data:video/mp4;base64," + base64.b64encode(raw).decode("ascii")


@pytest.fixture
def video_env(monkeypatch, tmp_path):
    from backend import video_runs

    storage = tmp_path / "video-runs"
    monkeypatch.setattr(video_runs, "VIDEO_RUN_ROOT", storage)
    monkeypatch.setenv("SMART_RETOUCH_DIRECT_BASE_URL", "https://api.tu-zi.com/v1")
    monkeypatch.setenv("SMART_RETOUCH_DIRECT_API_KEY", "sk-test-never-leak-this-secret")
    monkeypatch.setenv("SMART_RETOUCH_DIRECT_VIDEO_MODEL", "veo3-fast")
    monkeypatch.setenv("CASE_WORKBENCH_VIDEO_POLL_INTERVAL_SEC", "0.5")
    return {"storage": storage}


class _Resp:
    def __init__(self, status_code=200, json_body=None, content=b"", headers=None, text=""):
        self.status_code = status_code
        self._json = json_body
        self.content = content
        self.headers = headers or {}
        self.text = text or (json.dumps(json_body) if json_body is not None else "")

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


def test_video_catalog_lists_tools_presets_and_hides_secret(client, video_env):
    resp = client.get("/api/video-runs/catalog")
    assert resp.status_code == 200
    body = resp.json()
    raw = resp.text
    assert "sk-test-never-leak-this-secret" not in raw
    keys = {t["key"] for t in body["tools"]}
    assert keys == {"text-image-to-video", "motion-mimic", "micro-motion"}
    assert len(body["presets"]["micro_motion"]) == 6
    prov = body["providers"]["direct_tuzi_videos"]
    assert prov["ready"] is True
    assert prov["api_key_configured"] is True
    assert "veo3-fast" in prov["recommended_models"]


def test_video_run_validation(client, video_env):
    # Auth required
    r = client.post("/api/video-runs", json={"tool": "text-image-to-video", "ai_generation_authorized": False})
    assert r.status_code == 400

    # motion-mimic requires both reference image and motion video
    r2 = client.post("/api/video-runs", json={"tool": "motion-mimic", "ai_generation_authorized": True})
    assert r2.status_code == 400

    r3 = client.post(
        "/api/video-runs",
        json={
            "tool": "motion-mimic",
            "reference_images": [{"kind": "upload", "upload_name": "face.png", "data_url": _png_data_url()}],
            "ai_generation_authorized": True,
        },
    )
    assert r3.status_code == 400

    # micro-motion requires reference image
    r4 = client.post("/api/video-runs", json={"tool": "micro-motion", "ai_generation_authorized": True})
    assert r4.status_code == 400

    # Non-HTTPS / local URLs rejected
    r5 = client.post(
        "/api/video-runs",
        json={
            "tool": "micro-motion",
            "reference_images": [{"kind": "url", "url": "file:///etc/passwd"}],
            "ai_generation_authorized": True,
        },
    )
    assert r5.status_code == 400

    r6 = client.post(
        "/api/video-runs",
        json={
            "tool": "micro-motion",
            "reference_images": [{"kind": "url", "url": "https://127.0.0.1/a.png"}],
            "ai_generation_authorized": True,
        },
    )
    assert r6.status_code == 400


def test_video_run_multipart_lifecycle_and_cdn_header_safety(client, video_env, monkeypatch):
    from backend import db, video_generation_adapter

    calls: list[dict] = []
    poll_count = {"n": 0}
    fake_mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isomVIDEO_BYTES"

    def fake_post(url, **kwargs):
        calls.append({"method": "POST", "url": url, "has_files": bool(kwargs.get("files")), "data": kwargs.get("data")})
        return _Resp(200, json_body={"id": "vid_task_001", "status": "queued"}, headers={"x-request-id": "req-1"})

    def fake_get(url, **kwargs):
        calls.append({"method": "GET", "url": url, "headers": dict(kwargs.get("headers") or {})})
        if url.endswith("/vid_task_001"):
            poll_count["n"] += 1
            if poll_count["n"] == 1:
                return _Resp(200, json_body={"id": "vid_task_001", "status": "in_progress", "progress": 60})
            return _Resp(
                200,
                json_body={
                    "id": "vid_task_001",
                    "status": "completed",
                    "video_url": "https://cdn.example-storage.invalid/signed/out.mp4?sig=abc",
                },
            )
        if "cdn.example-storage.invalid" in url:
            return _Resp(200, content=fake_mp4, headers={"content-type": "video/mp4"})
        raise AssertionError(f"unexpected GET {url}")

    monkeypatch.setattr(video_generation_adapter.requests, "post", fake_post)
    monkeypatch.setattr(video_generation_adapter.requests, "get", fake_get)

    resp = client.post(
        "/api/video-runs?async_mode=false",
        json={
            "tool": "motion-mimic",
            "prompt": "柔和自然光线",
            "duration_sec": 5,
            "aspect_ratio": "9:16",
            "resolution": "720p",
            "async_mode": False,
            "reference_images": [{"kind": "upload", "upload_name": "face.png", "data_url": _png_data_url()}],
            "motion_video": {"kind": "upload", "upload_name": "ref.mp4", "data_url": _mp4_data_url()},
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done"
    assert body["upstream_task_id"] == "vid_task_001"
    assert "只复刻参考视频中的人体动作和运动节奏" in body["prompt"]
    assert "变形，闪烁，身份漂移" in body["negative_prompt"]
    assert body["audit"]["policy"]["can_publish_default"] is False

    # Multipart upload sent both image and motion video
    post_call = next(c for c in calls if c["method"] == "POST")
    assert post_call["has_files"] is True

    # External CDN download MUST NOT receive Bearer Authorization header
    cdn_call = next(c for c in calls if "cdn.example-storage.invalid" in c["url"])
    assert "Authorization" not in cdn_call["headers"]

    # Video file endpoint streams exact bytes
    file_resp = client.get(f"/api/video-runs/{body['id']}/file?kind=video")
    assert file_resp.status_code == 200
    assert file_resp.content == fake_mp4
    assert file_resp.headers["content-type"].startswith("video/mp4")

    # tool_runs table must stay strictly untouched by video runs
    with db.connect() as conn:
        count_img = conn.execute("SELECT COUNT(*) FROM tool_runs").fetchone()[0]
    assert count_img == 0


def test_video_download_rejects_html_error_page(tmp_path, video_env, monkeypatch):
    from backend import video_generation_adapter

    monkeypatch.setattr(
        video_generation_adapter.requests,
        "get",
        lambda url, **kw: _Resp(200, content=b"<!doctype html><html>error</html>", headers={"content-type": "text/html"}),
    )
    with pytest.raises(RuntimeError, match="HTML error page"):
        video_generation_adapter.download_video_content(
            "vid_html",
            video_url="https://cdn.example-storage.invalid/bad.mp4",
            dest_path=tmp_path / "out.mp4",
        )


def test_video_cancel_recover_and_sync_without_resubmit(client, video_env, monkeypatch):
    from backend import db, video_generation_adapter, video_runs

    now = video_runs._now_iso()
    with db.connect() as conn:
        # Row 1: queued (no upstream task) -> cancellable
        cur1 = conn.execute(
            """
            INSERT INTO video_runs (tool_key, status, provider, model_name, prompt, created_at, updated_at)
            VALUES ('text-image-to-video', 'queued', 'direct_tuzi_videos', 'veo3-fast', 'hi', ?, ?)
            """,
            (now, now),
        )
        queued_id = int(cur1.lastrowid)

        # Row 2: running with saved upstream_task_id -> interrupted recovery -> sync completes without POST
        cur2 = conn.execute(
            """
            INSERT INTO video_runs (tool_key, status, provider, model_name, upstream_task_id, prompt, created_at, updated_at)
            VALUES ('micro-motion', 'running', 'direct_tuzi_videos', 'veo3-fast', 'vid_resume_99', 'smile', ?, ?)
            """,
            (now, now),
        )
        resume_id = int(cur2.lastrowid)

    # Cancel queued run -> 200; cancel again -> 409
    c1 = client.post(f"/api/video-runs/{queued_id}/cancel")
    assert c1.status_code == 200
    assert c1.json()["status"] == "cancelled"
    assert client.post(f"/api/video-runs/{queued_id}/cancel").status_code == 409

    # Recover interrupted run (leaves upstream_task_id intact)
    recovered = video_runs.recover_interrupted_video_runs()
    assert recovered == 1
    after_rec = client.get(f"/api/video-runs/{resume_id}").json()
    assert after_rec["status"] == "failed"
    assert after_rec["upstream_task_id"] == "vid_resume_99"
    assert after_rec["audit"]["can_sync"] is True

    # Sync polls existing task_id and downloads MP4 from /content endpoint with Bearer auth
    post_called = {"n": 0}
    content_headers: dict = {}

    def fake_post(*a, **kw):
        post_called["n"] += 1
        raise AssertionError("sync must never re-submit POST")

    def fake_get(url, **kw):
        if url.endswith("/vid_resume_99"):
            return _Resp(200, json_body={"id": "vid_resume_99", "status": "completed"})
        if url.endswith("/vid_resume_99/content"):
            content_headers.update(kw.get("headers") or {})
            return _Resp(200, content=b"\x00\x00\x00\x18ftypmp42RESUMED", headers={"content-type": "video/mp4"})
        raise AssertionError(f"unexpected GET {url}")

    monkeypatch.setattr(video_generation_adapter.requests, "post", fake_post)
    monkeypatch.setattr(video_generation_adapter.requests, "get", fake_get)

    synced = client.post(f"/api/video-runs/{resume_id}/sync")
    assert synced.status_code == 200, synced.text
    assert synced.json()["status"] == "done"
    assert post_called["n"] == 0
    assert content_headers.get("Authorization") == "Bearer sk-test-never-leak-this-secret"
    assert Path(video_env["storage"], str(resume_id), "output.mp4").is_file()


def test_delete_video_run_guards_active_and_removes_record_and_files(client, video_env):
    from backend import db

    # 404 on unknown id
    assert client.delete("/api/video-runs/999999").status_code == 404

    now = "2026-12-29T00:00:00+00:00"
    with db.connect() as conn:
        done_id = conn.execute(
            """
            INSERT INTO video_runs (tool_key, status, prompt, audit_json, output_refs_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("text-image-to-video", "done", "done test", "{}", "[]", now, now),
        ).lastrowid
        queued_id = conn.execute(
            """
            INSERT INTO video_runs (tool_key, status, prompt, audit_json, output_refs_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("text-image-to-video", "queued", "queued test", "{}", "[]", now, now),
        ).lastrowid
        running_id = conn.execute(
            """
            INSERT INTO video_runs (tool_key, status, prompt, audit_json, output_refs_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("text-image-to-video", "running", "running test", "{}", "[]", now, now),
        ).lastrowid

    run_dir = Path(video_env["storage"], str(done_id))
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "output.mp4").write_bytes(b"fake-mp4")

    # Active rows return 409 and remain
    assert client.delete(f"/api/video-runs/{queued_id}").status_code == 409
    assert client.delete(f"/api/video-runs/{running_id}").status_code == 409
    assert client.get(f"/api/video-runs/{queued_id}").status_code == 200
    assert client.get(f"/api/video-runs/{running_id}").status_code == 200

    # Done row deletes DB row and disk dir
    del_resp = client.delete(f"/api/video-runs/{done_id}")
    assert del_resp.status_code == 200, del_resp.text
    assert del_resp.json() == {"deleted": True, "id": done_id}
    assert not run_dir.exists()
    assert client.get(f"/api/video-runs/{done_id}").status_code == 404
    assert all(item["id"] != done_id for item in client.get("/api/video-runs").json())


def test_micro_motion_accepts_step1_tool_run_handoff_and_blocks_motion_video_handoff(
    client, video_env, monkeypatch, tmp_path
):
    from backend import db, tool_runs, video_generation_adapter

    tool_root = tmp_path / "tool-runs"
    monkeypatch.setattr(tool_runs, "TOOL_RUN_ROOT", tool_root)
    img_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    step1_dir = tool_root / "101"
    step1_dir.mkdir(parents=True, exist_ok=True)
    raw_path = step1_dir / "generated_raw.png"
    raw_path.write_bytes(img_bytes)
    now = "2026-12-29T00:00:00+00:00"
    with db.connect() as conn:
        step1_id = int(
            conn.execute(
                """
                INSERT INTO tool_runs
                  (tool_key, status, focus_targets_json, input_json, output_refs_json, audit_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "single-area-adjustment",
                    "done",
                    json.dumps(["鼻背", "下颌线"], ensure_ascii=False),
                    json.dumps({"simulation_track": "preop_simulation"}, ensure_ascii=False),
                    json.dumps([{"kind": "generated_raw", "path": str(raw_path), "watermarked": False}]),
                    "{}",
                    now,
                    now,
                ),
            ).lastrowid
        )

    fake_mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isomVIDEO_BYTES"

    def fake_post(url, **kwargs):
        return _Resp(200, json_body={"id": "vid_handoff_001", "status": "queued"})

    def fake_get(url, **kwargs):
        if url.endswith("/vid_handoff_001"):
            return _Resp(
                200,
                json_body={
                    "id": "vid_handoff_001",
                    "status": "completed",
                    "video_url": "https://cdn.example-storage.invalid/signed/handoff.mp4",
                },
            )
        if "cdn.example-storage.invalid" in url:
            return _Resp(200, content=fake_mp4, headers={"content-type": "video/mp4"})
        raise AssertionError(f"unexpected GET {url}")

    monkeypatch.setattr(video_generation_adapter.requests, "post", fake_post)
    monkeypatch.setattr(video_generation_adapter.requests, "get", fake_get)

    # motion_video MUST reject kind="tool_run"
    bad_motion = client.post(
        "/api/video-runs?async_mode=false",
        json={
            "tool": "motion-mimic",
            "async_mode": False,
            "reference_images": [{"kind": "upload", "upload_name": "face.png", "data_url": _png_data_url()}],
            "motion_video": {"kind": "tool_run", "source_run_id": step1_id, "source_kind": "generated_raw"},
            "ai_generation_authorized": True,
        },
    )
    assert bad_motion.status_code == 400
    assert "reference_images" in bad_motion.json()["detail"]

    resp = client.post(
        "/api/video-runs?async_mode=false",
        json={
            "tool": "micro-motion",
            "motion_preset": "gentle_smile",
            "duration_sec": 5,
            "aspect_ratio": "9:16",
            "resolution": "720p",
            "async_mode": False,
            "reference_images": [
                {
                    "kind": "tool_run",
                    "source_run_id": step1_id,
                    "source_kind": "generated_raw",
                    "role": "identity",
                }
            ],
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done"
    assert "步骤 2 微动态预览锁定" in body["prompt"]
    assert "鼻背、下颌线" in body["prompt"]
    assert body["audit"]["handoff_lineage"]["source_run_id"] == step1_id
    assert body["audit"]["handoff_lineage"]["source_tool"] == "single-area-adjustment"
    assert body["audit"]["policy"]["derived_from_simulation_run_id"] == step1_id
    assert body["audit"]["policy"]["consultation_stage"] == "step2_motion_preview"
    assert body["audit"]["policy"]["can_publish_default"] is False
    assert body["audit"]["policy"]["mix_with_real_case"] is False


def test_google_ai_studio_web_handoff_and_mp4_archive_preserves_step1_lineage(
    client, video_env, monkeypatch, tmp_path
):
    from backend import db, tool_runs

    catalog = client.get("/api/video-runs/catalog")
    assert catalog.status_code == 200, catalog.text
    cat_body = catalog.json()
    assert cat_body["default_provider"] in {"google_flow_auto", "google_flow_web"}
    assert "google_flow_auto" in cat_body["providers"]
    assert cat_body["providers"]["google_flow_web"]["ready"] is True
    assert cat_body["providers"]["google_ai_studio_web"]["ready"] is True
    assert len(cat_body["presets"]["secondary_edit_presets"]) >= 4

    tool_root = tmp_path / "tool-runs-web"
    monkeypatch.setattr(tool_runs, "TOOL_RUN_ROOT", tool_root)
    img_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    step1_dir = tool_root / "202"
    step1_dir.mkdir(parents=True, exist_ok=True)
    raw_path = step1_dir / "generated_raw.png"
    raw_path.write_bytes(img_bytes)
    now = "2026-12-29T00:00:00+00:00"
    with db.connect() as conn:
        step1_id = int(
            conn.execute(
                """
                INSERT INTO tool_runs
                  (tool_key, status, focus_targets_json, input_json, output_refs_json, audit_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "single-area-adjustment",
                    "done",
                    json.dumps(["苹果肌", "法令纹"], ensure_ascii=False),
                    json.dumps({"simulation_track": "preop_simulation"}, ensure_ascii=False),
                    json.dumps([{"kind": "generated_raw", "path": str(raw_path), "watermarked": False}]),
                    "{}",
                    now,
                    now,
                ),
            ).lastrowid
        )

    created = client.post(
        "/api/video-runs",
        json={
            "tool": "micro-motion",
            "provider": "google_ai_studio_web",
            "motion_preset": "gentle_smile",
            "duration_sec": 5,
            "aspect_ratio": "9:16",
            "resolution": "720p",
            "reference_images": [
                {
                    "kind": "tool_run",
                    "source_run_id": step1_id,
                    "source_kind": "generated_raw",
                    "role": "identity",
                }
            ],
            "ai_generation_authorized": True,
        },
    )
    assert created.status_code == 200, created.text
    vrun = created.json()
    assert vrun["status"] == "awaiting_upload"
    assert vrun["provider"] == "google_ai_studio_web"
    handoff = vrun["audit"]["web_handoff"]
    assert handoff["launch_url"] == "https://aistudio.google.com/"
    assert "步骤 2 微动态预览锁定" in handoff["copy_prompt"]
    assert "苹果肌、法令纹" in handoff["copy_prompt"]
    ref_resp = client.get(f"/api/video-runs/{vrun['id']}/file?kind=reference_image")
    assert ref_resp.status_code == 200

    # Reject HTML disguised as MP4
    html_b64 = base64.b64encode(b"<!DOCTYPE html><html>error</html>").decode("ascii")
    bad_attach = client.post(
        f"/api/video-runs/{vrun['id']}/attach-video",
        json={"upload_name": "bad.mp4", "data_url": f"data:video/mp4;base64,{html_b64}"},
    )
    assert bad_attach.status_code == 400

    # Archive real MP4 bytes and verify lineage + policy preserved
    attached = client.post(
        f"/api/video-runs/{vrun['id']}/attach-video",
        json={"upload_name": "aistudio-out.mp4", "data_url": _mp4_data_url()},
    )
    assert attached.status_code == 200, attached.text
    done_vrun = attached.json()
    assert done_vrun["status"] == "done"
    assert done_vrun["audit"]["handoff_lineage"]["source_run_id"] == step1_id
    assert done_vrun["audit"]["policy"]["can_publish_default"] is False
    assert done_vrun["audit"]["policy"]["mix_with_real_case"] is False
    vid_resp = client.get(f"/api/video-runs/{vrun['id']}/file?kind=video")
    assert vid_resp.status_code == 200
    assert vid_resp.headers["content-type"] == "video/mp4"


def test_google_flow_web_handoff_secondary_edit_url_and_revisions(
    client, video_env, monkeypatch, tmp_path
):
    from backend import db, tool_runs, video_runs

    tool_root = tmp_path / "tool-runs-flow"
    monkeypatch.setattr(tool_runs, "TOOL_RUN_ROOT", tool_root)
    img_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    step1_dir = tool_root / "303"
    step1_dir.mkdir(parents=True, exist_ok=True)
    raw_path = step1_dir / "generated_raw.png"
    raw_path.write_bytes(img_bytes)
    now = "2026-12-29T00:00:00+00:00"
    with db.connect() as conn:
        step1_id = int(
            conn.execute(
                """
                INSERT INTO tool_runs
                  (tool_key, status, focus_targets_json, input_json, output_refs_json, audit_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "single-area-adjustment",
                    "done",
                    json.dumps(["泪沟", "下巴"], ensure_ascii=False),
                    json.dumps({"simulation_track": "preop_simulation"}, ensure_ascii=False),
                    json.dumps([{"kind": "generated_raw", "path": str(raw_path), "watermarked": False}]),
                    "{}",
                    now,
                    now,
                ),
            ).lastrowid
        )

    created = client.post(
        "/api/video-runs",
        json={
            "tool": "micro-motion",
            "provider": "google_flow_web",
            "motion_preset": "gentle_smile",
            "duration_sec": 5,
            "aspect_ratio": "9:16",
            "resolution": "720p",
            "reference_images": [
                {
                    "kind": "tool_run",
                    "source_run_id": step1_id,
                    "source_kind": "generated_raw",
                    "role": "identity",
                }
            ],
            "ai_generation_authorized": True,
        },
    )
    assert created.status_code == 200, created.text
    vrun = created.json()
    run_id = vrun["id"]
    assert vrun["status"] == "awaiting_upload"
    assert vrun["provider"] == "google_flow_web"
    handoff = vrun["audit"]["web_handoff"]
    assert handoff["launch_url"] == "https://flow.google.com/"
    assert "泪沟、下巴" in handoff["secondary_edit_guard"]
    assert handoff["revision"] == 0

    # Reject non-allowlisted external edit URLs
    for bad_url in (
        "https://evil.example/project/1/edit/2",
        "javascript:alert(1)",
        "http://127.0.0.1:8000/edit",
        "http://flow.google.com/project/1/edit/2",
    ):
        bad_resp = client.patch(
            f"/api/video-runs/{run_id}/web-handoff",
            json={"external_url": bad_url},
        )
        assert bad_resp.status_code == 400, f"expected 400 for {bad_url}, got {bad_resp.status_code}"

    # Accept valid Flow /edit/ URL
    edit_url = "https://flow.google.com/project/proj-123/edit/clip-456"
    saved = client.patch(f"/api/video-runs/{run_id}/web-handoff", json={"external_url": edit_url})
    assert saved.status_code == 200, saved.text
    assert saved.json()["audit"]["web_handoff"]["external_url"] == edit_url

    # Attach v1 then v2 secondary edit; verify cache-busting URL, preserved v1 file, and lineage
    v1_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isomFLOW_V1_BYTES"
    v2_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isomFLOW_V2_EDITED_BYTES"
    r1 = client.post(
        f"/api/video-runs/{run_id}/attach-video",
        json={
            "upload_name": "flow-v1.mp4",
            "data_url": f"data:video/mp4;base64,{base64.b64encode(v1_bytes).decode('ascii')}",
        },
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["status"] == "done"
    assert b1["audit"]["video_revision"] == 1
    assert any(ref.get("kind") == "video" and ref.get("url", "").endswith("&v=1") for ref in b1["output_refs"])

    r2 = client.post(
        f"/api/video-runs/{run_id}/attach-video",
        json={
            "upload_name": "flow-v2.mp4",
            "data_url": f"data:video/mp4;base64,{base64.b64encode(v2_bytes).decode('ascii')}",
            "revision_note": "softer lighting",
        },
    )
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["status"] == "done"
    assert b2["audit"]["video_revision"] == 2
    assert len(b2["audit"]["revisions"]) == 2
    assert b2["audit"]["web_handoff"]["external_url"] == edit_url
    assert b2["audit"]["handoff_lineage"]["source_run_id"] == step1_id
    assert b2["audit"]["policy"]["can_publish_default"] is False
    assert b2["audit"]["policy"]["mix_with_real_case"] is False
    assert any(ref.get("kind") == "video" and ref.get("url", "").endswith("&v=2") for ref in b2["output_refs"])

    run_dir = video_runs.VIDEO_RUN_ROOT / str(run_id)
    assert (run_dir / "output-v1.mp4").read_bytes() == v1_bytes
    assert (run_dir / "output-v2.mp4").read_bytes() == v2_bytes
    latest_resp = client.get(f"/api/video-runs/{run_id}/file?kind=video")
    assert latest_resp.status_code == 200
    assert latest_resp.content == v2_bytes


def test_google_flow_auto_generate_secondary_edit_fallback_and_restart_recovery(
    client, video_env, monkeypatch, tmp_path
):
    from backend import db, flow_browser_adapter, tool_runs, video_runs

    monkeypatch.setattr(
        flow_browser_adapter,
        "flow_browser_status",
        lambda: {"provider": "google_flow_auto", "ready": True, "status": "ready", "reason": "", "model": "google-flow-auto", "recommended_models": ["google-flow-auto"], "supports_secondary_edit": True},
    )

    # motion-mimic must be rejected for google_flow_auto
    bad_mimic = client.post(
        "/api/video-runs?async_mode=false",
        json={
            "tool": "motion-mimic",
            "provider": "google_flow_auto",
            "async_mode": False,
            "reference_images": [{"kind": "upload", "upload_name": "face.png", "data_url": _png_data_url()}],
            "motion_video": {"kind": "upload", "upload_name": "m.mp4", "data_url": _mp4_data_url()},
            "ai_generation_authorized": True,
        },
    )
    assert bad_mimic.status_code == 400
    assert "motion-mimic" in bad_mimic.json()["detail"]

    tool_root = tmp_path / "tool-runs-auto"
    monkeypatch.setattr(tool_runs, "TOOL_RUN_ROOT", tool_root)
    step1_dir = tool_root / "404"
    step1_dir.mkdir(parents=True, exist_ok=True)
    raw_path = step1_dir / "generated_raw.png"
    raw_path.write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))
    now = "2026-12-29T00:00:00+00:00"
    with db.connect() as conn:
        step1_id = int(
            conn.execute(
                """
                INSERT INTO tool_runs
                  (tool_key, status, focus_targets_json, input_json, output_refs_json, audit_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "single-area-adjustment",
                    "done",
                    json.dumps(["泪沟", "下巴"], ensure_ascii=False),
                    json.dumps({"simulation_track": "preop_simulation"}, ensure_ascii=False),
                    json.dumps([{"kind": "generated_raw", "path": str(raw_path), "watermarked": False}]),
                    "{}",
                    now,
                    now,
                ),
            ).lastrowid
        )

    v1_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isomAUTO_V1_BYTES"
    v2_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isomAUTO_V2_BYTES"

    def fake_gen(**kwargs):
        out = Path(kwargs["output_path"])
        out.write_bytes(v1_bytes)
        return {
            "edit_url": "https://flow.google.com/project/auto-p/edit/auto-c1",
            "project_url": "https://flow.google.com/project/auto-p",
            "credits_quoted": 12,
            "suggested_filename": "auto-v1.mp4",
            "video_path": str(out),
            "video_bytes": len(v1_bytes),
        }

    def fake_edit(**kwargs):
        out = Path(kwargs["output_path"])
        out.write_bytes(v2_bytes)
        assert "光线更柔和" in kwargs["edit_prompt"]
        assert "泪沟、下巴" in kwargs["edit_prompt"]
        return {
            "edit_url": kwargs["edit_url"],
            "credits_quoted": 12,
            "suggested_filename": "auto-v2.mp4",
            "video_path": str(out),
            "video_bytes": len(v2_bytes),
        }

    monkeypatch.setattr(flow_browser_adapter, "run_flow_generate", fake_gen)
    monkeypatch.setattr(flow_browser_adapter, "run_flow_secondary_edit", fake_edit)

    created = client.post(
        "/api/video-runs?async_mode=false",
        json={
            "tool": "micro-motion",
            "provider": "google_flow_auto",
            "async_mode": False,
            "motion_preset": "gentle_smile",
            "reference_images": [{"kind": "tool_run", "source_run_id": step1_id, "source_kind": "generated_raw", "role": "identity"}],
            "ai_generation_authorized": True,
        },
    )
    assert created.status_code == 200, created.text
    vrun = created.json()
    run_id = vrun["id"]
    assert vrun["status"] == "done"
    assert vrun["audit"]["video_revision"] == 1
    assert vrun["audit"]["credits_quoted"] == 12
    assert vrun["audit"]["web_handoff"]["external_url"] == "https://flow.google.com/project/auto-p/edit/auto-c1"
    assert vrun["audit"]["policy"]["can_publish_default"] is False
    assert any(r.get("kind") == "video" and r.get("url", "").endswith("&v=1") for r in vrun["output_refs"])

    # Trigger automated secondary edit -> v2, keep v1 on disk
    edited = client.post(
        f"/api/video-runs/{run_id}/flow-edit?async_mode=false",
        json={"preset_key": "softer_lighting", "instruction": "额头反光再弱一点", "async_mode": False},
    )
    assert edited.status_code == 200, edited.text
    v2 = edited.json()
    assert v2["status"] == "done"
    assert v2["audit"]["video_revision"] == 2
    assert len(v2["audit"]["revisions"]) == 2
    assert any(r.get("kind") == "video" and r.get("url", "").endswith("&v=2") for r in v2["output_refs"])
    assert (video_runs.VIDEO_RUN_ROOT / str(run_id) / "output-v1.mp4").read_bytes() == v1_bytes
    assert (video_runs.VIDEO_RUN_ROOT / str(run_id) / "output-v2.mp4").read_bytes() == v2_bytes

    # Secondary edit failure preserves previous v2
    def fake_edit_fail(**kwargs):
        raise flow_browser_adapter.FlowAutomationFallbackError("login expired", error_category="login_required", keep_task_space=True)

    monkeypatch.setattr(flow_browser_adapter, "run_flow_secondary_edit", fake_edit_fail)
    failed_edit = client.post(
        f"/api/video-runs/{run_id}/flow-edit?async_mode=false",
        json={"preset_key": "slow_push_in", "async_mode": False},
    )
    assert failed_edit.status_code == 200
    fe = failed_edit.json()
    assert fe["status"] == "done"
    assert fe["audit"]["video_revision"] == 2
    assert "login expired" in (fe["error_message"] or "")

    # Initial generation blocker gracefully falls back to awaiting_upload
    def fake_gen_fail(**kwargs):
        raise flow_browser_adapter.FlowAutomationFallbackError(
            "需要登录",
            error_category="login_required",
            fallback_url="https://flow.google.com/",
            keep_task_space=True,
        )

    monkeypatch.setattr(flow_browser_adapter, "run_flow_generate", fake_gen_fail)
    fb = client.post(
        "/api/video-runs?async_mode=false",
        json={
            "tool": "micro-motion",
            "provider": "google_flow_auto",
            "async_mode": False,
            "reference_images": [{"kind": "upload", "upload_name": "face.png", "data_url": _png_data_url()}],
            "ai_generation_authorized": True,
        },
    )
    assert fb.status_code == 200
    fb_body = fb.json()
    assert fb_body["status"] == "awaiting_upload"
    assert fb_body["audit"]["error_category"] == "login_required"
    assert fb_body["audit"]["task_space_kept"] is True

    # Restart recovery: running flow-auto without video -> awaiting_upload; with video -> done
    with db.connect() as conn:
        conn.execute("UPDATE video_runs SET status = 'running' WHERE id = ?", (fb_body["id"],))
        conn.execute("UPDATE video_runs SET status = 'running' WHERE id = ?", (run_id,))
    recovered = video_runs.recover_interrupted_video_runs()
    assert recovered == 2
    assert client.get(f"/api/video-runs/{fb_body['id']}").json()["status"] == "awaiting_upload"
    assert client.get(f"/api/video-runs/{run_id}").json()["status"] == "done"
