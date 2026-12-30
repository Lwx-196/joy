"""Brand logo management endpoints."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..services import brand_logos

router = APIRouter(prefix="/api/brands", tags=["brands"])


class BrandLogoUploadPayload(BaseModel):
    filename: str | None = None
    data_url: str


@router.get("/logos")
def list_logos() -> dict[str, Any]:
    return {"brands": brand_logos.list_brand_logos()}


@router.get("/{brand}/logo")
def get_logo_file(brand: str) -> FileResponse:
    try:
        key = brand_logos.normalize_brand_key(brand)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    path, _source = brand_logos.resolve_effective_logo_path(key)
    if path is None or not path.is_file():
        raise HTTPException(404, f"no logo configured for brand {key}")
    return FileResponse(path, headers={"Cache-Control": "no-store"})


@router.post("/{brand}/logo")
def upload_logo(brand: str, payload: BrandLogoUploadPayload) -> dict[str, Any]:
    try:
        return brand_logos.save_custom_brand_logo(
            brand,
            data_url=payload.data_url,
            filename=payload.filename,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/{brand}/logo")
def reset_logo(brand: str) -> dict[str, Any]:
    try:
        return brand_logos.delete_custom_brand_logo(brand)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/{brand}/logo/history/{logo_id}")
def get_logo_history_file(brand: str, logo_id: str) -> FileResponse:
    try:
        path = brand_logos.resolve_history_logo_path(brand, logo_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if path is None or not path.is_file():
        raise HTTPException(404, f"historical logo {logo_id!r} not found")
    return FileResponse(path, headers={"Cache-Control": "no-store"})


@router.post("/{brand}/logo/history/{logo_id}/activate")
def activate_logo_history(brand: str, logo_id: str) -> dict[str, Any]:
    try:
        return brand_logos.activate_brand_logo_history(brand, logo_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/{brand}/logo/history/{logo_id}")
def delete_logo_history(brand: str, logo_id: str) -> dict[str, Any]:
    try:
        return brand_logos.delete_brand_logo_history(brand, logo_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
