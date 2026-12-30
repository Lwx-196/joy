"""Direct asynchronous video-generation adapter (strictly decoupled from image tool_runs).

Supports the OpenAI-compatible ``/v1/videos`` lifecycle verified on Tuzi:
  1. ``POST /v1/videos`` -> returns ``id`` / ``task_id``
  2. ``GET  /v1/videos/{task_id}`` -> returns normalized status, progress, and video URL
  3. Download result from signed ``video_url`` (no Bearer header leaked to third-party CDNs)
     or ``GET /v1/videos/{task_id}/content`` (with Bearer header).
"""
from __future__ import annotations

import json
import mimetypes
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib import parse

import requests

from . import ai_generation_adapter

DIRECT_TUZI_VIDEOS_PROVIDER = "direct_tuzi_videos"
GOOGLE_FLOW_AUTO_PROVIDER = "google_flow_auto"
GOOGLE_FLOW_AUTO_MODEL = "google-flow-auto"
GOOGLE_FLOW_WEB_PROVIDER = "google_flow_web"
GOOGLE_FLOW_WEB_MODEL = "google-flow-web"
GOOGLE_FLOW_WEB_URL = "https://flow.google.com/"
GOOGLE_AI_STUDIO_WEB_PROVIDER = "google_ai_studio_web"
GOOGLE_AI_STUDIO_WEB_MODEL = "google-ai-studio-web"
GOOGLE_AI_STUDIO_WEB_URL = "https://aistudio.google.com/"
WEB_HANDOFF_PROVIDERS = frozenset({GOOGLE_FLOW_WEB_PROVIDER, GOOGLE_AI_STUDIO_WEB_PROVIDER})
FLOW_PROVIDERS = frozenset({GOOGLE_FLOW_AUTO_PROVIDER, GOOGLE_FLOW_WEB_PROVIDER})
DEFAULT_VIDEO_MODEL = "veo3-fast"
DEFAULT_VIDEO_NEGATIVE_PROMPT = "变形，闪烁，身份漂移，多余肢体，文字，水印"

VERIFIED_TUZI_VIDEO_MODELS: tuple[str, ...] = (
    "veo3-fast",
    "veo3-fast-frames",
    "veo3.1",
    "doubao-seedance-2-0-fast-260128",
    "doubao-seedance-2-0-260128",
    "kling-4.0",
    "viduq3-pro",
)

DEFAULT_SUBMIT_TIMEOUT_SEC = 60
DEFAULT_POLL_TIMEOUT_SEC = 30
DEFAULT_DOWNLOAD_TIMEOUT_SEC = 120
DEFAULT_POLL_INTERVAL_SEC = 6.0
DEFAULT_MAX_WAIT_SEC = 420.0


def _video_endpoint_settings() -> dict[str, Any]:
    base_url = ai_generation_adapter._direct_env(
        "SMART_RETOUCH_DIRECT_BASE_URL", "https://api.openai.com/v1"
    ).rstrip("/")
    endpoint = (
        ai_generation_adapter._direct_env("SMART_RETOUCH_DIRECT_VIDEO_ENDPOINT", "")
        or f"{base_url}/videos"
    ).rstrip("/")
    model = (
        ai_generation_adapter._direct_env("SMART_RETOUCH_DIRECT_VIDEO_MODEL", "")
        or DEFAULT_VIDEO_MODEL
    ).strip()
    api_key = ai_generation_adapter._direct_env("SMART_RETOUCH_DIRECT_API_KEY", "")
    host = (parse.urlparse(base_url).hostname or "").lower()
    is_local = host in {"127.0.0.1", "localhost", "::1"}
    poll_interval = float(
        ai_generation_adapter._direct_env("CASE_WORKBENCH_VIDEO_POLL_INTERVAL_SEC", str(DEFAULT_POLL_INTERVAL_SEC))
        or DEFAULT_POLL_INTERVAL_SEC
    )
    return {
        "base_url": base_url,
        "endpoint": endpoint,
        "model": model,
        "api_key": api_key,
        "is_local": is_local,
        "poll_interval_sec": max(0.5, poll_interval),
    }


def _auth_headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def google_flow_web_status() -> dict[str, Any]:
    """Return readiness metadata for the Google Flow web handoff & secondary-edit workflow."""
    return {
        "provider": GOOGLE_FLOW_WEB_PROVIDER,
        "ready": True,
        "status": "ready",
        "reason": "",
        "model": GOOGLE_FLOW_WEB_MODEL,
        "launch_url": GOOGLE_FLOW_WEB_URL,
        "mode": "web_handoff",
        "api_key_required": False,
        "billing_note": "使用 Google AI 会员 credits（按页面提示扣费）",
        "recommended_models": [GOOGLE_FLOW_WEB_MODEL],
    }


