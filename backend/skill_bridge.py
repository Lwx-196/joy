"""Bridge to the case-layout-board skill — for on-demand v3 upgrades.

Why this exists:
- The lite scanner uses filename heuristics (~40ms for the whole library) but
  produces approximate category/tier values.
- case-layout-board's `build_manifest()` runs MediaPipe pose detection and
  returns precise `category / template_tier / blocking_issues / pose_delta_max
  / sharp_ratio_min` per case (~5-30s per case).
- This module dynamically imports the skill so the heavy deps (mediapipe, cv2,
  numpy, pillow) are only loaded when an upgrade is actually requested. The
  scanner itself stays cheap.

Usage:
    payload = upgrade_case_to_v3(case_dir, brand="fumei")
    # payload has keys: category, template_tier, blocking_issues_json,
    # pose_delta_max, sharp_ratio_min, meta_extras

The skill path is hardcoded to ~/Desktop/飞书Claude/skills/case-layout-board/.
If that directory moves, update SKILL_PATH below.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .services import brand_logos, face_biometrics

# Locate the case-layout-board skill. The skill lives outside this repo.
SKILL_ROOT = Path.home() / "Desktop" / "飞书Claude" / "skills" / "case-layout-board"
SKILL_SCRIPT = SKILL_ROOT / "scripts" / "case_layout_board.py"

# The skill needs cv2/mediapipe/numpy/pillow. Those are installed in the system
# Python 3.12, not in case-workbench's venv. We spawn a subprocess so case-
# workbench doesn't have to pull ~500MB of CV deps into its venv.
SKILL_PYTHON = os.environ.get("CASE_LAYOUT_SKILL_PYTHON") or shutil.which("python3") or "/usr/bin/python3"


def _build_skill_runner() -> str:
    """Inline script the subprocess will execute. It loads the skill and prints
    the raw manifest dict as JSON on stdout."""
    return r"""
import importlib.util
import json
import sys
from pathlib import Path

skill_script = Path(sys.argv[1])
case_dir = sys.argv[2]
brand_token = sys.argv[3]
template = sys.argv[4]
semantic_judge_mode = sys.argv[5]

spec = importlib.util.spec_from_file_location("case_layout_board", skill_script)
if spec is None or spec.loader is None:
    raise RuntimeError(f"无法加载 case_layout_board.py: {skill_script}")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

def _is_workbench_generated_path(path):
    return any(str(part).startswith(".case-workbench-") for part in Path(path).parts)

if hasattr(module, "is_image_file"):
    _original_is_image_file = module.is_image_file

    def _is_image_file_without_workbench_outputs(path):
        if _is_workbench_generated_path(Path(path)):
            return False
        return _original_is_image_file(path)

    module.is_image_file = _is_image_file_without_workbench_outputs

if hasattr(module, "is_generated_case_layout_path"):
    _original_is_generated_case_layout_path = module.is_generated_case_layout_path

    def _is_generated_or_workbench_path(path, scan_root=None):
        if _is_workbench_generated_path(Path(path)):
            return True
        return _original_is_generated_case_layout_path(path, scan_root)

    module.is_generated_case_layout_path = _is_generated_or_workbench_path

import os as _logo_os
_custom_brand_logo = _logo_os.environ.get("CASE_WORKBENCH_CUSTOM_BRAND_LOGO_PATH", "").strip()
if _custom_brand_logo and Path(_custom_brand_logo).is_file():
    if hasattr(module, "BRANDS") and isinstance(module.BRANDS, dict):
        for _bk, _bv in module.BRANDS.items():
            if _bk == brand_token or (isinstance(_bv, dict) and _bv.get("name") == brand_token):
                _bv["logo_path"] = _custom_brand_logo

brand_dict = module.resolve_brand(brand_token)
if _custom_brand_logo and Path(_custom_brand_logo).is_file() and isinstance(brand_dict, dict):
    brand_dict["logo_path"] = _custom_brand_logo
