"""HTTP surface for case-less target-style tool runs."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import FileResponse

from .. import tool_runs
from ..models import ToolRunRequest, ToolRunResponse
from ..services import prompt_library

router = APIRouter(prefix="/api/tool-runs", tags=["tool-runs"])


@router.get("/catalog")
def get_tool_catalog() -> dict:
    return tool_runs.tool_catalog()


@router.get("/models")
def get_tool_upstream_models(refresh: bool = Query(False)) -> dict:
    return tool_runs.list_upstream_image_models(force_refresh=refresh)


@router.get("/presets")
def get_tool_presets(tool: str | None = Query(None)) -> dict:
    return tool_runs.tool_presets(tool)


@router.get("/subregions")
def get_facial_subregions(zone: str | None = Query(None)) -> dict:
    try:
        return prompt_library.list_subregions(zone)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("", response_model=list[ToolRunResponse])
def get_tool_runs(limit: int = Query(20, ge=1, le=100)) -> list[ToolRunResponse]:
    return tool_runs.list_tool_runs(limit)


@router.post("", response_model=ToolRunResponse)
def post_tool_run(
    payload: ToolRunRequest,
    response: Response,
    async_mode: bool = Query(False),
) -> ToolRunResponse:
    effective_async = bool(async_mode or payload.async_mode)
    result = tool_runs.create_tool_run(payload, async_mode=effective_async)
    if effective_async:
        response.status_code = 202
    return result


@router.get("/{run_id}", response_model=ToolRunResponse)
def get_tool_run(run_id: int) -> ToolRunResponse:
    return tool_runs.get_tool_run(run_id)


@router.post("/{run_id}/cancel", response_model=ToolRunResponse)
def cancel_tool_run(run_id: int) -> ToolRunResponse:
    return tool_runs.cancel_tool_run(run_id)


@router.delete("/{run_id}")
def delete_tool_run(run_id: int) -> dict:
    return tool_runs.delete_tool_run(run_id)


@router.post("/{run_id}/retry", response_model=ToolRunResponse)
def retry_tool_run(
    run_id: int,
    response: Response,
    async_mode: bool = Query(False),
) -> ToolRunResponse:
    result = tool_runs.retry_tool_run(run_id, async_mode=async_mode)
    if async_mode:
        response.status_code = 202
    return result


@router.get("/{run_id}/file")
def get_tool_run_file(run_id: int, kind: str | None = None) -> FileResponse:
    path = tool_runs.get_tool_run_file(run_id, kind)
    return FileResponse(path, filename=path.name)