def google_ai_studio_web_status() -> dict[str, Any]:
    """Return readiness metadata for the Google AI Studio web handoff flow."""
    return {
        "provider": GOOGLE_AI_STUDIO_WEB_PROVIDER,
        "ready": True,
        "status": "ready",
        "reason": "",
        "model": GOOGLE_AI_STUDIO_WEB_MODEL,
        "launch_url": GOOGLE_AI_STUDIO_WEB_URL,
        "mode": "web_handoff",
        "api_key_required": False,
        "billing_note": "按 Google AI Studio 绑定的 API Key 计费，且上传图片需开启 Google Drive",
        "recommended_models": [GOOGLE_AI_STUDIO_WEB_MODEL],
    }


def direct_videos_status() -> dict[str, Any]:
    """Return non-secret readiness metadata for the direct video provider."""
    cfg = _video_endpoint_settings()
    if not cfg["model"]:
        status, ready, reason = "blocked_missing_model", False, "未配置 direct video model"
    elif not cfg["api_key"] and not cfg["is_local"]:
        status, ready, reason = "blocked_missing_api_key", False, "未配置 direct video API key"
    else:
        status, ready, reason = "ready", True, ""
    return {
        "provider": DIRECT_TUZI_VIDEOS_PROVIDER,
        "ready": ready,
        "status": status,
        "reason": reason,
        "model": cfg["model"],
        "recommended_models": list(VERIFIED_TUZI_VIDEO_MODELS),
        "base_url": cfg["base_url"],
        "endpoint": cfg["endpoint"],
        "api_key_configured": bool(cfg["api_key"]),
        "timeout_sec": DEFAULT_MAX_WAIT_SEC,
        "poll_interval_sec": cfg["poll_interval_sec"],
    }


def _size_for_aspect_resolution(aspect_ratio: str, resolution: str) -> str:
    is_hd = resolution == "1080p"
    if aspect_ratio == "16:9":
        return "1920x1080" if is_hd else "1280x720"
    if aspect_ratio == "1:1":
        return "1080x1080" if is_hd else "720x720"
    return "1080x1920" if is_hd else "720x1280"