manifest = module.build_manifest(
    Path(case_dir),
    brand_dict,
    template,
    semantic_judge_mode=semantic_judge_mode,
)
sys.stdout.write(json.dumps(manifest, ensure_ascii=False, default=str))
"""


def _run_skill(case_dir: Path, brand: str, template: str, semantic_judge_mode: str, timeout: int = 120) -> dict[str, Any]:
    """Spawn system Python to run the skill and return the parsed manifest."""
    if not SKILL_SCRIPT.exists():
        raise RuntimeError(
            f"case-layout-board skill not found at {SKILL_SCRIPT}. "
            f"Install or move the skill, or set CASE_LAYOUT_SKILL_PYTHON."
        )
    if not Path(SKILL_PYTHON).exists():
        raise RuntimeError(
            f"Skill Python interpreter not found at {SKILL_PYTHON}. "
            f"Set CASE_LAYOUT_SKILL_PYTHON to a python3 with cv2 + mediapipe + numpy + pillow installed."
        )

    custom_logo = brand_logos.find_custom_logo_path(brand)
    skill_env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "PYTHONIOENCODING": "utf-8",
    }
    if custom_logo:
        skill_env["CASE_WORKBENCH_CUSTOM_BRAND_LOGO_PATH"] = str(custom_logo)

    proc = subprocess.run(
        [
            SKILL_PYTHON,
            "-c",
            _build_skill_runner(),
            str(SKILL_SCRIPT),
            str(case_dir),
            brand,
            template,
            semantic_judge_mode,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        # Skill's heavy deps (cv2/mediapipe) need a clean env; pass through
        # PATH/HOME so MediaPipe can find its model cache.
        env=skill_env,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"skill subprocess exited {proc.returncode}: {proc.stderr.strip()[:500]}"
        )
    if not proc.stdout.strip():
        raise RuntimeError("skill subprocess produced empty output")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"skill output was not valid JSON: {e}; first 500 chars: {proc.stdout[:500]}")


# Mapping from case-layout-board templates → case-workbench template_tier values.
# face mode + bi-compare → "bi", etc.
TEMPLATE_TIER_MAP_FACE = {
    "tri-compare": "tri",
    "bi-compare": "bi",
    "single-compare": "single",
}


def _coerce_blocking_issue(item: Any) -> dict[str, Any] | None:
    """Convert a raw blocking issue (string or dict) into the v2 envelope used
    by case-workbench: {code, files, severity}.
    Returns None if the item has no usable code."""
    if isinstance(item, str):
        if not item:
            return None
        return {"code": item, "files": [], "severity": "block"}
    if isinstance(item, dict):
        code = str(item.get("code") or item.get("flag") or "").strip()
        if not code:
            return None
        # Some skill outputs use "files" / "image_files" / "paths"; accept all.
        files_raw = (
            item.get("files")
            or item.get("image_files")
            or item.get("paths")
            or []
        )
        files = [str(f) for f in files_raw if f]
        severity = str(item.get("severity") or "block")
        if severity not in {"block", "warn"}:
            severity = "block"
        return {"code": code, "files": files, "severity": severity}
    return None


def _extract_per_image_metadata(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten skill `groups[i].entries[j]` into a per-image metadata list.

    Each manifest entry from case-layout-board already carries pose/view/phase/
    sharpness/issues per image. We surface that here so the UI can render view
    chips on each thumbnail and explain why a specific image was rejected.

    Returned dict shape (kept narrow, no nested objects beyond pose/view/crop_box):
        filename: str               # entry["name"], the bare basename
        relative_path: str          # entry["relative_path"], group-relative
        phase: str | None           # 'before' | 'after' | None
        phase_source: str | None    # 'filename' | 'compare_hint' | 'directory' | None
        angle: str | None           # 'front' | 'oblique' | 'side' | None
        angle_source: str | None    # 'filename' | 'pose' | 'compare_hint' | None
        angle_confidence: float | None
        direction: str | None       # 'left' | 'right' | 'center' | None
        view_bucket: str | None     # mirrors entry["view"]["bucket"], easier UI binding
        pose: dict | None           # {pitch, yaw, roll}
        sharpness_score: float | None
        sharpness_level: str | None
        issues: list[str]           # per-image issue strings (already CN)
        rejection_reason: str | None
    """
    out: list[dict[str, Any]] = []
    for group in groups or []:
        if not isinstance(group, dict):
            continue
        for entry in group.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            view = entry.get("view") if isinstance(entry.get("view"), dict) else None
            out.append({
                "filename": entry.get("name"),
                "relative_path": entry.get("relative_path"),
                "phase": entry.get("phase"),
                "phase_source": entry.get("phase_source"),
                "angle": entry.get("angle"),
                "angle_source": entry.get("angle_source"),
                "angle_confidence": entry.get("angle_confidence"),
                "direction": entry.get("direction"),
                "view_bucket": (view or {}).get("bucket"),
                "pose": entry.get("pose"),
                "sharpness_score": entry.get("sharpness_score"),
                "sharpness_level": entry.get("sharpness_level"),
                "issues": list(entry.get("issues") or []),
                "rejection_reason": entry.get("rejection_reason"),
            })
    return out


