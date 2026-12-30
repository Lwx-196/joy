from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any

from PIL import Image

from backend import db
from backend.services import case_vision_analyzer
from backend.services.vlm_provider import VLMResponse


def _png_data_url(color: tuple[int, int, int] = (200, 180, 160)) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class _StubVLMProvider:
    def __init__(self, parsed: dict[str, Any]) -> None:
        self.parsed = parsed
        self.calls: list[tuple[str, list[Path]]] = []

    def call_vision(
        self,
        prompt: str,
        images: list[Path],
        *,
        timeout: float = 30.0,
        max_dimension: int | None = None,
        purpose: str | None = None,
    ) -> VLMResponse:
        self.calls.append((prompt, list(images)))
        return VLMResponse(
            text=json.dumps(self.parsed, ensure_ascii=False),
            parsed=self.parsed,
            provider="openai_chat_completions",
            model="gemini-2.5-flash",
            latency_ms=120,
            input_tokens=100,
            output_tokens=80,
        )


def test_unlabeled_pair_routes_to_postop_refine_and_filters_invalid_subregions():
    stub = _StubVLMProvider(
        {
            "images": [
                {"index": 0, "phase": "before", "view": "front", "confidence": 0.91, "evidence": "术前鼻背偏平、鼻翼偏宽"},
                {"index": 1, "phase": "after", "view": "front", "confidence": 0.94, "evidence": "术后鼻梁立体且鼻翼收窄"},
            ],
            "recommended_subregions": [
                {
                    "key": "鼻背",  # Chinese alias should resolve to nose_dorsum
                    "issue_evidence": "术后鼻背中段高光过渡可再顺滑一点",
                    "suggested_strength": "light",
                    "bbox": {"x": 0.42, "y": 0.30, "width": 0.16, "height": 0.22},
                },
                {
                    "key": "columella",
                    "issue_evidence": "鼻小柱海鸥线微调",
                    "suggested_strength": "light",
                    "bbox": {"x": 0.45, "y": 0.50, "width": 0.10, "height": 0.08},
                },
                {
                    "key": "hallucinated_alien_part",
                    "issue_evidence": "should be dropped",
                    "suggested_strength": "strong",
                },
            ],
            "overall_summary": "已识别为术前+术后对比组，建议术后鼻背与鼻小柱轻量精修。",
        }
    )
    res = case_vision_analyzer.analyze_case_images(
        uploaded_images=[
            {"filename": "IMG_1001.png", "data_url": _png_data_url((180, 160, 150))},
            {"filename": "IMG_1002.png", "data_url": _png_data_url((200, 185, 175))},
        ],
        provider=stub,  # type: ignore[arg-type]
    )
    assert res["workflow_track"] == "postop_refine"
    assert res["needs_phase_confirm"] is False
    assert res["suggested_before_index"] == 0
    assert res["suggested_after_index"] == 1
    assert res["images"][0]["source"] == "vlm_pair_compare"
    assert res["images"][1]["phase"] == "after"
    assert [s["key"] for s in res["recommended_subregions"]] == ["nose_dorsum", "columella"]
    assert res["dropped_invalid_subregions"] == ["hallucinated_alien_part"]
    # Post-op track must attach postop_refine_action + boundary + forbidden_drift
    dorsum = res["recommended_subregions"][0]
    assert dorsum["parent_zone"] == "nose"
    assert "postoperative" in dorsum["action_prompt"].lower() or "lightly" in dorsum["action_prompt"].lower()
    assert dorsum["boundary_anchor"]
    assert dorsum["forbidden_drift"]


