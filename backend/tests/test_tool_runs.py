from __future__ import annotations

import base64
import io
import json
import threading
import time

import pytest
from PIL import Image


def _png(color: tuple[int, int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _data_url(raw: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(raw).decode()


class _FakeResponse:
    def __init__(self, raw: bytes) -> None:
        self.status_code = 200
        self.headers = {"x-request-id": "test-request"}
        self.text = ""
        self._payload = {
            "created": 1,
            "data": [{"b64_json": base64.b64encode(raw).decode()}],
            "usage": {"total_tokens": 12},
        }

    def json(self):
        return self._payload


@pytest.fixture
def direct_env(monkeypatch, tmp_path):
    from backend import ai_generation_adapter, tool_runs

    monkeypatch.setattr(tool_runs, "TOOL_RUN_ROOT", tmp_path / "tool-runs")
    monkeypatch.setattr(ai_generation_adapter, "SIMULATION_ROOT", tmp_path / "simulation-jobs")
    monkeypatch.setattr(
        ai_generation_adapter,
        "direct_images_edits_status",
        lambda: {
            "provider": "direct_images_edits",
            "ready": True,
            "status": "ready",
            "reason": "",
            "model": "gpt-image-2",
            "base_url": "https://example.invalid/v1",
            "endpoint": "https://example.invalid/v1/images/edits",
            "api_key_configured": True,
            "api_key_required": True,
            "is_local": False,
            "timeout_sec": 180,
        },
    )
    monkeypatch.setattr(
        ai_generation_adapter,
        "direct_images_generations_status",
        lambda: {
            "provider": "direct_images_generations",
            "ready": True,
            "status": "ready",
            "reason": "",
            "model": "gpt-image-2",
            "base_url": "https://example.invalid/v1",
            "endpoint": "https://example.invalid/v1/images/generations",
            "edits_endpoint": "https://example.invalid/v1/images/edits",
            "api_key_configured": True,
            "api_key_required": True,
            "is_local": False,
            "timeout_sec": 180,
        },
    )
    captured: dict = {"calls": []}
    calls_lock = threading.Lock()

    def fake_post(url, **kwargs):
        file_names = [entry[1][0] for entry in (kwargs.get("files") or [])]
        with calls_lock:
            captured["url"] = url
            captured["kwargs"] = kwargs
            captured["calls"].append(
                {
                    "url": url,
                    "json": kwargs.get("json"),
                    "data": kwargs.get("data"),
                    "file_names": file_names,
                    "file_fields": [entry[0] for entry in (kwargs.get("files") or [])],
                }
            )
        return _FakeResponse(_png((140, 80, 200)))

    monkeypatch.setenv("CASE_WORKBENCH_DIRECT_RETRY_BASE_SEC", "0")
    monkeypatch.setattr(ai_generation_adapter.requests, "post", fake_post)
    return captured


def test_focus_region_instruction_is_rendered_in_prompt():
    from backend.ai_generation_adapter import build_after_enhancement_prompt

    prompt = build_after_enhancement_prompt(
        ["下颌线"],
        [
            {
                "x": 0.1,
                "y": 0.2,
                "width": 0.3,
                "height": 0.2,
                "label": "下颌线",
                "instruction": "只处理下颌缘，收紧约 20%，不要动嘴角",
            }
        ],
        brand="meiji_ai",
    )
    assert "只处理下颌缘，收紧约 20%，不要动嘴角" in prompt
    assert "框 1" in prompt


def test_healvision_tool_run_end_to_end(client, direct_env):
    created = client.post(
        "/api/tool-runs",
        json={
            "tool": "healvision",
            "after_image": {"kind": "upload", "upload_name": "after.png", "data_url": _data_url(_png((200, 160, 150)))},
            "before_image": {"kind": "upload", "upload_name": "before.png", "data_url": _data_url(_png((190, 150, 140)))},
            "focus_targets": ["面部轮廓", "肤质"],
            "ai_generation_authorized": True,
        },
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["tool"] == "healvision"
    assert body["status"] == "done"
    assert body["watermarked"] is False
    assert body["audit"]["provider"] == "direct_images_edits"
    kinds = {item["kind"] for item in body["output_refs"]}
    assert {"ai_after_simulation", "generated_raw", "difference_heatmap", "audit"} <= kinds
    captured = direct_env
    assert captured["url"].endswith("/images/edits")
    image_fields = [entry for entry in captured["kwargs"]["files"] if entry[0] == "image"]
    assert len(image_fields) == 2
    assert "mask" not in {entry[0] for entry in captured["kwargs"]["files"]}

    file_resp = client.get(f"/api/tool-runs/{body['id']}/file?kind=ai_after_simulation")
    assert file_resp.status_code == 200
    assert file_resp.headers["content-type"] == "image/png"


def test_ai_retouch_uses_region_instructions_and_generated_mask(client, direct_env):
    created = client.post(
        "/api/tool-runs",
        json={
            "tool": "ai-retouch",
            "after_image": {"kind": "upload", "upload_name": "face.png", "data_url": _data_url(_png((200, 160, 150)))},
            "focus_regions": [
                {
                    "x": 0.1,
                    "y": 0.2,
                    "width": 0.3,
                    "height": 0.2,
                    "label": "下颌线",
                    "instruction": "只把下颌缘收紧，保留嘴角",
                }
            ],
            "ai_generation_authorized": True,
        },
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["status"] == "done"
    assert "只把下颌缘收紧，保留嘴角" in body["audit"]["prompt"]
    assert body["focus_regions"][0]["instruction"] == "只把下颌缘收紧，保留嘴角"
    fields = {entry[0] for entry in direct_env["kwargs"]["files"]}
    assert "mask" in fields
    assert "image" in fields


def test_ai_retouch_requires_regions_or_mask(client, direct_env):
    created = client.post(
        "/api/tool-runs",
        json={
            "tool": "ai-retouch",
            "after_image": {"kind": "upload", "upload_name": "face.png", "data_url": _data_url(_png((200, 160, 150)))},
            "ai_generation_authorized": True,
        },
    )
    assert created.status_code == 400
    assert "focus_regions or mask_image" in created.json()["detail"]


def test_tool_run_requires_generation_authorization(client, direct_env):
    created = client.post(
        "/api/tool-runs",
        json={
            "tool": "healvision",
            "after_image": {"kind": "upload", "upload_name": "after.png", "data_url": _data_url(_png((200, 160, 150)))},
        },
    )
    assert created.status_code == 400
    assert "ai_generation_authorized" in created.json()["detail"]


def test_single_area_adjustment_assembles_prompt_and_mask(client, direct_env):
    created = client.post(
        "/api/tool-runs",
        json={
            "tool": "single-area-adjustment",
            "after_image": {"kind": "upload", "upload_name": "face.png", "data_url": _data_url(_png((200, 160, 150)))},
            "selections": [
                {"key": "nose_bridge", "note": "山根微抬 1mm"},
                {"key": "jawline", "note": "下颌缘更利落"},
            ],
            "view_angle": "three_quarter_left",
            "strength": "standard",
            "global_note": "宁可保守，不要网红脸",
            "sticker_keys": ["nose-gentle-lift"],
            "focus_regions": [
                {"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5, "label": "中下庭"}
            ],
            "ai_generation_authorized": True,
        },
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["tool"] == "single-area-adjustment"
    assert body["status"] == "done"
    assert body["watermarked"] is False
    assert body["view_angle"] == "three_quarter_left"
    assert body["strength"] == "standard"
    assert body["global_note"] == "宁可保守，不要网红脸"
    assert body["sticker_keys"] == ["nose-gentle-lift"]
    assert body["focus_targets"] == ["鼻梁/山根", "下颌线"]
    assert [s["key"] for s in body["selections"]] == ["nose_bridge", "jawline"]

    prompt = body["audit"]["prompt"]
    assert "你是医美 AI 影像工具的后端影像导演" in prompt
    assert "单部位精细化调整" in prompt
    assert "45 度左侧角度" in prompt
    assert "强度要求：标准" in prompt
    assert "鼻梁/山根" in prompt and "山根微抬 1mm" in prompt
    assert "下颌线" in prompt and "下颌缘更利落" in prompt
    assert "多部位约束" in prompt
    assert "宁可保守，不要网红脸" in prompt
    assert "遮罩覆盖参考：约" in prompt
    assert "输出要求：只返回一张最终结果图" in prompt
    assert 20.0 <= body["audit"]["mask_coverage_pct"] <= 30.0

    fields = {entry[0] for entry in direct_env["kwargs"]["files"]}
    assert "mask" in fields and "image" in fields


def test_single_area_adjustment_prompt_override_and_validation(client, direct_env):
    bad_part = client.post(
        "/api/tool-runs",
        json={
            "tool": "single-area-adjustment",
            "after_image": {"kind": "upload", "upload_name": "face.png", "data_url": _data_url(_png((200, 160, 150)))},
            "selections": [{"key": "nonexistent_part"}],
            "ai_generation_authorized": True,
        },
    )
    assert bad_part.status_code == 400
    assert "unknown single-area part key" in bad_part.json()["detail"]

    empty = client.post(
        "/api/tool-runs",
        json={
            "tool": "single-area-adjustment",
            "after_image": {"kind": "upload", "upload_name": "face.png", "data_url": _data_url(_png((200, 160, 150)))},
            "ai_generation_authorized": True,
        },
    )
    assert empty.status_code == 400

    override_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "single-area-adjustment",
            "after_image": {"kind": "upload", "upload_name": "face.png", "data_url": _data_url(_png((200, 160, 150)))},
            "prompt_override": "只微调鼻尖圆润度，保持原有肤质。",
            "ai_generation_authorized": True,
        },
    )
    assert override_resp.status_code == 200, override_resp.text
    body = override_resp.json()
    assert body["prompt_override"] == "只微调鼻尖圆润度，保持原有肤质。"
    assert "只微调鼻尖圆润度，保持原有肤质。" in body["audit"]["prompt"]
    assert "你是医美 AI 影像工具的后端影像导演" in body["audit"]["prompt"]
    assert "mask" not in {entry[0] for entry in direct_env["kwargs"]["files"]}


def test_tool_catalog_lists_all_tools_and_providers(client, direct_env):
    resp = client.get("/api/tool-runs/catalog")
    assert resp.status_code == 200
    body = resp.json()
    tool_keys = {t["key"] for t in body["tools"]}
    assert {
        "healvision",
        "ai-retouch",
        "single-area-adjustment",
        "free-image",
        "second-life",
        "prevsim",
        "ai-model",
    } <= tool_keys
    assert "direct_images_edits" in body["providers"]
    assert "direct_images_generations" in body["providers"]


def test_free_image_text_to_image_and_real_skin_mode(client, direct_env, monkeypatch):
    from backend import ai_generation_adapter

    # Simulate Tuzi /images/generations returning a URL instead of b64_json.
    class _UrlResponse:
        status_code = 200
        headers = {"x-request-id": "gen-url-req"}
        text = ""

        def json(self):
            return {"created": 1, "data": [{"url": "https://example.invalid/out.png"}]}

    class _DownloadResponse:
        status_code = 200
        headers = {"content-type": "image/png"}
        content = _png((90, 150, 210))

    recorded = []

    def fake_post(url, **kwargs):
        recorded.append((url, kwargs))
        return _UrlResponse()

    monkeypatch.setattr(ai_generation_adapter.requests, "post", fake_post)
    monkeypatch.setattr(ai_generation_adapter.requests, "get", lambda url, **kw: _DownloadResponse())

    resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "free-image",
            "prompt": "自然光咖啡馆窗边写实手机人像",
            "real_skin_mode": True,
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["tool"] == "free-image"
    assert body["status"] == "done"
    assert body["watermarked"] is False
    assert body["audit"]["provider"] == "direct_images_generations"
    assert body["audit"]["generation_mode"] == "text_to_image"
    assert body["audit"]["real_skin_mode"] is True
    assert body["audit"]["policy"]["can_publish_default"] is False
    assert body["audit"]["difference_analysis"]["skipped"] is True
    assert "保留毛孔、细纹、斑点和真实肤色" in body["audit"]["prompt"]
    assert len(recorded) == 1
    assert recorded[0][0].endswith("/images/generations")
    assert recorded[0][1]["json"]["prompt"] == body["audit"]["prompt"]


def test_free_image_with_references_and_limit(client, direct_env):
    refs = [
        {"kind": "upload", "upload_name": f"ref{i}.png", "data_url": _data_url(_png((100 + i * 20, 120, 140)))}
        for i in range(1, 5)
    ]
    too_many = client.post(
        "/api/tool-runs",
        json={
            "tool": "free-image",
            "prompt": "融合两张参考图",
            "reference_images": refs,
            "ai_generation_authorized": True,
        },
    )
    assert too_many.status_code == 400
    assert "at most 3" in too_many.json()["detail"]

    ok = client.post(
        "/api/tool-runs",
        json={
            "tool": "free-image",
            "prompt": "把两张参考图自然融合",
            "reference_images": refs[:2],
            "ai_generation_authorized": True,
        },
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["status"] == "done"
    assert body["audit"]["generation_mode"] == "reference_guided"
    assert direct_env["url"].endswith("/images/edits")
    assert len(direct_env["calls"][-1]["file_names"]) == 2
    assert "difference_heatmap" in {r["kind"] for r in body["output_refs"]}


def test_second_life_assembles_presets_and_validates(client, direct_env):
    from backend.services import prompt_library

    sl_cats = prompt_library.list_presets("second-life")["categories"]
    scene_key = sl_cats["scene"][0]["key"]
    outfit_key = sl_cats["outfit"][0]["key"]
    hair_key = sl_cats["hairstyle"][0]["key"]
    pose_key = sl_cats["pose"][0]["key"]

    bad = client.post(
        "/api/tool-runs",
        json={
            "tool": "second-life",
            "reference_images": [
                {"kind": "upload", "upload_name": "person.png", "data_url": _data_url(_png((180, 150, 140)))}
            ],
            "scene": "nonexistent_scene",
            "ai_generation_authorized": True,
        },
    )
    assert bad.status_code == 400
    assert "unknown second-life scene" in bad.json()["detail"]

    ok = client.post(
        "/api/tool-runs",
        json={
            "tool": "second-life",
            "reference_images": [
                {"kind": "upload", "upload_name": "person.png", "data_url": _data_url(_png((180, 150, 140)))}
            ],
            "scene": scene_key,
            "outfit": outfit_key,
            "hairstyle": hair_key,
            "pose": pose_key,
            "global_note": "阴天自然光",
            "ai_generation_authorized": True,
        },
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["status"] == "done"
    assert body["watermarked"] is False
    assert body["scene"] == scene_key
    assert body["outfit"] == outfit_key
    assert body["hairstyle"] == hair_key
    assert body["pose"] == pose_key
    prompt = body["audit"]["prompt"]
    assert sl_cats["scene"][0]["prompt"] in prompt
    assert sl_cats["outfit"][0]["prompt"] in prompt
    assert sl_cats["hairstyle"][0]["prompt"] in prompt
    assert sl_cats["pose"][0]["prompt"] in prompt
    assert "真实 iPhone 生活照" in prompt
    assert "阴天自然光" in prompt


def test_prevsim_stage_isolation_and_after_ref_restriction(client, direct_env):
    resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "prevsim",
            "project": "鼻综合",
            "improvement_level": "noticeable",
            "stages": ["before", "during", "after"],
            "before_prompt": "BEFORE_UNIQUE_BASELINE",
            "during_prompt": "DURING_UNIQUE_RECOVERY",
            "after_prompt": "AFTER_UNIQUE_STABLE",
            "lock_face": True,
            "subject_profile": {"gender": "女", "age": "28岁", "background": "诊室自然光"},
            "reference_images": [
                {"kind": "upload", "upload_name": "id.png", "data_url": _data_url(_png((210, 180, 170))), "role": "identity"},
                {"kind": "upload", "upload_name": "pre.png", "data_url": _data_url(_png((200, 170, 160))), "role": "before"},
                {"kind": "upload", "upload_name": "mid.png", "data_url": _data_url(_png((190, 160, 150))), "role": "during"},
                {"kind": "upload", "upload_name": "post.png", "data_url": _data_url(_png((180, 150, 140))), "role": "after"},
            ],
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["tool"] == "prevsim"
    assert body["status"] == "done"
    assert body["watermarked"] is False
    assert body["audit"]["stage_isolation"] is True
    assert body["audit"]["after_ref_restricted_to_after_stage"] is True

    calls = direct_env["calls"]
    assert len(calls) == 3

    by_stage = {}
    for call in calls:
        p = call["data"]["prompt"]
        if "【术前】" in p:
            by_stage["before"] = call
        elif "【恢复中】" in p:
            by_stage["during"] = call
        elif "【术后稳定期】" in p:
            by_stage["after"] = call
    assert set(by_stage.keys()) == {"before", "during", "after"}

    before_prompt = by_stage["before"]["data"]["prompt"]
    during_prompt = by_stage["during"]["data"]["prompt"]
    after_prompt = by_stage["after"]["data"]["prompt"]

    # Strict stage prompt isolation
    assert "BEFORE_UNIQUE_BASELINE" in before_prompt
    assert "DURING_UNIQUE_RECOVERY" not in before_prompt
    assert "AFTER_UNIQUE_STABLE" not in before_prompt

    assert "DURING_UNIQUE_RECOVERY" in during_prompt
    assert "BEFORE_UNIQUE_BASELINE" not in during_prompt
    assert "AFTER_UNIQUE_STABLE" not in during_prompt

    assert "AFTER_UNIQUE_STABLE" in after_prompt
    assert "BEFORE_UNIQUE_BASELINE" not in after_prompt
    assert "DURING_UNIQUE_RECOVERY" not in after_prompt

    # Strict reference role isolation: ref-4.png (role=after) ONLY attached to after stage!
    assert "ref-1.png" in by_stage["before"]["file_names"] and "ref-2.png" in by_stage["before"]["file_names"]
    assert "ref-3.png" not in by_stage["before"]["file_names"] and "ref-4.png" not in by_stage["before"]["file_names"]

    assert "ref-1.png" in by_stage["during"]["file_names"] and "ref-3.png" in by_stage["during"]["file_names"]
    assert "ref-4.png" not in by_stage["during"]["file_names"]

    assert "ref-1.png" in by_stage["after"]["file_names"] and "ref-4.png" in by_stage["after"]["file_names"]
    assert "ref-3.png" not in by_stage["after"]["file_names"]

    # Verify audit role tags and stage output file downloads
    assert [r["role"] for r in body["audit"]["stages"]["before"]["input_refs"]] == ["identity", "before"]
    assert [r["role"] for r in body["audit"]["stages"]["during"]["input_refs"]] == ["identity", "during"]
    assert [r["role"] for r in body["audit"]["stages"]["after"]["input_refs"]] == ["identity", "after"]

    output_kinds = {ref["kind"] for ref in body["output_refs"]}
    assert {"prevsim_before", "prevsim_during", "prevsim_after", "ai_after_simulation", "audit"} <= output_kinds
    for kind in ("prevsim_before", "prevsim_during", "prevsim_after", "ai_after_simulation"):
        dl = client.get(f"/api/tool-runs/{body['id']}/file?kind={kind}")
        assert dl.status_code == 200, f"failed downloading {kind}"


class _ErrorResponse:
    def __init__(self, status_code: int, text: str = "upstream error", headers: dict | None = None) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}

    def json(self):
        return {"error": self.text}


def test_direct_retry_on_429_503_reopens_multipart_files(client, direct_env, monkeypatch):
    from backend import ai_generation_adapter

    monkeypatch.setenv("CASE_WORKBENCH_DIRECT_MAX_RETRIES", "2")
    monkeypatch.setenv("CASE_WORKBENCH_DIRECT_RETRY_BASE_SEC", "0")
    read_sizes: list[int] = []
    responses = [
        _ErrorResponse(429, "rate limited", {"Retry-After": "0.001"}),
        _ErrorResponse(503, "service unavailable"),
        _FakeResponse(_png((110, 140, 170))),
    ]

    def fake_post(url, **kwargs):
        # Read the uploaded image stream on every attempt to prove handles are freshly reopened.
        files = kwargs.get("files") or []
        total = sum(len(entry[1][1].read()) for entry in files)
        read_sizes.append(total)
        return responses.pop(0)

    monkeypatch.setattr(ai_generation_adapter.requests, "post", fake_post)
    monkeypatch.setattr(ai_generation_adapter.time, "sleep", lambda _s: None)

    resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "healvision",
            "after_image": {"kind": "upload", "upload_name": "a.png", "data_url": _data_url(_png((200, 160, 150)))},
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done"
    assert len(read_sizes) == 3
    assert all(size > 0 for size in read_sizes)
    assert len(set(read_sizes)) == 1
    assert body["audit"]["attempt_count"] == 3
    assert body["audit"]["fallback_used"] is False


def test_direct_auth_error_fails_fast_without_retry(client, direct_env, monkeypatch):
    from backend import ai_generation_adapter

    monkeypatch.setenv("CASE_WORKBENCH_DIRECT_MAX_RETRIES", "3")
    calls = []

    def fake_post(url, **kwargs):
        calls.append(url)
        return _ErrorResponse(401, "invalid api key")

    monkeypatch.setattr(ai_generation_adapter.requests, "post", fake_post)

    resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "free-image",
            "prompt": "test auth fail fast",
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "failed"
    assert body["audit"]["error_category"] == "auth_error"
    assert len(calls) == 1


def test_direct_model_fallback_recovers_after_primary_exhausted(client, direct_env, monkeypatch):
    from backend import ai_generation_adapter

    monkeypatch.setenv("CASE_WORKBENCH_DIRECT_MAX_RETRIES", "1")
    monkeypatch.setenv("CASE_WORKBENCH_DIRECT_RETRY_BASE_SEC", "0")
    monkeypatch.setattr(
        ai_generation_adapter,
        "direct_images_generations_status",
        lambda: {
            "provider": "direct_images_generations",
            "ready": True,
            "status": "ready",
            "reason": "",
            "model": "primary-model",
            "fallback_models": ["backup-model"],
            "base_url": "https://example.invalid/v1",
            "endpoint": "https://example.invalid/v1/images/generations",
            "edits_endpoint": "https://example.invalid/v1/images/edits",
            "api_key_configured": True,
            "api_key_required": True,
            "is_local": False,
            "timeout_sec": 180,
            "max_retries": 1,
        },
    )
    seen_models: list[str] = []

    def fake_post(url, **kwargs):
        model = (kwargs.get("json") or {}).get("model")
        seen_models.append(str(model))
        if model == "primary-model":
            return _ErrorResponse(503, "primary overloaded")
        return _FakeResponse(_png((120, 180, 90)))

    monkeypatch.setattr(ai_generation_adapter.requests, "post", fake_post)
    monkeypatch.setattr(ai_generation_adapter.time, "sleep", lambda _s: None)

    resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "free-image",
            "prompt": "fallback test",
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "done"
    assert seen_models == ["primary-model", "primary-model", "backup-model"]
    assert body["model_name"] == "backup-model"
    assert body["audit"]["primary_model"] == "primary-model"
    assert body["audit"]["fallback_used"] is True
    assert body["audit"]["attempt_count"] == 3


def test_async_tool_run_returns_202_and_completes(client, direct_env, monkeypatch):
    from backend import ai_generation_adapter

    gate = threading.Event()
    entered = threading.Event()

    def gated_post(url, **kwargs):
        entered.set()
        assert gate.wait(timeout=5.0)
        return _FakeResponse(_png((150, 130, 110)))

    monkeypatch.setattr(ai_generation_adapter.requests, "post", gated_post)

    created = client.post(
        "/api/tool-runs?async_mode=true",
        json={
            "tool": "free-image",
            "prompt": "async smoke test",
            "ai_generation_authorized": True,
        },
    )
    assert created.status_code == 202, created.text
    body = created.json()
    assert body["status"] in {"queued", "running"}
    run_id = body["id"]

    assert entered.wait(timeout=3.0)
    gate.set()

    deadline = time.monotonic() + 5.0
    latest = body
    while time.monotonic() < deadline:
        poll = client.get(f"/api/tool-runs/{run_id}")
        assert poll.status_code == 200
        latest = poll.json()
        if latest["status"] in {"done", "done_with_issues", "failed"}:
            break
        time.sleep(0.05)

    assert latest["status"] == "done"
    assert latest["watermarked"] is False
    assert latest["progress"]["phase"] == "done"


def test_prevsim_executes_three_stages_in_parallel(client, direct_env, monkeypatch):
    from backend import ai_generation_adapter

    barrier = threading.Barrier(3, timeout=3.0)

    def parallel_post(url, **kwargs):
        # All 3 stages must enter simultaneously; serial execution would deadlock and raise BrokenBarrierError.
        barrier.wait()
        return _FakeResponse(_png((130, 160, 190)))

    monkeypatch.setattr(ai_generation_adapter.requests, "post", parallel_post)

    resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "prevsim",
            "project": "下颌缘提升",
            "stages": ["before", "during", "after"],
            "reference_images": [
                {"kind": "upload", "upload_name": "id.png", "data_url": _data_url(_png((210, 180, 170))), "role": "identity"}
            ],
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done"
    assert body["audit"]["parallel_stages"] is True
    assert body["progress"]["completed_stages"] == 3
    assert body["progress"]["total_stages"] == 3


def test_prevsim_partial_failure_preserves_succeeded_and_retry_reruns_only_failed(client, direct_env, monkeypatch):
    from backend import ai_generation_adapter

    monkeypatch.setenv("CASE_WORKBENCH_DIRECT_MAX_RETRIES", "0")
    fail_during = {"active": True}
    stage_hits: list[str] = []
    hit_lock = threading.Lock()

    def selective_post(url, **kwargs):
        prompt = (kwargs.get("data") or {}).get("prompt") or (kwargs.get("json") or {}).get("prompt") or ""
        stage = "before" if "【术前】" in prompt else "during" if "【恢复中】" in prompt else "after"
        with hit_lock:
            stage_hits.append(stage)
        if stage == "during" and fail_during["active"]:
            return _ErrorResponse(503, "during stage transient failure")
        return _FakeResponse(_png((145, 115, 195)))

    monkeypatch.setattr(ai_generation_adapter.requests, "post", selective_post)

    first = client.post(
        "/api/tool-runs",
        json={
            "tool": "prevsim",
            "project": "鼻综合",
            "stages": ["before", "during", "after"],
            "reference_images": [
                {"kind": "upload", "upload_name": "id.png", "data_url": _data_url(_png((200, 180, 170))), "role": "identity"}
            ],
            "ai_generation_authorized": True,
        },
    )
    assert first.status_code == 200, first.text
    body1 = first.json()
    assert body1["status"] == "done_with_issues"
    assert body1["audit"]["succeeded_stages"] == ["before", "after"]
    assert body1["audit"]["failed_stages"] == ["during"]
    assert body1["progress"]["completed_stages"] == 2
    assert client.get(f"/api/tool-runs/{body1['id']}/file?kind=prevsim_before").status_code == 200
    assert client.get(f"/api/tool-runs/{body1['id']}/file?kind=prevsim_after").status_code == 200

    # Retry: must re-execute ONLY `during`, preserving `before` and `after`!
    stage_hits.clear()
    fail_during["active"] = False
    retried = client.post(f"/api/tool-runs/{body1['id']}/retry")
    assert retried.status_code == 200, retried.text
    body2 = retried.json()
    assert stage_hits == ["during"]
    assert body2["status"] == "done"
    assert body2["audit"]["succeeded_stages"] == ["before", "during", "after"]
    assert body2["audit"]["failed_stages"] == []
    for kind in ("prevsim_before", "prevsim_during", "prevsim_after"):
        assert client.get(f"/api/tool-runs/{body2['id']}/file?kind={kind}").status_code == 200


def test_cancel_queued_run_and_startup_recovery(client, direct_env, monkeypatch):
    from backend import db, tool_runs

    # Prevent async worker from immediately executing so we deterministically test queued cancellation.
    submitted = []
    monkeypatch.setattr(tool_runs, "_submit_async_run", lambda run_id, run_dir, plan, **kw: submitted.append(run_id))

    created = client.post(
        "/api/tool-runs?async_mode=true",
        json={
            "tool": "free-image",
            "prompt": "to be cancelled",
            "ai_generation_authorized": True,
        },
    )
    assert created.status_code == 202
    run_id = created.json()["id"]
    assert created.json()["status"] == "queued"

    cancelled = client.post(f"/api/tool-runs/{run_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["progress"]["phase"] == "cancelled"
    assert len(direct_env["calls"]) == 0

    # Cancelling again returns 409
    again = client.post(f"/api/tool-runs/{run_id}/cancel")
    assert again.status_code == 409

    # Startup recovery turns leftover queued/running rows into failed without calling upstream.
    with db.connect() as conn:
        conn.execute("UPDATE tool_runs SET status = 'running' WHERE id = ?", (run_id,))
    recovered = tool_runs.recover_interrupted_tool_runs()
    assert recovered == 1
    after_recover = client.get(f"/api/tool-runs/{run_id}").json()
    assert after_recover["status"] == "failed"
    assert after_recover["error_message"] == "interrupted by server restart"
    assert after_recover["audit"]["error_category"] == "interrupted_by_restart"


def test_single_area_prompt_calibration_and_feathered_mask(tmp_path):
    from backend import tool_runs
    from backend.services import prompt_library

    part = prompt_library.get_part_prompt("jawline")
    view = prompt_library.get_view_prompt("front")
    assert part is not None and view is not None

    prompts = {}
    for lvl in ("light", "standard", "strong"):
        st = prompt_library.get_strength_prompt(lvl)
        assert st is not None
        prompts[lvl] = prompt_library.build_single_area_prompt(
            resolved_selections=[{**part, "note": "收紧下颌缘"}],
            view=view,
            strength=st,
            mask_coverage_pct=35.0,
        )

    assert "12% change" in prompts["light"]
    assert "22% change" in prompts["standard"]
    assert "32% change" in prompts["strong"]
    assert "visibly slim and tighten the lower jawline" in prompts["standard"]
    assert "不要拉成 V 脸" not in prompts["standard"]
    assert "宁可保守" not in prompts["standard"]

    # Verify real-sized image (>=128px) receives outer margin + Gaussian feathering
    buf = io.BytesIO()
    Image.new("RGB", (256, 256), (180, 160, 150)).save(buf, format="PNG")
    mask_path = tmp_path / "feathered_mask.png"
    tool_runs._make_mask_from_regions(
        buf.getvalue(),
        [{"x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5}],
        mask_path,
    )
    with Image.open(mask_path) as m:
        pixels = list(m.convert("L").getdata())
    assert any(0 < px < 255 for px in pixels), "expected soft feathered transition pixels"
    assert max(pixels) == 255 and min(pixels) == 0


def test_single_area_skips_auto_mask_for_gemini_but_keeps_explicit_mask(client, direct_env):
    auto_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "single-area-adjustment",
            "model_name": "gemini-3.1-flash-image-preview",
            "after_image": {"kind": "upload", "upload_name": "face.png", "data_url": _data_url(_png((200, 160, 150)))},
            "selections": [{"key": "jawline"}],
            "focus_regions": [{"x": 0.2, "y": 0.4, "width": 0.6, "height": 0.4}],
            "ai_generation_authorized": True,
        },
    )
    assert auto_resp.status_code == 200, auto_resp.text
    auto_body = auto_resp.json()
    assert auto_body["audit"]["mask_attached"] is False
    assert auto_body["audit"]["mask_skipped_reason"] == "gemini_contour_edit"
    assert "mask" not in direct_env["calls"][-1]["file_fields"]

    explicit_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "single-area-adjustment",
            "model_name": "gemini-3.1-flash-image-preview",
            "after_image": {"kind": "upload", "upload_name": "face.png", "data_url": _data_url(_png((200, 160, 150)))},
            "mask_image": {"kind": "upload", "upload_name": "custom_mask.png", "data_url": _data_url(_png((255, 255, 255)))},
            "selections": [{"key": "jawline"}],
            "ai_generation_authorized": True,
        },
    )
    assert explicit_resp.status_code == 200, explicit_resp.text
    assert explicit_resp.json()["audit"]["mask_attached"] is True
    assert "mask" in direct_env["calls"][-1]["file_fields"]


def test_tool_run_preop_only_dual_track_and_nose_subregion_guardrails(client, direct_env):
    # Preop-only input (only before_image, no after_image) must route cleanly to preop_simulation
    resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "single-area-adjustment",
            "before_image": {"kind": "upload", "upload_name": "术前.png", "data_url": _data_url(_png((200, 175, 165)))},
            "subregion_keys": ["nose_dorsum", "columella"],
            "strength": "standard",
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done"
    assert body["watermarked"] is False
    assert body["audit"]["simulation_track"] == "preop_simulation"
    assert body["audit"]["policy"]["artifact_mode"] == "ai_preop_simulation"
    assert body["audit"]["policy"]["can_publish_default"] is False
    prompt = direct_env["calls"][-1]["data"]["prompt"]
    assert "Preoperative outcome simulation" in prompt
    assert "nose_dorsum" in prompt and "columella" in prompt
    assert "Boundary:" in prompt and "Do NOT drift:" in prompt

    # Post-op refine track when both before + after images exist
    post_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "single-area-adjustment",
            "before_image": {"kind": "upload", "upload_name": "术前.png", "data_url": _data_url(_png((190, 165, 155)))},
            "after_image": {"kind": "upload", "upload_name": "术后.png", "data_url": _data_url(_png((210, 185, 175)))},
            "subregion_keys": ["nose_wing"],
            "strength": "light",
            "ai_generation_authorized": True,
        },
    )
    assert post_resp.status_code == 200, post_resp.text
    post_body = post_resp.json()
    assert post_body["audit"]["simulation_track"] == "postop_refine"
    post_prompt = direct_env["calls"][-1]["data"]["prompt"]
    assert "Postoperative refinement" in post_prompt
    assert "nose_wing" in post_prompt


def test_case_simulate_after_supports_preop_only_track_with_subregion_guardrails(client, direct_env, tmp_path):
    from backend import db

    case_dir = tmp_path / "case_preop_only_sim"
    case_dir.mkdir()
    pre_img = case_dir / "术前正面.png"
    pre_img.write_bytes(_png((200, 180, 170)))

    with db.connect() as conn:
        scan_cur = conn.execute(
            """
            INSERT INTO scans (started_at, completed_at, root_paths, case_count, mode)
            VALUES ('2026-12-29T00:00:00Z', '2026-12-29T00:00:00Z', '[]', 1, 'full')
            """
        )
        scan_id = int(scan_cur.lastrowid or 0)
        cur = conn.execute(
            """
            INSERT INTO cases (scan_id, abs_path, category, review_status, last_modified, indexed_at)
            VALUES (?, ?, '鼻综合', 'pending', '2026-12-29T00:00:00Z', '2026-12-29T00:00:00Z')
            """,
            (scan_id, str(case_dir)),
        )
        case_id = int(cur.lastrowid or 0)

    resp = client.post(
        f"/api/cases/{case_id}/simulate-after",
        json={
            "before_image_path": "术前正面.png",
            "subregion_keys": ["nose_dorsum", "nose_wing"],
            "strength": "standard",
            "provider": "direct_images_edits",
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    from pathlib import Path

    assert body["status"] == "done"
    assert body["audit"]["watermark_applied"] is False
    # Verify output image is clean (byte-identical to raw generated output, zero watermark pixels).
    out_by_kind = {ref["kind"]: Path(ref["path"]) for ref in body["output_refs"]}
    assert out_by_kind["ai_after_simulation"].read_bytes() == out_by_kind["generated_raw"].read_bytes()
    assert body["audit"]["simulation_track"] == "preop_simulation"
    assert body["audit"]["subregion_keys"] == ["nose_dorsum", "nose_wing"]
    assert body["audit"]["policy"]["artifact_mode"] == "ai_preop_simulation"
    assert body["audit"]["policy"]["can_publish_default"] is False
    prompt = direct_env["calls"][-1]["data"]["prompt"]
    assert "术前预期效果模拟" in prompt
    assert "原始光学锐度" in prompt
    assert "姿态对齐与差异化规范" not in prompt
    assert "nose_dorsum" in prompt and "nose_wing" in prompt
    assert "Boundary:" in prompt and "Do NOT drift:" in prompt


def test_ai_model_validation_and_group_photo_roles(client, direct_env):
    # Invalid mode rejected
    bad_mode = client.post(
        "/api/tool-runs",
        json={"tool": "ai-model", "ai_model_mode": "unknown_mode", "ai_generation_authorized": True},
    )
    assert bad_mode.status_code == 400

    # lifestyle_scene requires >= 1 reference image
    no_ref_life = client.post(
        "/api/tool-runs",
        json={"tool": "ai-model", "ai_model_mode": "lifestyle_scene", "ai_generation_authorized": True},
    )
    assert no_ref_life.status_code == 400

    # group_photo requires >= 2 reference images
    one_ref_group = client.post(
        "/api/tool-runs",
        json={
            "tool": "ai-model",
            "ai_model_mode": "group_photo",
            "reference_images": [{"kind": "upload", "upload_name": "a.png", "data_url": _data_url(_png((100, 120, 140)))}],
            "ai_generation_authorized": True,
        },
    )
    assert one_ref_group.status_code == 400

    # generate_model works with 0 refs (pure text-to-image)
    gen_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "ai-model",
            "ai_model_mode": "generate_model",
            "ai_model_params": {"gender": "女", "age": "25-30岁", "body_type": "匀称"},
            "ai_generation_authorized": True,
        },
    )
    assert gen_resp.status_code == 200, gen_resp.text
    gen_body = gen_resp.json()
    assert gen_body["status"] == "done"
    assert gen_body["ai_model_mode"] == "generate_model"
    assert gen_body["audit"]["generation_mode"] == "text_to_image"
    assert "创建一位全新的女性 AI 模特标准人像" in gen_body["audit"]["prompt"]

    # group_photo with 3 refs auto-assigns person_a / person_b / background roles
    group_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "ai-model",
            "ai_model_mode": "group_photo",
            "ai_model_params": {
                "person_a_position": "左侧",
                "person_a_gesture": "自然微笑",
                "person_b_position": "右侧",
                "person_b_gesture": "轻抬手比心",
                "description": "阳光窗边合影",
            },
            "reference_images": [
                {"kind": "upload", "upload_name": "a.png", "data_url": _data_url(_png((100, 120, 140)))},
                {"kind": "upload", "upload_name": "b.png", "data_url": _data_url(_png((140, 120, 100)))},
                {"kind": "upload", "upload_name": "bg.png", "data_url": _data_url(_png((200, 200, 210)))},
            ],
            "ai_generation_authorized": True,
        },
    )
    assert group_resp.status_code == 200, group_resp.text
    g_body = group_resp.json()
    assert g_body["status"] == "done"
    roles = [r["role"] for r in g_body["audit"]["reference_images"]]
    assert roles == ["person_a", "person_b", "background"]
    assert "参考图 1 锁定人物 A；参考图 2 锁定人物 B" in g_body["audit"]["prompt"]
    assert "阳光窗边合影" in g_body["audit"]["prompt"]


def test_delete_tool_run_guards_active_and_removes_record_and_files(client, direct_env):
    from backend import db, tool_runs

    # 404 on unknown id
    assert client.delete("/api/tool-runs/999999").status_code == 404

    # Create a finished run
    resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "free-image",
            "prompt_override": "delete test portrait",
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200, resp.text
    run_id = resp.json()["id"]
    run_dir = tool_runs.TOOL_RUN_ROOT / str(run_id)
    assert run_dir.is_dir()

    # Delete finished run -> removes DB row and on-disk dir
    del_resp = client.delete(f"/api/tool-runs/{run_id}")
    assert del_resp.status_code == 200, del_resp.text
    assert del_resp.json() == {"deleted": True, "id": run_id}
    assert not run_dir.exists()
    assert client.get(f"/api/tool-runs/{run_id}").status_code == 404
    assert all(item["id"] != run_id for item in client.get("/api/tool-runs").json())

    # Active queued/running rows cannot be deleted (409)
    now = "2026-12-29T00:00:00+00:00"
    active_ids: list[int] = []
    with db.connect() as conn:
        for st in ("queued", "running"):
            cur = conn.execute(
                """
                INSERT INTO tool_runs (tool_key, status, audit_json, output_refs_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("free-image", st, "{}", "[]", now, now),
            )
            active_ids.append(int(cur.lastrowid))
    for active_id in active_ids:
        assert client.delete(f"/api/tool-runs/{active_id}").status_code == 409
        with db.connect() as conn:
            assert conn.execute("SELECT 1 FROM tool_runs WHERE id = ?", (active_id,)).fetchone() is not None


def test_two_step_handoff_single_area_to_second_life_and_source_deletion_safety(client, direct_env):
    from backend import tool_runs

    step1_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "single-area-adjustment",
            "after_image": {"kind": "upload", "upload_name": "preop.png", "data_url": _data_url(_png((210, 170, 155)))},
            "selections": [{"key": "nose_dorsum"}],
            "simulation_track": "preop_simulation",
            "view_angle": "front",
            "strength": "standard",
            "ai_generation_authorized": True,
        },
    )
    assert step1_resp.status_code == 200, step1_resp.text
    step1 = step1_resp.json()
    assert step1["status"] == "done"

    step2_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "second-life",
            "reference_images": [
                {
                    "kind": "tool_run",
                    "source_run_id": step1["id"],
                    "source_kind": "generated_raw",
                    "role": "identity",
                }
            ],
            "scene": "coffee_shop",
            "ai_generation_authorized": True,
        },
    )
    assert step2_resp.status_code == 200, step2_resp.text
    step2 = step2_resp.json()
    assert step2["status"] == "done"
    lineage = step2["audit"]["handoff_lineage"]
    assert lineage["source_run_id"] == step1["id"]
    assert lineage["source_tool"] == "single-area-adjustment"
    assert lineage["source_kind"] == "generated_raw"
    assert lineage["step"] == 2
    assert lineage["mode"] == "lifestyle_preview"
    policy = step2["audit"]["policy"]
    assert policy["derived_from_simulation_run_id"] == step1["id"]
    assert policy["consultation_stage"] == "step2_lifestyle_preview"
    assert policy["can_publish_default"] is False
    assert policy["mix_with_real_case"] is False
    assert "步骤 2 生活态预览锁定" in step2["audit"]["prompt"]
    assert "鼻背" in step2["audit"]["prompt"]

    # Deleting Step 1 must not break Step 2's copied input or output files.
    del_resp = client.delete(f"/api/tool-runs/{step1['id']}")
    assert del_resp.status_code == 200, del_resp.text
    copied_ref = tool_runs.TOOL_RUN_ROOT / str(step2["id"]) / "input" / "ref-1.png"
    assert copied_ref.is_file()
    out_resp = client.get(f"/api/tool-runs/{step2['id']}/file?kind=ai_after_simulation")
    assert out_resp.status_code == 200
    assert out_resp.headers["content-type"] == "image/png"


def test_second_life_handoff_ignores_stale_after_image_and_uses_default_model(client, direct_env):
    from backend import tool_runs

    step1_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "single-area-adjustment",
            "after_image": {"kind": "upload", "upload_name": "preop.png", "data_url": _data_url(_png((210, 170, 155)))},
            "selections": [{"key": "tear_trough"}, {"key": "chin"}],
            "simulation_track": "preop_simulation",
            "model_name": "gemini-3.1-flash-image-preview",
            "view_angle": "front",
            "strength": "light",
            "ai_generation_authorized": True,
        },
    )
    assert step1_resp.status_code == 200, step1_resp.text
    step1 = step1_resp.json()
    assert step1["status"] == "done"
    assert step1["model_name"] == "gemini-3.1-flash-image-preview"
    step1_raw_path = tool_runs.TOOL_RUN_ROOT / str(step1["id"]) / "generated-raw.png"
    assert step1_raw_path.is_file()
    step1_raw_bytes = step1_raw_path.read_bytes()

    # Deliberately send a stale original after_image alongside a tool_run handoff ref and omit model_name.
    step2_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "second-life",
            "after_image": {"kind": "upload", "upload_name": "stale-preop.png", "data_url": _data_url(_png((210, 170, 155)))},
            "reference_images": [
                {
                    "kind": "tool_run",
                    "source_run_id": step1["id"],
                    "source_kind": "generated_raw",
                    "role": "identity",
                }
            ],
            "scene": "coffee_shop",
            "ai_generation_authorized": True,
        },
    )
    assert step2_resp.status_code == 200, step2_resp.text
    step2 = step2_resp.json()
    assert step2["status"] == "done"
    last_call = direct_env["calls"][-1]
    assert last_call["file_names"] == ["ref-1.png"]
    # Must NOT inherit gemini-3.1-flash-image-preview from Step 1; stays on provider default (gpt-image-2 in direct_env).
    assert last_call["data"]["model"] == "gpt-image-2"

    copied_ref = tool_runs.TOOL_RUN_ROOT / str(step2["id"]) / "input" / "ref-1.png"
    stale_after = tool_runs.TOOL_RUN_ROOT / str(step2["id"]) / "input" / "after.png"
    assert copied_ref.is_file()
    assert copied_ref.read_bytes() == step1_raw_bytes
    assert not stale_after.exists()

    lineage = step2["audit"]["handoff_lineage"]
    assert lineage["ignored_stale_after_image"] is True
    assert lineage["source_subregion_keys"] == ["tear_trough", "chin"]
    assert lineage["source_model_name"] == "gemini-3.1-flash-image-preview"
    assert "inherited_model_name" not in lineage
    assert step2["model_name"] == "gpt-image-2"

    prompt = step2["audit"]["prompt"]
    assert "步骤 2 生活态预览锁定" in prompt
    assert "泪沟" in prompt
    assert "下巴" in prompt
    assert "自然瑕疵" not in prompt
    assert "不完美" not in prompt

    # Explicit model_name on Step 2 must be honored.
    explicit_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "second-life",
            "reference_images": [
                {
                    "kind": "tool_run",
                    "source_run_id": step1["id"],
                    "source_kind": "generated_raw",
                    "role": "identity",
                }
            ],
            "scene": "coffee_shop",
            "model_name": "gpt-image-2.6-flare",
            "ai_generation_authorized": True,
        },
    )
    assert explicit_resp.status_code == 200, explicit_resp.text
    explicit = explicit_resp.json()
    assert explicit["model_name"] == "gpt-image-2.6-flare"
    assert direct_env["calls"][-1]["data"]["model"] == "gpt-image-2.6-flare"
    assert "inherited_model_name" not in explicit["audit"]["handoff_lineage"]


def test_tool_run_handoff_validation_guards(client, direct_env):
    from backend import db

    step1_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "single-area-adjustment",
            "after_image": {"kind": "upload", "upload_name": "preop.png", "data_url": _data_url(_png((210, 170, 155)))},
            "selections": [{"key": "nose_dorsum"}],
            "simulation_track": "preop_simulation",
            "ai_generation_authorized": True,
        },
    )
    assert step1_resp.status_code == 200, step1_resp.text
    step1_id = step1_resp.json()["id"]

    # Disallowed output kinds
    for bad_kind in ("audit", "difference_heatmap"):
        resp = client.post(
            "/api/tool-runs",
            json={
                "tool": "second-life",
                "reference_images": [
                    {"kind": "tool_run", "source_run_id": step1_id, "source_kind": bad_kind, "role": "identity"}
                ],
                "scene": "coffee_shop",
                "ai_generation_authorized": True,
            },
        )
        assert resp.status_code == 400, f"expected 400 for {bad_kind}, got {resp.status_code}: {resp.text}"

    # Missing source_run_id
    missing_id_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "second-life",
            "reference_images": [{"kind": "tool_run", "source_run_id": None, "role": "identity"}],
            "scene": "coffee_shop",
            "ai_generation_authorized": True,
        },
    )
    assert missing_id_resp.status_code == 400

    # Unknown source_run_id
    not_found_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "second-life",
            "reference_images": [
                {"kind": "tool_run", "source_run_id": 999999, "source_kind": "generated_raw", "role": "identity"}
            ],
            "scene": "coffee_shop",
            "ai_generation_authorized": True,
        },
    )
    assert not_found_resp.status_code == 404

    # Non-completed (failed) source run -> 409
    now = "2026-12-29T00:00:00+00:00"
    with db.connect() as conn:
        failed_id = int(
            conn.execute(
                """
                INSERT INTO tool_runs (tool_key, status, audit_json, output_refs_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("single-area-adjustment", "failed", "{}", "[]", now, now),
            ).lastrowid
        )
    conflict_resp = client.post(
        "/api/tool-runs",
        json={
            "tool": "second-life",
            "reference_images": [
                {"kind": "tool_run", "source_run_id": failed_id, "source_kind": "generated_raw", "role": "identity"}
            ],
            "scene": "coffee_shop",
            "ai_generation_authorized": True,
        },
    )
    assert conflict_resp.status_code == 409


def test_direct_image_defaults_and_upstream_models_endpoint(client, monkeypatch):
    import requests
    from backend import ai_generation_adapter

    monkeypatch.delenv("SMART_RETOUCH_DIRECT_MODEL", raising=False)
    monkeypatch.delenv("SMART_RETOUCH_DIRECT_GENERATION_MODEL", raising=False)
    monkeypatch.setenv("SMART_RETOUCH_DIRECT_BASE_URL", "https://api.example.invalid/v1")
    monkeypatch.setenv("SMART_RETOUCH_DIRECT_API_KEY", "sk-secret-never-leak-models")

    edits_status = ai_generation_adapter.direct_images_edits_status()
    gen_status = ai_generation_adapter.direct_images_generations_status()
    assert edits_status["model"] == "gpt-image-2.6-flare"
    assert gen_status["model"] == "gpt-image-2.6-flare"
    assert "gpt-image-2.5-flare" in edits_status["recommended_models"]
    assert "gpt-image-2.6-flare" in gen_status["recommended_models"]

    class _ModelsResp:
        status_code = 200

        def json(self):
            return {
                "data": [
                    {"id": "veo3-fast"},
                    {"id": "gpt-image-2.5-flare"},
                    {"id": "gpt-image-2.6-flare"},
                    {"id": "gpt-4o"},
                    {"id": "gemini-3.1-flash-image-preview"},
                    {"id": "suno_music"},
                ]
            }

    monkeypatch.setattr(ai_generation_adapter.requests, "get", lambda *a, **kw: _ModelsResp())
    live = client.get("/api/tool-runs/models?refresh=true")
    assert live.status_code == 200, live.text
    body = live.json()
    assert body["source"] == "upstream_live"
    assert body["live_image_models"] == [
        "gpt-image-2.6-flare",
        "gpt-image-2.5-flare",
        "gemini-3.1-flash-image-preview",
    ]
    assert body["live_total_count"] == 6
    assert "sk-secret-never-leak-models" not in live.text

    def _boom(*_a, **_kw):
        raise requests.ConnectionError("failed with key sk-secret-never-leak-models")

    monkeypatch.setattr(ai_generation_adapter.requests, "get", _boom)
    fallback = client.get("/api/tool-runs/models?refresh=true")
    assert fallback.status_code == 200, fallback.text
    fb = fallback.json()
    assert fb["source"] == "curated_fallback"
    assert fb["live_image_models"] == []
    assert "gpt-image-2.6-flare" in fb["curated_models"]
    assert "sk-secret-never-leak-models" not in fallback.text