def _pose_delta_numeric(raw: Any) -> float | None:
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, dict):
        for key in ("weighted", "max", "total"):
            val = raw.get(key)
            if isinstance(val, (int, float)):
                return float(val)
        axes = [abs(float(raw[k])) for k in ("yaw", "pitch", "roll") if isinstance(raw.get(k), (int, float))]
        if axes:
            return max(axes)
    return None


def _sharp_ratio_from_slot(slot_data: dict[str, Any]) -> float | None:
    explicit = slot_data.get("sharp_ratio_min") or slot_data.get("sharp_ratio")
    if isinstance(explicit, (int, float)):
        return float(explicit)
    before = slot_data.get("before") if isinstance(slot_data.get("before"), dict) else None
    after = slot_data.get("after") if isinstance(slot_data.get("after"), dict) else None
    if before and after:
        bs = before.get("sharpness_score")
        as_ = after.get("sharpness_score")
        if isinstance(bs, (int, float)) and isinstance(as_, (int, float)) and max(bs, as_) > 0:
            return round(min(float(bs), float(as_)) / max(float(bs), float(as_)), 4)
    return None


def _extract_geometric_aggregates(groups: list[dict[str, Any]]) -> tuple[float | None, float | None]:
    """Reduce per-group pose/sharpness signals into case-level max/min.

    Handles both legacy scalar fields (`pair_review.pose_delta_max`) and current
    `selected_slots[slot]` dict payloads (`pose_delta.weighted` + before/after `sharpness_score`).
    """
    pose_deltas: list[float] = []
    sharp_ratios: list[float] = []
    for group in groups or []:
        if not isinstance(group, dict):
            continue
        pair = group.get("pair_review")
        if isinstance(pair, dict):
            pd = _pose_delta_numeric(pair.get("pose_delta_max"))
            if pd is not None:
                pose_deltas.append(pd)
            sr = pair.get("sharp_ratio_min")
            if isinstance(sr, (int, float)):
                sharp_ratios.append(float(sr))
        slots = group.get("selected_slots")
        if isinstance(slots, dict):
            for slot_data in slots.values():
                if isinstance(slot_data, dict):
                    pd = _pose_delta_numeric(slot_data.get("pose_delta_max") or slot_data.get("pose_delta"))
                    if pd is not None:
                        pose_deltas.append(pd)
                    sr = _sharp_ratio_from_slot(slot_data)
                    if sr is not None:
                        sharp_ratios.append(sr)
    pose_max = round(max(pose_deltas), 4) if pose_deltas else None
    sharp_min = round(min(sharp_ratios), 4) if sharp_ratios else None
    return pose_max, sharp_min


