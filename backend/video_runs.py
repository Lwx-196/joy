"""Isolated runner for asynchronous video-generation tasks (/api/video-runs).

Deliberately separate from image ``tool_runs`` so video schemas, long-polling
recovery, and MP4 storage never pollute the image simulation pipeline.
"""
from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import os
import shutil
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import parse

from fastapi import HTTPException

from . import db, flow_browser_adapter, tool_runs, video_generation_adapter
from .models import (
    VideoAttachRequest,
    VideoFlowSecondaryEditRequest,
    VideoReferenceAssetInput,
    VideoRunRequest,
    VideoRunResponse,
    VideoWebHandoffUpdateRequest,
)

MAX_VIDEO_REF_IMAGE_BYTES = 25 * 1024 * 1024
MAX_MOTION_VIDEO_BYTES = 80 * 1024 * 1024
ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".webm"}
_IMAGE_MIME_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
_VIDEO_MIME_EXT = {
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
}

VIDEO_RUN_ROOT = Path(
    os.environ.get(
        "CASE_WORKBENCH_VIDEO_RUN_ROOT",
        str(Path(__file__).resolve().parent.parent / "case-workbench-ai" / "video-runs"),
    )
).expanduser().resolve()

_VIDEO_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="video-run")
_ACTIVE_FUTURES: dict[int, Future[Any]] = {}
_CANCELLED_RUNS: set[int] = set()
_LOCK = threading.Lock()

MICRO_MOTION_PRESETS: tuple[dict[str, str], ...] = (
    {
        "key": "gentle_smile",
        "label": "自然微笑",
        "prompt": "保持同一人物与背景光线，轻微抬眸看向镜头，嘴角自然展开浅笑，呼吸起伏柔和。",
    },
    {
        "key": "slow_turn",
        "label": "缓慢转头",
        "prompt": "从正面缓慢转向约 30 度侧颜再轻缓回正，清晰展示鼻背与下颌缘自然立体过渡。",
    },
    {
        "key": "eye_blink",
        "label": "轻眨凝视",
        "prompt": "自然轻眨眼两次，眼神保持柔和放松，面部肌肉与皮肤纹理自然连贯。",
    },
    {
        "key": "soft_push_in",
        "label": "柔焦缓推",
        "prompt": "镜头匀速轻微向前推进，人物保持平静自然微笑与稳定姿态，景深过渡细腻。",
    },
    {
        "key": "three_quarter_pan",
        "label": "45° 弧形运镜",
        "prompt": "摄影机沿人物正面至 45 度微弧线平稳移动，光线连续自然，轮廓真实无变形。",
    },
    {
        "key": "breathing_loop",
        "label": "短循环呼吸感",
        "prompt": "动作适合短视频循环，开始和结尾都保持稳定姿态，仅带细腻呼吸感与发丝微动。",
    },
)

MICRO_MOTION_BY_KEY = {p["key"]: p for p in MICRO_MOTION_PRESETS}

SECONDARY_EDIT_PRESETS: tuple[dict[str, str], ...] = (
    {
        "key": "softer_lighting",
        "label": "光线更柔和",
        "prompt": "光线更柔和自然，高光过渡更细腻，避免额头和鼻背出现过强反光。",
    },
    {
        "key": "subtler_smile",
        "label": "微笑更克制",
        "prompt": "微笑幅度更克制自然，嘴角轻微上扬即可，眼周保持放松无挤压变形。",
    },
    {
        "key": "slow_push_in",
        "label": "镜头缓推",
        "prompt": "镜头匀速轻微向前推近，景深过渡自然柔和，人物重心与画幅稳定。",
    },
    {
        "key": "slower_turn",
        "label": "转头更慢",
        "prompt": "转头动作放慢且更连贯，避免快速晃动和五官运动模糊。",
    },
)

ALLOWED_WEB_HANDOFF_HOSTS = frozenset({"flow.google.com", "aistudio.google.com"})

GOOGLE_FLOW_WORKFLOW_STEPS: tuple[str, ...] = (
    "打开 Google Flow → 选择 Animate Image / Omni 1.2 Flash",
    "上传参考图并粘贴提示词，按页面提示确认 credits 生成首版",
    "点开视频详情页 → Download media → 选择 720p Original size（或 1080p Upscaled）下载归档 v1",
    "如需精修：粘贴保存 /edit/ 链接，在底部输入框执行二次修改后下载 v2 覆盖归档",
)

VIDEO_TOOLS: dict[str, dict[str, Any]] = {
    "text-image-to-video": {
        "key": "text-image-to-video",
        "name": "文+图生视频",
        "description": "输入提示词（可选 1–2 张参考图），生成自然真实的医美沟通短视频。",
        "provider": video_generation_adapter.DIRECT_TUZI_VIDEOS_PROVIDER,
        "requires_reference_image": False,
        "requires_motion_video": False,
        "max_reference_images": 2,
        "default_prompt": "看向镜头，自然微笑，然后缓慢转头",
        "supports_motion_presets": False,
    },
    "motion-mimic": {
        "key": "motion-mimic",
        "name": "动作模仿视频",
        "description": "严格锁定上传人像身份，仅复刻参考视频的人体动作与运动节奏。",
        "provider": video_generation_adapter.DIRECT_TUZI_VIDEOS_PROVIDER,
        "requires_reference_image": True,
        "requires_motion_video": True,
        "max_reference_images": 1,
        "default_prompt": "",
        "supports_motion_presets": False,
    },
    "micro-motion": {
        "key": "micro-motion",
        "name": "微动态人像",
        "description": "上传静态人像，选用克制微动态预设（微笑/慢转头/微弧运镜）生成展示短片。",
        "provider": video_generation_adapter.DIRECT_TUZI_VIDEOS_PROVIDER,
        "requires_reference_image": True,
        "requires_motion_video": False,
        "max_reference_images": 1,
        "default_prompt": "看向镜头，自然微笑，然后缓慢转头",
        "supports_motion_presets": True,
    },
}