def test_preop_only_routes_to_preop_simulation():
    stub = _StubVLMProvider(
        {
            "images": [
                {"index": 0, "phase": "before", "view": "front", "confidence": 0.90, "evidence": "原始素颜未治疗基线，泪沟与鼻翼较明显"},
            ],
            "recommended_subregions": [
                {
                    "key": "nose_wing",
                    "issue_evidence": "双侧鼻翼略宽",
                    "suggested_strength": "standard",
                    "bbox": {"x": 0.36, "y": 0.45, "width": 0.28, "height": 0.14},
                }
            ],
            "overall_summary": "单张术前基线照，建议术前预期模拟鼻翼收窄。",
        }
    )
    res = case_vision_analyzer.analyze_case_images(
        uploaded_images=[{"filename": "IMG_9999.png", "data_url": _png_data_url()}],
        provider=stub,  # type: ignore[arg-type]
    )
    assert res["workflow_track"] == "preop_simulation"
    assert res["needs_phase_confirm"] is False
    assert res["suggested_before_index"] == 0
    assert res["suggested_after_index"] is None
    wing = res["recommended_subregions"][0]
    assert wing["key"] == "nose_wing"
    assert "narrow flared outer alar wings" in wing["action_prompt"].lower()


def test_low_confidence_triggers_confirm_by_default_and_fallback_when_requested():
    stub = _StubVLMProvider(
        {
            "images": [
                {"index": 0, "phase": "uncertain", "view": "front", "confidence": 0.52, "evidence": "单张素颜轻度微调难断术前术后"},
            ],
            "recommended_subregions": [
                {"key": "tear_trough", "issue_evidence": "眼下轻度泪沟暗影", "suggested_strength": "standard"}
            ],
            "overall_summary": "单图阶段不确定。",
        }
    )
    confirm_res = case_vision_analyzer.analyze_case_images(
        uploaded_images=[{"filename": "photo.png", "data_url": _png_data_url()}],
        on_low_confidence="confirm",
        provider=stub,  # type: ignore[arg-type]
    )
    assert confirm_res["workflow_track"] == "needs_phase_confirm"
    assert confirm_res["needs_phase_confirm"] is True
    assert confirm_res["low_confidence_fallback"] is False

    fallback_res = case_vision_analyzer.analyze_case_images(
        uploaded_images=[{"filename": "photo.png", "data_url": _png_data_url()}],
        on_low_confidence="fallback_preop",
        provider=stub,  # type: ignore[arg-type]
    )
    assert fallback_res["workflow_track"] == "preop_simulation"
    assert fallback_res["needs_phase_confirm"] is False
    assert fallback_res["low_confidence_fallback"] is True
    assert fallback_res["suggested_before_index"] == 0


def test_filename_rule_locks_phase_against_vlm_disagreement():
    # Even if VLM misclassifies a clearly named 术前 file as after, Layer-1 filename rule wins.
    stub = _StubVLMProvider(
        {
            "images": [
                {"index": 0, "phase": "after", "view": "front", "confidence": 0.99, "evidence": "误判为术后"},
            ],
            "recommended_subregions": [
                {"key": "jawline", "issue_evidence": "下颌缘可收紧", "suggested_strength": "standard"}
            ],
        }
    )
    res = case_vision_analyzer.analyze_case_images(
        uploaded_images=[{"filename": "术前正面.png", "data_url": _png_data_url()}],
        provider=stub,  # type: ignore[arg-type]
    )
    assert res["images"][0]["phase"] == "before"
    assert res["images"][0]["source"] == "filename_rule"
    assert res["workflow_track"] == "preop_simulation"