def _extract_task_id(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in ("id", "task_id"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    nested = payload.get("data")
    if isinstance(nested, dict):
        for key in ("id", "task_id"):
            val = nested.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _extract_error_message(payload: Any, fallback: str = "") -> str:
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code")
            if msg:
                return str(msg)[:800]
        elif isinstance(err, str) and err.strip():
            return err.strip()[:800]
        for key in ("message", "fail_reason", "reason"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:800]
        nested = payload.get("data")
        if isinstance(nested, dict):
            return _extract_error_message(nested, fallback)
    return fallback[:800]


def _normalize_video_status(raw_status: str) -> str:
    s = str(raw_status or "").strip().lower()
    if s in {"completed", "succeeded", "success", "done", "finished"}:
        return "done"
    if s in {"failed", "error", "errored", "rejected", "cancelled", "canceled"}:
        return "failed"
    if s in {"queued", "pending", "submitted", "created"}:
        return "queued"
    if s in {"in_progress", "processing", "running", "generating"}:
        return "running"
    return "running"


def _extract_video_url(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in ("video_url", "url"):
        val = payload.get(key)
        if isinstance(val, str) and val.startswith(("https://", "http://")):
            return val.strip()
    output = payload.get("output")
    if isinstance(output, dict):
        url = _extract_video_url(output)
        if url:
            return url
    data = payload.get("data")
    if isinstance(data, dict):
        url = _extract_video_url(data)
        if url:
            return url
    elif isinstance(data, list) and data:
        for item in data:
            url = _extract_video_url(item)
            if url:
                return url
    return None


def _extract_progress(payload: Any, normalized_status: str) -> int:
    if normalized_status == "done":
        return 100
    if isinstance(payload, dict):
        for container in (payload, payload.get("data")):
            if not isinstance(container, dict):
                continue
            raw_prog = container.get("progress")
            if isinstance(raw_prog, (int, float)):
                val = int(round(raw_prog))
                return max(0, min(99, val))
            if isinstance(raw_prog, str) and raw_prog.strip().rstrip("%").isdigit():
                return max(0, min(99, int(raw_prog.strip().rstrip("%"))))
    return 10 if normalized_status == "queued" else 45 if normalized_status == "running" else 0


def _guess_mime(path: Path, fallback: str) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or fallback


def submit_video_task(
    *,
    prompt: str,
    negative_prompt: str | None = None,
    model_name: str | None = None,
    duration_sec: int = 5,
    aspect_ratio: str = "9:16",
    resolution: str = "720p",
    reference_image_paths: list[Path] | None = None,
    reference_image_urls: list[str] | None = None,
    motion_video_path: Path | None = None,
    motion_video_url: str | None = None,
    timeout_sec: int = DEFAULT_SUBMIT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Submit a video generation task to ``POST {endpoint}``."""
    cfg = _video_endpoint_settings()
    if not cfg["api_key"] and not cfg["is_local"]:
        raise RuntimeError("未配置 direct video API key")
    model = str(model_name or cfg["model"] or DEFAULT_VIDEO_MODEL).strip()
    size = _size_for_aspect_resolution(aspect_ratio, resolution)
    img_paths = [Path(p) for p in (reference_image_paths or []) if Path(p).is_file()]
    img_urls = [u.strip() for u in (reference_image_urls or []) if u and u.strip()]
    mv_path = Path(motion_video_path) if motion_video_path and Path(motion_video_path).is_file() else None
    mv_url = motion_video_url.strip() if motion_video_url and motion_video_url.strip() else None

    headers = _auth_headers(cfg["api_key"])
    endpoint = cfg["endpoint"]
    has_local_files = bool(img_paths or mv_path)

    from .services import generation_budget

    generation_budget.enforce_generation_budget(
        channel="video_submit",
        provider=DIRECT_TUZI_VIDEOS_PROVIDER,
        model=model,
    )
    usage_status = "failed"
    usage_error: str | None = None
    try:
        if has_local_files:
            data_fields: dict[str, str] = {
                "model": model,
                "prompt": prompt,
                "seconds": str(int(duration_sec)),
                "duration": str(int(duration_sec)),
                "size": size,
                "aspect_ratio": aspect_ratio,
                "resolution": resolution,
            }
            if negative_prompt and negative_prompt.strip():
                data_fields["negative_prompt"] = negative_prompt.strip()
            opened_handles: list[Any] = []
            files_payload: list[tuple[str, tuple[str, Any, str]]] = []
            try:
                for p in img_paths:
                    fh = p.open("rb")
                    opened_handles.append(fh)
                    files_payload.append(("input_reference", (p.name, fh, _guess_mime(p, "image/png"))))
                if mv_path is not None:
                    fh = mv_path.open("rb")
                    opened_handles.append(fh)
                    files_payload.append(("motion_video", (mv_path.name, fh, _guess_mime(mv_path, "video/mp4"))))
                response = requests.post(
                    endpoint,
                    headers=headers,
                    data=data_fields,
                    files=files_payload,
                    timeout=timeout_sec,
                )
            finally:
                for fh in opened_handles:
                    try:
                        fh.close()
                    except OSError:
                        pass
        else:
            json_body: dict[str, Any] = {
                "model": model,
                "prompt": prompt,
                "duration": int(duration_sec),
                "seconds": int(duration_sec),
                "size": size,
                "aspect_ratio": aspect_ratio,
                "resolution": resolution,
            }
            if negative_prompt and negative_prompt.strip():
                json_body["negative_prompt"] = negative_prompt.strip()
            if img_urls or mv_url:
                input_ref: dict[str, Any] = {}
                if img_urls:
                    input_ref["first_frame"] = img_urls[0]
                    if len(img_urls) > 1:
                        input_ref["reference_images"] = img_urls
                if mv_url:
                    input_ref["motion_video"] = mv_url
                json_body["input_reference"] = input_ref
            response = requests.post(
                endpoint,
                headers={**headers, "Content-Type": "application/json"},
                json=json_body,
                timeout=timeout_sec,
            )

        try:
            payload = response.json()
        except ValueError:
            payload = {"raw_text": response.text[:500]}

        if response.status_code >= 400:
            detail = _extract_error_message(payload, response.text[:400])
            raise RuntimeError(f"video submit HTTP {response.status_code}: {detail}")

        upstream_task_id = _extract_task_id(payload)
        if not upstream_task_id:
            raise RuntimeError(f"video submit succeeded without task id: {json.dumps(payload, ensure_ascii=False)[:400]}")

        raw_status = str(
            payload.get("status")
            or ((payload.get("data") or {}).get("status") if isinstance(payload.get("data"), dict) else "")
            or "queued"
        )
        usage_status = "ok"
        return {
            "upstream_task_id": upstream_task_id,
            "status": _normalize_video_status(raw_status),
            "raw_status": raw_status,
            "model_name": model,
            "endpoint": endpoint,
            "request_id": response.headers.get("x-request-id"),
            "raw_response": payload,
        }
    except Exception as exc:
        usage_error = str(exc)[:500]
        raise
    finally:
        generation_budget.record_generation_usage(
            "video_submit",
            DIRECT_TUZI_VIDEOS_PROVIDER,
            model,
            attempt_count=1,
            status=usage_status,
            error_detail=usage_error,
        )


def poll_video_task(upstream_task_id: str, *, timeout_sec: int = DEFAULT_POLL_TIMEOUT_SEC) -> dict[str, Any]:
    """Fetch current upstream status via ``GET {endpoint}/{upstream_task_id}``."""
    cfg = _video_endpoint_settings()
    endpoint = f"{cfg['endpoint']}/{parse.quote(str(upstream_task_id), safe='')}"
    response = requests.get(
        endpoint,
        headers=_auth_headers(cfg["api_key"]),
        timeout=timeout_sec,
    )
    try:
        payload = response.json()
    except ValueError:
        payload = {"raw_text": response.text[:500]}

    if response.status_code >= 400:
        detail = _extract_error_message(payload, response.text[:400])
        raise RuntimeError(f"video poll HTTP {response.status_code}: {detail}")

    raw_status = str(
        payload.get("status")
        or ((payload.get("data") or {}).get("status") if isinstance(payload.get("data"), dict) else "")
        or ""
    )
    norm_status = _normalize_video_status(raw_status)
    video_url = _extract_video_url(payload)
    error_msg = _extract_error_message(payload, "") if norm_status == "failed" else None
    return {
        "upstream_task_id": str(upstream_task_id),
        "status": norm_status,
        "raw_status": raw_status,
        "progress": _extract_progress(payload, norm_status),
        "video_url": video_url,
        "error_message": error_msg,
        "raw_response": payload,
    }


def download_video_content(
    upstream_task_id: str,
    *,
    video_url: str | None = None,
    dest_path: Path,
    timeout_sec: int = DEFAULT_DOWNLOAD_TIMEOUT_SEC,
) -> Path:
    """Download completed MP4 content safely without leaking Bearer auth to third-party CDNs."""
    cfg = _video_endpoint_settings()
    api_host = (parse.urlparse(cfg["endpoint"]).hostname or "").lower()

    if video_url and video_url.strip():
        target_url = video_url.strip()
        target_host = (parse.urlparse(target_url).hostname or "").lower()
        # Only attach Bearer auth when hitting the configured API host itself;
        # signed OSS/S3/CDN URLs often reject unexpected Authorization headers.
        headers = _auth_headers(cfg["api_key"]) if (target_host and target_host == api_host) else {}
    else:
        target_url = f"{cfg['endpoint']}/{parse.quote(str(upstream_task_id), safe='')}/content"
        headers = _auth_headers(cfg["api_key"])

    response = requests.get(target_url, headers=headers, timeout=timeout_sec)
    if response.status_code >= 400:
        raise RuntimeError(f"video download HTTP {response.status_code}: {response.text[:300]}")

    content = response.content or b""
    if not content:
        raise RuntimeError("downloaded video content is empty")

    content_type = str(response.headers.get("content-type") or "").lower()
    head_sample = content[:64].lstrip().lower()
    if "text/html" in content_type or head_sample.startswith((b"<!doctype", b"<html")):
        raise RuntimeError("downloaded video payload appears to be HTML error page, not video bytes")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.{os.getpid()}.tmp")
    tmp_path.write_bytes(content)
    os.replace(tmp_path, dest_path)
    return dest_path


def run_direct_video_generation(
    *,
    run_id: int,
    output_dir: Path,
    prompt: str,
    negative_prompt: str | None = None,
    model_name: str | None = None,
    duration_sec: int = 5,
    aspect_ratio: str = "9:16",
    resolution: str = "720p",
    reference_image_paths: list[Path] | None = None,
    reference_image_urls: list[str] | None = None,
    motion_video_path: Path | None = None,
    motion_video_url: str | None = None,
    on_submitted: Callable[[str, str], None] | None = None,
    on_progress: Callable[[str, int, str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    max_wait_sec: float = DEFAULT_MAX_WAIT_SEC,
) -> dict[str, Any]:
    """Full submit -> persist task_id -> poll -> download -> audit lifecycle."""
    output_dir.mkdir(parents=True, exist_ok=True)
    cfg = _video_endpoint_settings()
    started_mono = time.monotonic()

    sub = submit_video_task(
        prompt=prompt,
        negative_prompt=negative_prompt,
        model_name=model_name,
        duration_sec=duration_sec,
        aspect_ratio=aspect_ratio,
        resolution=resolution,
        reference_image_paths=reference_image_paths,
        reference_image_urls=reference_image_urls,
        motion_video_path=motion_video_path,
        motion_video_url=motion_video_url,
    )
    upstream_task_id = sub["upstream_task_id"]
    if on_submitted:
        on_submitted(upstream_task_id, sub["status"])

    poll_result: dict[str, Any] | None = None
    last_status = sub["status"]
    last_progress = 10

    while True:
        if is_cancelled and is_cancelled():
            return {
                "status": "cancelled",
                "upstream_task_id": upstream_task_id,
                "output_refs": [],
                "audit": {
                    "provider": DIRECT_TUZI_VIDEOS_PROVIDER,
                    "model_name": sub["model_name"],
                    "upstream_task_id": upstream_task_id,
                    "cancelled": True,
                    "duration_ms": int((time.monotonic() - started_mono) * 1000),
                },
                "error_message": "cancelled by user",
            }
        poll_result = poll_video_task(upstream_task_id)
        last_status = poll_result["status"]
        last_progress = poll_result["progress"]
        if on_progress:
            on_progress(last_status, last_progress, poll_result.get("raw_status") or last_status)

        if last_status in {"done", "failed"}:
            break
        if time.monotonic() - started_mono >= max_wait_sec:
            raise TimeoutError(
                f"video task {upstream_task_id} timed out after {int(max_wait_sec)}s (last_status={last_status}); use sync to resume polling"
            )
        time.sleep(cfg["poll_interval_sec"])

    duration_ms = int((time.monotonic() - started_mono) * 1000)
    if last_status == "failed":
        err = (poll_result or {}).get("error_message") or "upstream video generation failed"
        audit = {
            "provider": DIRECT_TUZI_VIDEOS_PROVIDER,
            "model_name": sub["model_name"],
            "upstream_task_id": upstream_task_id,
            "request_id": sub.get("request_id"),
            "duration_ms": duration_ms,
            "error": err,
            "last_poll": (poll_result or {}).get("raw_response"),
            "policy": {
                "artifact_mode": "ai_video_simulation",
                "provider": DIRECT_TUZI_VIDEOS_PROVIDER,
                "can_publish_default": False,
                "mix_with_real_case": False,
            },
        }
        audit_path = output_dir / "audit.json"
        audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "status": "failed",
            "upstream_task_id": upstream_task_id,
            "output_refs": [{"kind": "audit", "path": str(audit_path)}],
            "audit": audit,
            "error_message": err,
        }

    video_dest = output_dir / "output.mp4"
    download_video_content(
        upstream_task_id,
        video_url=(poll_result or {}).get("video_url"),
        dest_path=video_dest,
    )
    audit = {
        "provider": DIRECT_TUZI_VIDEOS_PROVIDER,
        "endpoint": sub["endpoint"],
        "model_name": sub["model_name"],
        "upstream_task_id": upstream_task_id,
        "request_id": sub.get("request_id"),
        "duration_sec": duration_sec,
        "aspect_ratio": aspect_ratio,
        "resolution": resolution,
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "duration_ms": duration_ms,
        "video_bytes": video_dest.stat().st_size,
        "video_url_source": "signed_url" if (poll_result or {}).get("video_url") else "content_endpoint",
        "policy": {
            "artifact_mode": "ai_video_simulation",
            "provider": DIRECT_TUZI_VIDEOS_PROVIDER,
            "candidate_only": True,
            "mix_with_real_case": False,
            "can_publish_default": False,
            "promote_to_default": False,
        },
    }
    audit_path = output_dir / "audit.json"
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "status": "done",
        "upstream_task_id": upstream_task_id,
        "output_refs": [
            {"kind": "video", "path": str(video_dest)},
            {"kind": "audit", "path": str(audit_path)},
        ],
        "audit": audit,
        "error_message": None,
    }