_MOTION_MIMIC_RULE = (
    "只复刻参考视频中的人体动作和运动节奏。人物身份、脸、发型、服装、场景、构图和光线全部严格以输入图片为准，不得从视频复制人物或背景。"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate_https_url(raw_url: str, field: str) -> str:
    cleaned = str(raw_url or "").strip()
    parsed = parse.urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise HTTPException(400, f"{field}: only public https:// URLs are allowed")
    host = parsed.hostname.lower()
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        raise HTTPException(400, f"{field}: local/private URLs are not allowed")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            raise HTTPException(400, f"{field}: private IP URLs are not allowed")
    except ValueError:
        pass
    return cleaned


def _validate_web_handoff_url(raw_url: str | None) -> str | None:
    cleaned = str(raw_url or "").strip()
    if not cleaned:
        return None
    parsed = parse.urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or host not in ALLOWED_WEB_HANDOFF_HOSTS:
        raise HTTPException(
            400,
            "external_url: only https://flow.google.com/ or https://aistudio.google.com/ URLs are allowed",
        )
    return cleaned


def build_secondary_edit_prompt(handoff_lineage: dict[str, Any] | None = None) -> str:
    """Return the anatomy-lock guardrail text for secondary edits in Google Flow."""
    targets = [
        str(x).strip()
        for x in ((handoff_lineage or {}).get("source_targets") or [])
        if str(x).strip()
    ]
    if targets:
        return (
            f"严格保持同一人物身份以及已模拟的目标部位（{'、'.join(targets)}）轮廓与原视频一致，"
            "不漂移不回弹，保留真实皮肤纹理，无文字水印。"
        )
    return "严格保持同一人物身份、五官比例与轮廓与原视频一致，不漂移不回弹，保留真实皮肤纹理，无文字水印。"


def _decode_data_url(
    raw_data_url: str,
    upload_name: str | None,
    *,
    allowed_exts: set[str],
    mime_ext_map: dict[str, str],
    max_bytes: int,
    field: str,
) -> tuple[bytes, str]:
    header = ""
    payload = raw_data_url
    if raw_data_url.startswith("data:") and "," in raw_data_url:
        header, payload = raw_data_url.split(",", 1)
    mime = header[5:].split(";", 1)[0].lower() if header.startswith("data:") else ""
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(400, f"{field}: data_url is not valid base64") from exc
    if not raw:
        raise HTTPException(400, f"{field}: uploaded file is empty")
    if len(raw) > max_bytes:
        raise HTTPException(413, f"{field}: file exceeds {max_bytes // (1024 * 1024)}MB limit")
    ext = Path(upload_name or "").suffix.lower()
    if ext not in allowed_exts:
        ext = mime_ext_map.get(mime, "")
    if ext not in allowed_exts:
        raise HTTPException(400, f"{field}: unsupported file type ({ext or mime or 'unknown'})")
    return raw, ext


def build_video_prompt(
    *,
    tool_key: str,
    prompt: str | None = None,
    negative_prompt: str | None = None,
    motion_preset: str | None = None,
    global_note: str | None = None,
    handoff_lineage: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Assemble final video prompt and negative prompt with strict identity & motion rules."""
    lines: list[str] = []
    if tool_key == "motion-mimic":
        lines.append(_MOTION_MIMIC_RULE)
        if prompt and prompt.strip():
            lines.append(f"动作与镜头补充：{prompt.strip()}")
    elif tool_key == "micro-motion":
        preset = MICRO_MOTION_BY_KEY.get(str(motion_preset or "").strip())
        if preset:
            lines.append(preset["prompt"])
        if prompt and prompt.strip():
            lines.append(prompt.strip())
        if not lines:
            lines.append(str(VIDEO_TOOLS[tool_key]["default_prompt"]))
        lines.append("严格保持同一人物身份、五官比例、真实皮肤纹理、服装和背景光影稳定。")
    else:
        body = str(prompt or "").strip() or str(VIDEO_TOOLS[tool_key]["default_prompt"])
        lines.append(body)
        lines.append("真实自然生活视频质感，光线连贯稳定，人物五官与皮肤纹理真实，不新增多余人物。")

    if global_note and global_note.strip():
        lines.append(f"补充约束：{global_note.strip()}")
    if handoff_lineage:
        targets = [
            str(x).strip()
            for x in (handoff_lineage.get("source_targets") or [])
            if str(x).strip()
        ]
        targets_desc = f"（目标部位：{'、'.join(targets)}）" if targets else ""
        lines.append(
            f"步骤 2 微动态预览锁定：图 1 为步骤 1 控变量解剖模拟效果基线图{targets_desc}，"
            "动态过程中严格锁定人物身份与已模拟部位轮廓稳定，不得在微笑或转头时发生五官回弹或漂移。"
        )
    lines.append("医美沟通 AI 模拟视频，不添加文字、水印、Logo 或夸张特效。")

    eff_neg = str(negative_prompt or "").strip() or video_generation_adapter.DEFAULT_VIDEO_NEGATIVE_PROMPT
    return "\n".join(lines), eff_neg


def _row_to_model(row: Any) -> VideoRunResponse:
    run_id = int(row["id"])
    output_refs = json.loads(row["output_refs_json"] or "[]")
    audit_data = json.loads(row["audit_json"] or "{}")
    if not isinstance(audit_data, dict):
        audit_data = {}
    video_revision = audit_data.get("video_revision")
    for ref in output_refs:
        if isinstance(ref, dict) and ref.get("kind"):
            kind = str(ref["kind"])
            if kind == "video" and video_revision:
                ref["url"] = f"/api/video-runs/{run_id}/file?kind=video&v={int(video_revision)}"
            else:
                ref["url"] = f"/api/video-runs/{run_id}/file?kind={kind}"
    progress = audit_data.get("progress") if isinstance(audit_data.get("progress"), dict) else {}
    return VideoRunResponse(
        id=run_id,
        tool=str(row["tool_key"]),
        status=str(row["status"]),
        provider=row["provider"],
        model_name=row["model_name"],
        upstream_task_id=row["upstream_task_id"],
        prompt=str(row["prompt"] or ""),
        negative_prompt=row["negative_prompt"],
        duration_sec=row["duration_sec"],
        aspect_ratio=row["aspect_ratio"],
        resolution=row["resolution"],
        output_refs=output_refs,
        audit=audit_data,
        progress=progress,
        error_message=row["error_message"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _update_video_row(
    run_id: int,
    *,
    status: str | None = None,
    upstream_task_id: str | None = None,
    output_refs: list[dict[str, Any]] | None = None,
    audit: dict[str, Any] | None = None,
    error_message: str | None = None,
    clear_error: bool = False,
) -> None:
    now = _now_iso()
    fields: list[str] = ["updated_at = ?"]
    values: list[Any] = [now]
    if status is not None:
        fields.append("status = ?")
        values.append(status)
    if upstream_task_id is not None:
        fields.append("upstream_task_id = ?")
        values.append(upstream_task_id)
    if output_refs is not None:
        fields.append("output_refs_json = ?")
        values.append(json.dumps(output_refs, ensure_ascii=False))
    if audit is not None:
        fields.append("audit_json = ?")
        values.append(json.dumps(audit, ensure_ascii=False))
    if clear_error:
        fields.append("error_message = NULL")
    elif error_message is not None:
        fields.append("error_message = ?")
        values.append(error_message[:4000])
    values.append(run_id)
    with db.connect() as conn:
        conn.execute(f"UPDATE video_runs SET {', '.join(fields)} WHERE id = ?", values)


def _update_video_progress(run_id: int, *, status: str, pct: int, message: str) -> None:
    now = _now_iso()
    with db.connect() as conn:
        row = conn.execute("SELECT audit_json FROM video_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return
        audit = json.loads(row["audit_json"] or "{}")
        if not isinstance(audit, dict):
            audit = {}
        audit["progress"] = {"phase": status, "pct": pct, "message": message, "updated_at": now}
        conn.execute(
            "UPDATE video_runs SET status = ?, audit_json = ?, updated_at = ? WHERE id = ? AND status != 'cancelled'",
            (status, json.dumps(audit, ensure_ascii=False), now, run_id),
        )


def _execute_video_job(run_id: int, run_dir: Path, plan: dict[str, Any]) -> None:
    with _LOCK:
        if run_id in _CANCELLED_RUNS:
            return
    _update_video_progress(run_id, status="running", pct=5, message="submitting video task")
    try:
        def _on_submitted(task_id: str, initial_status: str) -> None:
            _update_video_row(run_id, status=initial_status, upstream_task_id=task_id)
            _update_video_progress(run_id, status=initial_status, pct=12, message=f"submitted ({task_id})")

        def _on_progress(norm_status: str, pct: int, raw_status: str) -> None:
            if norm_status in {"queued", "running"}:
                _update_video_progress(run_id, status=norm_status, pct=pct, message=raw_status)

        def _is_cancelled() -> bool:
            with _LOCK:
                return run_id in _CANCELLED_RUNS

        res = video_generation_adapter.run_direct_video_generation(
            run_id=run_id,
            output_dir=run_dir,
            prompt=plan["prompt"],
            negative_prompt=plan["negative_prompt"],
            model_name=plan["model_name"],
            duration_sec=plan["duration_sec"],
            aspect_ratio=plan["aspect_ratio"],
            resolution=plan["resolution"],
            reference_image_paths=[Path(p) for p in plan.get("ref_image_paths", [])],
            reference_image_urls=plan.get("ref_image_urls", []),
            motion_video_path=Path(plan["motion_video_path"]) if plan.get("motion_video_path") else None,
            motion_video_url=plan.get("motion_video_url"),
            on_submitted=_on_submitted,
            on_progress=_on_progress,
            is_cancelled=_is_cancelled,
        )
        audit = dict(res.get("audit") or {})
        handoff_lineage = plan.get("handoff_lineage")
        if handoff_lineage:
            audit["handoff_lineage"] = dict(handoff_lineage)
            policy = dict(audit.get("policy") or {})
            policy["derived_from_simulation_run_id"] = handoff_lineage["source_run_id"]
            policy["consultation_stage"] = "step2_motion_preview"
            policy["can_publish_default"] = False
            policy["mix_with_real_case"] = False
            audit["policy"] = policy
        audit["progress"] = {
            "phase": res["status"],
            "pct": 100 if res["status"] == "done" else 0,
            "message": res["status"],
            "updated_at": _now_iso(),
        }
        _update_video_row(
            run_id,
            status=res["status"],
            upstream_task_id=res.get("upstream_task_id"),
            output_refs=list(res.get("output_refs") or []),
            audit=audit,
            error_message=res.get("error_message"),
            clear_error=res.get("error_message") is None,
        )
    except Exception as exc:  # noqa: BLE001
        now = _now_iso()
        with db.connect() as conn:
            row = conn.execute("SELECT audit_json FROM video_runs WHERE id = ?", (run_id,)).fetchone()
            audit = json.loads(row["audit_json"] or "{}") if row else {}
            if not isinstance(audit, dict):
                audit = {}
        if plan.get("handoff_lineage"):
            audit["handoff_lineage"] = dict(plan["handoff_lineage"])
        audit["error"] = str(exc)[:2000]
        audit["progress"] = {"phase": "failed", "pct": 0, "message": "error", "updated_at": now}
        _update_video_row(
            run_id,
            status="failed",
            audit=audit,
            error_message=str(exc)[:2000],
        )
    finally:
        with _LOCK:
            _ACTIVE_FUTURES.pop(run_id, None)


def video_catalog() -> dict[str, Any]:
    flow_auto_status = flow_browser_adapter.flow_browser_status()
    default_provider = (
        video_generation_adapter.GOOGLE_FLOW_AUTO_PROVIDER
        if flow_auto_status.get("ready")
        else video_generation_adapter.GOOGLE_FLOW_WEB_PROVIDER
    )
    return {
        "default_provider": default_provider,
        "tools": [dict(v) for v in VIDEO_TOOLS.values()],
        "presets": {
            "micro_motion": [dict(p) for p in MICRO_MOTION_PRESETS],
            "secondary_edit_presets": [dict(p) for p in SECONDARY_EDIT_PRESETS],
            "default_negative_prompt": video_generation_adapter.DEFAULT_VIDEO_NEGATIVE_PROMPT,
            "durations": [5, 8, 10],
            "aspect_ratios": ["9:16", "16:9", "1:1"],
            "resolutions": ["720p", "1080p"],
        },
        "providers": {
            video_generation_adapter.GOOGLE_FLOW_AUTO_PROVIDER: flow_auto_status,
            video_generation_adapter.GOOGLE_FLOW_WEB_PROVIDER: video_generation_adapter.google_flow_web_status(),
            video_generation_adapter.GOOGLE_AI_STUDIO_WEB_PROVIDER: video_generation_adapter.google_ai_studio_web_status(),
            video_generation_adapter.DIRECT_TUZI_VIDEOS_PROVIDER: video_generation_adapter.direct_videos_status(),
        },
    }


def _save_asset(
    asset: VideoReferenceAssetInput,
    dest_dir: Path,
    stem: str,
    *,
    allowed_exts: set[str],
    mime_ext_map: dict[str, str],
    max_bytes: int,
    field: str,
    allow_tool_run: bool = False,
    preresolved: tuple[bytes, str, dict[str, Any]] | None = None,
) -> tuple[Path | None, str | None, dict[str, Any]]:
    if asset.kind == "tool_run":
        if not allow_tool_run:
            raise HTTPException(
                400,
                f"{field}: kind='tool_run' is only supported for portrait reference_images",
            )
        if preresolved is not None:
            raw, ext, lineage = preresolved
        else:
            if asset.source_run_id is None:
                raise HTTPException(400, f"{field}: source_run_id is required for kind='tool_run'")
            raw, ext, lineage = tool_runs.resolve_tool_run_handoff_file(
                int(asset.source_run_id),
                asset.source_kind,
            )
        if ext not in allowed_exts:
            raise HTTPException(400, f"{field}: unsupported handoff image type ({ext or 'unknown'})")
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / f"{stem}{ext}"
        target.write_bytes(raw)
        return (
            target,
            None,
            {
                "kind": "tool_run",
                "source_run_id": lineage["source_run_id"],
                "source_kind": lineage["source_kind"],
                "bytes": len(raw),
                "role": asset.role,
                "handoff_lineage": lineage,
            },
        )
    if asset.kind == "url":
        if not asset.url:
            raise HTTPException(400, f"{field}: url is required for kind='url'")
        valid_url = _validate_https_url(asset.url, field)
        return None, valid_url, {"kind": "url", "url": valid_url, "role": asset.role}
    if not asset.data_url:
        raise HTTPException(400, f"{field}: data_url is required for kind='upload'")
    raw, ext = _decode_data_url(
        asset.data_url,
        asset.upload_name,
        allowed_exts=allowed_exts,
        mime_ext_map=mime_ext_map,
        max_bytes=max_bytes,
        field=field,
    )
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"{stem}{ext}"
    target.write_bytes(raw)
    return target, None, {"kind": "upload", "filename": asset.upload_name or target.name, "bytes": len(raw), "role": asset.role}


def create_video_run(payload: VideoRunRequest, *, async_mode: bool = True) -> VideoRunResponse:
    tool = VIDEO_TOOLS.get(str(payload.tool or "").strip())
    if not tool:
        raise HTTPException(404, f"unknown video tool: {payload.tool}")
    if not payload.ai_generation_authorized:
        raise HTTPException(400, "ai_generation_authorized must be true")
    max_refs = int(tool["max_reference_images"])
    if len(payload.reference_images) > max_refs:
        raise HTTPException(400, f"{payload.tool} accepts at most {max_refs} reference image(s)")
    if bool(tool["requires_reference_image"]) and not payload.reference_images:
        raise HTTPException(400, f"{payload.tool} requires at least 1 reference image")
    if bool(tool["requires_motion_video"]) and payload.motion_video is None:
        raise HTTPException(400, f"{payload.tool} requires motion_video")
    if payload.motion_preset and payload.motion_preset not in MICRO_MOTION_BY_KEY:
        raise HTTPException(400, f"unknown micro-motion preset: {payload.motion_preset}")
    if payload.motion_video is not None and payload.motion_video.kind == "tool_run":
        raise HTTPException(400, "motion_video: kind='tool_run' is only supported for portrait reference_images")

    preresolved_tool_runs: dict[int, tuple[bytes, str, dict[str, Any]]] = {}
    handoff_lineage: dict[str, Any] | None = None
    for idx, asset in enumerate(payload.reference_images, start=1):
        if asset.kind == "tool_run":
            if asset.source_run_id is None:
                raise HTTPException(
                    400,
                    f"reference_images[{idx}]: source_run_id is required for kind='tool_run'",
                )
            raw, ext, lineage = tool_runs.resolve_tool_run_handoff_file(
                int(asset.source_run_id),
                asset.source_kind,
            )
            if ext not in ALLOWED_IMAGE_EXTS:
                raise HTTPException(
                    400,
                    f"reference_images[{idx}]: unsupported handoff image type ({ext or 'unknown'})",
                )
            preresolved_tool_runs[idx] = (raw, ext, lineage)
            if handoff_lineage is None:
                handoff_lineage = {
                    **lineage,
                    "step": 2,
                    "mode": "motion_preview",
                }

    assembled_prompt, negative_prompt = build_video_prompt(
        tool_key=payload.tool,
        prompt=payload.prompt,
        negative_prompt=payload.negative_prompt,
        motion_preset=payload.motion_preset,
        global_note=payload.global_note,
        handoff_lineage=handoff_lineage,
    )
    requested_provider = str(payload.provider or "").strip()
    requested_model = str(payload.model_name or "").strip()
    if requested_provider == video_generation_adapter.GOOGLE_FLOW_AUTO_PROVIDER or (
        not requested_provider and requested_model == video_generation_adapter.GOOGLE_FLOW_AUTO_MODEL
    ):
        provider = video_generation_adapter.GOOGLE_FLOW_AUTO_PROVIDER
    elif requested_provider == video_generation_adapter.GOOGLE_FLOW_WEB_PROVIDER or (
        not requested_provider and requested_model == video_generation_adapter.GOOGLE_FLOW_WEB_MODEL
    ):
        provider = video_generation_adapter.GOOGLE_FLOW_WEB_PROVIDER
    elif requested_provider == video_generation_adapter.GOOGLE_AI_STUDIO_WEB_PROVIDER or (
        not requested_provider and requested_model == video_generation_adapter.GOOGLE_AI_STUDIO_WEB_MODEL
    ):
        provider = video_generation_adapter.GOOGLE_AI_STUDIO_WEB_PROVIDER
    elif requested_provider in {"", video_generation_adapter.DIRECT_TUZI_VIDEOS_PROVIDER}:
        provider = video_generation_adapter.DIRECT_TUZI_VIDEOS_PROVIDER
    else:
        raise HTTPException(400, f"unsupported video provider: {requested_provider}")

    is_flow_auto = provider == video_generation_adapter.GOOGLE_FLOW_AUTO_PROVIDER
    is_flow_web = provider == video_generation_adapter.GOOGLE_FLOW_WEB_PROVIDER
    is_web_handoff = provider in video_generation_adapter.WEB_HANDOFF_PROVIDERS
    if is_flow_auto:
        if payload.tool == "motion-mimic":
            raise HTTPException(
                400,
                "motion-mimic 需要动作参考视频，暂不支持 Google Flow 自动执行，请切换兔子 API",
            )
        if not flow_browser_adapter.flow_browser_status().get("ready"):
            raise HTTPException(
                400,
                "未找到本机 ego-browser 可执行文件，请改用 Google Flow 手动任务包或安装 ego-browser",
            )

    if is_web_handoff:
        default_web_model = (
            video_generation_adapter.GOOGLE_FLOW_WEB_MODEL
            if is_flow_web
            else video_generation_adapter.GOOGLE_AI_STUDIO_WEB_MODEL
        )
        model_name = requested_model or default_web_model
        initial_status = "awaiting_upload"
        ready_msg = (
            "ready for Google Flow web generation"
            if is_flow_web
            else "ready for Google AI Studio web generation"
        )
    elif is_flow_auto:
        model_name = requested_model or video_generation_adapter.GOOGLE_FLOW_AUTO_MODEL
        initial_status = "queued" if async_mode else "running"
        ready_msg = "queued for Google Flow browser automation"
    else:
        model_name = (
            requested_model
            or str(video_generation_adapter.direct_videos_status().get("model") or video_generation_adapter.DEFAULT_VIDEO_MODEL)
        )
        initial_status = "queued" if async_mode else "running"
        ready_msg = "queued"

    now = _now_iso()
    initial_audit: dict[str, Any] = {
        "tool": payload.tool,
        "provider": provider,
        "model_name": model_name,
        "motion_preset": payload.motion_preset,
        "progress": {
            "phase": initial_status,
            "pct": 50 if is_web_handoff else 0,
            "message": ready_msg,
            "updated_at": now,
        },
    }
    if handoff_lineage:
        initial_audit["handoff_lineage"] = dict(handoff_lineage)
        initial_audit["policy"] = {
            "derived_from_simulation_run_id": handoff_lineage["source_run_id"],
            "consultation_stage": "step2_motion_preview",
            "can_publish_default": False,
            "mix_with_real_case": False,
        }
    with db.connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO video_runs
              (tool_key, status, provider, model_name, upstream_task_id, prompt, negative_prompt,
               duration_sec, aspect_ratio, resolution, input_json, output_refs_json, audit_json,
               error_message, created_at, updated_at)
            VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, '{}', '[]', ?, NULL, ?, ?)
            """,
            (
                payload.tool,
                initial_status,
                provider,
                model_name,
                assembled_prompt,
                negative_prompt,
                payload.duration_sec,
                payload.aspect_ratio,
                payload.resolution,
                json.dumps(initial_audit, ensure_ascii=False),
                now,
                now,
            ),
        )
        run_id = int(cur.lastrowid)

    run_dir = VIDEO_RUN_ROOT / str(run_id)
    input_dir = run_dir / "input"
    ref_image_paths: list[str] = []
    ref_image_urls: list[str] = []
    input_meta_refs: list[dict[str, Any]] = []
    for idx, asset in enumerate(payload.reference_images, start=1):
        p, u, meta = _save_asset(
            asset,
            input_dir,
            f"ref-{idx}",
            allowed_exts=ALLOWED_IMAGE_EXTS,
            mime_ext_map=_IMAGE_MIME_EXT,
            max_bytes=MAX_VIDEO_REF_IMAGE_BYTES,
            field=f"reference_images[{idx}]",
            allow_tool_run=True,
            preresolved=preresolved_tool_runs.get(idx),
        )
        if p is not None:
            ref_image_paths.append(str(p))
        if u is not None:
            ref_image_urls.append(u)
        input_meta_refs.append(meta)

    motion_video_path: str | None = None
    motion_video_url: str | None = None
    motion_video_meta: dict[str, Any] | None = None
    if payload.motion_video is not None:
        p, u, meta = _save_asset(
            payload.motion_video,
            input_dir,
            "motion",
            allowed_exts=ALLOWED_VIDEO_EXTS,
            mime_ext_map=_VIDEO_MIME_EXT,
            max_bytes=MAX_MOTION_VIDEO_BYTES,
            field="motion_video",
        )
        if p is not None:
            motion_video_path = str(p)
        if u is not None:
            motion_video_url = u
        motion_video_meta = meta

    input_summary = {
        "reference_images": input_meta_refs,
        "motion_video": motion_video_meta,
        "motion_preset": payload.motion_preset,
        "global_note": payload.global_note,
        "handoff_lineage": handoff_lineage,
    }
    with db.connect() as conn:
        conn.execute(
            "UPDATE video_runs SET input_json = ? WHERE id = ?",
            (json.dumps(input_summary, ensure_ascii=False), run_id),
        )

    plan = {
        "tool": payload.tool,
        "prompt": assembled_prompt,
        "negative_prompt": negative_prompt,
        "model_name": model_name,
        "duration_sec": payload.duration_sec,
        "aspect_ratio": payload.aspect_ratio,
        "resolution": payload.resolution,
        "ref_image_paths": ref_image_paths,
        "ref_image_urls": ref_image_urls,
        "motion_video_path": motion_video_path,
        "motion_video_url": motion_video_url,
        "handoff_lineage": handoff_lineage,
    }
    if is_web_handoff or is_flow_auto:
        run_dir.mkdir(parents=True, exist_ok=True)
        audit_data = dict(initial_audit)
        is_any_flow = provider in video_generation_adapter.FLOW_PROVIDERS
        launch_url = (
            video_generation_adapter.GOOGLE_FLOW_WEB_URL
            if is_any_flow
            else video_generation_adapter.GOOGLE_AI_STUDIO_WEB_URL
        )
        audit_data["video_revision"] = 0
        audit_data["revisions"] = []
        audit_data["web_handoff"] = {
            "provider": provider,
            "launch_url": launch_url,
            "external_url": None,
            "copy_prompt": assembled_prompt,
            "negative_prompt": negative_prompt,
            "secondary_edit_guard": build_secondary_edit_prompt(handoff_lineage),
            "has_reference_image": bool(ref_image_paths),
            "reference_download_url": (
                f"/api/video-runs/{run_id}/file?kind=reference_image" if ref_image_paths else None
            ),
            "revision": 0,
            "revisions": [],
            "workflow_steps": list(GOOGLE_FLOW_WORKFLOW_STEPS) if is_any_flow else [],
        }
        policy: dict[str, Any] = {
            "artifact_mode": "ai_video_flow_auto" if is_flow_auto else "ai_video_web_handoff",
            "provider": provider,
            "candidate_only": True,
            "mix_with_real_case": False,
            "can_publish_default": False,
            "promote_to_default": False,
        }
        if handoff_lineage:
            policy["derived_from_simulation_run_id"] = handoff_lineage["source_run_id"]
            policy["consultation_stage"] = "step2_motion_preview"
        audit_data["policy"] = policy
        audit_path = run_dir / "audit.json"
        audit_path.write_text(json.dumps(audit_data, ensure_ascii=False, indent=2), encoding="utf-8")
        output_refs: list[dict[str, Any]] = []
        if ref_image_paths:
            output_refs.append({"kind": "reference_image", "path": ref_image_paths[0]})
        output_refs.append({"kind": "audit", "path": str(audit_path)})
        if is_web_handoff:
            _update_video_row(
                run_id,
                status="awaiting_upload",
                output_refs=output_refs,
                audit=audit_data,
                clear_error=True,
            )
            return get_video_run(run_id)
        _update_video_row(
            run_id,
            status=initial_status,
            output_refs=output_refs,
            audit=audit_data,
            clear_error=True,
        )
        if async_mode:
            with _LOCK:
                _CANCELLED_RUNS.discard(run_id)
                _ACTIVE_FUTURES[run_id] = _VIDEO_POOL.submit(_execute_flow_auto_generate, run_id, run_dir, plan)
            return get_video_run(run_id)
        _execute_flow_auto_generate(run_id, run_dir, plan)
        return get_video_run(run_id)
    if async_mode:
        with _LOCK:
            _CANCELLED_RUNS.discard(run_id)
            _ACTIVE_FUTURES[run_id] = _VIDEO_POOL.submit(_execute_video_job, run_id, run_dir, plan)
        return get_video_run(run_id)

    _execute_video_job(run_id, run_dir, plan)
    return get_video_run(run_id)


def _execute_flow_auto_generate(run_id: int, run_dir: Path, plan: dict[str, Any]) -> None:
    with _LOCK:
        if run_id in _CANCELLED_RUNS:
            return
    _update_video_progress(run_id, status="running", pct=10, message="opening_flow")
    video_dest = run_dir / "output-v1.mp4"
    try:
        def _on_progress(phase: str, pct: int, message: str) -> None:
            _update_video_progress(run_id, status="running", pct=pct, message=message or phase)

        def _is_cancelled() -> bool:
            with _LOCK:
                return run_id in _CANCELLED_RUNS

        ref_paths = plan.get("ref_image_paths") or []
        res = flow_browser_adapter.run_flow_generate(
            run_id=run_id,
            prompt=plan["prompt"],
            reference_image_path=Path(ref_paths[0]) if ref_paths else None,
            output_path=video_dest,
            on_progress=_on_progress,
            is_cancelled=_is_cancelled,
        )
        with db.connect() as conn:
            row = conn.execute("SELECT audit_json, output_refs_json FROM video_runs WHERE id = ?", (run_id,)).fetchone()
        audit = json.loads(row["audit_json"] or "{}") if row else {}
        if not isinstance(audit, dict):
            audit = {}
        existing_refs = json.loads(row["output_refs_json"] or "[]") if row else []
        kept_refs = [
            ref for ref in existing_refs if isinstance(ref, dict) and ref.get("kind") not in {"video", "audit"}
        ]
        now = _now_iso()
        rev_entry = {
            "revision": 1,
            "filename": res.get("suggested_filename") or video_dest.name,
            "stored_name": video_dest.name,
            "bytes": int(res["video_bytes"]),
            "note": "Google Flow 自动生成首版",
            "credits_quoted": res.get("credits_quoted"),
            "attached_at": now,
        }
        audit["video_revision"] = 1
        audit["revisions"] = [rev_entry]
        audit["video_bytes"] = int(res["video_bytes"])
        audit["credits_quoted"] = res.get("credits_quoted")
        audit["attached_via"] = "google_flow_auto"
        wh = dict(audit.get("web_handoff") or {})
        wh["revision"] = 1
        wh["revisions"] = [rev_entry]
        if res.get("edit_url"):
            wh["external_url"] = res["edit_url"]
        audit["web_handoff"] = wh
        policy = dict(audit.get("policy") or {})
        policy["can_publish_default"] = False
        policy["mix_with_real_case"] = False
        if plan.get("handoff_lineage"):
            policy["derived_from_simulation_run_id"] = plan["handoff_lineage"]["source_run_id"]
            policy["consultation_stage"] = "step2_motion_preview"
        audit["policy"] = policy
        audit["progress"] = {"phase": "done", "pct": 100, "message": "archived v1 from Google Flow auto", "updated_at": now}
        audit_path = run_dir / "audit.json"
        audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
        _update_video_row(
            run_id,
            status="done",
            output_refs=kept_refs
            + [
                {"kind": "video", "path": str(video_dest)},
                {"kind": "audit", "path": str(audit_path)},
            ],
            audit=audit,
            clear_error=True,
        )
    except Exception as exc:  # noqa: BLE001
        now = _now_iso()
        with db.connect() as conn:
            row = conn.execute("SELECT audit_json FROM video_runs WHERE id = ?", (run_id,)).fetchone()
        audit = json.loads(row["audit_json"] or "{}") if row else {}
        if not isinstance(audit, dict):
            audit = {}
        err_cat = getattr(exc, "error_category", "flow_ui_changed")
        fallback_url = getattr(exc, "fallback_url", None)
        keep_space = bool(getattr(exc, "keep_task_space", False))
        audit["error_category"] = err_cat
        audit["task_space_kept"] = keep_space
        if getattr(exc, "credits_quoted", None) is not None:
            audit["credits_quoted"] = getattr(exc, "credits_quoted")
        wh = dict(audit.get("web_handoff") or {})
        if fallback_url:
            try:
                validated = _validate_web_handoff_url(fallback_url)
                if validated:
                    wh["external_url"] = validated
            except HTTPException:
                pass
        audit["web_handoff"] = wh
        audit["fallback_reason"] = str(exc)[:1000]
        audit["progress"] = {"phase": "awaiting_upload", "pct": 50, "message": "fallback to manual handoff", "updated_at": now}
        audit_path = run_dir / "audit.json"
        run_dir.mkdir(parents=True, exist_ok=True)
        audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
        _update_video_row(
            run_id,
            status="awaiting_upload",
            audit=audit,
            error_message=str(exc)[:2000],
        )
    finally:
        with _LOCK:
            _ACTIVE_FUTURES.pop(run_id, None)


def _execute_flow_auto_secondary_edit(
    run_id: int,
    run_dir: Path,
    edit_url: str,
    edit_prompt: str,
    next_rev: int,
    revision_note: str | None,
) -> None:
    with _LOCK:
        if run_id in _CANCELLED_RUNS:
            return
    _update_video_progress(run_id, status="running", pct=12, message="opening_flow")
    video_dest = run_dir / f"output-v{next_rev}.mp4"
    try:
        def _on_progress(phase: str, pct: int, message: str) -> None:
            _update_video_progress(run_id, status="running", pct=pct, message=message or phase)

        def _is_cancelled() -> bool:
            with _LOCK:
                return run_id in _CANCELLED_RUNS

        res = flow_browser_adapter.run_flow_secondary_edit(
            run_id=run_id,
            revision=next_rev,
            edit_url=edit_url,
            edit_prompt=edit_prompt,
            output_path=video_dest,
            on_progress=_on_progress,
            is_cancelled=_is_cancelled,
        )
        with db.connect() as conn:
            row = conn.execute("SELECT audit_json, output_refs_json FROM video_runs WHERE id = ?", (run_id,)).fetchone()
        audit = json.loads(row["audit_json"] or "{}") if row else {}
        if not isinstance(audit, dict):
            audit = {}
        existing_refs = json.loads(row["output_refs_json"] or "[]") if row else []
        kept_refs = [
            ref for ref in existing_refs if isinstance(ref, dict) and ref.get("kind") not in {"video", "audit"}
        ]
        now = _now_iso()
        revisions = list(audit.get("revisions") or [])
        revisions.append(
            {
                "revision": next_rev,
                "filename": res.get("suggested_filename") or video_dest.name,
                "stored_name": video_dest.name,
                "bytes": int(res["video_bytes"]),
                "note": revision_note,
                "credits_quoted": res.get("credits_quoted"),
                "attached_at": now,
            }
        )
        audit["video_revision"] = next_rev
        audit["revisions"] = revisions
        audit["video_bytes"] = int(res["video_bytes"])
        audit["credits_quoted"] = res.get("credits_quoted")
        audit["attached_via"] = "google_flow_auto_edit"
        audit.pop("secondary_edit_error", None)
        wh = dict(audit.get("web_handoff") or {})
        wh["revision"] = next_rev
        wh["revisions"] = revisions
        if res.get("edit_url"):
            wh["external_url"] = res["edit_url"]
        audit["web_handoff"] = wh
        policy = dict(audit.get("policy") or {})
        policy["can_publish_default"] = False
        policy["mix_with_real_case"] = False
        audit["policy"] = policy
        audit["progress"] = {"phase": "done", "pct": 100, "message": f"archived v{next_rev} from Google Flow auto edit", "updated_at": now}
        audit_path = run_dir / "audit.json"
        audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
        _update_video_row(
            run_id,
            status="done",
            output_refs=kept_refs
            + [
                {"kind": "video", "path": str(video_dest)},
                {"kind": "audit", "path": str(audit_path)},
            ],
            audit=audit,
            clear_error=True,
        )
    except Exception as exc:  # noqa: BLE001
        now = _now_iso()
        with db.connect() as conn:
            row = conn.execute("SELECT audit_json FROM video_runs WHERE id = ?", (run_id,)).fetchone()
        audit = json.loads(row["audit_json"] or "{}") if row else {}
        if not isinstance(audit, dict):
            audit = {}
        has_prev_video = int(audit.get("video_revision") or 0) >= 1
        audit["secondary_edit_error"] = str(exc)[:1000]
        audit["error_category"] = getattr(exc, "error_category", "flow_ui_changed")
        audit["task_space_kept"] = bool(getattr(exc, "keep_task_space", False))
        restore_status = "done" if has_prev_video else "awaiting_upload"
        audit["progress"] = {
            "phase": restore_status,
            "pct": 100 if has_prev_video else 50,
            "message": "secondary edit fell back; previous video preserved" if has_prev_video else "fallback to manual",
            "updated_at": now,
        }
        audit_path = run_dir / "audit.json"
        run_dir.mkdir(parents=True, exist_ok=True)
        audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
        _update_video_row(
            run_id,
            status=restore_status,
            audit=audit,
            error_message=str(exc)[:2000],
        )
    finally:
        with _LOCK:
            _ACTIVE_FUTURES.pop(run_id, None)


def trigger_flow_secondary_edit(
    run_id: int,
    payload: VideoFlowSecondaryEditRequest,
    *,
    async_mode: bool = True,
) -> VideoRunResponse:
    """Run automated secondary edit on an existing Google Flow /edit/ URL."""
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM video_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "video run not found")
    status = str(row["status"])
    if status in {"queued", "running"}:
        raise HTTPException(409, f"cannot start secondary edit while run is {status!r}")
    if not flow_browser_adapter.flow_browser_status().get("ready"):
        raise HTTPException(400, "未找到本机 ego-browser 可执行文件，请改用手动复制提示词二改")

    audit = json.loads(row["audit_json"] or "{}")
    if not isinstance(audit, dict):
        audit = {}
    wh = dict(audit.get("web_handoff") or {})
    raw_edit_url = wh.get("external_url")
    edit_url = _validate_web_handoff_url(raw_edit_url)
    if not edit_url or "flow.google.com" not in edit_url or "/edit/" not in edit_url:
        raise HTTPException(400, "缺少有效的 Google Flow /edit/ 链接，请先生成视频或粘贴保存编辑链接")

    preset_key = str(payload.preset_key or "").strip()
    preset = next((p for p in SECONDARY_EDIT_PRESETS if p["key"] == preset_key), None)
    if preset_key and preset is None:
        raise HTTPException(400, f"unknown secondary edit preset: {preset_key}")
    instruction = str(payload.instruction or "").strip()
    if not preset and not instruction:
        raise HTTPException(400, "请先选择一条二改预设或填写修改说明")

    guard = str(wh.get("secondary_edit_guard") or build_secondary_edit_prompt(audit.get("handoff_lineage")))
    edit_prompt = " ".join(part for part in [preset["prompt"] if preset else "", instruction, guard] if part)
    revision_note = " / ".join(part for part in [preset["label"] if preset else "", instruction] if part) or None
    next_rev = int(audit.get("video_revision") or 0) + 1
    run_dir = VIDEO_RUN_ROOT / str(run_id)
    now = _now_iso()
    initial_status = "queued" if async_mode else "running"
    audit["progress"] = {"phase": initial_status, "pct": 5, "message": "queued for Google Flow secondary edit", "updated_at": now}
    _update_video_row(run_id, status=initial_status, audit=audit, clear_error=True)

    if async_mode:
        with _LOCK:
            _CANCELLED_RUNS.discard(run_id)
            _ACTIVE_FUTURES[run_id] = _VIDEO_POOL.submit(
                _execute_flow_auto_secondary_edit,
                run_id,
                run_dir,
                edit_url,
                edit_prompt,
                next_rev,
                revision_note,
            )
        return get_video_run(run_id)
    _execute_flow_auto_secondary_edit(run_id, run_dir, edit_url, edit_prompt, next_rev, revision_note)
    return get_video_run(run_id)


