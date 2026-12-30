"""HTTP surface for isolated video-generation runs (/api/video-runs)."""
from __future__ import annotations

from fastapi import APIRouter, Query, Response
from fastapi.responses import FileResponse

from .. import video_runs
from ..models import (
    VideoAttachRequest,
    VideoFlowSecondaryEditRequest,
    VideoRunRequest,
    VideoRunResponse,
    VideoWebHandoffUpdateRequest,
)

router = APIRouter(prefix="/api/video-runs", tags=["video-runs"])


@router.get("/catalog")
def get_video_catalog() -> dict:
    return video_runs.video_catalog()


@router.get("", response_model=list[VideoRunResponse])
def get_video_runs(limit: int = Query(20, ge=1, le=100)) -> list[VideoRunResponse]:
    return video_runs.list_video_runs(limit)


@router.post("", response_model=VideoRunResponse)
def post_video_run(
    payload: VideoRunRequest,
    response: Response,
    async_mode: bool = Query(True),
) -> VideoRunResponse:
    effective_async = bool(async_mode and payload.async_mode)
    result = video_runs.create_video_run(payload, async_mode=effective_async)
    if effective_async and result.status == "queued":
        response.status_code = 202
    return result


@router.get("/{run_id}", response_model=VideoRunResponse)
def get_video_run(run_id: int) -> VideoRunResponse:
    return video_runs.get_video_run(run_id)


@router.post("/{run_id}/sync", response_model=VideoRunResponse)
def sync_video_run(run_id: int) -> VideoRunResponse:
    return video_runs.sync_video_run(run_id)


@router.post("/{run_id}/cancel", response_model=VideoRunResponse)
def cancel_video_run(run_id: int) -> VideoRunResponse:
    return video_runs.cancel_video_run(run_id)


@router.post("/{run_id}/attach-video", response_model=VideoRunResponse)
def attach_video_run_file(run_id: int, payload: VideoAttachRequest) -> VideoRunResponse:
    return video_runs.attach_video_result(run_id, payload)


@router.patch("/{run_id}/web-handoff", response_model=VideoRunResponse)
def patch_video_run_web_handoff(run_id: int, payload: VideoWebHandoffUpdateRequest) -> VideoRunResponse:
    return video_runs.update_video_web_handoff(run_id, payload)


@router.post("/{run_id}/flow-edit", response_model=VideoRunResponse)
def post_video_run_flow_edit(
    run_id: int,
    payload: VideoFlowSecondaryEditRequest,
    response: Response,
    async_mode: bool = Query(True),
) -> VideoRunResponse:
    effective_async = bool(async_mode and payload.async_mode)
    result = video_runs.trigger_flow_secondary_edit(run_id, payload, async_mode=effective_async)
    if effective_async and result.status == "queued":
        response.status_code = 202
    return result


@router.delete("/{run_id}")
def delete_video_run(run_id: int) -> dict:
    return video_runs.delete_video_run(run_id)


@router.get("/{run_id}/file")
def get_video_run_file(run_id: int, kind: str | None = None) -> FileResponse:
    path = video_runs.get_video_run_file(run_id, kind)
    ext = path.suffix.lower()
    media_type = (
        "video/mp4"
        if ext == ".mp4"
        else "video/quicktime"
        if ext == ".mov"
        else "video/webm"
        if ext == ".webm"
        else None
    )
    return FileResponse(path, filename=path.name, media_type=media_type)