def test_vision_endpoint_reads_case_id_and_respects_manual_override(client, tmp_path, monkeypatch):
    case_dir = tmp_path / "case_nose_only_pre"
    case_dir.mkdir()
    img_path = case_dir / "IMG_001.jpg"
    Image.new("RGB", (128, 128), (210, 190, 175)).save(img_path, format="JPEG")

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
            VALUES (?, ?, ?, 'pending', '2026-12-29T00:00:00Z', '2026-12-29T00:00:00Z')
            """,
            (scan_id, str(case_dir), "鼻综合"),
        )
        case_id = int(cur.lastrowid or 0)
        conn.execute(
            """
            INSERT INTO case_image_overrides (case_id, filename, manual_phase, manual_view, updated_at)
            VALUES (?, 'IMG_001.jpg', 'before', 'front', '2026-12-29T00:00:00Z')
            """,
            (case_id,),
        )

    stub = _StubVLMProvider(
        {
            "images": [{"index": 0, "phase": "after", "view": "front", "confidence": 0.60, "evidence": "low conf"}],
            "recommended_subregions": [
                {"key": "nose_dorsum", "issue_evidence": "鼻背线条略低", "suggested_strength": "standard", "bbox": {"x": 0.44, "y": 0.30, "width": 0.12, "height": 0.20}},
                {"key": "nose_wing", "issue_evidence": "鼻翼略宽", "suggested_strength": "light", "bbox": {"x": 0.38, "y": 0.48, "width": 0.24, "height": 0.12}},
            ],
            "overall_summary": "人工锁定为术前，推荐鼻背与鼻翼预期模拟。",
        }
    )
    monkeypatch.setattr(
        case_vision_analyzer,
        "build_default_vision_provider",
        lambda env=None: (stub, {"ready": True, "source": "stub", "provider": "stub", "model": "gemini-2.5-flash"}),
    )

    resp = client.post("/api/vision/analyze-case-images", json={"case_id": case_id})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["case_id"] == case_id
    assert body["workflow_track"] == "preop_simulation"
    assert body["images"][0]["source"] == "manual_override"
    assert body["images"][0]["phase"] == "before"
    assert [s["key"] for s in body["recommended_subregions"]] == ["nose_dorsum", "nose_wing"]
    # Prompt passed to VLM should include the case's category hint ("鼻综合")
    assert "鼻综合" in stub.calls[0][0]


def test_case_vision_samples_balanced_before_and_after_when_case_exceeds_max_images(
    client, monkeypatch, tmp_path
):
    """Regression: 6 术前 + 6 术后 sorted alphabetically must not slice off all 术后 images."""
    case_dir = tmp_path / "case_balanced"
    case_dir.mkdir()
    for i in range(1, 7):
        Image.new("RGB", (64, 64), (120 + i * 5, 110, 110)).save(case_dir / f"术前{i}.jpg", format="JPEG")
        Image.new("RGB", (64, 64), (190 + i * 5, 170, 160)).save(case_dir / f"术后{i}.jpg", format="JPEG")

    with db.connect() as conn:
        scan_cur = conn.execute(
            "INSERT INTO scans (started_at, completed_at, root_paths, case_count, mode) VALUES (?, ?, ?, ?, ?)",
            ("2026-12-29T00:00:00Z", "2026-12-29T00:00:00Z", "[]", 1, "full"),
        )
        scan_id = int(scan_cur.lastrowid or 0)
        cur = conn.execute(
            """
            INSERT INTO cases (scan_id, abs_path, category, review_status, last_modified, indexed_at)
            VALUES (?, ?, ?, 'pending', '2026-12-29T00:00:00Z', '2026-12-29T00:00:00Z')
            """,
            (scan_id, str(case_dir), "standard_face"),
        )
        case_id = int(cur.lastrowid or 0)

    stub = _StubVLMProvider(
        {
            "images": [],
            "recommended_subregions": [
                {"key": "tear_trough", "issue_evidence": "泪沟平整度可进一步优化", "suggested_strength": "light"},
            ],
            "overall_summary": "术前术后成对齐全，建议术后微调泪沟衔接。",
        }
    )
    monkeypatch.setattr(
        case_vision_analyzer,
        "build_default_vision_provider",
        lambda env=None: (stub, {"ready": True, "source": "stub", "provider": "stub", "model": "gemini-2.5-flash"}),
    )

    resp = client.post("/api/vision/analyze-case-images", json={"case_id": case_id})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    phases = [img["phase"] for img in body["images"]]
    assert phases.count("before") == 3
    assert phases.count("after") == 3
    assert body["workflow_track"] == "postop_refine"
    assert body["suggested_before_index"] is not None
    assert body["suggested_after_index"] is not None