def update_video_web_handoff(run_id: int, payload: VideoWebHandoffUpdateRequest) -> VideoRunResponse:
    """Persist a validated Google Flow / AI Studio edit URL on an existing web-handoff run."""
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM video_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "video run not found")
    provider = str(row["provider"] or "")
    if provider not in video_generation_adapter.WEB_HANDOFF_PROVIDERS and provider != video_generation_adapter.GOOGLE_FLOW_AUTO_PROVIDER:
        raise HTTPException(400, f"web handoff URL update is not supported for provider {provider!r}")

    validated_url = _validate_web_handoff_url(payload.external_url)
    audit = json.loads(row["audit_json"] or "{}")
    if not isinstance(audit, dict):
        audit = {}
    web_handoff = dict(audit.get("web_handoff") or {})
    web_handoff["external_url"] = validated_url
    audit["web_handoff"] = web_handoff

    run_dir = VIDEO_RUN_ROOT / str(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    audit_path = run_dir / "audit.json"
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    _update_video_row(run_id, audit=audit)
    return get_video_run(run_id)


def attach_video_result(run_id: int, payload: VideoAttachRequest) -> VideoRunResponse:
    """Archive a video generated or secondary-edited externally (Google Flow / AI Studio Web)."""
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM video_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "video run not found")
    status = str(row["status"])
    if status in {"queued", "running"}:
        raise HTTPException(409, f"cannot attach video to run in status {status!r}")
    raw, ext = _decode_data_url(
        payload.data_url,
        payload.upload_name,
        allowed_exts=ALLOWED_VIDEO_EXTS,
        mime_ext_map=_VIDEO_MIME_EXT,
        max_bytes=MAX_MOTION_VIDEO_BYTES,
        field="video",
    )
    if raw.lstrip()[:15].lower().startswith((b"<!doctype", b"<html")):
        raise HTTPException(400, "video: uploaded file looks like HTML, not a valid video")

    validated_external_url: str | None = None
    has_external_url = payload.external_url is not None
    if has_external_url:
        validated_external_url = _validate_web_handoff_url(payload.external_url)

    audit = json.loads(row["audit_json"] or "{}")
    if not isinstance(audit, dict):
        audit = {}
    prev_rev = int(audit.get("video_revision") or 0)
    next_rev = prev_rev + 1

    run_dir = VIDEO_RUN_ROOT / str(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    video_dest = run_dir / f"output-v{next_rev}{ext}"
    video_dest.write_bytes(raw)

    existing_refs = json.loads(row["output_refs_json"] or "[]")
    kept_refs = [
        ref
        for ref in existing_refs
        if isinstance(ref, dict) and ref.get("kind") not in {"video", "audit"}
    ]
    provider = str(row["provider"] or "")
    now = _now_iso()
    revisions = list(audit.get("revisions") or [])
    revisions.append(
        {
            "revision": next_rev,
            "filename": payload.upload_name,
            "stored_name": video_dest.name,
            "bytes": len(raw),
            "note": (payload.revision_note or "").strip() or None,
            "attached_at": now,
        }
    )
    audit["video_revision"] = next_rev
    audit["revisions"] = revisions
    audit["video_bytes"] = len(raw)
    audit["attached_via"] = (
        "google_flow_web_upload"
        if provider == video_generation_adapter.GOOGLE_FLOW_WEB_PROVIDER
        else "google_ai_studio_web_upload"
    )
    audit["attached_filename"] = payload.upload_name
    web_handoff = audit.get("web_handoff")
    if isinstance(web_handoff, dict):
        wh = dict(web_handoff)
        wh["revision"] = next_rev
        wh["revisions"] = revisions
        if has_external_url:
            wh["external_url"] = validated_external_url
        audit["web_handoff"] = wh
    policy = dict(audit.get("policy") or {})
    policy["can_publish_default"] = False
    policy["mix_with_real_case"] = False
    audit["policy"] = policy
    audit["progress"] = {
        "phase": "done",
        "pct": 100,
        "message": (
            f"archived v{next_rev} from Google Flow web"
            if provider == video_generation_adapter.GOOGLE_FLOW_WEB_PROVIDER
            else f"archived v{next_rev} from Google AI Studio web"
        ),
        "updated_at": now,
    }
    audit_path = run_dir / "audit.json"
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    next_refs = kept_refs + [
        {"kind": "video", "path": str(video_dest)},
        {"kind": "audit", "path": str(audit_path)},
    ]
    _update_video_row(
        run_id,
        status="done",
        output_refs=next_refs,
        audit=audit,
        clear_error=True,
    )
    return get_video_run(run_id)


def list_video_runs(limit: int = 20) -> list[VideoRunResponse]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM video_runs ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
    return [_row_to_model(row) for row in rows]


def get_video_run(run_id: int) -> VideoRunResponse:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM video_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "video run not found")
    return _row_to_model(row)


