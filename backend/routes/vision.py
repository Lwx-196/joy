"""HTTP routes for three-layer phase recognition and fine sub-region vision diagnosis."""
from __future__ import annotations

from fastapi import APIRouter

from ..models import VisionAnalyzeRequest, VisionAnalyzeResponse
from ..services import case_vision_analyzer

router = APIRouter(prefix="/api/vision", tags=["vision"])


@router.get("/status")
def get_vision_status() -> dict:
    return case_vision_analyzer.vision_status()


@router.post("/analyze-case-images", response_model=VisionAnalyzeResponse)
def post_analyze_case_images(payload: VisionAnalyzeRequest) -> dict:
    uploaded = [item.model_dump() for item in payload.images] if payload.images else None
    return case_vision_analyzer.analyze_case_images(
        case_id=payload.case_id,
        uploaded_images=uploaded,
        project_hint=payload.project_hint,
        on_low_confidence=payload.on_low_confidence,
        max_subregions=payload.max_subregions,
    )
