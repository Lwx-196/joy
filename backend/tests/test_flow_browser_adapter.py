"""Unit tests for Google Flow browser automation adapter (stubbed ego-browser binary)."""
from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path

import pytest

from backend import flow_browser_adapter as adapter


def _write_fake_ego(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "fake-ego-browser"
    script.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def test_flow_browser_status_missing_and_ready(monkeypatch, tmp_path):
    missing = tmp_path / "does-not-exist"
    monkeypatch.setenv("CASE_WORKBENCH_EGO_BROWSER_BIN", str(missing))
    st = adapter.flow_browser_status()
    assert st["ready"] is False
    assert st["status"] == "blocked_missing_browser"

    fake = _write_fake_ego(tmp_path, "import sys\nsys.exit(0)\n")
    monkeypatch.setenv("CASE_WORKBENCH_EGO_BROWSER_BIN", str(fake))
    st2 = adapter.flow_browser_status()
    assert st2["ready"] is True
    assert st2["provider"] == "google_flow_auto"
    assert st2["supports_secondary_edit"] is True


def test_run_flow_generate_allows_any_credits_and_closes_space(monkeypatch, tmp_path):
    log_file = tmp_path / "invocations.log"
    fake = _write_fake_ego(
        tmp_path,
        f"""
import json, re, sys
from pathlib import Path

script = sys.stdin.read()
with open({str(log_file)!r}, "a", encoding="utf-8") as fh:
    fh.write("CLOSE" if "finish(" in script else "GEN")
    fh.write("\\n")

if "finish(" in script:
    sys.exit(0)

m = re.search(r"const CFG = (\\{{.*\\}});", script)
cfg = json.loads(m.group(1))
Path(cfg["outputPath"]).write_bytes(b"\\x00\\x00\\x00\\x18ftypmp42\\x00\\x00\\x00\\x00mp42isomFLOW_AUTO_REAL")
print('FLOW_EVENT:{{"type":"progress","phase":"opening_flow","pct":15,"message":"open"}}', flush=True)
print('FLOW_EVENT:{{"type":"progress","phase":"generating","pct":65,"message":"gen"}}', flush=True)
print('FLOW_EVENT:{{"type":"result","edit_url":"https://flow.google.com/project/p1/edit/c1","project_url":"https://flow.google.com/project/p1","credits_quoted":35,"suggested_filename":"out.mp4"}}', flush=True)
""",
    )
    monkeypatch.setenv("CASE_WORKBENCH_EGO_BROWSER_BIN", str(fake))
    ref = tmp_path / "ref.jpg"
    ref.write_bytes(b"\xff\xd8\xff\xe0fakejpg")
    out = tmp_path / "output-v1.mp4"
    phases: list[tuple[str, int]] = []

    res = adapter.run_flow_generate(
        run_id=7,
        prompt="gentle smile",
        reference_image_path=ref,
        output_path=out,
        on_progress=lambda phase, pct, msg: phases.append((phase, pct)),
    )
    assert res["credits_quoted"] == 35
    assert res["edit_url"] == "https://flow.google.com/project/p1/edit/c1"
    assert res["video_bytes"] > 16
    assert out.is_file()
    assert ("opening_flow", 15) in phases
    assert ("generating", 65) in phases
    assert log_file.read_text(encoding="utf-8").splitlines() == ["GEN", "CLOSE"]


@pytest.mark.parametrize("category", ["login_required", "captcha_blocked", "payment_required"])
def test_run_flow_generate_keeps_space_on_human_blockers(monkeypatch, tmp_path, category):
    log_file = tmp_path / "invocations.log"
    fake = _write_fake_ego(
        tmp_path,
        f"""
import json, sys
script = sys.stdin.read()
with open({str(log_file)!r}, "a", encoding="utf-8") as fh:
    fh.write("CLOSE" if "finish(" in script else "GEN")
    fh.write("\\n")
if "finish(" in script:
    sys.exit(0)
evt = {{"type": "fallback", "error_category": {category!r}, "message": "blocked", "fallback_url": "https://flow.google.com/", "keep_task_space": True, "credits_quoted": None}}
print("FLOW_EVENT:" + json.dumps(evt), flush=True)
""",
    )
    monkeypatch.setenv("CASE_WORKBENCH_EGO_BROWSER_BIN", str(fake))
    with pytest.raises(adapter.FlowAutomationFallbackError) as exc_info:
        adapter.run_flow_generate(
            run_id=9,
            prompt="test",
            reference_image_path=None,
            output_path=tmp_path / "out.mp4",
        )
    assert exc_info.value.error_category == category
    assert exc_info.value.keep_task_space is True
    assert log_file.read_text(encoding="utf-8").splitlines() == ["GEN"]


def test_run_flow_generate_rejects_html_disguised_as_mp4(monkeypatch, tmp_path):
    fake = _write_fake_ego(
        tmp_path,
        """
import json, re, sys
from pathlib import Path
script = sys.stdin.read()
if "finish(" in script:
    sys.exit(0)
cfg = json.loads(re.search(r"const CFG = (\\{.*\\});", script).group(1))
Path(cfg["outputPath"]).write_bytes(b"<!DOCTYPE html><html>not video</html>")
print('FLOW_EVENT:{"type":"result","edit_url":"https://flow.google.com/project/p1/edit/c1","credits_quoted":12}', flush=True)
""",
    )
    monkeypatch.setenv("CASE_WORKBENCH_EGO_BROWSER_BIN", str(fake))
    with pytest.raises(adapter.FlowAutomationFallbackError) as exc_info:
        adapter.run_flow_generate(
            run_id=10,
            prompt="test",
            reference_image_path=None,
            output_path=tmp_path / "bad.mp4",
        )
    assert exc_info.value.error_category == "generation_failed"


def test_single_flight_lock_serializes_concurrent_calls(monkeypatch, tmp_path):
    timeline: list[tuple[str, float]] = []
    tlock = threading.Lock()

    def fake_run_ego(script, **kwargs):
        with tlock:
            timeline.append(("start", time.monotonic()))
        time.sleep(0.15)
        Path(kwargs["space_name"])
        out_path = tmp_path / f"{kwargs['space_name']}.mp4"
        with tlock:
            timeline.append(("end", time.monotonic()))
        return {
            "edit_url": "https://flow.google.com/project/p1/edit/c1",
            "project_url": "https://flow.google.com/project/p1",
            "credits_quoted": 12,
            "suggested_filename": out_path.name,
        }

    monkeypatch.setattr(adapter, "_run_ego_script", fake_run_ego)
    out1 = tmp_path / "a.mp4"
    out2 = tmp_path / "b.mp4"
    out1.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom111111")
    out2.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom222222")

    threads = [
        threading.Thread(
            target=adapter.run_flow_generate,
            kwargs={"run_id": 1, "prompt": "p1", "reference_image_path": None, "output_path": out1},
        ),
        threading.Thread(
            target=adapter.run_flow_generate,
            kwargs={"run_id": 2, "prompt": "p2", "reference_image_path": None, "output_path": out2},
        ),
    ]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert [e[0] for e in timeline] == ["start", "end", "start", "end"]
    assert timeline[2][1] >= timeline[1][1]