def sync_video_run(run_id: int) -> VideoRunResponse:
    """Poll the existing ``upstream_task_id`` once without re-submitting a billable task."""
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM video_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "video run not found")
    task_id = str(row["upstream_task_id"] or "").strip()
    if not task_id:
        raise HTTPException(409, "video run has no upstream_task_id to sync")

    poll = video_generation_adapter.poll_video_task(task_id)
    run_dir = VIDEO_RUN_ROOT / str(run_id)
    audit = json.loads(row["audit_json"] or "{}")
    if not isinstance(audit, dict):
        audit = {}
    audit["last_sync_at"] = _now_iso()
    audit["progress"] = {
        "phase": poll["status"],
        "pct": poll["progress"],
        "message": poll.get("raw_status") or poll["status"],
        "updated_at": _now_iso(),
    }

    if poll["status"] == "done":
        video_dest = run_dir / "output.mp4"
        video_generation_adapter.download_video_content(
            task_id,
            video_url=poll.get("video_url"),
            dest_path=video_dest,
        )
        audit["video_bytes"] = video_dest.stat().st_size
        audit.setdefault(
            "policy",
            {
                "artifact_mode": "ai_video_simulation",
                "provider": video_generation_adapter.DIRECT_TUZI_VIDEOS_PROVIDER,
                "candidate_only": True,
                "mix_with_real_case": False,
                "can_publish_default": False,
                "promote_to_default": False,
            },
        )
        audit_path = run_dir / "audit.json"
        run_dir.mkdir(parents=True, exist_ok=True)
        audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
        _update_video_row(
            run_id,
            status="done",
            output_refs=[
                {"kind": "video", "path": str(video_dest)},
                {"kind": "audit", "path": str(audit_path)},
            ],
            audit=audit,
            clear_error=True,
        )
    elif poll["status"] == "failed":
        _update_video_row(
            run_id,
            status="failed",
            audit=audit,
            error_message=poll.get("error_message") or "upstream video generation failed",
        )
    else:
        _update_video_row(run_id, status=poll["status"], audit=audit, clear_error=True)
    return get_video_run(run_id)


