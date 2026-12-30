"""Case-less tool runner for target-style image tools.

A tool run is deliberately separate from a formal ``render_job`` or a case
simulation job: callers upload one image (plus optional before/mask) and receive
the same auditable AI-after-simulation envelope (watermarked output, raw output,
difference heatmap, audit JSON).
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import os
import shutil
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from . import ai_generation_adapter, db, scanner
from .models import ManualRenderImageInput, ToolRunRequest, ToolRunResponse
from .services import prompt_library
from .services.tool_registry import get_tool, list_tools

try:  # Keep HEIC inputs readable when pillow-heif is installed.
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # pragma: no cover - optional dependency
    pass

MAX_INPUT_BYTES = 25 * 1024 * 1024
TOOL_RUN_ROOT = Path(
    os.environ.get(
        "CASE_WORKBENCH_TOOL_RUN_ROOT",
        str(Path(__file__).resolve().parent.parent / "case-workbench-ai" / "tool-runs"),
    )
).expanduser().resolve()

# Dedicated network-I/O executor so tool runs never compete with mediapipe's
# CPU-capped `_job_pool` (max_workers=2) and never deadlock parallel stages.
TOOL_RUN_MAX_WORKERS = max(1, min(8, int(os.environ.get("CASE_WORKBENCH_TOOL_RUN_WORKERS", "4"))))
_TOOL_RUN_POOL = ThreadPoolExecutor(max_workers=TOOL_RUN_MAX_WORKERS, thread_name_prefix="tool-run")
_ACTIVE_FUTURES: dict[int, Future[Any]] = {}
_ACTIVE_LOCK = threading.Lock()
_CANCELLED_RUNS: set[int] = set()

_MIME_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "image/heif": ".heif",
    "image/bmp": ".bmp",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _decode_upload(item: ManualRenderImageInput, field: str) -> tuple[bytes, str]:
    if item.kind != "upload":
        raise HTTPException(400, f"{field}: only upload inputs are supported for tool runs")
    if not item.data_url:
        raise HTTPException(400, f"{field}: data_url is required")
    header = ""
    payload = item.data_url
    if item.data_url.startswith("data:") and "," in item.data_url:
        header, payload = item.data_url.split(",", 1)
    mime = ""
    if header.startswith("data:"):
        mime = header[5:].split(";", 1)[0].lower()
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(400, f"{field}: data_url is not valid base64") from exc
    if not raw:
        raise HTTPException(400, f"{field}: image is empty")
    if len(raw) > MAX_INPUT_BYTES:
        raise HTTPException(413, f"{field}: image exceeds 25MB")
    ext = Path(item.upload_name or "").suffix.lower()
    if ext not in scanner.IMAGE_EXTS:
        ext = _MIME_EXT.get(mime, "")
    if ext not in scanner.IMAGE_EXTS:
        raise HTTPException(400, f"{field}: unsupported image type")
    return raw, ext


def _normalize_focus_regions(regions: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for idx, region in enumerate(regions, start=1):
        data = region.model_dump() if hasattr(region, "model_dump") else dict(region)
        try:
            x = float(data.get("x", 0))
            y = float(data.get("y", 0))
            width = float(data.get("width", 0))
            height = float(data.get("height", 0))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, f"focus_regions[{idx}]: numeric 0-1 coordinates required") from exc
        if x < 0 or y < 0 or width <= 0 or height <= 0 or x > 1 or y > 1:
            raise HTTPException(400, f"focus_regions[{idx}]: outside normalized 0-1 bounds")
        if x + width > 1.001 or y + height > 1.001:
            raise HTTPException(400, f"focus_regions[{idx}]: exceeds normalized image bounds")
        normalized.append(
            {
                "x": round(x, 4),
                "y": round(y, 4),
                "width": round(width, 4),
                "height": round(height, 4),
                "label": str(data.get("label") or "").strip() or None,
                "instruction": str(data.get("instruction") or "").strip() or None,
            }
        )
    return normalized


def _make_mask_from_regions(after_bytes: bytes, regions: list[dict[str, Any]], dest: Path) -> None:
    if not regions:
        raise HTTPException(400, "mask is required when no focus_regions are supplied")
    try:
        with Image.open(io.BytesIO(after_bytes)) as source:
            base = ImageOps.exif_transpose(source).convert("RGBA")
            mask = Image.new("L", base.size, 0)
            draw = ImageDraw.Draw(mask)
            width, height = base.size
            short_side = min(width, height)
            # For real photos (>=128px), add a small outer transition margin and soft
            # Gaussian feathering so contour edits (e.g. jawline retraction) are not
            # hard-clipped right on the facial edge.
            margin = max(2, int(round(short_side * 0.025))) if short_side >= 128 else 0
            feather_radius = max(2, int(round(short_side * 0.015))) if short_side >= 128 else 0
            for region in regions:
                left = max(0, int(round(float(region["x"]) * width)) - margin)
                top = max(0, int(round(float(region["y"]) * height)) - margin)
                right = min(width - 1, int(round((float(region["x"]) + float(region["width"])) * width)) + margin)
                bottom = min(height - 1, int(round((float(region["y"]) + float(region["height"])) * height)) + margin)
                draw.rectangle((left, top, right, bottom), fill=255)
            if feather_radius > 0:
                mask = mask.filter(ImageFilter.GaussianBlur(radius=feather_radius))
            dest.parent.mkdir(parents=True, exist_ok=True)
            mask.save(dest, format="PNG")
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"cannot create mask from focus_regions: {exc}") from exc


def _make_progress(
    *,
    phase: str,
    completed_stages: int = 0,
    total_stages: int = 1,
    stage_states: dict[str, str] | None = None,
    elapsed_ms: int = 0,
    message: str = "",
) -> dict[str, Any]:
    return {
        "phase": phase,
        "completed_stages": completed_stages,
        "total_stages": max(1, total_stages),
        "stage_states": dict(stage_states or {}),
        "elapsed_ms": max(0, int(elapsed_ms)),
        "message": message,
        "updated_at": _now_iso(),
    }


def _insert_run(
    payload: ToolRunRequest,
    provider: str,
    input_summary: dict[str, Any],
    focus_targets: list[str],
    focus_regions: list[dict[str, Any]],
    *,
    model_name: str | None = None,
    initial_status: str = "running",
    initial_audit: dict[str, Any] | None = None,
) -> int:
    now = _now_iso()
    stored_model_name = payload.model_name if model_name is None else model_name
    with db.connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO tool_runs
              (tool_key, status, provider, model_name, focus_targets_json,
               focus_regions_json, input_json, output_refs_json, audit_json,
               error_message, watermarked, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, '[]', ?, NULL, 0, ?, ?)
            """,
            (
                payload.tool,
                initial_status,
                provider,
                stored_model_name,
                json.dumps(focus_targets, ensure_ascii=False),
                json.dumps(focus_regions, ensure_ascii=False),
                json.dumps(input_summary, ensure_ascii=False),
                json.dumps(initial_audit or {}, ensure_ascii=False),
                now,
                now,
            ),
        )
        return int(cur.lastrowid)