def upgrade_case_to_v3(
    case_dir: Path | str,
    brand: str = "fumei",
    template: str = "auto",
    semantic_judge_mode: str = "auto",
) -> dict[str, Any]:
    """Run case-layout-board's `build_manifest()` and map the result into the
    case-workbench schema.

    Returns a dict with these keys (suitable for direct DB UPDATE):
        category: str  (e.g., "standard_face" / "body" / "non_labeled" / ...)
        template_tier: str | None  ("tri" / "bi" / "single" / "body-dual-compare" / None)
        blocking_issues_json: str  (JSON-encoded list of v2 envelopes)
        pose_delta_max: float | None
        sharp_ratio_min: float | None
        meta_extras: dict  (additional info to merge into cases.meta_json)
        raw_status: str  (case-layout-board's "ok" / "error")
        raw_blocking_count: int
    """
    case_dir = Path(case_dir).resolve()
    if not case_dir.exists() or not case_dir.is_dir():
        raise ValueError(f"case_dir not a directory: {case_dir}")

    manifest = _run_skill(case_dir, brand, template, semantic_judge_mode)

    case_mode = str(manifest.get("case_mode") or "")
    effective_templates = manifest.get("effective_templates") or []
    if isinstance(effective_templates, list) and effective_templates:
        primary_template = str(effective_templates[0])
    else:
        primary_template = ""

    # --- Map to case-workbench category ---
    if case_mode == "body":
        category = "body"
        template_tier: str | None = "body-dual-compare"
    elif case_mode == "face":
        category = "standard_face"
        template_tier = TEMPLATE_TIER_MAP_FACE.get(primary_template)
    else:
        # Unknown case_mode (e.g., empty manifest, fragment_only). Fall back to
        # whatever the skill says without forcing a specific bucket.
        category = case_mode or "unsupported"
        template_tier = None

    # --- Blocking issues → v2 envelopes ---
    raw_blocking = manifest.get("blocking_issues") or []
    v2_issues: list[dict[str, Any]] = []
    for item in raw_blocking:
        norm = _coerce_blocking_issue(item)
        if norm is not None:
            v2_issues.append(norm)
    # Deduplicate by code, merging files
    by_code: dict[str, dict[str, Any]] = {}
    for issue in v2_issues:
        existing = by_code.get(issue["code"])
        if existing is None:
            by_code[issue["code"]] = {
                "code": issue["code"],
                "files": list(issue["files"]),
                "severity": issue["severity"],
            }
        else:
            existing["files"] = list({*existing["files"], *issue["files"]})
            if issue["severity"] == "block":
                existing["severity"] = "block"
    deduped = list(by_code.values())

    # --- Pose / sharpness aggregates from groups ---
    groups = manifest.get("groups") or []
    pose_max, sharp_min = _extract_geometric_aggregates(groups)

    # --- Per-image + raw blocking/warnings transparent passthrough ---
    image_metadata = _extract_per_image_metadata(groups)
    # Enrich with local InsightFace ArcFace embeddings (cached on disk) + MediaPipe EAR/gaze
    biometric_targets = [
        str(item.get("relative_path") or item.get("filename") or "").strip()
        for item in image_metadata
        if item.get("relative_path") or item.get("filename")
    ]
    if biometric_targets:
        biometrics_map = face_biometrics.extract_case_biometrics(
            case_dir,
            biometric_targets,
            skill_python=SKILL_PYTHON,
        )
        for item in image_metadata:
            rel_key = str(item.get("relative_path") or item.get("filename") or "")
            rec = biometrics_map.get(rel_key) or biometrics_map.get(str(item.get("filename") or ""))
            if rec:
                item.update(face_biometrics.public_biometrics_fields(rec))
    raw_blocking_strings = [str(x) for x in (manifest.get("blocking_issues") or [])]
    raw_warning_strings = [str(x) for x in (manifest.get("warnings") or [])]

    # --- meta_extras: things we want to surface in UI but don't have a column for ---
    meta_extras = {
        "source": "skill_v3",
        "skill_template": primary_template,
        "skill_case_mode": case_mode,
        "skill_status": manifest.get("status"),
        "skill_warning_count": manifest.get("warning_count"),
        "skill_blocking_issue_count": manifest.get("blocking_issue_count"),
        "skill_upgraded_at": manifest.get("created_at"),
    }

    return {
        "category": category,
        "template_tier": template_tier,
        "blocking_issues_json": json.dumps(deduped, ensure_ascii=False),
        "pose_delta_max": pose_max,
        "sharp_ratio_min": sharp_min,
        "meta_extras": meta_extras,
        "raw_status": str(manifest.get("status") or ""),
        "raw_blocking_count": int(manifest.get("blocking_issue_count") or 0),
        # Stage A: transparent passthrough for UI consumption
        "skill_image_metadata_json": json.dumps(image_metadata, ensure_ascii=False),
        "skill_blocking_detail_json": json.dumps(raw_blocking_strings, ensure_ascii=False),
        "skill_warnings_json": json.dumps(raw_warning_strings, ensure_ascii=False),
    }