def cancel_video_run(run_id: int) -> VideoRunResponse:
    now = _now_iso()
    with db.connect() as conn:
        row = conn.execute("SELECT status, audit_json FROM video_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            raise HTTPException(404, "video run not found")
        if str(row["status"]) != "queued":
            raise HTTPException(409, f"cannot cancel video run in status {row['status']!r}")
        audit = json.loads(row["audit_json"] or "{}")
        if not isinstance(audit, dict):
            audit = {}
        audit["progress"] = {"phase": "cancelled", "pct": 0, "message": "cancelled by user", "updated_at": now}
        cur = conn.execute(
            """
            UPDATE video_runs
            SET status = 'cancelled', error_message = 'cancelled by user',
                audit_json = ?, updated_at = ?
            WHERE id = ? AND status = 'queued'
            """,
            (json.dumps(audit, ensure_ascii=False), now, run_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(409, "video run is no longer queued")
    with _LOCK:
        _CANCELLED_RUNS.add(run_id)
        fut = _ACTIVE_FUTURES.get(run_id)
        if fut is not None:
            fut.cancel()
    return get_video_run(run_id)


def delete_video_run(run_id: int) -> dict[str, Any]:
    """Delete a non-active video run record and remove its on-disk run directory."""
    with _LOCK:
        with db.connect() as conn:
            row = conn.execute("SELECT status FROM video_runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                raise HTTPException(404, "video run not found")
            status = str(row["status"])
            fut = _ACTIVE_FUTURES.get(run_id)
            if status in {"queued", "running"} or (fut is not None and not fut.done()):
                raise HTTPException(
                    409,
                    f"cannot delete video run in status {status!r}; cancel or wait for completion first",
                )
            cur = conn.execute(
                "DELETE FROM video_runs WHERE id = ? AND status NOT IN ('queued', 'running')",
                (run_id,),
            )
            if cur.rowcount == 0:
                raise HTTPException(409, "video run is active and cannot be deleted")
        _CANCELLED_RUNS.discard(run_id)
        _ACTIVE_FUTURES.pop(run_id, None)

    root = VIDEO_RUN_ROOT.expanduser().resolve()
    run_dir = (root / str(run_id)).resolve()
    if root in run_dir.parents and run_dir.exists():
        shutil.rmtree(run_dir, ignore_errors=True)
    return {"deleted": True, "id": run_id}


def get_video_run_file(run_id: int, kind: str | None = None) -> Path:
    with db.connect() as conn:
        row = conn.execute("SELECT output_refs_json FROM video_runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "video run not found")
    refs = json.loads(row["output_refs_json"] or "[]")
    selected = next(
        (ref for ref in refs if isinstance(ref, dict) and (kind is None or ref.get("kind") == kind)),
        None,
    )
    if not selected or not selected.get("path"):
        raise HTTPException(404, "video run output file not found")
    path = Path(str(selected["path"])).expanduser().resolve()
    if VIDEO_RUN_ROOT != path and VIDEO_RUN_ROOT not in path.parents:
        raise HTTPException(403, "output path is outside video-run storage")
    if not path.is_file():
        raise HTTPException(404, "output file missing")
    return path


def recover_interrupted_video_runs() -> int:
    """Recover leftover queued/running video runs on restart without auto-re-billing."""
    now = _now_iso()
    recovered = 0
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, provider, upstream_task_id, audit_json FROM video_runs WHERE status IN ('queued', 'running')"
        ).fetchall()
        for row in rows:
            run_id = int(row["id"])
            provider = str(row["provider"] or "")
            audit = json.loads(row["audit_json"] or "{}")
            if not isinstance(audit, dict):
                audit = {}
            audit["error_category"] = "interrupted_by_restart"
            if provider == video_generation_adapter.GOOGLE_FLOW_AUTO_PROVIDER:
                has_prev_video = int(audit.get("video_revision") or 0) >= 1
                next_status = "done" if has_prev_video else "awaiting_upload"
                err_msg = (
                    "二次修改被服务重启中断，已保留上一版视频"
                    if has_prev_video
                    else "浏览器自动执行被服务重启中断，已退回手动模式"
                )
                audit["progress"] = {
                    "phase": next_status,
                    "pct": 100 if has_prev_video else 50,
                    "message": "interrupted by server restart",
                    "updated_at": now,
                }
            else:
                next_status = "failed"
                err_msg = "interrupted by server restart"
                audit["can_sync"] = bool(row["upstream_task_id"])
                audit["progress"] = {"phase": "failed", "pct": 0, "message": "interrupted by server restart", "updated_at": now}
            conn.execute(
                """
                UPDATE video_runs
                SET status = ?,
                    error_message = ?,
                    audit_json = ?,
                    updated_at = ?
                WHERE id = ? AND status IN ('queued', 'running')
                """,
                (next_status, err_msg, json.dumps(audit, ensure_ascii=False), now, run_id),
            )
            recovered += 1
    return recovered