def _update_progress(run_id: int, progress: dict[str, Any]) -> None:
    now = _now_iso()
    with db.connect() as conn:
        row = conn.execute("SELECT audit_json FROM tool_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return
        audit = json.loads(row["audit_json"] or "{}")
        if not isinstance(audit, dict):
            audit = {}
        audit["progress"] = progress
        conn.execute(
            "UPDATE tool_runs SET audit_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(audit, ensure_ascii=False), now, run_id),
        )


def _claim_queued_run(run_id: int, progress: dict[str, Any]) -> bool:
    """Atomically transition a queued run to running; returns False if cancelled or claimed."""
    with _ACTIVE_LOCK:
        if run_id in _CANCELLED_RUNS:
            return False
    now = _now_iso()
    with db.connect() as conn:
        row = conn.execute("SELECT status, audit_json FROM tool_runs WHERE id = ?", (run_id,)).fetchone()
        if not row or str(row["status"]) != "queued":
            return False
        audit = json.loads(row["audit_json"] or "{}")
        if not isinstance(audit, dict):
            audit = {}
        audit["progress"] = progress
        cur = conn.execute(
            """
            UPDATE tool_runs
            SET status = 'running', audit_json = ?, updated_at = ?
            WHERE id = ? AND status = 'queued'
            """,
            (json.dumps(audit, ensure_ascii=False), now, run_id),
        )
        return cur.rowcount == 1


def _update_run(
    run_id: int,
    *,
    status: str,
    output_refs: list[dict[str, Any]] | None = None,
    audit: dict[str, Any] | None = None,
    error_message: str | None = None,
    watermarked: bool = False,
    focus_targets: list[str] | None = None,
    focus_regions: list[dict[str, Any]] | None = None,
    model_name: str | None = None,
) -> None:
    now = _now_iso()
    with db.connect() as conn:
        conn.execute(
            """
            UPDATE tool_runs
            SET status = ?, output_refs_json = ?, audit_json = ?, error_message = ?,
                watermarked = ?, focus_targets_json = COALESCE(?, focus_targets_json),
                focus_regions_json = COALESCE(?, focus_regions_json),
                model_name = COALESCE(?, model_name), updated_at = ?
            WHERE id = ?
            """,
            (
                status,
                json.dumps(output_refs or [], ensure_ascii=False),
                json.dumps(audit or {}, ensure_ascii=False),
                error_message,
                1 if watermarked else 0,
                json.dumps(focus_targets, ensure_ascii=False) if focus_targets is not None else None,
                json.dumps(focus_regions, ensure_ascii=False) if focus_regions is not None else None,
                model_name,
                now,
                run_id,
            ),
        )


def _mask_coverage_pct(mask_path: Path | None) -> float | None:
    if mask_path is None or not mask_path.is_file():
        return None
    try:
        with Image.open(mask_path) as img:
            gray = img.convert("L")
            hist = gray.histogram()
            total = sum(hist)
            if not total:
                return None
            covered = sum(hist[128:])
            return round((covered / total) * 100.0, 1)
    except Exception:  # noqa: BLE001
        return None


def _normalize_str_list(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        cleaned = str(item or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def _resolve_stickers(keys: list[str]) -> list[dict[str, Any]]:
    normalized = _normalize_str_list(keys)
    resolved: list[dict[str, Any]] = []
    for key in normalized:
        sticker = prompt_library.get_sticker_prompt(key)
        if not sticker:
            raise HTTPException(400, f"unknown sticker key: {key}")
        resolved.append(sticker)
    return resolved


def _resolve_single_area_selections(payload: ToolRunRequest) -> list[dict[str, Any]]:
    resolved: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in payload.selections:
        raw_key = str(item.key or "").strip()
        if not raw_key:
            raise HTTPException(400, "selections item requires non-empty key")
        canonical = prompt_library.resolve_subregion_key(raw_key) or raw_key
        part = prompt_library.get_part_prompt(canonical)
        if not part:
            raise HTTPException(400, f"unknown single-area part key: {raw_key}")
        key = str(part["key"])
        if key in seen:
            continue
        seen.add(key)
        resolved.append(
            {
                "key": key,
                "label": part["label"],
                "instruction": part["instruction"],
                "note": str(item.note or "").strip() or None,
            }
        )
    # Also accept subregion_keys (from vision diagnosis) and preset_keys shorthand.
    extra_keys = _normalize_str_list(list(payload.subregion_keys) + ([] if resolved else list(payload.preset_keys)))
    for raw_key in extra_keys:
        canonical = prompt_library.resolve_subregion_key(raw_key) or raw_key
        part = prompt_library.get_part_prompt(canonical)
        if not part:
            raise HTTPException(400, f"unknown single-area part key: {raw_key}")
        key = str(part["key"])
        if key in seen:
            continue
        seen.add(key)
        resolved.append(
            {
                "key": key,
                "label": part["label"],
                "instruction": part["instruction"],
                "note": None,
            }
        )
    return resolved


def _row_to_model(row: Any) -> ToolRunResponse:
    run_id = int(row["id"])
    output_refs = json.loads(row["output_refs_json"] or "[]")
    for ref in output_refs:
        if isinstance(ref, dict) and ref.get("kind"):
            ref["url"] = f"/api/tool-runs/{run_id}/file?kind={ref['kind']}"
    input_meta = json.loads(row["input_json"] or "{}")
    if not isinstance(input_meta, dict):
        input_meta = {}
    audit_data = json.loads(row["audit_json"] or "{}")
    if not isinstance(audit_data, dict):
        audit_data = {}
    progress_data = audit_data.get("progress") if isinstance(audit_data.get("progress"), dict) else {}
    return ToolRunResponse(
        id=run_id,
        tool=str(row["tool_key"]),
        status=str(row["status"]),
        provider=row["provider"],
        model_name=row["model_name"],
        focus_targets=json.loads(row["focus_targets_json"] or "[]"),
        focus_regions=json.loads(row["focus_regions_json"] or "[]"),
        preset_keys=list(input_meta.get("preset_keys") or []),
        sticker_keys=list(input_meta.get("sticker_keys") or []),
        selections=list(input_meta.get("selections") or []),
        view_angle=input_meta.get("view_angle"),
        strength=input_meta.get("strength"),
        global_note=input_meta.get("global_note"),
        prompt_override=input_meta.get("prompt_override"),
        scene=input_meta.get("scene"),
        outfit=input_meta.get("outfit"),
        hairstyle=input_meta.get("hairstyle"),
        pose=input_meta.get("pose"),
        ai_model_mode=input_meta.get("ai_model_mode"),
        ai_model_params=dict(input_meta.get("ai_model_params") or {}),
        output_refs=output_refs,
        audit=audit_data,
        progress=progress_data,
        error_message=row["error_message"],
        watermarked=bool(row["watermarked"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def get_tool_run(run_id: int) -> ToolRunResponse:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM tool_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "tool run not found")
    return _row_to_model(row)


def list_tool_runs(limit: int = 20) -> list[ToolRunResponse]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM tool_runs ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
    return [_row_to_model(row) for row in rows]


HANDOFF_OUTPUT_KIND_PRIORITY: tuple[str, ...] = (
    "prevsim_after_raw",
    "generated_raw",
    "prevsim_after",
    "ai_after_simulation",
)
HANDOFF_ALLOWED_OUTPUT_KINDS: frozenset[str] = frozenset(
    {
        "generated_raw",
        "ai_after_simulation",
        "prevsim_after_raw",
        "prevsim_after",
        "prevsim_during_raw",
        "prevsim_during",
        "prevsim_before_raw",
        "prevsim_before",
    }
)


def resolve_tool_run_handoff_file(
    source_run_id: int,
    preferred_kind: str | None = None,
) -> tuple[bytes, str, dict[str, Any]]:
    """Resolve and validate a completed Step-1 tool run image for Step-2 handoff."""
    if source_run_id <= 0:
        raise HTTPException(400, "source_run_id must be a positive integer")
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM tool_runs WHERE id = ?", (source_run_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"source tool run {source_run_id} not found")
    status = str(row["status"])
    if status not in {"done", "done_with_issues"}:
        raise HTTPException(
            409,
            f"source tool run {source_run_id} is not completed (status={status!r})",
        )
    refs = json.loads(row["output_refs_json"] or "[]")
    by_kind: dict[str, dict[str, Any]] = {
        str(ref.get("kind")): ref
        for ref in refs
        if isinstance(ref, dict) and ref.get("kind") and ref.get("path")
    }
    requested_kind = str(preferred_kind or "").strip()
    chosen_kind: str | None = None
    if requested_kind:
        if requested_kind not in HANDOFF_ALLOWED_OUTPUT_KINDS:
            raise HTTPException(400, f"unsupported handoff output kind: {requested_kind}")
        if requested_kind not in by_kind:
            raise HTTPException(404, f"source tool run {source_run_id} has no output kind {requested_kind!r}")
        chosen_kind = requested_kind
    else:
        for candidate in HANDOFF_OUTPUT_KIND_PRIORITY:
            if candidate in by_kind:
                chosen_kind = candidate
                break
    if not chosen_kind:
        raise HTTPException(404, f"source tool run {source_run_id} has no handoff-eligible image output")
    selected = by_kind[chosen_kind]
    path = Path(str(selected["path"])).expanduser().resolve()
    allowed_roots = [
        TOOL_RUN_ROOT.expanduser().resolve(),
        Path(ai_generation_adapter.SIMULATION_ROOT).resolve(),
    ]
    if not any(path == root or root in path.parents for root in allowed_roots):
        raise HTTPException(403, "source output path is outside tool-run storage")
    if not path.is_file():
        raise HTTPException(404, "source output file missing")
    ext = path.suffix.lower()
    if ext not in scanner.IMAGE_EXTS:
        raise HTTPException(400, f"unsupported source output image type: {ext or 'unknown'}")
    raw = path.read_bytes()
    if not raw:
        raise HTTPException(400, "source output image is empty")
    if len(raw) > MAX_INPUT_BYTES:
        raise HTTPException(413, "source output image exceeds 25MB")

    focus_targets = [
        str(x).strip()
        for x in json.loads(row["focus_targets_json"] or "[]")
        if str(x).strip()
    ]
    input_meta = json.loads(row["input_json"] or "{}")
    if not isinstance(input_meta, dict):
        input_meta = {}
    source_subregion_keys: list[str] = []
    seen_subregions: set[str] = set()
    raw_sub_candidates: list[str] = [str(x) for x in (input_meta.get("subregion_keys") or [])]
    for sel in input_meta.get("selections") or []:
        if isinstance(sel, dict) and sel.get("key"):
            raw_sub_candidates.append(str(sel["key"]))
    for raw_sub in raw_sub_candidates:
        resolved_sub = prompt_library.resolve_subregion_key(raw_sub)
        if resolved_sub and resolved_sub not in seen_subregions:
            seen_subregions.add(resolved_sub)
            source_subregion_keys.append(resolved_sub)
    source_model_name = str(row["model_name"] or "").strip() or None
    lineage_meta: dict[str, Any] = {
        "source_run_id": int(row["id"]),
        "source_tool": str(row["tool_key"]),
        "source_kind": chosen_kind,
        "source_targets": focus_targets,
        "source_subregion_keys": source_subregion_keys,
        "source_model_name": source_model_name,
        "source_simulation_track": input_meta.get("simulation_track"),
    }
    return raw, ext, lineage_meta


def get_tool_run_file(run_id: int, kind: str | None = None) -> Path:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM tool_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "tool run not found")
    refs = json.loads(row["output_refs_json"] or "[]")
    selected = None
    for ref in refs:
        if isinstance(ref, dict) and (kind is None or ref.get("kind") == kind):
            selected = ref
            break
    if not selected or not selected.get("path"):
        raise HTTPException(404, "tool run output file not found")
    path = Path(str(selected["path"])).expanduser().resolve()
    allowed_roots = [TOOL_RUN_ROOT, Path(ai_generation_adapter.SIMULATION_ROOT).resolve()]
    if not any(path == root or root in path.parents for root in allowed_roots):
        raise HTTPException(403, "output path is outside tool-run storage")
    if not path.is_file():
        raise HTTPException(404, "output file missing")
    return path


_PREVSIM_IMPROVEMENT_MAP = {
    "mild": "轻度改善",
    "noticeable": "显著改善",
    "轻度改善": "轻度改善",
    "显著改善": "显著改善",
}
_PREVSIM_VALID_STAGES = ("before", "during", "after")
_PREVSIM_VALID_ROLES = {"identity", "before", "during", "after"}


def _resolve_second_life_options(payload: ToolRunRequest) -> dict[str, dict[str, Any] | None]:
    resolved: dict[str, dict[str, Any] | None] = {}
    for cat in ("scene", "outfit", "hairstyle", "pose"):
        raw = str(getattr(payload, cat, None) or "").strip()
        if not raw:
            resolved[cat] = None
            continue
        opt = prompt_library.get_second_life_option(cat, raw)
        if not opt:
            raise HTTPException(400, f"unknown second-life {cat} key: {raw}")
        resolved[cat] = opt
    return resolved


def _resolve_prevsim_stages(raw_stages: list[str]) -> list[str]:
    if not raw_stages:
        return list(_PREVSIM_VALID_STAGES)
    stages: list[str] = []
    seen: set[str] = set()
    for item in raw_stages:
        key = str(item or "").strip().lower()
        if key not in _PREVSIM_VALID_STAGES:
            raise HTTPException(400, f"unknown prevsim stage: {item}")
        if key not in seen:
            seen.add(key)
            stages.append(key)
    return stages


def _select_prevsim_stage_refs(
    tagged_refs: list[dict[str, Any]],
    stage: str,
) -> list[dict[str, Any]]:
    """Return stage-isolated reference images with explicit role tags.

    Hard rule: ``role == 'after'`` references are ONLY attached to the
    ``after`` (stable post-op) stage and never leaked to ``before`` or ``during``.
    """
    identity_refs = [r for r in tagged_refs if r["role"] == "identity"]
    before_refs = [r for r in tagged_refs if r["role"] == "before"]
    during_refs = [r for r in tagged_refs if r["role"] == "during"]
    after_refs = [r for r in tagged_refs if r["role"] == "after"]

    selected: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    def _add(items: list[dict[str, Any]], role_override: str | None = None) -> None:
        for item in items:
            path_key = str(item["path"])
            if path_key in seen_paths:
                continue
            seen_paths.add(path_key)
            entry = dict(item)
            if role_override:
                entry["role"] = role_override
            selected.append(entry)

    if stage == "before":
        _add(identity_refs)
        _add(before_refs)
    elif stage == "during":
        _add(identity_refs)
        if not identity_refs and before_refs:
            _add(before_refs[:1], role_override="identity")
        _add(during_refs)
    elif stage == "after":
        _add(identity_refs)
        if not identity_refs and before_refs:
            _add(before_refs[:1], role_override="identity")
        _add(after_refs)
    return selected


def _prevsim_stage_output_refs(stage: str, stage_result: dict[str, Any]) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    ref_by_kind = {
        str(ref.get("kind")): ref
        for ref in (stage_result.get("output_refs") or [])
        if isinstance(ref, dict) and ref.get("kind")
    }
    if "ai_after_simulation" in ref_by_kind:
        refs.append(
            {
                "kind": f"prevsim_{stage}",
                "stage": stage,
                "path": ref_by_kind["ai_after_simulation"]["path"],
                "watermarked": bool(ref_by_kind["ai_after_simulation"].get("watermarked")),
            }
        )
    if "generated_raw" in ref_by_kind:
        refs.append(
            {
                "kind": f"prevsim_{stage}_raw",
                "stage": stage,
                "path": ref_by_kind["generated_raw"]["path"],
                "watermarked": False,
            }
        )
    if "difference_heatmap" in ref_by_kind:
        refs.append(
            {
                "kind": f"prevsim_{stage}_heatmap",
                "stage": stage,
                "path": ref_by_kind["difference_heatmap"]["path"],
                "watermarked": False,
            }
        )
    return refs


def _execute_prevsim(
    *,
    run_id: int,
    run_dir: Path,
    plan: dict[str, Any],
    existing_stage_audits: dict[str, Any] | None = None,
    existing_output_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    stages: list[str] = list(plan["prevsim_stages"])
    provider = str(plan["provider"])
    model_name = plan.get("model_name")
    brand = str(plan.get("brand") or "meiji_ai")
    project = str(plan["prevsim_project"])
    improvement_level = str(plan["prevsim_improvement"])
    lock_face = bool(plan.get("prevsim_lock_face", True))
    subject_profile = dict(plan.get("prevsim_subject_profile") or {})
    tagged_refs: list[dict[str, Any]] = list(plan.get("tagged_refs") or [])
    focus_targets: list[str] = list(plan.get("focus_targets") or [])
    regions: list[dict[str, Any]] = list(plan.get("focus_regions") or [])
    global_note = plan.get("global_note")
    stage_prompt_map = {
        "before": plan.get("before_prompt"),
        "during": plan.get("during_prompt"),
        "after": plan.get("after_prompt"),
    }

    # Preserve already-succeeded stages during retry so completed stages are never billed twice.
    preserved_stages: set[str] = set()
    stage_audits: dict[str, Any] = {}
    preserved_refs_by_stage: dict[str, list[dict[str, Any]]] = {}
    if existing_stage_audits and existing_output_refs:
        refs_by_kind = {
            str(ref.get("kind")): dict(ref)
            for ref in existing_output_refs
            if isinstance(ref, dict) and ref.get("kind")
        }
        for stage in stages:
            prev_audit = existing_stage_audits.get(stage)
            main_ref = refs_by_kind.get(f"prevsim_{stage}")
            if (
                isinstance(prev_audit, dict)
                and not prev_audit.get("error")
                and main_ref
                and main_ref.get("path")
                and Path(str(main_ref["path"])).is_file()
            ):
                preserved_stages.add(stage)
                stage_audits[stage] = dict(prev_audit)
                stage_refs_saved = [main_ref]
                for extra_kind in (f"prevsim_{stage}_raw", f"prevsim_{stage}_heatmap"):
                    extra_ref = refs_by_kind.get(extra_kind)
                    if extra_ref and extra_ref.get("path") and Path(str(extra_ref["path"])).is_file():
                        stage_refs_saved.append(extra_ref)
                preserved_refs_by_stage[stage] = stage_refs_saved

    stages_to_run = [s for s in stages if s not in preserved_stages]
    stage_states: dict[str, str] = {
        s: ("done" if s in preserved_stages else "running")
        for s in stages
    }
    started_mono = time.monotonic()
    progress_lock = threading.Lock()
    _update_progress(
        run_id,
        _make_progress(
            phase="running",
            completed_stages=len(preserved_stages),
            total_stages=len(stages),
            stage_states=stage_states,
            elapsed_ms=0,
            message=f"parallel prevsim running ({len(stages_to_run)} stage(s))",
        ),
    )

    stage_results: dict[str, dict[str, Any]] = {}
    stage_errors: dict[str, dict[str, Any]] = {}

    def _run_one_stage(stage: str) -> tuple[str, dict[str, Any]]:
        stage_refs = _select_prevsim_stage_refs(tagged_refs, stage)
        stage_paths = [Path(r["path"]) for r in stage_refs]
        stage_roles = [{"role": r["role"], "path": str(r["path"])} for r in stage_refs]
        stage_prompt = prompt_library.build_prevsim_stage_prompt(
            stage=stage,
            project=project,
            improvement_level=improvement_level,
            stage_prompt=stage_prompt_map.get(stage),
            reference_roles=stage_roles,
            lock_face=lock_face,
            subject_profile=subject_profile,
            global_note=global_note,
        )
        stage_dir = run_dir / stage
        if provider == ai_generation_adapter.DIRECT_IMAGES_EDITS_PROVIDER and stage_paths:
            res = ai_generation_adapter.run_direct_images_edits_after_simulation(
                job_id=run_id,
                after_image_path=stage_paths[0],
                before_image_path=stage_paths[1] if len(stage_paths) > 1 else None,
                focus_targets=focus_targets,
                focus_regions=regions,
                model_name=model_name,
                note=global_note,
                style_reference_image_paths=stage_paths[2:] or None,
                brand=brand,
                output_dir=stage_dir,
                custom_prompt=stage_prompt,
            )
        else:
            res = ai_generation_adapter.run_direct_images_generations(
                job_id=run_id,
                prompt=stage_prompt,
                reference_image_paths=stage_paths,
                reference_roles=stage_roles,
                model_name=model_name,
                note=global_note,
                brand=brand,
                output_dir=stage_dir,
                focus_targets=focus_targets,
                focus_regions=regions,
                compute_diff_against=stage_paths[0] if stage_paths else None,
            )
        audit = dict(res.get("audit") or {})
        audit["stage"] = stage
        audit["input_refs"] = stage_roles
        res["audit"] = audit
        return stage, res

    if stages_to_run:
        worker_count = max(1, min(3, len(stages_to_run)))
        with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix=f"prevsim-{run_id}") as stage_pool:
            future_map = {stage_pool.submit(_run_one_stage, stage): stage for stage in stages_to_run}
            for fut in as_completed(future_map):
                stage = future_map[fut]
                try:
                    _, res = fut.result()
                    with progress_lock:
                        stage_results[stage] = res
                        stage_audits[stage] = dict(res["audit"])
                        stage_states[stage] = "done"
                        completed_cnt = sum(1 for st in stage_states.values() if st == "done")
                        _update_progress(
                            run_id,
                            _make_progress(
                                phase="running",
                                completed_stages=completed_cnt,
                                total_stages=len(stages),
                                stage_states=stage_states,
                                elapsed_ms=int((time.monotonic() - started_mono) * 1000),
                                message=f"stage {stage} done ({completed_cnt}/{len(stages)})",
                            ),
                        )
                except Exception as exc:  # noqa: BLE001 - isolate stage failure, preserve sibling stages
                    err_info: dict[str, Any] = {
                        "stage": stage,
                        "error": str(exc)[:1000],
                        "error_category": getattr(exc, "error_category", "stage_error"),
                        "attempts": getattr(exc, "attempts", []),
                        "duration_ms": getattr(exc, "duration_ms", 0),
                    }
                    with progress_lock:
                        stage_errors[stage] = err_info
                        stage_audits[stage] = err_info
                        stage_states[stage] = "failed"
                        completed_cnt = sum(1 for st in stage_states.values() if st == "done")
                        _update_progress(
                            run_id,
                            _make_progress(
                                phase="running",
                                completed_stages=completed_cnt,
                                total_stages=len(stages),
                                stage_states=stage_states,
                                elapsed_ms=int((time.monotonic() - started_mono) * 1000),
                                message=f"stage {stage} failed",
                            ),
                        )

    # Assemble outputs in canonical stage order.
    all_output_refs: list[dict[str, Any]] = []
    succeeded_stages: list[str] = []
    failed_stages: list[str] = []
    all_watermarked = True
    model_used: str | None = model_name
    total_attempts = 0
    fallback_used = False

    for stage in stages:
        if stage in stage_errors:
            failed_stages.append(stage)
            total_attempts += len(stage_errors[stage].get("attempts") or [])
            continue
        succeeded_stages.append(stage)
        st_audit = stage_audits.get(stage) or {}
        if st_audit.get("model_name"):
            model_used = str(st_audit["model_name"])
        total_attempts += int(st_audit.get("attempt_count") or len(st_audit.get("attempts") or []) or 1)
        if st_audit.get("fallback_used"):
            fallback_used = True
        if stage in stage_results:
            if not bool(stage_results[stage].get("watermarked")):
                all_watermarked = False
            all_output_refs.extend(_prevsim_stage_output_refs(stage, stage_results[stage]))
        elif stage in preserved_refs_by_stage:
            if not bool(st_audit.get("watermark_applied", True)):
                all_watermarked = False
            all_output_refs.extend(preserved_refs_by_stage[stage])

    primary_stage: str | None = None
    if "after" in succeeded_stages:
        primary_stage = "after"
    elif succeeded_stages:
        primary_stage = succeeded_stages[-1]

    if primary_stage is not None:
        if primary_stage in stage_results:
            primary_refs = {
                str(ref.get("kind")): ref
                for ref in (stage_results[primary_stage].get("output_refs") or [])
                if isinstance(ref, dict) and ref.get("kind")
            }
            for alias_kind in ("ai_after_simulation", "generated_raw", "difference_heatmap", "original_after"):
                if alias_kind in primary_refs:
                    all_output_refs.append(dict(primary_refs[alias_kind]))
        else:
            saved_by_kind = {ref["kind"]: ref for ref in preserved_refs_by_stage.get(primary_stage, [])}
            mapping = [
                (f"prevsim_{primary_stage}", "ai_after_simulation"),
                (f"prevsim_{primary_stage}_raw", "generated_raw"),
                (f"prevsim_{primary_stage}_heatmap", "difference_heatmap"),
            ]
            for src_kind, dst_kind in mapping:
                if src_kind in saved_by_kind:
                    copied = dict(saved_by_kind[src_kind])
                    copied["kind"] = dst_kind
                    copied.pop("stage", None)
                    all_output_refs.append(copied)

    total_duration_ms = int((time.monotonic() - started_mono) * 1000)
    if not failed_stages:
        final_status = "done"
        final_phase = "done"
        error_msg = None
    elif succeeded_stages:
        final_status = "done_with_issues"
        final_phase = "done_with_issues"
        error_msg = "; ".join(f"{s}: {stage_errors[s]['error']}" for s in failed_stages)[:4000]
    else:
        final_status = "failed"
        final_phase = "failed"
        error_msg = "; ".join(f"{s}: {stage_errors[s]['error']}" for s in failed_stages)[:4000]

    final_progress = _make_progress(
        phase=final_phase,
        completed_stages=len(succeeded_stages),
        total_stages=len(stages),
        stage_states=stage_states,
        elapsed_ms=total_duration_ms,
        message=(
            f"{len(succeeded_stages)}/{len(stages)} stages succeeded"
            + (f"; failed: {', '.join(failed_stages)}" if failed_stages else "")
        ),
    )

    combined_audit: dict[str, Any] = {
        "provider": provider,
        "model_name": model_used,
        "requested_model_name": model_name,
        "fallback_used": fallback_used,
        "attempt_count": total_attempts,
        "duration_ms": total_duration_ms,
        "tool": "prevsim",
        "project": project,
        "improvement_level": improvement_level,
        "lock_face": lock_face,
        "stage_isolation": True,
        "after_ref_restricted_to_after_stage": True,
        "parallel_stages": True,
        "stages_order": stages,
        "succeeded_stages": succeeded_stages,
        "failed_stages": failed_stages,
        "primary_stage": primary_stage,
        "prompt": stage_audits[primary_stage].get("prompt") if primary_stage else None,
        "stages": {s: stage_audits[s] for s in stages if s in stage_audits},
        "watermark_applied": bool(succeeded_stages) and all_watermarked,
        "progress": final_progress,
        "policy": {
            "artifact_mode": "ai_prevsim_simulation",
            "provider": provider,
            "candidate_only": True,
            "watermark_required": False,
            "mix_with_real_case": False,
            "can_publish_default": False,
            "promote_to_default": False,
        },
    }
    if failed_stages:
        combined_audit["error_category"] = stage_errors[failed_stages[0]].get("error_category", "stage_error")
    audit_path = run_dir / "audit.json"
    audit_path.write_text(json.dumps(combined_audit, ensure_ascii=False, indent=2), encoding="utf-8")
    all_output_refs.append({"kind": "audit", "path": str(audit_path), "watermarked": False})

    return {
        "status": final_status,
        "output_refs": all_output_refs,
        "audit": combined_audit,
        "watermarked": bool(succeeded_stages) and all_watermarked,
        "error_message": error_msg,
    }


def _execute_run_from_plan(
    run_id: int,
    run_dir: Path,
    plan: dict[str, Any],
    *,
    existing_audit: dict[str, Any] | None = None,
    existing_output_refs: list[dict[str, Any]] | None = None,
) -> None:
    tool_key = str(plan["tool"])
    provider = str(plan["provider"])
    model_name = plan.get("model_name")
    brand = str(plan.get("brand") or "fumei")
    focus_targets: list[str] = list(plan.get("focus_targets") or [])
    regions: list[dict[str, Any]] = list(plan.get("focus_regions") or [])
    input_refs: list[dict[str, Any]] = list(plan.get("input_refs") or [])
    after_path = Path(plan["after_path"]) if plan.get("after_path") else None
    before_path = Path(plan["before_path"]) if plan.get("before_path") else None
    mask_path = Path(plan["mask_path"]) if plan.get("mask_path") else None
    ref_paths = [Path(p) for p in (plan.get("ref_paths") or [])]
    ref_entries: list[dict[str, Any]] = list(plan.get("ref_entries") or [])
    global_note = plan.get("global_note")
    prompt_override = plan.get("prompt_override")
    resolved_selections: list[dict[str, Any]] = list(plan.get("resolved_selections") or [])
    stored_selections: list[dict[str, Any]] = list(plan.get("stored_selections") or [])
    resolved_stickers: list[dict[str, Any]] = list(plan.get("resolved_stickers") or [])
    sticker_keys: list[str] = list(plan.get("sticker_keys") or [])
    preset_keys: list[str] = list(plan.get("preset_keys") or [])
    effective_view_angle = plan.get("effective_view_angle")
    effective_strength = plan.get("effective_strength")
    started_mono = time.monotonic()

    try:
        if tool_key == "free-image":
            gen_paths: list[Path] = []
            gen_roles: list[dict[str, Any]] = []
            if after_path is not None:
                gen_paths.append(after_path)
                gen_roles.append({"role": "reference_primary", "path": str(after_path)})
            for path, entry in zip(ref_paths, ref_entries):
                gen_paths.append(path)
                gen_roles.append(entry)
            prompt = prompt_library.build_free_image_prompt(
                user_prompt=str(plan.get("free_user_prompt") or "按参考五官贴纸生成自然真实人像"),
                real_skin_mode=bool(plan.get("real_skin_mode")),
                reference_roles=gen_roles,
                stickers=resolved_stickers,
            )
            result = ai_generation_adapter.run_direct_images_generations(
                job_id=run_id,
                prompt=prompt,
                reference_image_paths=gen_paths,
                reference_roles=gen_roles,
                model_name=model_name,
                note=global_note,
                brand=brand,
                output_dir=run_dir,
                focus_targets=focus_targets,
                focus_regions=regions,
            )
        elif tool_key == "second-life":
            gen_paths = []
            gen_roles = []
            # Defense-in-depth: never let a stale after_path preempt a Step-1 handoff ref as image 1.
            if after_path is not None and not (plan.get("handoff_lineage") and ref_paths):
                gen_paths.append(after_path)
                gen_roles.append({"role": "identity", "path": str(after_path)})
            for path, entry in zip(ref_paths, ref_entries):
                role_label = entry["role"] if entry["role"] != "reference_1" else "identity"
                gen_paths.append(path)
                gen_roles.append({"role": role_label, "path": str(path)})
            second_life_opts = plan.get("second_life_opts") or {}
            prompt = prompt_library.build_second_life_prompt(
                scene=second_life_opts.get("scene"),
                outfit=second_life_opts.get("outfit"),
                hairstyle=second_life_opts.get("hairstyle"),
                pose=second_life_opts.get("pose"),
                style_mode=plan.get("style_mode"),
                angle=plan.get("angle"),
                shot=plan.get("shot"),
                bystanders=plan.get("bystanders"),
                stickers=resolved_stickers,
                global_note=global_note,
                prompt_override=prompt_override,
                handoff_lineage=plan.get("handoff_lineage"),
            )
            result = ai_generation_adapter.run_direct_images_generations(
                job_id=run_id,
                prompt=prompt,
                reference_image_paths=gen_paths,
                reference_roles=gen_roles,
                model_name=model_name,
                note=global_note,
                brand=brand,
                output_dir=run_dir,
                focus_targets=focus_targets,
                focus_regions=regions,
            )
        elif tool_key == "prevsim":
            prior_stages = (
                existing_audit.get("stages")
                if isinstance(existing_audit, dict) and isinstance(existing_audit.get("stages"), dict)
                else None
            )
            result = _execute_prevsim(
                run_id=run_id,
                run_dir=run_dir,
                plan=plan,
                existing_stage_audits=prior_stages,
                existing_output_refs=existing_output_refs,
            )
        elif tool_key == "ai-model":
            ai_model_mode = str(plan.get("ai_model_mode") or "generate_model")
            ai_model_params = dict(plan.get("ai_model_params") or {})
            gen_paths = []
            gen_roles = []
            if after_path is not None:
                default_after_role = "person_a" if ai_model_mode == "group_photo" else "identity"
                gen_paths.append(after_path)
                gen_roles.append({"role": default_after_role, "path": str(after_path)})
            for path, entry in zip(ref_paths, ref_entries):
                pos_idx = len(gen_paths)
                raw_role = str(entry.get("role") or "").strip()
                if not raw_role or raw_role.startswith("reference_"):
                    if ai_model_mode == "group_photo":
                        role_label = ("person_a", "person_b", "background")[min(pos_idx, 2)]
                    elif ai_model_mode == "generate_model":
                        role_label = "style_reference"
                    else:
                        role_label = "identity" if pos_idx == 0 else "style_reference"
                else:
                    role_label = raw_role
                gen_paths.append(path)
                gen_roles.append({"role": role_label, "path": str(path)})
            prompt = prompt_library.build_ai_model_prompt(
                mode=ai_model_mode,
                params=ai_model_params,
                reference_roles=gen_roles,
                stickers=resolved_stickers,
                global_note=global_note,
                prompt_override=prompt_override,
            )
            result = ai_generation_adapter.run_direct_images_generations(
                job_id=run_id,
                prompt=prompt,
                reference_image_paths=gen_paths,
                reference_roles=gen_roles,
                model_name=model_name,
                note=global_note,
                brand=brand,
                output_dir=run_dir,
                focus_targets=focus_targets,
                focus_regions=regions,
            )
        else:
            custom_prompt: str | None = None
            effective_track = str(plan.get("simulation_track") or "preop_simulation")
            subregion_keys_plan: list[str] = list(plan.get("subregion_keys") or [])
            mask_coverage_pct = _mask_coverage_pct(mask_path)
            if tool_key == "single-area-adjustment":
                custom_prompt = prompt_library.build_single_area_prompt(
                    resolved_selections=resolved_selections,
                    view=plan["view_info"],
                    strength=plan["strength_info"],
                    focus_regions=regions,
                    stickers=resolved_stickers,
                    mask_coverage_pct=mask_coverage_pct,
                    global_note=global_note,
                    prompt_override=prompt_override,
                    simulation_track=effective_track,
                )
            elif prompt_override:
                custom_prompt = "\n\n".join(
                    [
                        prompt_library.build_tool_system_prompt(),
                        "--- 自定义总提示词 ---",
                        str(prompt_override),
                        "输出要求：只返回一张最终结果图，效果自然、细、稳。",
                    ]
                )
            assert after_path is not None
            effective_mask_path = mask_path
            mask_skipped_reason: str | None = None
            if (
                tool_key == "single-area-adjustment"
                and mask_path is not None
                and not bool(plan.get("mask_is_explicit"))
                and provider == ai_generation_adapter.DIRECT_IMAGES_EDITS_PROVIDER
            ):
                resolved_model = str(
                    model_name
                    or ai_generation_adapter.direct_images_edits_status().get("model")
                    or ""
                ).lower()
                if "gemini" in resolved_model:
                    # Empirically verified on Tuzi Gemini /images/edits: attaching a
                    # synthetic rectangle mask suppresses geometric contour sculpting
                    # (e.g. jawline retraction), whereas coordinate-guided prompt edits
                    # without the multipart mask sculpt cleanly while preserving identity.
                    effective_mask_path = None
                    mask_skipped_reason = "gemini_contour_edit"
            result = ai_generation_adapter.run_after_simulation(
                provider=provider,
                job_id=run_id,
                after_image_path=after_path,
                before_image_path=before_path,
                focus_targets=focus_targets,
                focus_regions=regions,
                model_name=model_name,
                note=global_note,
                style_reference_image_paths=ref_paths or None,
                brand=brand,
                mask_path=effective_mask_path,
                output_dir=run_dir,
                custom_prompt=custom_prompt,
                simulation_track=effective_track,
                subregion_keys=subregion_keys_plan or ([item["key"] for item in resolved_selections] or None),
                strength=effective_strength,
                attach_before_to_model=(tool_key != "single-area-adjustment"),
            )
            if isinstance(result.get("audit"), dict):
                if mask_coverage_pct is not None:
                    result["audit"]["mask_coverage_pct"] = mask_coverage_pct
                result["audit"]["mask_attached"] = effective_mask_path is not None
                if mask_skipped_reason:
                    result["audit"]["mask_skipped_reason"] = mask_skipped_reason
                result["audit"]["simulation_track"] = effective_track
                if subregion_keys_plan:
                    result["audit"]["subregion_keys"] = subregion_keys_plan

        audit = dict(result.get("audit") or {})
        audit.setdefault("input_refs", input_refs)
        audit["tool"] = tool_key
        if resolved_selections:
            audit["selections"] = stored_selections
        if effective_view_angle:
            audit["view_angle"] = effective_view_angle
        if effective_strength:
            audit["strength"] = effective_strength
        if sticker_keys:
            audit["sticker_keys"] = sticker_keys
        if preset_keys:
            audit["preset_keys"] = preset_keys
        if tool_key == "free-image":
            audit["real_skin_mode"] = bool(plan.get("real_skin_mode"))
        if tool_key == "second-life":
            second_life_opts = plan.get("second_life_opts") or {}
            audit["second_life_options"] = {
                k: v["key"] for k, v in second_life_opts.items() if isinstance(v, dict) and v.get("key")
            }
        if tool_key == "ai-model":
            audit["ai_model_mode"] = plan.get("ai_model_mode")
            audit["ai_model_params"] = dict(plan.get("ai_model_params") or {})
        handoff_lineage = plan.get("handoff_lineage")
        if handoff_lineage:
            audit["handoff_lineage"] = dict(handoff_lineage)
            policy = dict(audit.get("policy") or {})
            policy["derived_from_simulation_run_id"] = handoff_lineage["source_run_id"]
            policy["consultation_stage"] = (
                "step2_lifestyle_preview" if tool_key == "second-life" else "step2_derived_preview"
            )
            policy["can_publish_default"] = False
            policy["mix_with_real_case"] = False
            audit["policy"] = policy
        final_status = str(result.get("status") or "failed")
        if "progress" not in audit:
            audit["progress"] = _make_progress(
                phase=final_status,
                completed_stages=1 if final_status in {"done", "done_with_issues"} else 0,
                total_stages=1,
                stage_states={"main": final_status},
                elapsed_ms=int(audit.get("duration_ms") or (time.monotonic() - started_mono) * 1000),
                message=final_status,
            )
        _update_run(
            run_id,
            status=final_status,
            output_refs=list(result.get("output_refs") or []),
            audit=audit,
            error_message=result.get("error_message"),
            watermarked=bool(result.get("watermarked")),
            focus_targets=focus_targets,
            focus_regions=regions,
            model_name=audit.get("model_name") if isinstance(audit, dict) else None,
        )
    except Exception as exc:  # noqa: BLE001 - record provider failure as a terminal run
        error = str(exc)[:4000]
        elapsed_ms = int(getattr(exc, "duration_ms", 0) or (time.monotonic() - started_mono) * 1000)
        attempts = getattr(exc, "attempts", [])
        error_category = getattr(exc, "error_category", "execution_error")
        audit = {
            "provider": provider,
            "model_name": model_name,
            "focus_targets": focus_targets,
            "focus_regions": regions,
            "input_refs": input_refs,
            "error": error,
            "error_category": error_category,
            "attempts": attempts,
            "attempt_count": len(attempts),
            "duration_ms": elapsed_ms,
            "tool": tool_key,
            "progress": _make_progress(
                phase="failed",
                completed_stages=0,
                total_stages=len(plan.get("prevsim_stages") or []) or 1,
                stage_states={},
                elapsed_ms=elapsed_ms,
                message=error_category,
            ),
        }
        if plan.get("handoff_lineage"):
            audit["handoff_lineage"] = dict(plan["handoff_lineage"])
        _update_run(
            run_id,
            status="failed",
            output_refs=[],
            audit=audit,
            error_message=error,
            watermarked=False,
            focus_targets=focus_targets,
            focus_regions=regions,
        )


def _run_queued_job(
    run_id: int,
    run_dir: Path,
    plan: dict[str, Any],
    *,
    existing_audit: dict[str, Any] | None = None,
    existing_output_refs: list[dict[str, Any]] | None = None,
) -> None:
    stages = list(plan.get("prevsim_stages") or [])
    running_progress = _make_progress(
        phase="running",
        completed_stages=0,
        total_stages=len(stages) or 1,
        stage_states={s: "running" for s in stages} if stages else {"main": "running"},
        elapsed_ms=0,
        message="running",
    )
    if not _claim_queued_run(run_id, running_progress):
        return
    try:
        _execute_run_from_plan(
            run_id,
            run_dir,
            plan,
            existing_audit=existing_audit,
            existing_output_refs=existing_output_refs,
        )
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE_FUTURES.pop(run_id, None)


def _submit_async_run(
    run_id: int,
    run_dir: Path,
    plan: dict[str, Any],
    *,
    existing_audit: dict[str, Any] | None = None,
    existing_output_refs: list[dict[str, Any]] | None = None,
) -> None:
    with _ACTIVE_LOCK:
        _CANCELLED_RUNS.discard(run_id)
        future = _TOOL_RUN_POOL.submit(
            _run_queued_job,
            run_id,
            run_dir,
            plan,
            existing_audit=existing_audit,
            existing_output_refs=existing_output_refs,
        )
        _ACTIVE_FUTURES[run_id] = future


def create_tool_run(payload: ToolRunRequest, *, async_mode: bool = False) -> ToolRunResponse:
    tool = get_tool(payload.tool)
    if not tool:
        raise HTTPException(404, f"unknown tool: {payload.tool}")
    if not payload.ai_generation_authorized:
        raise HTTPException(400, "ai_generation_authorized must be true")
    provider = (payload.provider or str(tool["provider"])).strip()
    if provider not in tool["allowed_providers"]:
        raise HTTPException(400, f"provider {provider!r} is not allowed for {payload.tool}")
    # Support dual-track preop-only input when after_image is absent and before_image is supplied.
    requested_track = str(payload.simulation_track or "auto").strip().lower()
    preop_only_edit = (
        bool(tool.get("requires_after_image", True))
        and payload.after_image is None
        and payload.before_image is not None
        and requested_track in {"auto", "preop_simulation"}
    )
    if bool(tool.get("requires_after_image", True)) and payload.after_image is None and not preop_only_edit:
        raise HTTPException(400, f"{payload.tool} requires after_image")
    if preop_only_edit:
        effective_simulation_track = "preop_simulation"
    elif requested_track in {"postop_refine", "preop_simulation"}:
        effective_simulation_track = requested_track
    elif payload.tool == "single-area-adjustment":
        effective_simulation_track = "postop_refine" if (payload.after_image is not None and payload.before_image is not None) else "preop_simulation"
    else:
        effective_simulation_track = "postop_refine"

    resolved_subregion_keys: list[str] = []
    for raw_sub in _normalize_str_list(payload.subregion_keys):
        canonical_sub = prompt_library.resolve_subregion_key(raw_sub)
        if not canonical_sub:
            raise HTTPException(400, f"unknown subregion key: {raw_sub}")
        if canonical_sub not in resolved_subregion_keys:
            resolved_subregion_keys.append(canonical_sub)
    if bool(tool["requires_regions"]) and not payload.focus_regions and not payload.mask_image:
        raise HTTPException(400, f"{payload.tool} requires focus_regions or mask_image")
    if payload.mask_image is not None and not bool(tool["supports_mask"]):
        raise HTTPException(400, f"{payload.tool} does not accept mask_image")

    preset_keys = _normalize_str_list(payload.preset_keys)
    sticker_keys = _normalize_str_list(payload.sticker_keys)
    resolved_stickers = _resolve_stickers(sticker_keys)
    global_note = str(payload.global_note or payload.note or "").strip() or None
    prompt_override = str(payload.prompt_override or "").strip() or None
    free_user_prompt = str(payload.prompt or payload.prompt_override or payload.global_note or payload.note or "").strip()

    resolved_selections: list[dict[str, Any]] = []
    view_info: dict[str, Any] | None = None
    strength_info: dict[str, Any] | None = None
    effective_view_angle = str(payload.view_angle or "").strip() or None
    effective_strength = str(payload.strength or "").strip() or None
    second_life_opts: dict[str, dict[str, Any] | None] = {}
    prevsim_stages: list[str] = []
    prevsim_project = ""
    prevsim_improvement = ""
    ai_model_mode: str | None = None
    ai_model_params: dict[str, Any] = {}

    has_tool_run_handoff = any(ref.kind == "tool_run" for ref in payload.reference_images)
    ignore_stale_main_inputs = payload.tool == "second-life" and has_tool_run_handoff
    ignored_stale_after = ignore_stale_main_inputs and payload.after_image is not None

    if payload.tool == "single-area-adjustment":
        resolved_selections = _resolve_single_area_selections(payload)
        if not resolved_selections and not payload.focus_regions and not payload.mask_image and not prompt_override:
            raise HTTPException(
                400,
                "single-area-adjustment requires selections, focus_regions, mask_image, or prompt_override",
            )
        effective_view_angle = effective_view_angle or "front"
        view_info = prompt_library.get_view_prompt(effective_view_angle)
        if not view_info:
            raise HTTPException(400, f"unknown view_angle: {effective_view_angle}")
        effective_strength = effective_strength or "light"
        strength_info = prompt_library.get_strength_prompt(effective_strength)
        if not strength_info:
            raise HTTPException(400, f"unknown strength: {effective_strength}")
    elif payload.tool == "free-image":
        if not free_user_prompt and not resolved_stickers:
            raise HTTPException(400, "free-image requires prompt or sticker_keys")
        total_refs = len(payload.reference_images) + (1 if payload.after_image is not None else 0)
        if total_refs > 3:
            raise HTTPException(400, "free-image accepts at most 3 reference images")
    elif payload.tool == "second-life":
        total_refs = (
            len(payload.reference_images)
            if ignore_stale_main_inputs
            else len(payload.reference_images) + (1 if payload.after_image is not None else 0)
        )
        if total_refs == 0:
            raise HTTPException(400, "second-life requires reference_images or after_image")
        if total_refs > 3:
            raise HTTPException(400, "second-life accepts at most 3 reference images")
        second_life_opts = _resolve_second_life_options(payload)
        if not any(second_life_opts.values()) and not prompt_override and not global_note:
            raise HTTPException(
                400,
                "second-life requires at least one of scene, outfit, hairstyle, pose, or prompt_override",
            )
    elif payload.tool == "prevsim":
        prevsim_stages = _resolve_prevsim_stages(payload.stages)
        raw_imp = str(payload.improvement_level or "mild").strip()
        if raw_imp not in _PREVSIM_IMPROVEMENT_MAP:
            raise HTTPException(400, f"unknown prevsim improvement_level: {raw_imp}")
        prevsim_improvement = _PREVSIM_IMPROVEMENT_MAP[raw_imp]
        for idx, ref_img in enumerate(payload.reference_images, start=1):
            role = str(ref_img.role or "identity").strip().lower()
            if role not in _PREVSIM_VALID_ROLES:
                raise HTTPException(400, f"reference_images[{idx}]: invalid prevsim role {role!r}")
        has_any_image = (
            payload.after_image is not None
            or payload.before_image is not None
            or bool(payload.reference_images)
        )
        if provider == ai_generation_adapter.DIRECT_IMAGES_EDITS_PROVIDER and not has_any_image:
            raise HTTPException(400, "prevsim with direct_images_edits requires at least one image")
    elif payload.tool == "ai-model":
        ai_model_mode = (payload.ai_model_mode or "generate_model").strip()
        if ai_model_mode not in prompt_library.AI_MODEL_MODE_KEYS:
            raise HTTPException(400, f"unknown ai-model mode: {ai_model_mode}")
        ai_model_params = dict(payload.ai_model_params or {})
        total_refs = len(payload.reference_images) + (1 if payload.after_image is not None else 0)
        if total_refs > 3:
            raise HTTPException(400, "ai-model accepts at most 3 reference images")
        if ai_model_mode == "group_photo" and total_refs < 2:
            raise HTTPException(
                400,
                "ai-model group_photo requires at least 2 reference images (Person A & Person B)",
            )
        if (
            ai_model_mode in {"lifestyle_scene", "ugly_sim", "beauty_sim", "recovery_sim", "clinic_photo"}
            and total_refs < 1
        ):
            raise HTTPException(400, f"ai-model {ai_model_mode} requires at least 1 reference image")
    else:
        resolved_selections = [
            {"key": str(item.key or "").strip(), "note": str(item.note or "").strip() or None}
            for item in payload.selections
            if str(item.key or "").strip()
        ]

    after_raw: bytes | None = None
    after_ext = ""
    if payload.after_image is not None and not ignore_stale_main_inputs:
        after_raw, after_ext = _decode_upload(payload.after_image, "after_image")
    before_raw: bytes | None = None
    before_ext = ""
    if payload.before_image is not None and not ignore_stale_main_inputs:
        before_raw, before_ext = _decode_upload(payload.before_image, "before_image")
    if preop_only_edit and before_raw is not None:
        # Use before_image as the primary image to simulate expected outcome from,
        # without duplicating it as a separate pose-reference attachment.
        after_raw, after_ext = before_raw, before_ext
        before_raw, before_ext = None, ""
    mask_raw: bytes | None = None
    mask_ext = ""
    if payload.mask_image is not None:
        mask_raw, mask_ext = _decode_upload(payload.mask_image, "mask_image")

    decoded_refs: list[tuple[bytes, str, str | None]] = []
    ref_source_meta: list[dict[str, Any]] = []
    handoff_lineage: dict[str, Any] | None = None
    for idx, ref_img in enumerate(payload.reference_images, start=1):
        role_val = str(ref_img.role or "").strip() or None
        if ref_img.kind == "tool_run":
            if ref_img.source_run_id is None:
                raise HTTPException(
                    400,
                    f"reference_images[{idx}]: source_run_id is required for kind='tool_run'",
                )
            ref_raw, ref_ext, lineage = resolve_tool_run_handoff_file(
                int(ref_img.source_run_id),
                ref_img.source_kind,
            )
            if handoff_lineage is None:
                handoff_lineage = {
                    **lineage,
                    "step": 2,
                    "mode": "lifestyle_preview" if payload.tool == "second-life" else "derived_preview",
                }
            decoded_refs.append((ref_raw, ref_ext, role_val))
            ref_source_meta.append(
                {
                    "kind": "tool_run",
                    "source_run_id": lineage["source_run_id"],
                    "source_kind": lineage["source_kind"],
                }
            )
        else:
            ref_raw, ref_ext = _decode_upload(ref_img, f"reference_images[{idx}]")
            decoded_refs.append((ref_raw, ref_ext, role_val))
            ref_source_meta.append({"kind": ref_img.kind})

    if ignored_stale_after and handoff_lineage is not None:
        handoff_lineage["ignored_stale_after_image"] = True

    effective_model_name = str(payload.model_name or "").strip() or None

    regions = _normalize_focus_regions(payload.focus_regions)
    focus_targets = [str(x).strip() for x in payload.focus_targets if str(x).strip()]
    if not focus_targets and resolved_selections:
        focus_targets = [str(item.get("label") or item.get("key")) for item in resolved_selections]
    if not focus_targets and second_life_opts:
        focus_targets = [opt["label"] for opt in second_life_opts.values() if opt]
    if not focus_targets and payload.tool == "prevsim" and str(payload.project or "").strip():
        focus_targets = [str(payload.project).strip()]
    if not focus_targets:
        focus_targets = list(tool["default_focus_targets"])

    if payload.tool == "prevsim":
        prevsim_project = str(payload.project or "").strip() or (
            "、".join(focus_targets) if focus_targets else "医美综合沟通"
        )

    stored_selections = [
        {
            "key": item["key"],
            **({"label": item["label"]} if item.get("label") else {}),
            **({"note": item["note"]} if item.get("note") else {}),
        }
        for item in resolved_selections
    ]
    input_summary = {
        "after": {"suffix": after_ext, "bytes": len(after_raw)} if after_raw is not None else None,
        "before": {"suffix": before_ext, "bytes": len(before_raw)} if before_raw is not None else None,
        "mask": {"suffix": mask_ext, "bytes": len(mask_raw)} if mask_raw is not None else None,
        "reference_images": [
            {
                "index": idx,
                "suffix": ext,
                "bytes": len(raw),
                "role": role,
                **(ref_source_meta[idx - 1] if idx - 1 < len(ref_source_meta) else {}),
            }
            for idx, (raw, ext, role) in enumerate(decoded_refs, start=1)
        ],
        "handoff_lineage": handoff_lineage,
        "preset_keys": preset_keys,
        "sticker_keys": sticker_keys,
        "subregion_keys": resolved_subregion_keys,
        "simulation_track": effective_simulation_track,
        "selections": stored_selections,
        "view_angle": effective_view_angle,
        "strength": effective_strength,
        "global_note": global_note,
        "prompt_override": prompt_override,
        "scene": str(payload.scene or "").strip() or None,
        "outfit": str(payload.outfit or "").strip() or None,
        "hairstyle": str(payload.hairstyle or "").strip() or None,
        "pose": str(payload.pose or "").strip() or None,
        "real_skin_mode": bool(payload.real_skin_mode),
        "stages": prevsim_stages if payload.tool == "prevsim" else [],
        "project": prevsim_project if payload.tool == "prevsim" else None,
        "improvement_level": prevsim_improvement if payload.tool == "prevsim" else None,
        "ai_model_mode": ai_model_mode if payload.tool == "ai-model" else None,
        "ai_model_params": ai_model_params if payload.tool == "ai-model" else {},
    }
    initial_status = "queued" if async_mode else "running"
    initial_stage_states = (
        {s: initial_status for s in prevsim_stages}
        if prevsim_stages
        else {"main": initial_status}
    )
    initial_audit: dict[str, Any] = {
        "tool": payload.tool,
        "provider": provider,
        "model_name": effective_model_name,
        "progress": _make_progress(
            phase=initial_status,
            completed_stages=0,
            total_stages=len(prevsim_stages) or 1,
            stage_states=initial_stage_states,
            elapsed_ms=0,
            message="queued for background execution" if async_mode else "running",
        ),
    }
    if handoff_lineage:
        initial_audit["handoff_lineage"] = dict(handoff_lineage)
    run_id = _insert_run(
        payload,
        provider,
        input_summary,
        focus_targets,
        regions,
        model_name=effective_model_name,
        initial_status=initial_status,
        initial_audit=initial_audit,
    )
    run_dir = TOOL_RUN_ROOT / str(run_id)
    input_dir = run_dir / "input"
    input_dir.mkdir(parents=True, exist_ok=True)

    after_path: Path | None = None
    if after_raw is not None:
        after_path = input_dir / f"after{after_ext}"
        after_path.write_bytes(after_raw)
    before_path: Path | None = None
    if before_raw is not None:
        before_path = input_dir / f"before{before_ext}"
        before_path.write_bytes(before_raw)
    mask_path: Path | None = None
    if mask_raw is not None:
        mask_path = input_dir / f"mask{mask_ext}"
        mask_path.write_bytes(mask_raw)
    elif bool(tool["supports_mask"]) and regions and after_raw is not None:
        mask_path = input_dir / "mask.png"
        _make_mask_from_regions(after_raw, regions, mask_path)

    ref_paths: list[Path] = []
    ref_entries: list[dict[str, Any]] = []
    for idx, (ref_raw, ref_ext, role) in enumerate(decoded_refs, start=1):
        ref_path = input_dir / f"ref-{idx}{ref_ext}"
        ref_path.write_bytes(ref_raw)
        ref_paths.append(ref_path)
        ref_entries.append({"role": role or f"reference_{idx}", "path": str(ref_path)})

    input_refs: list[dict[str, Any]] = []
    if after_path is not None:
        input_refs.append({"role": "after", "path": str(after_path)})
    if before_path is not None:
        input_refs.append({"role": "before", "path": str(before_path)})
    if mask_path is not None:
        input_refs.append({"role": "mask", "path": str(mask_path)})
    input_refs.extend(ref_entries)

    tagged_refs: list[dict[str, Any]] = []
    if payload.tool == "prevsim":
        for path, (_, _, raw_role) in zip(ref_paths, decoded_refs):
            role = (raw_role or "identity").strip().lower()
            tagged_refs.append({"role": role, "path": str(path)})
        if before_path is not None:
            tagged_refs.append({"role": "before", "path": str(before_path)})
        if after_path is not None:
            has_other_subject = before_path is not None or any(
                r["role"] in {"identity", "before"} for r in tagged_refs
            )
            tagged_refs.append(
                {"role": "after" if has_other_subject else "identity", "path": str(after_path)}
            )

    plan: dict[str, Any] = {
        "tool": payload.tool,
        "provider": provider,
        "model_name": effective_model_name,
        "brand": str(tool.get("brand") or "fumei"),
        "focus_targets": focus_targets,
        "focus_regions": regions,
        "input_refs": input_refs,
        "after_path": str(after_path) if after_path else None,
        "before_path": str(before_path) if before_path else None,
        "mask_path": str(mask_path) if mask_path else None,
        "mask_is_explicit": mask_raw is not None,
        "ref_paths": [str(p) for p in ref_paths],
        "ref_entries": ref_entries,
        "global_note": global_note,
        "prompt_override": prompt_override,
        "free_user_prompt": free_user_prompt,
        "real_skin_mode": bool(payload.real_skin_mode),
        "resolved_selections": resolved_selections,
        "stored_selections": stored_selections,
        "view_info": view_info,
        "strength_info": strength_info,
        "effective_view_angle": effective_view_angle,
        "effective_strength": effective_strength,
        "resolved_stickers": resolved_stickers,
        "sticker_keys": sticker_keys,
        "preset_keys": preset_keys,
        "subregion_keys": resolved_subregion_keys,
        "simulation_track": effective_simulation_track,
        "second_life_opts": second_life_opts,
        "style_mode": payload.style_mode,
        "angle": payload.angle,
        "shot": payload.shot,
        "bystanders": payload.bystanders,
        "prevsim_stages": prevsim_stages,
        "prevsim_project": prevsim_project,
        "prevsim_improvement": prevsim_improvement,
        "prevsim_lock_face": payload.lock_face,
        "prevsim_subject_profile": dict(payload.subject_profile or {}),
        "before_prompt": payload.before_prompt,
        "during_prompt": payload.during_prompt,
        "after_prompt": payload.after_prompt,
        "tagged_refs": tagged_refs,
        "ai_model_mode": ai_model_mode,
        "ai_model_params": ai_model_params,
        "handoff_lineage": handoff_lineage,
    }
    (run_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    if async_mode:
        _submit_async_run(run_id, run_dir, plan)
        return get_tool_run(run_id)

    _execute_run_from_plan(run_id, run_dir, plan)
    return get_tool_run(run_id)


def cancel_tool_run(run_id: int) -> ToolRunResponse:
    """Cancel a queued tool run atomically. Returns 409 if already running or terminal."""
    now = _now_iso()
    with db.connect() as conn:
        row = conn.execute("SELECT status, audit_json FROM tool_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            raise HTTPException(404, "tool run not found")
        if str(row["status"]) != "queued":
            raise HTTPException(409, f"cannot cancel tool run in status {row['status']!r}")
        audit = json.loads(row["audit_json"] or "{}")
        if not isinstance(audit, dict):
            audit = {}
        prev_progress = audit.get("progress") if isinstance(audit.get("progress"), dict) else {}
        audit["progress"] = _make_progress(
            phase="cancelled",
            completed_stages=int(prev_progress.get("completed_stages") or 0),
            total_stages=int(prev_progress.get("total_stages") or 1),
            stage_states={k: "cancelled" for k in (prev_progress.get("stage_states") or {})},
            elapsed_ms=int(prev_progress.get("elapsed_ms") or 0),
            message="cancelled by user",
        )
        cur = conn.execute(
            """
            UPDATE tool_runs
            SET status = 'cancelled', error_message = 'cancelled by user',
                audit_json = ?, updated_at = ?
            WHERE id = ? AND status = 'queued'
            """,
            (json.dumps(audit, ensure_ascii=False), now, run_id),
        )
        if cur.rowcount == 0:
            latest = conn.execute("SELECT status FROM tool_runs WHERE id = ?", (run_id,)).fetchone()
            raise HTTPException(409, f"cannot cancel tool run in status {(latest['status'] if latest else 'unknown')!r}")
    with _ACTIVE_LOCK:
        _CANCELLED_RUNS.add(run_id)
        fut = _ACTIVE_FUTURES.get(run_id)
        if fut is not None:
            fut.cancel()
    return get_tool_run(run_id)


def delete_tool_run(run_id: int) -> dict[str, Any]:
    """Delete a non-active tool run record and remove its on-disk run directory."""
    with _ACTIVE_LOCK:
        with db.connect() as conn:
            row = conn.execute("SELECT status FROM tool_runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                raise HTTPException(404, "tool run not found")
            status = str(row["status"])
            fut = _ACTIVE_FUTURES.get(run_id)
            if status in {"queued", "running"} or (fut is not None and not fut.done()):
                raise HTTPException(
                    409,
                    f"cannot delete tool run in status {status!r}; cancel or wait for completion first",
                )
            cur = conn.execute(
                "DELETE FROM tool_runs WHERE id = ? AND status NOT IN ('queued', 'running')",
                (run_id,),
            )
            if cur.rowcount == 0:
                raise HTTPException(409, "tool run is active and cannot be deleted")
        _CANCELLED_RUNS.discard(run_id)
        _ACTIVE_FUTURES.pop(run_id, None)

    root = TOOL_RUN_ROOT.expanduser().resolve()
    run_dir = (root / str(run_id)).resolve()
    if root in run_dir.parents and run_dir.exists():
        shutil.rmtree(run_dir, ignore_errors=True)
    return {"deleted": True, "id": run_id}


def retry_tool_run(run_id: int, *, async_mode: bool = False) -> ToolRunResponse:
    """Retry a failed/cancelled/partial tool run from its persisted plan on disk.

    For ``prevsim``, already-succeeded stages are preserved and only failed/missing
    stages are re-executed.
    """
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM tool_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "tool run not found")
    status = str(row["status"])
    if status not in {"failed", "cancelled", "done_with_issues"}:
        raise HTTPException(409, f"cannot retry tool run in status {status!r}")
    run_dir = TOOL_RUN_ROOT / str(run_id)
    plan_path = run_dir / "plan.json"
    if not plan_path.is_file():
        raise HTTPException(400, "tool run execution plan not found on disk; cannot retry")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    existing_audit = json.loads(row["audit_json"] or "{}")
    existing_output_refs = json.loads(row["output_refs_json"] or "[]")

    next_status = "queued" if async_mode else "running"
    stages = list(plan.get("prevsim_stages") or [])
    next_audit = dict(existing_audit) if isinstance(existing_audit, dict) else {}
    next_audit["progress"] = _make_progress(
        phase=next_status,
        completed_stages=len(next_audit.get("succeeded_stages") or []) if stages else 0,
        total_stages=len(stages) or 1,
        stage_states={s: next_status for s in stages} if stages else {"main": next_status},
        elapsed_ms=0,
        message="retry queued" if async_mode else "retrying",
    )
    now = _now_iso()
    with db.connect() as conn:
        conn.execute(
            """
            UPDATE tool_runs
            SET status = ?, error_message = NULL, audit_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (next_status, json.dumps(next_audit, ensure_ascii=False), now, run_id),
        )

    if async_mode:
        _submit_async_run(
            run_id,
            run_dir,
            plan,
            existing_audit=existing_audit,
            existing_output_refs=existing_output_refs,
        )
        return get_tool_run(run_id)

    _execute_run_from_plan(
        run_id,
        run_dir,
        plan,
        existing_audit=existing_audit,
        existing_output_refs=existing_output_refs,
    )
    return get_tool_run(run_id)


def recover_interrupted_tool_runs() -> int:
    """Mark leftover queued/running runs from a prior crash as failed (never auto-bill)."""
    now = _now_iso()
    recovered = 0
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, audit_json FROM tool_runs WHERE status IN ('queued', 'running')"
        ).fetchall()
        for row in rows:
            run_id = int(row["id"])
            audit = json.loads(row["audit_json"] or "{}")
            if not isinstance(audit, dict):
                audit = {}
            audit["error_category"] = "interrupted_by_restart"
            audit["progress"] = _make_progress(
                phase="failed",
                completed_stages=int((audit.get("progress") or {}).get("completed_stages") or 0),
                total_stages=int((audit.get("progress") or {}).get("total_stages") or 1),
                stage_states=(audit.get("progress") or {}).get("stage_states") or {},
                elapsed_ms=int((audit.get("progress") or {}).get("elapsed_ms") or 0),
                message="interrupted by server restart",
            )
            conn.execute(
                """
                UPDATE tool_runs
                SET status = 'failed',
                    error_message = 'interrupted by server restart',
                    audit_json = ?,
                    updated_at = ?
                WHERE id = ? AND status IN ('queued', 'running')
                """,
                (json.dumps(audit, ensure_ascii=False), now, run_id),
            )
            recovered += 1
    return recovered


def list_upstream_image_models(*, force_refresh: bool = False) -> dict[str, Any]:
    return ai_generation_adapter.list_direct_upstream_models(force_refresh=force_refresh)


def tool_catalog() -> dict[str, Any]:
    return {
        "tools": list_tools(),
        "providers": {
            "direct_images_edits": ai_generation_adapter.direct_images_edits_status(),
            "direct_images_generations": ai_generation_adapter.direct_images_generations_status(),
        },
    }


def tool_presets(tool: str | None = None) -> dict[str, Any]:
    try:
        return prompt_library.list_presets(tool)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
