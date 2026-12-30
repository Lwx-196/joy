"""Three-layer phase recognition + fine facial sub-region diagnosis via VLM.

Combines deterministic signals (manual overrides, filename/folder rules, EXIF
capture timestamps) with grouped multi-image or single-image VLM reasoning to:
1. Identify each photo's clinical phase (before / after / intraop / uncertain)
   and viewing angle.
2. Decide the safe workflow track:
   - ``postop_refine`` when a high-confidence post-op image is present.
   - ``preop_simulation`` when only pre-op image(s) are present.
   - ``needs_phase_confirm`` when confidence < 0.80 (unless caller explicitly
     requests ``on_low_confidence="fallback_preop"``).
3. Recommend fine anatomical sub-regions strictly validated against the 35-item
   ``facial_subregions.json`` taxonomy, attaching boundary anchors, forbidden
   neighbor drift rules, anti-artifact guards, and track-specific actions.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from PIL import Image, ImageDraw, ImageOps

from .. import ai_generation_adapter, db
from . import prompt_library
from .vlm_provider import VLMProvider, VLMRequestError

PHASE_CONFIDENCE_THRESHOLD = 0.80
DEFAULT_VISION_MODEL = "gemini-2.5-flash"
MAX_ANALYZE_IMAGES = 6

_BEFORE_RE = re.compile(r"术前|治疗前|before|pre[\-_ ]?op|\bpre\b", re.IGNORECASE)
_AFTER_RE = re.compile(r"术后|治疗后|after|post[\-_ ]?op|\bpost\b", re.IGNORECASE)
_INTRAOP_RE = re.compile(r"术中|治疗中|during|intra[\-_ ]?op", re.IGNORECASE)

_ALLOWED_PHASES = {"before", "after", "intraop", "uncertain"}
_ALLOWED_STRENGTHS = {"light", "standard", "strong"}
_ALLOWED_VIEWS = {
    "front",
    "three_quarter_left",
    "three_quarter_right",
    "left_profile",
    "right_profile",
}

_VIEW_NORMALIZE_MAP = {
    "front": "front",
    "frontal": "front",
    "正面": "front",
    "正脸": "front",
    "three_quarter_left": "three_quarter_left",
    "45deg_left": "three_quarter_left",
    "45_left": "three_quarter_left",
    "left_45": "three_quarter_left",
    "oblique_left": "three_quarter_left",
    "45度左侧": "three_quarter_left",
    "three_quarter_right": "three_quarter_right",
    "45deg_right": "three_quarter_right",
    "45_right": "three_quarter_right",
    "right_45": "three_quarter_right",
    "oblique_right": "three_quarter_right",
    "45度右侧": "three_quarter_right",
    "oblique": "three_quarter_left",
    "45deg": "three_quarter_left",
    "left_profile": "left_profile",
    "side_left": "left_profile",
    "left_side": "left_profile",
    "左侧脸": "left_profile",
    "right_profile": "right_profile",
    "side_right": "right_profile",
    "right_side": "right_profile",
    "右侧脸": "right_profile",
    "side": "left_profile",
    "profile": "left_profile",
}

_PHASE_NORMALIZE_MAP = {
    "before": "before",
    "pre": "before",
    "preop": "before",
    "pre-op": "before",
    "术前": "before",
    "after": "after",
    "post": "after",
    "postop": "after",
    "post-op": "after",
    "术后": "after",
    "during": "intraop",
    "intraop": "intraop",
    "intra-op": "intraop",
    "术中": "intraop",
    "uncertain": "uncertain",
    "unknown": "uncertain",
}

_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp"}


@dataclass
class _CandidateImage:
    index: int
    filename: str
    path: Path
    rule_phase: str | None = None
    rule_confidence: float = 0.0
    rule_source: str = "unlabeled"
    rule_evidence: str = ""
    rule_view: str | None = None
    exif_datetime: str | None = None


def _normalize_phase(raw: Any) -> str:
    cleaned = str(raw or "").strip().lower()
    return _PHASE_NORMALIZE_MAP.get(cleaned, "uncertain")


def _normalize_view(raw: Any) -> str:
    cleaned = str(raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _VIEW_NORMALIZE_MAP.get(cleaned, "front")


def _clamp_0_1(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return round(max(0.0, min(1.0, num)), 4)


def _infer_phase_from_name(filename: str) -> tuple[str | None, float, str]:
    text = str(filename or "")
    has_before = bool(_BEFORE_RE.search(text))
    has_after = bool(_AFTER_RE.search(text))
    has_intra = bool(_INTRAOP_RE.search(text))
    if has_before and not has_after:
        return "before", 0.92, f"文件名/路径含术前标注 ({Path(text).name})"
    if has_after and not has_before:
        return "after", 0.92, f"文件名/路径含术后标注 ({Path(text).name})"
    if has_intra and not has_before and not has_after:
        return "intraop", 0.90, f"文件名/路径含术中标注 ({Path(text).name})"
    return None, 0.0, ""


def _extract_exif_datetime(path: Path) -> str | None:
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            if not exif:
                return None
            # 36867 = DateTimeOriginal, 36868 = DateTimeDigitized, 306 = DateTime
            for tag_id in (36867, 36868, 306):
                val = exif.get(tag_id)
                if val and str(val).strip():
                    return str(val).strip()
    except Exception:  # noqa: BLE001
        return None
    return None


def _decode_data_url_to_file(data_url: str, filename: str, dest_dir: Path, idx: int) -> Path:
    payload = str(data_url or "").strip()
    if not payload:
        raise HTTPException(400, f"images[{idx}].data_url is required")
    header = ""
    if payload.startswith("data:") and "," in payload:
        header, payload = payload.split(",", 1)
    try:
        raw = base64.b64decode(payload, validate=False)
    except (ValueError, binascii.Error) as exc:
        raise HTTPException(400, f"images[{idx}]: invalid base64 data_url") from exc
    if not raw:
        raise HTTPException(400, f"images[{idx}]: empty image payload")
    ext = Path(filename).suffix.lower()
    if ext not in _IMAGE_SUFFIXES:
        if "png" in header.lower():
            ext = ".png"
        elif "webp" in header.lower():
            ext = ".webp"
        else:
            ext = ".jpg"
    out = dest_dir / f"img_{idx:02d}{ext}"
    out.write_bytes(raw)
    return out


def build_default_vision_provider(env: dict[str, str] | None = None) -> tuple[VLMProvider, dict[str, Any]]:
    """Build a VLMProvider preferring explicit VLM env, falling back to direct Tuzi env."""
    merged: dict[str, str] = dict(os.environ)
    if env:
        merged.update(env)

    probe = VLMProvider(merged)
    cfg = probe.configure(purpose="classifier")
    if cfg.ready:
        return probe, {
            "ready": True,
            "source": "vlm_env",
            "provider": cfg.provider,
            "model": cfg.model,
        }

    base_url = ai_generation_adapter._direct_env("SMART_RETOUCH_DIRECT_BASE_URL")
    api_key = ai_generation_adapter._direct_env("SMART_RETOUCH_DIRECT_API_KEY")
    if base_url and api_key:
        vision_model = (
            merged.get("CASE_WORKBENCH_VISION_MODEL")
            or ai_generation_adapter._direct_env("CASE_WORKBENCH_VISION_MODEL")
            or DEFAULT_VISION_MODEL
        ).strip()
        fallback_env = dict(merged)
        fallback_env.update(
            {
                "VLM_PROVIDER": "openai_compatible",
                "VLM_ENDPOINT": base_url,
                "VLM_API_KEY": api_key,
                "VLM_MODEL": vision_model,
                "VLM_OPENAI_COMPATIBLE_API": "chat_completions",
                "VLM_MAX_TOKENS": str(merged.get("VLM_MAX_TOKENS") or "1600"),
            }
        )
        provider = VLMProvider(fallback_env)
        cfg2 = provider.configure(purpose="classifier")
        return provider, {
            "ready": cfg2.ready,
            "source": "direct_tuzi_env",
            "provider": cfg2.provider,
            "model": cfg2.model,
            "status": cfg2.status,
        }

    return probe, {
        "ready": False,
        "source": "none",
        "provider": cfg.provider,
        "model": cfg.model,
        "status": cfg.status,
    }


def vision_status() -> dict[str, Any]:
    """Report non-secret vision analyzer readiness."""
    _, meta = build_default_vision_provider()
    return {
        **meta,
        "confidence_threshold": PHASE_CONFIDENCE_THRESHOLD,
        "subregion_count": prompt_library.list_subregions()["count"],
    }


_VIEW_SAMPLE_PRIORITY: dict[str, int] = {
    "front": 0,
    "oblique": 1,
    "three_quarter": 1,
    "side": 2,
}


def _select_balanced_case_files(
    files: list[Path],
    case_dir: Path,
    overrides: dict[str, tuple[str | None, str | None]],
    limit: int,
    skill_meta_by_name: dict[str, dict[str, Any]] | None = None,
) -> list[Path]:
    """Select up to `limit` files round-robin across before/after/unlabeled/intraop buckets
    so alphabetical sorting (e.g. 术前1..6 before 术后1..6) never slices off post-op photos.
    When MediaPipe v3 skill metadata exists, prioritizes crisp front/oblique photos first."""
    if len(files) <= limit:
        return files
    skill_meta_by_name = skill_meta_by_name or {}
    buckets: dict[str, list[tuple[tuple[int, float, str], Path]]] = {
        "before": [],
        "after": [],
        "unlabeled": [],
        "intraop": [],
    }
    for fpath in files:
        rel = str(fpath.relative_to(case_dir))
        m_phase, m_view = overrides.get(rel) or overrides.get(fpath.name) or (None, None)
        smeta = skill_meta_by_name.get(rel) or skill_meta_by_name.get(fpath.name) or {}
        inferred = _infer_phase_from_name(rel)[0]
        phase = (
            _normalize_phase(m_phase)
            if m_phase
            else (inferred or (_normalize_phase(smeta.get("phase")) if smeta.get("phase") else None))
        )
        if phase not in buckets:
            phase = "unlabeled"
        view_raw = str(m_view or smeta.get("view_bucket") or smeta.get("angle") or "").strip().lower()
        view_rank = _VIEW_SAMPLE_PRIORITY.get(view_raw, 3)
        sharp = smeta.get("sharpness_score")
        sharp_rank = -float(sharp) if isinstance(sharp, (int, float)) else 0.0
        buckets[phase].append(((view_rank, sharp_rank, rel), fpath))
    for key in buckets:
        buckets[key].sort(key=lambda pair: pair[0])
    order = ("before", "after", "unlabeled", "intraop")
    picked: list[Path] = []
    idx = 0
    while len(picked) < limit:
        added_any = False
        for key in order:
            items = buckets[key]
            if idx < len(items):
                picked.append(items[idx][1])
                added_any = True
                if len(picked) >= limit:
                    break
        if not added_any:
            break
        idx += 1
    return picked


def _collect_case_candidates(case_id: int, max_images: int = MAX_ANALYZE_IMAGES) -> tuple[list[_CandidateImage], str | None]:
    with db.connect() as conn:
        case_row = conn.execute(
            "SELECT id, abs_path, category, manual_category, notes, skill_image_metadata_json FROM cases WHERE id = ?",
            (case_id,),
        ).fetchone()
        if not case_row:
            raise HTTPException(404, f"case {case_id} not found")
        override_rows = conn.execute(
            "SELECT filename, manual_phase, manual_view FROM case_image_overrides WHERE case_id = ?",
            (case_id,),
        ).fetchall()

    skill_meta_by_name: dict[str, dict[str, Any]] = {}
    try:
        raw_smeta = json.loads(case_row["skill_image_metadata_json"] or "[]")
        if isinstance(raw_smeta, list):
            for entry in raw_smeta:
                if isinstance(entry, dict):
                    for k in (entry.get("relative_path"), entry.get("filename")):
                        if k:
                            skill_meta_by_name[str(k)] = entry
    except (TypeError, ValueError):
        pass

    overrides: dict[str, tuple[str | None, str | None]] = {}
    for row in override_rows:
        fname = str(row["filename"] or "").strip()
        if fname:
            overrides[fname] = (row["manual_phase"], row["manual_view"])
            overrides[Path(fname).name] = (row["manual_phase"], row["manual_view"])

    case_dir = Path(str(case_row["abs_path"] or "")).expanduser()
    if not case_dir.is_dir():
        raise HTTPException(404, f"case directory not found: {case_dir}")

    files: list[Path] = []
    for p in sorted(case_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in _IMAGE_SUFFIXES:
            continue
        if any(part.startswith(".") or part.startswith(".case-layout-") for part in p.relative_to(case_dir).parts):
            continue
        files.append(p)
    if not files:
        raise HTTPException(400, f"case {case_id} has no readable images")

    # Select balanced sample up to max_images (round-robin across before/after/unlabeled, front-first)
    selected = _select_balanced_case_files(
        files,
        case_dir,
        overrides,
        max(1, min(max_images, MAX_ANALYZE_IMAGES)),
        skill_meta_by_name=skill_meta_by_name,
    )
    candidates: list[_CandidateImage] = []
    for idx, fpath in enumerate(selected):
        rel = str(fpath.relative_to(case_dir))
        m_phase, m_view = overrides.get(rel) or overrides.get(fpath.name) or (None, None)
        exif_dt = _extract_exif_datetime(fpath)
        if m_phase:
            candidates.append(
                _CandidateImage(
                    index=idx,
                    filename=rel,
                    path=fpath,
                    rule_phase=_normalize_phase(m_phase),
                    rule_confidence=1.0,
                    rule_source="manual_override",
                    rule_evidence=f"案例人工覆写为 {m_phase}",
                    rule_view=_normalize_view(m_view) if m_view else None,
                    exif_datetime=exif_dt,
                )
            )
            continue
        r_phase, r_conf, r_ev = _infer_phase_from_name(rel)
        candidates.append(
            _CandidateImage(
                index=idx,
                filename=rel,
                path=fpath,
                rule_phase=r_phase,
                rule_confidence=r_conf,
                rule_source="filename_rule" if r_phase else "unlabeled",
                rule_evidence=r_ev,
                rule_view=_normalize_view(m_view) if m_view else None,
                exif_datetime=exif_dt,
            )
        )

    project_hint = str(case_row["manual_category"] or case_row["category"] or "").strip() or None
    return candidates, project_hint


def _build_side_by_side_comparison_sheet(candidates: list[_CandidateImage], dest_dir: Path) -> Path | None:
    """Create a labeled horizontal comparison strip so VLMs can compare width/contours accurately without order bias."""
    if len(candidates) < 2:
        return None
    try:
        loaded: list[tuple[int, Image.Image]] = []
        target_h = 560
        for c in candidates:
            with Image.open(c.path) as raw_img:
                img = ImageOps.exif_transpose(raw_img).convert("RGB")
                w, h = img.size
                scale = target_h / max(1, h)
                resized = img.resize((max(1, int(round(w * scale))), target_h), Image.Resampling.LANCZOS)
                loaded.append((c.index, resized))
        header_h = 44
        pad = 12
        total_w = pad + sum(im.size[0] + pad for _, im in loaded)
        canvas = Image.new("RGB", (total_w, target_h + header_h + pad), (20, 22, 26))
        draw = ImageDraw.Draw(canvas)
        x = pad
        for idx, im in loaded:
            draw.rectangle((x, 6, x + im.size[0], header_h - 4), fill=(38, 92, 196))
            draw.text((x + 12, 14), f"IMAGE INDEX {idx}", fill=(255, 255, 255))
            canvas.paste(im, (x, header_h))
            x += im.size[0] + pad
        out_path = dest_dir / "_comparison_strip.jpg"
        canvas.save(out_path, format="JPEG", quality=88)
        return out_path
    except Exception:  # noqa: BLE001
        return None


def _build_vlm_analysis_prompt(
    candidates: list[_CandidateImage],
    *,
    project_hint: str | None,
    max_subregions: int,
    has_comparison_strip: bool = False,
) -> str:
    taxonomy = prompt_library.list_subregions()
    zone_lines: list[str] = []
    for zone in taxonomy["zones"]:
        items = taxonomy["by_zone"].get(zone["key"], [])
        entries = ", ".join(f"{it['key']}({it['label']})" for it in items)
        zone_lines.append(f"- {zone['label']} [{zone['key']}]: {entries}")

    image_meta_lines: list[str] = []
    for c in candidates:
        parts = [f"index={c.index}", f"filename={c.filename}"]
        if c.rule_phase:
            parts.append(f"known_phase={c.rule_phase} ({c.rule_source})")
        else:
            parts.append("known_phase=UNLABELED")
        if c.exif_datetime:
            parts.append(f"exif_time={c.exif_datetime}")
        image_meta_lines.append("- " + ", ".join(parts))

    strip_note = (
        " The LAST attached image is a labeled side-by-side comparison strip (IMAGE INDEX 0 | IMAGE INDEX 1 | ...) created strictly to help you compare facial widths, jawline tightness, shadows, and proportions directly across indices."
        if has_comparison_strip
        else ""
    )
    multi_note = (
        "Multiple images of the same person are provided in order (index 0..N-1)."
        + strip_note
        + " WARNING — DO NOT ASSUME ORDER! Users frequently upload the AFTER photo at index 0 and the BEFORE photo at index 1. "
        "CRITICAL PAIRWISE COMPARISON: Compare every index horizontally on the comparison strip—measure lower-face/jawline width and crispness, "
        "under-eye tear trough/dark circles, nasal bridge/tip/alar width, nasolabial fold depth, and lip fullness—together with any EXIF capture time. "
        "Whichever index visually has the SLIMMER/TIGHTER jawline, BRIGHTER/SMOOTHER under-eye, NARROWER nose wings, HIGHER bridge, or SOFTER folds MUST be labeled 'after', "
        "and the fuller/looser/deeper-shadow baseline index MUST be labeled 'before' (even if 'after' is index 0!). Explicitly name which index is tighter/smoother in 'evidence'. "
        "Only label all images 'before' when they show different angles of one untreated face or zero visible difference."
        if len(candidates) > 1
        else "Only ONE image is provided. Judge honestly whether visual evidence clearly shows a pre-treatment baseline ('before'), "
        "an unmistakable post-treatment/finished result ('after'), intraoperative ('intraop'), or if it cannot be reliably told from a single photo ('uncertain' with confidence < 0.75)."
    )

    project_line = f"Project/treatment context hint: {project_hint}" if project_hint else "Project context: not specified (infer from visible facial features)."

    return "\n".join(
        [
            "You are a senior medical-aesthetic clinical vision analyzer.",
            "Analyze the attached image(s) and return STRICT JSON ONLY (no markdown fences, no commentary).",
            "",
            multi_note,
            project_line,
            "",
            "Input image metadata:",
            *image_meta_lines,
            "",
            "Allowed fine facial sub-region keys (YOU MUST ONLY USE EXACT KEYS FROM THIS CATALOG):",
            *zone_lines,
            "",
            f"Identify 1 to {max_subregions} highest-value fine facial sub-regions that warrant visual optimization.",
            "- If a post-treatment ('after') image exists, focus on restrained local polishing targets on that post-op image.",
            "- If only pre-treatment ('before') image(s) exist (or phase is uncertain), focus on the most impactful preoperative fine sub-regions to simulate.",
            "- Be anatomically precise: for nasal concerns, distinguish nose_radix (山根), nose_dorsum (鼻背), nose_tip (鼻尖), columella (鼻小柱), nose_wing (鼻翼), and nose_base (鼻基底) instead of using vague descriptions.",
            "- For every recommended sub-region, provide a normalized 0..1 bounding box (x, y, width, height) tightly enclosing that sub-region on the target photo.",
            "",
            "Return exact JSON schema:",
            "{",
            '  "images": [',
            '    {"index": 0, "phase": "before|after|intraop|uncertain", "view": "front|three_quarter_left|three_quarter_right|left_profile|right_profile", "confidence": 0.0, "evidence": "简短中文视觉判断依据"}',
            "  ],",
            '  "recommended_subregions": [',
            '    {"key": "exact_catalog_key", "issue_evidence": "简短中文视觉问题与优化理由", "suggested_strength": "light|standard|strong", "bbox": {"x": 0.3, "y": 0.3, "width": 0.2, "height": 0.15}}',
            "  ],",
            '  "overall_summary": "一句话中文诊断结论"',
            "}",
        ]
    )


def _sanitize_bbox(raw: Any) -> dict[str, float] | None:
    if not isinstance(raw, dict):
        return None
    x = _clamp_0_1(raw.get("x"), -1.0)
    y = _clamp_0_1(raw.get("y"), -1.0)
    w = _clamp_0_1(raw.get("width", raw.get("w")), -1.0)
    h = _clamp_0_1(raw.get("height", raw.get("h")), -1.0)
    if x < 0 or y < 0 or w <= 0.01 or h <= 0.01:
        return None
    if x + w > 1.0:
        w = round(max(0.02, 1.0 - x), 4)
    if y + h > 1.0:
        h = round(max(0.02, 1.0 - y), 4)
    return {"x": x, "y": y, "width": w, "height": h}


def _pick_best_index(images: list[dict[str, Any]], target_phase: str) -> int | None:
    matching = [img for img in images if img["phase"] == target_phase]
    if not matching:
        return None
    # Prefer front view, then higher confidence, then earlier index.
    matching.sort(key=lambda it: (0 if it["view"] == "front" else 1, -float(it["confidence"]), int(it["index"])))
    return int(matching[0]["index"])


def _resolve_workflow_track(
    analyzed_images: list[dict[str, Any]],
    *,
    on_low_confidence: str,
    threshold: float = PHASE_CONFIDENCE_THRESHOLD,
) -> tuple[str, str, float, bool, bool, int | None, int | None]:
    high_after = [img for img in analyzed_images if img["phase"] == "after" and float(img["confidence"]) >= threshold]
    high_before = [img for img in analyzed_images if img["phase"] == "before" and float(img["confidence"]) >= threshold]
    low_or_uncertain = [
        img
        for img in analyzed_images
        if img["phase"] == "uncertain" or (img["phase"] in {"before", "after"} and float(img["confidence"]) < threshold)
    ]

    if high_after:
        best_after = _pick_best_index(high_after, "after")
        best_before = _pick_best_index(high_before, "before")
        conf = round(max(float(img["confidence"]) for img in high_after), 4)
        return (
            "postop_refine",
            f"已识别高置信度术后图（index={best_after}，置信度 {conf:.2f}），进入术后轻量精修轨。",
            conf,
            False,
            False,
            best_before,
            best_after,
        )

    if high_before and not low_or_uncertain:
        best_before = _pick_best_index(high_before, "before")
        conf = round(min(float(img["confidence"]) for img in high_before), 4)
        return (
            "preop_simulation",
            f"仅识别到术前照（共 {len(high_before)} 张，无术后照），自动分流至术前预期模拟轨（独立隔离，默认不可发布）。",
            conf,
            False,
            False,
            best_before,
            None,
        )

    # Low confidence or uncertain phase: apply configured policy.
    overall_conf = round(
        max((float(img["confidence"]) for img in analyzed_images), default=0.0),
        4,
    )
    fallback_idx = _pick_best_index(analyzed_images, "before")
    if fallback_idx is None and analyzed_images:
        fallback_idx = int(analyzed_images[0]["index"])

    if on_low_confidence == "fallback_preop":
        return (
            "preop_simulation",
            f"阶段识别置信度不足（{overall_conf:.2f} < {threshold:.2f}），按批处理兜底策略降级为术前预期模拟轨（独立隔离，默认不可发布）。",
            overall_conf,
            False,
            True,
            fallback_idx,
            None,
        )

    return (
        "needs_phase_confirm",
        f"阶段识别置信度低于阈值（{overall_conf:.2f} < {threshold:.2f}），请人工确认术前/术后角色或切换为仅术前模拟。",
        overall_conf,
        True,
        False,
        fallback_idx,
        _pick_best_index(analyzed_images, "after"),
    )


def analyze_case_images(
    *,
    case_id: int | None = None,
    uploaded_images: list[dict[str, Any]] | None = None,
    project_hint: str | None = None,
    on_low_confidence: str = "confirm",
    max_subregions: int = 5,
    provider: VLMProvider | None = None,
    timeout: float = 45.0,
) -> dict[str, Any]:
    """Run three-layer phase recognition + fine sub-region diagnosis on case or uploaded images."""
    if case_id is None and not uploaded_images:
        raise HTTPException(400, "either case_id or images must be provided")
    if on_low_confidence not in {"confirm", "fallback_preop"}:
        raise HTTPException(400, "on_low_confidence must be 'confirm' or 'fallback_preop'")
    max_subs = max(1, min(int(max_subregions or 5), 10))

    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="case-vision-") as tmp:
        tmp_dir = Path(tmp)
        resolved_project_hint = str(project_hint or "").strip() or None
        if case_id is not None:
            candidates, case_project = _collect_case_candidates(case_id)
            if not resolved_project_hint:
                resolved_project_hint = case_project
        else:
            candidates = []
            for idx, item in enumerate((uploaded_images or [])[:MAX_ANALYZE_IMAGES]):
                fname = str(item.get("filename") or f"upload_{idx + 1}.jpg").strip()
                fpath = _decode_data_url_to_file(str(item.get("data_url") or ""), fname, tmp_dir, idx)
                exif_dt = _extract_exif_datetime(fpath)
                hint_phase = str(item.get("hint_phase") or "").strip()
                if hint_phase:
                    candidates.append(
                        _CandidateImage(
                            index=idx,
                            filename=fname,
                            path=fpath,
                            rule_phase=_normalize_phase(hint_phase),
                            rule_confidence=1.0,
                            rule_source="user_hint",
                            rule_evidence=f"用户显式指定为 {hint_phase}",
                            exif_datetime=exif_dt,
                        )
                    )
                else:
                    r_phase, r_conf, r_ev = _infer_phase_from_name(fname)
                    candidates.append(
                        _CandidateImage(
                            index=idx,
                            filename=fname,
                            path=fpath,
                            rule_phase=r_phase,
                            rule_confidence=r_conf,
                            rule_source="filename_rule" if r_phase else "unlabeled",
                            rule_evidence=r_ev,
                            exif_datetime=exif_dt,
                        )
                    )

        if not candidates:
            raise HTTPException(400, "no images available for vision analysis")

        active_provider = provider
        provider_meta: dict[str, Any] = {"source": "injected"}
        if active_provider is None:
            active_provider, provider_meta = build_default_vision_provider()
            if not provider_meta.get("ready"):
                raise HTTPException(
                    503,
                    f"vision provider is not configured ({provider_meta.get('status') or 'missing_config'})",
                )

        strip_path = _build_side_by_side_comparison_sheet(candidates, tmp_dir)
        vlm_prompt = _build_vlm_analysis_prompt(
            candidates,
            project_hint=resolved_project_hint,
            max_subregions=max_subs,
            has_comparison_strip=strip_path is not None,
        )
        vlm_image_paths = [c.path for c in candidates] + ([strip_path] if strip_path is not None else [])
        try:
            vlm_resp = active_provider.call_vision(
                vlm_prompt,
                vlm_image_paths,
                timeout=timeout,
                max_dimension=896,
                purpose="classifier",
            )
        except VLMRequestError as exc:
            raise HTTPException(502, f"vision analysis failed: {exc}") from exc

        parsed = vlm_resp.parsed if isinstance(vlm_resp.parsed, dict) else {}
        vlm_images_by_idx: dict[int, dict[str, Any]] = {}
        raw_vlm_images = parsed.get("images") if isinstance(parsed.get("images"), list) else []
        for pos, entry in enumerate(raw_vlm_images):
            if not isinstance(entry, dict):
                continue
            try:
                e_idx = int(entry.get("index", pos))
            except (TypeError, ValueError):
                e_idx = pos
            vlm_images_by_idx[e_idx] = entry

        analyzed_images: list[dict[str, Any]] = []
        vlm_mode = "vlm_pair_compare" if len(candidates) > 1 else "vlm_single_image"
        for c in candidates:
            vlm_item = vlm_images_by_idx.get(c.index, {})
            vlm_phase = _normalize_phase(vlm_item.get("phase"))
            vlm_view = _normalize_view(vlm_item.get("view"))
            vlm_conf = _clamp_0_1(vlm_item.get("confidence"), 0.0)
            vlm_ev = str(vlm_item.get("evidence") or vlm_item.get("reasoning") or "").strip()

            if c.rule_phase in {"before", "after", "intraop"} and c.rule_confidence >= 0.90:
                final_phase = c.rule_phase
                final_conf = c.rule_confidence
                final_source = c.rule_source
                final_evidence = c.rule_evidence + (f"；视觉辅证：{vlm_ev}" if vlm_ev else "")
            else:
                final_phase = vlm_phase
                final_conf = vlm_conf
                final_source = vlm_mode
                final_evidence = vlm_ev or "VLM 视觉研判"

            analyzed_images.append(
                {
                    "index": c.index,
                    "filename": c.filename,
                    "phase": final_phase,
                    "view": c.rule_view or vlm_view,
                    "confidence": final_conf,
                    "source": final_source,
                    "evidence": final_evidence,
                    "exif_datetime": c.exif_datetime,
                    "vlm_predicted_phase": vlm_phase,
                    "vlm_confidence": vlm_conf,
                }
            )

        (
            workflow_track,
            track_reason,
            track_conf,
            needs_confirm,
            low_conf_fallback,
            before_idx,
            after_idx,
        ) = _resolve_workflow_track(
            analyzed_images,
            on_low_confidence=on_low_confidence,
        )

        prompt_track = "postop_refine" if workflow_track == "postop_refine" else "preop_simulation"

        recommended: list[dict[str, Any]] = []
        dropped_invalid: list[str] = []
        seen_keys: set[str] = set()
        raw_subs = parsed.get("recommended_subregions")
        if isinstance(raw_subs, list):
            for entry in raw_subs:
                if not isinstance(entry, dict):
                    continue
                raw_key = str(entry.get("key") or entry.get("subregion") or "").strip()
                resolved_key = prompt_library.resolve_subregion_key(raw_key)
                if not resolved_key:
                    if raw_key:
                        dropped_invalid.append(raw_key)
                    continue
                if resolved_key in seen_keys:
                    continue
                sub = prompt_library.get_subregion(resolved_key)
                if not sub:
                    continue
                seen_keys.add(resolved_key)
                strength_raw = str(entry.get("suggested_strength") or "standard").strip().lower()
                strength = strength_raw if strength_raw in _ALLOWED_STRENGTHS else "standard"
                recommended.append(
                    {
                        "key": sub["key"],
                        "parent_zone": sub["parent_zone"],
                        "label": sub["label"],
                        "issue_evidence": str(entry.get("issue_evidence") or entry.get("reason") or "").strip()
                        or f"建议针对 {sub['label']} 进行精细优化",
                        "suggested_strength": strength,
                        "bbox": _sanitize_bbox(entry.get("bbox")),
                        "boundary_anchor": sub["boundary_anchor"],
                        "forbidden_drift": sub["forbidden_drift"],
                        "anti_artifact_guard": sub["anti_artifact_guard"],
                        "action_prompt": prompt_library.get_subregion_action(sub, simulation_track=prompt_track),
                    }
                )
                if len(recommended) >= max_subs:
                    break

        duration_ms = int((time.perf_counter() - started) * 1000)
        return {
            "case_id": case_id,
            "workflow_track": workflow_track,
            "track_reason": track_reason,
            "confidence": track_conf,
            "confidence_threshold": PHASE_CONFIDENCE_THRESHOLD,
            "needs_phase_confirm": needs_confirm,
            "low_confidence_fallback": low_conf_fallback,
            "suggested_before_index": before_idx,
            "suggested_after_index": after_idx,
            "images": analyzed_images,
            "recommended_subregions": recommended,
            "dropped_invalid_subregions": dropped_invalid,
            "overall_summary": str(parsed.get("overall_summary") or "").strip() or track_reason,
            "provider": vlm_resp.provider,
            "model_name": vlm_resp.model,
            "provider_source": provider_meta.get("source"),
            "duration_ms": duration_ms,
        }
