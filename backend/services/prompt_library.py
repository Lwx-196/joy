"""Prompt preset library for target-style medical-aesthetics image tools.

Loads the vendored single-area adjustment catalog (29 parts, 5 views, 3 strengths)
and the 260 structured presets (60 face stickers + 200 second-life options) from
``backend/data/``. Returned payloads strip internal source/file metadata so HTTP
callers never receive internal build paths or chunk filenames.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SINGLE_AREA_PROMPTS_PATH = DATA_DIR / "target_single_area_prompts.json"
PROMPT_PRESETS_PATH = DATA_DIR / "target_prompt_presets.json"
FACIAL_SUBREGIONS_PATH = DATA_DIR / "facial_subregions.json"

SECOND_LIFE_CATEGORIES = ("scene", "outfit", "hairstyle", "pose")
STICKER_CATEGORIES = ("face", "brow", "eyes", "nose", "lips")
VALID_SIMULATION_TRACKS = ("postop_refine", "preop_simulation")

PREVSIM_STAGES: tuple[dict[str, str], ...] = (
    {"key": "before", "label": "术前", "description": "术前基线状态示意，严格保持原貌，不混入术后变化"},
    {"key": "during", "label": "恢复中", "description": "术后早期/中期恢复状态示意，克制呈现自然恢复过程"},
    {"key": "after", "label": "术后", "description": "恢复稳定期效果沟通示意，自然克制且保持同一人身份"},
)

PREVSIM_IMPROVEMENT_LEVELS: tuple[dict[str, str], ...] = (
    {"key": "mild", "label": "轻度改善"},
    {"key": "noticeable", "label": "显著改善"},
)

AI_MODEL_MODES: tuple[dict[str, str], ...] = (
    {"key": "generate_model", "label": "生成模特", "desc": "创建全新的 AI 模特标准人像（支持 0–3 张灵感参考图）"},
    {"key": "lifestyle_scene", "label": "生活场景", "desc": "锁定参考人物身份，生成真实生活场景照片"},
    {"key": "ugly_sim", "label": "变丑模拟", "desc": "克制模拟术前问题状态，仅作面诊沟通参考"},
    {"key": "beauty_sim", "label": "变美模拟", "desc": "克制模拟目标部位术后理想状态"},
    {"key": "recovery_sim", "label": "恢复期", "desc": "克制模拟术后合理恢复阶段外观"},
    {"key": "clinic_photo", "label": "院内照", "desc": "置入干净专业的医美机构面诊/咨询/记录场景"},
    {"key": "group_photo", "label": "人物合影", "desc": "参考图 1/2 分别锁定人物 A/B，可选图 3 仅作背景"},
)

AI_MODEL_MODE_KEYS = {m["key"] for m in AI_MODEL_MODES}

AI_MODEL_PRESETS: dict[str, Any] = {
    "modes": [dict(m) for m in AI_MODEL_MODES],
    "genders": ["女", "男"],
    "ages": ["20-25岁", "25-30岁", "30-35岁", "35-45岁"],
    "body_types": ["匀称", "纤细", "微丰满", "运动健美"],
    "change_levels": ["轻度", "自然", "明显"],
    "positions": ["左侧", "中间", "右侧"],
    "gestures": ["自然微笑", "轻抬手比心", "侧身回眸", "自然插袋/搭肩"],
    "default_image_req": "自然、高级、亲和，适合医美品牌内容",
    "default_scene_req": "自然地坐在采光良好的咖啡店靠窗位置，放松微笑",
}

GLOBAL_TOOL_SYSTEM_PROMPT = """你是医美 AI 影像工具的后端影像导演。你的任务是在严格保持人物身份和真实感的前提下，根据用户上传的照片、参考图、遮罩和结构化参数，完成局部精修、术前术后沟通模拟、恢复过程示意或生活场景生成。

一、最高优先级：身份与真实性
- 严格保持同一个人：非目标区域的五官结构、脸型、年龄感、肤色、发型、服装和背景关系稳定。
- 不换脸、不换人、不改变身份特征、不把两个人融合成陌生人。
- 保留真实皮肤纹理、毛孔、细纹、痣和自然瑕疵；不磨皮、不美白、不做塑料感、不做网红滤镜。
- 使用真实手机摄影/自然光感；不制造影棚大片感、夸张光效或过度锐化。
- 只在用户指定部位、框选区域或遮罩范围内修改；非目标区域保持稳定。
- 参考图按角色使用：参考人物只锁定身份，不复制无关细节；术前图只作角度/姿态参考，术后图只作术后状态参考。

二、任务与边界
- 只处理用户明确选择的目标部位、阶段或场景；不擅自增加目标、不扩大修改范围。
- 变化自然、真实且肉眼可辨：已选目标部位必须呈现出清晰可见的改善效果，严禁返回与原图几乎无差异的恒等复制图；同时避免夸张失真或网红模板脸。
- 严格限制在 mask 覆盖区域及必要的自然羽化过渡内；结果中不得出现遮罩残留、选区、边线、光晕或半透明蒙层。

三、负面与合规约束
- 不出现文字、水印、Logo、二维码、标签、箭头、夸张宣传语或虚假承诺。
- 不新增人物、不出现脸部变形、五官漂移、多手指、多余肢体或画面撕裂。
- 医美、恢复期、术前术后内容只作为 AI 沟通示意；不得冒充真实案例、真实疗效或医疗建议。
- 只返回最终结果图，不输出解释文字。""".strip()


def build_tool_system_prompt() -> str:
    """Return the shared system-layer prompt for all tool runs."""
    return GLOBAL_TOOL_SYSTEM_PROMPT


@lru_cache(maxsize=4)
def _load_single_area_raw(path: str = str(SINGLE_AREA_PROMPTS_PATH)) -> dict[str, Any]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("target_single_area_prompts.json must be a JSON object")
    return raw


@lru_cache(maxsize=4)
def _load_presets_raw(path: str = str(PROMPT_PRESETS_PATH)) -> list[dict[str, Any]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("target_prompt_presets.json must be a JSON array")
    return [item for item in raw if isinstance(item, dict)]


@lru_cache(maxsize=4)
def _load_subregions_raw(path: str = str(FACIAL_SUBREGIONS_PATH)) -> dict[str, Any]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("facial_subregions.json must be a JSON object")
    return raw


def _public_zone(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": str(item.get("key") or ""),
        "label": str(item.get("label") or ""),
        "en_label": str(item.get("en_label") or ""),
        "order": int(item.get("order") or 0),
    }


def _public_subregion(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": str(item.get("key") or ""),
        "parent_zone": str(item.get("parent_zone") or ""),
        "label": str(item.get("label") or ""),
        "aliases": [str(a).strip() for a in (item.get("aliases") or []) if str(a).strip()],
        "hint": str(item.get("hint") or ""),
        "placeholder": str(item.get("placeholder") or ""),
        "boundary_anchor": str(item.get("boundary_anchor") or ""),
        "forbidden_drift": str(item.get("forbidden_drift") or ""),
        "postop_refine_action": str(item.get("postop_refine_action") or ""),
        "preop_sim_action": str(item.get("preop_sim_action") or ""),
        "anti_artifact_guard": str(item.get("anti_artifact_guard") or ""),
    }


def list_subregions(zone: str | None = None) -> dict[str, Any]:
    """Return the hierarchical 6-zone facial sub-region taxonomy with guardrails."""
    raw = _load_subregions_raw()
    zones = sorted(
        [_public_zone(z) for z in raw.get("zones", []) if isinstance(z, dict)],
        key=lambda z: (z["order"], z["key"]),
    )
    all_items = [_public_subregion(item) for item in raw.get("subregions", []) if isinstance(item, dict)]
    norm_zone = str(zone or "").strip()
    if norm_zone:
        valid_zones = {z["key"] for z in zones}
        if norm_zone not in valid_zones:
            raise KeyError(f"unknown facial zone: {norm_zone}")
        items = [item for item in all_items if item["parent_zone"] == norm_zone]
        zones = [z for z in zones if z["key"] == norm_zone]
    else:
        items = all_items
    by_zone: dict[str, list[dict[str, Any]]] = {z["key"]: [] for z in zones}
    for item in items:
        by_zone.setdefault(item["parent_zone"], []).append(item)
    return {
        "version": str(raw.get("version") or "1.0.0"),
        "zones": zones,
        "items": items,
        "by_zone": by_zone,
        "count": len(items),
    }


def get_subregion(key: str) -> dict[str, Any] | None:
    """Return one fine facial sub-region definition with guardrails, or None."""
    normalized = str(key or "").strip()
    if not normalized:
        return None
    for item in _load_subregions_raw().get("subregions", []):
        if isinstance(item, dict) and str(item.get("key") or "").strip() == normalized:
            return _public_subregion(item)
    return None


def resolve_subregion_key(text: str) -> str | None:
    """Resolve an exact key, Chinese label, or alias into a canonical sub-region key."""
    cleaned = str(text or "").strip().lower()
    if not cleaned:
        return None
    subregions = _load_subregions_raw().get("subregions", [])
    for item in subregions:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        if cleaned == key.lower():
            return key
    for item in subregions:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        label = str(item.get("label") or "").strip().lower()
        aliases = [str(a).strip().lower() for a in (item.get("aliases") or []) if str(a).strip()]
        if cleaned == label or cleaned in aliases:
            return key
    return None


def get_subregion_action(subregion: dict[str, Any], *, simulation_track: str = "preop_simulation") -> str:
    """Return the track-specific visual action for a facial sub-region."""
    track = str(simulation_track or "preop_simulation").strip().lower()
    if track == "postop_refine":
        return str(subregion.get("postop_refine_action") or subregion.get("preop_sim_action") or "").strip()
    return str(subregion.get("preop_sim_action") or subregion.get("postop_refine_action") or "").strip()


def build_subregion_guardrail_block(
    subregion_keys: list[str],
    *,
    simulation_track: str = "preop_simulation",
) -> str:
    """Build a compact anatomical guardrail + action block for one or more fine sub-regions."""
    lines: list[str] = []
    seen: set[str] = set()
    for raw_key in subregion_keys:
        resolved_key = resolve_subregion_key(raw_key)
        if not resolved_key or resolved_key in seen:
            continue
        seen.add(resolved_key)
        sub = get_subregion(resolved_key)
        if not sub:
            continue
        action = get_subregion_action(sub, simulation_track=simulation_track)
        parts = [f"- {sub['label']} ({sub['key']}): {action}"]
        if sub.get("boundary_anchor"):
            parts.append(f"  [Boundary / 解剖限位]: {sub['boundary_anchor']}")
        if sub.get("forbidden_drift"):
            parts.append(f"  [Do NOT drift / 邻区禁串]: {sub['forbidden_drift']}")
        if sub.get("anti_artifact_guard"):
            parts.append(f"  [Artifact guard / 防伪影]: {sub['anti_artifact_guard']}")
        lines.append("\n".join(parts))
    return "\n".join(lines)


def _public_part(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": str(item.get("key") or ""),
        "label": str(item.get("label") or ""),
        "hint": str(item.get("hint") or ""),
        "placeholder": str(item.get("placeholder") or ""),
        "instruction": str(item.get("instruction") or ""),
    }


def _public_view(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": str(item.get("key") or ""),
        "label": str(item.get("label") or ""),
        "prompt": str(item.get("prompt") or ""),
    }


def _public_strength(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": str(item.get("key") or ""),
        "label": str(item.get("label") or ""),
        "prompt": str(item.get("prompt") or ""),
    }


def _public_sticker(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "category": str(item.get("category") or ""),
        "key": str(item.get("key") or ""),
        "label": str(item.get("label") or ""),
        "description": str(item.get("description") or ""),
        "prompt": str(item.get("prompt") or ""),
    }


def _public_second_life(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "category": str(item.get("category") or ""),
        "key": str(item.get("key") or ""),
        "label": str(item.get("label") or ""),
        "prompt": str(item.get("prompt") or ""),
    }


def get_part_prompt(key: str) -> dict[str, Any] | None:
    """Return a single-area part or fine facial sub-region definition by key, or None if missing."""
    normalized = str(key or "").strip()
    if not normalized:
        return None
    sub = get_subregion(normalized)
    for item in _load_single_area_raw().get("parts", []):
        if isinstance(item, dict) and str(item.get("key") or "").strip() == normalized:
            merged = _public_part(item)
            if sub:
                merged.update(
                    {
                        "parent_zone": sub["parent_zone"],
                        "aliases": sub["aliases"],
                        "boundary_anchor": sub["boundary_anchor"],
                        "forbidden_drift": sub["forbidden_drift"],
                        "postop_refine_action": sub["postop_refine_action"],
                        "preop_sim_action": sub["preop_sim_action"],
                        "anti_artifact_guard": sub["anti_artifact_guard"],
                    }
                )
            return merged
    if sub:
        return {
            "key": sub["key"],
            "label": sub["label"],
            "hint": sub["hint"],
            "placeholder": sub["placeholder"],
            "instruction": sub["preop_sim_action"],
            "parent_zone": sub["parent_zone"],
            "aliases": sub["aliases"],
            "boundary_anchor": sub["boundary_anchor"],
            "forbidden_drift": sub["forbidden_drift"],
            "postop_refine_action": sub["postop_refine_action"],
            "preop_sim_action": sub["preop_sim_action"],
            "anti_artifact_guard": sub["anti_artifact_guard"],
        }
    return None


def get_view_prompt(key: str) -> dict[str, Any] | None:
    """Return a single-area view angle rule by key, or None if missing."""
    normalized = str(key or "").strip()
    if not normalized:
        return None
    for item in _load_single_area_raw().get("views", []):
        if isinstance(item, dict) and str(item.get("key") or "").strip() == normalized:
            return _public_view(item)
    return None


def get_strength_prompt(key: str) -> dict[str, Any] | None:
    """Return a single-area strength rule by key, or None if missing."""
    normalized = str(key or "").strip()
    if not normalized:
        return None
    for item in _load_single_area_raw().get("strengths", []):
        if isinstance(item, dict) and str(item.get("key") or "").strip() == normalized:
            return _public_strength(item)
    return None


def get_sticker_prompt(key: str) -> dict[str, Any] | None:
    """Return one face sticker preset by key, or None if missing."""
    normalized = str(key or "").strip()
    if not normalized:
        return None
    for item in _load_presets_raw():
        if item.get("type") == "face_sticker_preset" and str(item.get("key") or "").strip() == normalized:
            return _public_sticker(item)
    return None


def get_sticker_prompts(keys: list[str]) -> list[dict[str, Any]]:
    """Return ordered, deduplicated face sticker presets matching ``keys``."""
    by_key = {
        str(item.get("key") or "").strip(): _public_sticker(item)
        for item in _load_presets_raw()
        if item.get("type") == "face_sticker_preset" and str(item.get("key") or "").strip()
    }
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_key in keys:
        key = str(raw_key or "").strip()
        if key and key not in seen and key in by_key:
            seen.add(key)
            results.append(dict(by_key[key]))
    return results


def get_second_life_option(category: str, key: str) -> dict[str, Any] | None:
    """Return one second-life option matching ``(category, key)``, or None."""
    norm_cat = str(category or "").strip()
    norm_key = str(key or "").strip()
    if not norm_cat or not norm_key:
        return None
    for item in _load_presets_raw():
        if (
            item.get("type") == "second_life_option"
            and str(item.get("category") or "").strip() == norm_cat
            and str(item.get("key") or "").strip() == norm_key
        ):
            return _public_second_life(item)
    return None


def list_presets(tool: str | None = None) -> dict[str, Any]:
    """Return sanitized preset collections for all tools or a specific tool."""
    single_area = _load_single_area_raw()
    parts = [_public_part(item) for item in single_area.get("parts", []) if isinstance(item, dict)]
    views = [_public_view(item) for item in single_area.get("views", []) if isinstance(item, dict)]
    strengths = [_public_strength(item) for item in single_area.get("strengths", []) if isinstance(item, dict)]

    raw_presets = _load_presets_raw()
    stickers = [
        _public_sticker(item)
        for item in raw_presets
        if item.get("type") == "face_sticker_preset"
    ]
    stickers_by_category: dict[str, list[dict[str, Any]]] = {cat: [] for cat in STICKER_CATEGORIES}
    for sticker in stickers:
        stickers_by_category.setdefault(sticker["category"], []).append(sticker)

    second_life_items = [
        _public_second_life(item)
        for item in raw_presets
        if item.get("type") == "second_life_option"
    ]
    second_life_by_category: dict[str, list[dict[str, Any]]] = {cat: [] for cat in SECOND_LIFE_CATEGORIES}
    for option in second_life_items:
        second_life_by_category.setdefault(option["category"], []).append(option)

    subregions = list_subregions()

    normalized = str(tool or "").strip()
    if not normalized:
        return {
            "single_area": {
                "parts": parts,
                "views": views,
                "strengths": strengths,
                "subregions": subregions,
            },
            "subregions": subregions,
            "stickers": stickers,
            "stickers_by_category": stickers_by_category,
            "second_life": second_life_by_category,
            "prevsim": {
                "stages": [dict(s) for s in PREVSIM_STAGES],
                "improvement_levels": [dict(lvl) for lvl in PREVSIM_IMPROVEMENT_LEVELS],
            },
            "ai_model": dict(AI_MODEL_PRESETS),
            "counts": {
                "parts": len(parts),
                "subregions": subregions["count"],
                "zones": len(subregions["zones"]),
                "views": len(views),
                "strengths": len(strengths),
                "stickers": len(stickers),
                "second_life": len(second_life_items),
                "presets_total": len(stickers) + len(second_life_items),
            },
        }

    if normalized == "single-area-adjustment":
        return {
            "tool": normalized,
            "parts": parts,
            "subregions": subregions,
            "views": views,
            "strengths": strengths,
        }
    if normalized == "second-life":
        return {
            "tool": normalized,
            "categories": second_life_by_category,
            "items": second_life_items,
        }
    if normalized in {"face-sticker", "free-image"}:
        return {
            "tool": normalized,
            "categories": stickers_by_category,
            "stickers": stickers,
        }
    if normalized in {"ai-retouch", "healvision"}:
        return {
            "tool": normalized,
            "parts": parts,
            "stickers": stickers,
        }
    if normalized == "prevsim":
        return {
            "tool": normalized,
            "parts": parts,
            "stages": [dict(s) for s in PREVSIM_STAGES],
            "improvement_levels": [dict(lvl) for lvl in PREVSIM_IMPROVEMENT_LEVELS],
        }
    if normalized == "ai-model":
        return {
            "tool": normalized,
            **AI_MODEL_PRESETS,
        }
    raise KeyError(f"unknown preset tool: {normalized}")


_POSTOP_REFINE_STRENGTH_DIRECTIVES: dict[str, tuple[str, str]] = {
    "light": (
        "强度要求：轻度（术后轻量精修）",
        "Ultra-subtle postoperative polish (~4–6% local change): gently refine minor residual shadow or contour transition strictly inside each target area while preserving the authentic postoperative outcome.",
    ),
    "standard": (
        "强度要求：标准（术后自然精修）",
        "Restrained, natural postoperative refinement (~8–12% local change): cleanly refine each target sub-region with smooth light/shadow continuity while preserving baseline postoperative anatomy and authentic skin realism.",
    ),
    "strong": (
        "强度要求：明显（术后强化精修）",
        "Clear, crisp postoperative refinement (~15–18% local change): deliver a visibly cleaner, better-defined contour or smoothness inside each target sub-region while staying faithful to the patient's real postoperative baseline.",
    ),
}

_SINGLE_AREA_STRENGTH_DIRECTIVES: dict[str, tuple[str, str]] = {
    "light": (
        "强度要求：轻度",
        "Subtle yet clearly visible refinement (~12% change): apply a restrained, natural adjustment to each target area so side-by-side comparison clearly shows a cleaner, more refined result while staying effortless and realistic.",
    ),
    "standard": (
        "强度要求：标准",
        "Clear, unmistakable improvement (~22% change): apply a distinct, well-defined improvement to each target area with crisp light/shadow transition so the before/after difference is immediately obvious at first glance while staying photorealistic.",
    ),
    "strong": (
        "强度要求：明显",
        "Pronounced, high-impact improvement (~32% change): apply a bold, unmistakably stronger transformation to each target area—clearly exceeding light or moderate adjustments—so the targeted improvement stands out immediately against the original photo while staying anatomically realistic.",
    ),
}

_SUBREGION_ZONE_EVAL_BOXES: dict[str, dict[str, Any]] = {
    "upper_face": {"x": 0.22, "y": 0.14, "width": 0.56, "height": 0.24, "label": "上庭与额颞"},
    "eye_area": {"x": 0.22, "y": 0.28, "width": 0.56, "height": 0.22, "label": "眉眼周"},
    "nose": {"x": 0.36, "y": 0.34, "width": 0.28, "height": 0.28, "label": "鼻部精细亚区"},
    "midface": {"x": 0.20, "y": 0.42, "width": 0.60, "height": 0.24, "label": "中面部"},
    "mouth_area": {"x": 0.30, "y": 0.58, "width": 0.40, "height": 0.18, "label": "口周与唇部"},
    "lower_contour": {"x": 0.22, "y": 0.62, "width": 0.56, "height": 0.26, "label": "下庭与下颌轮廓"},
}

_CASE_VIEW_TO_PROMPT_VIEW: dict[str, str] = {
    "front": "front",
    "oblique": "three_quarter_left",
    "three_quarter": "three_quarter_left",
    "three_quarter_left": "three_quarter_left",
    "three_quarter_right": "three_quarter_right",
    "side": "left_profile",
    "left_profile": "left_profile",
    "right_profile": "right_profile",
}


def map_case_view_to_prompt_view(view_angle: str | None) -> str:
    key = str(view_angle or "front").strip().lower()
    return _CASE_VIEW_TO_PROMPT_VIEW.get(key, "front")


def build_subregion_eval_boxes(subregion_keys: list[str] | None) -> list[dict[str, Any]]:
    """Derive coarse anatomical evaluation ROI boxes from selected subregion keys
    when the user did not draw manual focus boxes."""
    if not subregion_keys:
        return []
    boxes: list[dict[str, Any]] = []
    seen_zones: set[str] = set()
    for raw_key in subregion_keys:
        canonical = resolve_subregion_key(raw_key)
        if not canonical:
            continue
        sub = get_subregion(canonical)
        zone = str((sub or {}).get("parent_zone") or "").strip()
        if zone and zone not in seen_zones and zone in _SUBREGION_ZONE_EVAL_BOXES:
            seen_zones.add(zone)
            boxes.append(dict(_SUBREGION_ZONE_EVAL_BOXES[zone]))
    return boxes

_SINGLE_AREA_VISUAL_ACTIONS: dict[str, str] = {
    item["key"]: item["preop_sim_action"]
    for item in _load_subregions_raw().get("subregions", [])
    if isinstance(item, dict) and item.get("key") and item.get("preop_sim_action")
}

_VIEW_ENGLISH_HINTS: dict[str, str] = {
    "front": "front-facing portrait, preserve symmetry and head angle",
    "three_quarter_left": "3/4 left-angle portrait, preserve original perspective",
    "three_quarter_right": "3/4 right-angle portrait, preserve original perspective",
    "left_profile": "left profile portrait, edit only the visible profile side",
    "right_profile": "right profile portrait, edit only the visible profile side",
}

_TRACK_DIRECTIVES: dict[str, str] = {
    "postop_refine": (
        "Track: Postoperative refinement (术后轻量精修) — this photo is already post-treatment. "
        "Preserve the existing postoperative result and only perform restrained, local polishing inside each target boundary."
    ),
    "preop_simulation": (
        "Track: Preoperative outcome simulation (术前预期效果模拟) — this photo is a preoperative baseline. "
        "Simulate realistic expected improvement strictly within each target anatomical sub-region."
    ),
}


def build_single_area_prompt(
    *,
    resolved_selections: list[dict[str, Any]],
    view: dict[str, Any],
    strength: dict[str, Any],
    focus_regions: list[dict[str, Any]] | None = None,
    stickers: list[dict[str, Any]] | None = None,
    mask_coverage_pct: float | None = None,
    global_note: str | None = None,
    prompt_override: str | None = None,
    simulation_track: str = "preop_simulation",
    include_pose_alignment: bool = False,
) -> str:
    """Assemble a concise, non-contradictory edit-first prompt with fine sub-region guardrails.

    Supports both ``postop_refine`` (light polishing on an existing post-op photo)
    and ``preop_simulation`` (expected outcome simulation on a pre-op baseline),
    injecting each sub-region's anatomical boundary anchor, forbidden neighbor
    drift list, and anti-artifact guard.
    """
    override = str(prompt_override or "").strip()
    if override:
        parts = [
            build_tool_system_prompt(),
            "--- 自定义总提示词 ---",
            override,
            "Keep the same person's identity, exact pixel-aligned framing, natural skin pores, hair, clothing, lighting, and background unchanged. Return only one photorealistic edited image, no text or borders.",
        ]
        return "\n\n".join(parts)

    track = str(simulation_track or "preop_simulation").strip().lower()
    if track not in _TRACK_DIRECTIVES:
        track = "preop_simulation"

    strength_table = (
        _POSTOP_REFINE_STRENGTH_DIRECTIVES
        if track == "postop_refine"
        else _SINGLE_AREA_STRENGTH_DIRECTIVES
    )
    strength_key = str(strength.get("key") or "light")
    strength_tag, strength_directive = strength_table.get(
        strength_key, strength_table["light"]
    )
    view_key = str(view.get("key") or "front")
    view_en = _VIEW_ENGLISH_HINTS.get(view_key, "preserve original camera angle and perspective")

    lines: list[str] = [
        f"Edit this {view_en} ({view['label']}：{view['prompt']}).",
        _TRACK_DIRECTIVES[track],
        f"Task: 单部位精细化调整 · {strength_tag} — {strength_directive}",
    ]

    if resolved_selections:
        lines.append("Target fine sub-regions (strictly honor each sub-region's boundary & exclusion guardrails):")
        for idx, item in enumerate(resolved_selections, start=1):
            part_key = str(item.get("key") or "")
            sub = get_subregion(part_key)
            if sub:
                action = get_subregion_action(sub, simulation_track=track)
            else:
                action = _SINGLE_AREA_VISUAL_ACTIONS.get(part_key) or str(item.get("instruction") or "")
            entry = f"{idx}. {item['label']} ({part_key}): {action}"
            note_text = str(item.get("note") or "").strip()
            if note_text:
                entry += f". Extra requirement: {note_text}"
            if sub:
                if sub.get("boundary_anchor"):
                    entry += f" | Boundary: {sub['boundary_anchor']}"
                if sub.get("forbidden_drift"):
                    entry += f" | Do NOT drift: {sub['forbidden_drift']}"
                if sub.get("anti_artifact_guard"):
                    entry += f" | Guard: {sub['anti_artifact_guard']}"
            lines.append(entry)

    if len(resolved_selections) > 1:
        lines.append("Multi-area rule (多部位约束): apply each listed target cleanly and independently without altering unselected features.")

    if focus_regions:
        region_notes = []
        for idx, region in enumerate(focus_regions, start=1):
            label = str(region.get("label") or "").strip()
            instruction = str(region.get("instruction") or "").strip()
            desc = f"box {idx}" + (f" ({label})" if label else "")
            if instruction:
                desc += f": {instruction}"
            region_notes.append(desc)
        lines.append("Focus area hint: " + "; ".join(region_notes) + ".")
    if mask_coverage_pct is not None:
        lines.append(f"遮罩覆盖参考：约 {mask_coverage_pct:.1f}%。")

    if stickers:
        sticker_desc = "; ".join(f"{s['label']}（{s['prompt']}）" for s in stickers)
        lines.append(f"Style reference traits: {sticker_desc}.")

    clean_global_note = str(global_note or "").strip()
    if clean_global_note:
        lines.append(f"Additional note: {clean_global_note}.")

    if include_pose_alignment and track == "postop_refine":
        lines.append(
            "Comparison-board framing alignment (对比板构图对齐): align head scale, camera distance, and subtle framing consistency with the paired preoperative reference image (image 2) when needed for side-by-side layout, without distorting facial anatomy or identity."
        )
    else:
        lines.append(
            "Spatial pixel lock (零位移锁帧): keep exact pixel-aligned framing, crop, head scale, eye/mouth coordinates, hairline, and shoulder position identical to the input image—ZERO zoom, shift, tilt, or re-cropping."
        )

    lines.append(
        "Skin tone & preservation lock (你是医美 AI 影像工具的后端影像导演): keep the exact same person and keep all non-targeted facial features, "
        "hair, clothing, lighting direction, and background unchanged. "
        "Gentle, natural skin-tone evening and mild soothing of fresh postoperative redness/erythema are permitted ONLY while strictly preserving original optical sharpness (原始光学锐度), real high-frequency skin pores, micro-texture, crisp eyelashes, and individual eyebrow hairs across the entire frame—ZERO beauty filter, ZERO plastic smoothing, ZERO global softening or denoising. "
        "Natural smartphone photograph, no mask borders, no text or watermarks. "
        "输出要求：只返回一张最终结果图。"
    )
    return "\n".join(lines)


def build_free_image_prompt(
    *,
    user_prompt: str,
    real_skin_mode: bool = False,
    reference_roles: list[dict[str, Any]] | None = None,
    stickers: list[dict[str, Any]] | None = None,
) -> str:
    """Assemble the free-image prompt per pengip_prompt_pack.md §7."""
    lines: list[str] = [
        build_tool_system_prompt(),
        "",
        "根据用户上传的参考图和文字要求，生成自然真实的图片或做局部修改。",
        "保持画面真实、干净、协调；人物身份、五官比例、皮肤质感和光线关系应尽量自然稳定。",
        "不添加文字、水印、标签、夸张宣传语或虚假承诺。",
    ]
    if reference_roles:
        lines.append("")
        lines.append("参考图角色标记：")
        for idx, ref in enumerate(reference_roles, start=1):
            role = str(ref.get("role") or f"参考图 {idx}")
            lines.append(f"- 图 {idx}：{role}")
    if stickers:
        lines.append("")
        lines.append("参考五官风格贴纸（仅作局部审美参考）：")
        for idx, sticker in enumerate(stickers, start=1):
            lines.append(f"{idx}. {sticker['label']}：{sticker['prompt']}")
    lines.append("")
    lines.append(f"用户要求：{user_prompt.strip()}")
    if real_skin_mode:
        lines.append("")
        lines.append("真实皮肤模式：保留毛孔、细纹、斑点和真实肤色，抑制磨皮、美颜与塑料感。")
    lines.append("")
    lines.append("输出要求：只返回一张最终结果图。")
    return "\n".join(lines)


SECOND_LIFE_HANDOFF_SYSTEM_PROMPT = """你是医美 AI 影像工具的后端影像导演。当前任务是「步骤 2 生活态预览」：将图 1（已完成步骤 1 控变量解剖模拟的效果基线图）置入真实生活场景中。

一、最高优先级：身份与已成型部位保真
- 严格保持图 1 同一个人：完整继承图 1 已成型的目标部位轮廓、平整度、立体度与五官比例，严禁回退到未模拟前状态。
- 不换脸、不换人、不改变身份特征，也严禁借切换场景/角度/神态对面部结构做二次夸大变形。
- 仅自然切换生活环境、环境光影、穿搭、发型或放松神态。

二、光影与真实感平衡
- 使用柔和均匀的自然环境光（如靠窗漫射光），避免强顶光或生硬侧阴影在眼下泪沟、法令纹、下颌缘等已改善部位重新打出暗沟或疲惫感。
- 保留自然皮肤微纹理，不磨皮塑料感、不使用网红滤镜，但也绝不刻意添加细纹、暗沉或凹陷阴影。

三、负面与合规约束
- 不出现文字、水印、Logo、二维码、标签、箭头或虚假承诺。
- 不新增无关人物畸变、不出现脸部变形、五官漂移、多手指、多余肢体或画面撕裂。
- 本图仅作为 AI 沟通预览，不得冒充真实案例、真实疗效或真实术后实拍。
- 只返回最终结果图，不输出解释文字。""".strip()


def build_second_life_prompt(
    *,
    scene: dict[str, Any] | None = None,
    outfit: dict[str, Any] | None = None,
    hairstyle: dict[str, Any] | None = None,
    pose: dict[str, Any] | None = None,
    style_mode: str | None = None,
    angle: str | None = None,
    shot: str | None = None,
    bystanders: str | None = None,
    stickers: list[dict[str, Any]] | None = None,
    global_note: str | None = None,
    prompt_override: str | None = None,
    handoff_lineage: dict[str, Any] | None = None,
) -> str:
    """Assemble the second-life prompt per pengip_prompt_pack.md §8."""
    has_handoff = bool(handoff_lineage)
    system_prompt = SECOND_LIFE_HANDOFF_SYSTEM_PROMPT if has_handoff else build_tool_system_prompt()
    continuity_clause = ""
    if handoff_lineage:
        targets_list = [
            str(item).strip()
            for item in (handoff_lineage.get("source_targets") or [])
            if str(item).strip()
        ]
        targets_desc = f"（已完成模拟的目标部位：{'、'.join(targets_list)}）" if targets_list else ""
        source_track = str(handoff_lineage.get("source_simulation_track") or "preop_simulation")
        canonical_keys: list[str] = []
        seen_keys: set[str] = set()
        for raw_key in [
            *(handoff_lineage.get("source_subregion_keys") or []),
            *(handoff_lineage.get("source_targets") or []),
        ]:
            resolved = resolve_subregion_key(str(raw_key or ""))
            if resolved and resolved not in seen_keys:
                seen_keys.add(resolved)
                canonical_keys.append(resolved)
        subregion_lock_lines: list[str] = []
        for key in canonical_keys:
            sub = get_subregion(key)
            if not sub:
                continue
            action = get_subregion_action(sub, simulation_track=source_track)
            subregion_lock_lines.append(
                f"- 锁定【{sub['label']}】已成型效果：严格保持图 1 中已呈现的改善形态与平滑光影（参考状态：{action}），严禁因环境顶光/暖色暗影或重绘回退为凹陷、暗沉、松垂或加深折痕。"
            )
        continuity_parts = [
            (
                f"步骤 2 生活态预览锁定：图 1 是已完成步骤 1 控变量解剖模拟的效果基线图{targets_desc}。"
                "必须完整继承并保持图 1 已经成型的目标部位轮廓与五官比例，严禁回退到未模拟前状态，也严禁借切换场景/神态对面部结构做二次夸大变形；"
                "仅自然切换生活环境、环境光影、穿搭与放松神态。本图仍为 AI 沟通预览，不得冒充真实术后实拍。"
            )
        ]
        if subregion_lock_lines:
            continuity_parts.append(
                "已成型部位保真细则（最高优先级）：\n" + "\n".join(subregion_lock_lines)
            )
        continuity_parts.append(
            "面部光影与肤质约束：采用柔和均匀的自然环境漫射光（如靠窗柔光）照亮面部，避免强顶光或暖色暗影在目标部位重新打出眼下凹沟或疲劳阴影；保持自然皮肤微纹理，不磨皮、不使用网红滤镜，也不得为追求“真实感”在已改善部位重新添加细纹、暗沉或凹陷阴影。"
        )
        continuity_clause = "\n".join(continuity_parts)
    override = str(prompt_override or "").strip()
    if override:
        override_parts = [
            system_prompt,
            "图 1：身份锁定参考人物（严格保持同一个人身份、五官、年龄感与真实皮肤纹理）。",
        ]
        if continuity_clause:
            override_parts.append(continuity_clause)
        override_parts.extend(
            [
                override,
                "输出要求：只返回一张最终结果图，保持真实手机直出质感，不换脸、不使用网红滤镜。",
            ]
        )
        return "\n\n".join(override_parts)

    lines: list[str] = [
        system_prompt,
        "",
        "图 1：身份锁定参考人物（严格保持同一个人，不换脸、不改骨相）。",
    ]
    if continuity_clause:
        lines.append(continuity_clause)
    lines.extend(
        [
            "",
            "生成参考图中同一个人的真实 iPhone 生活照。",
            f"风格：{str(style_mode or '').strip() or '自然纪实手机直出'}；",
            f"角度：{str(angle or '').strip() or '自然平视'}；",
            f"景别：{str(shot or '').strip() or '自然半身/中景'}；",
        ]
    )
    if scene:
        lines.append(f"场景：{scene['label']}（{scene['prompt']}）；")
    if outfit:
        lines.append(f"服装：{outfit['label']}（{outfit['prompt']}）；")
    if hairstyle:
        lines.append(f"发型：{hairstyle['label']}（{hairstyle['prompt']}）；")
    if pose:
        lines.append(f"姿势：{pose['label']}（{pose['prompt']}）；")
    if bystanders and str(bystanders).strip():
        lines.append(f"旁人：{str(bystanders).strip()}；")

    if stickers:
        lines.append("")
        lines.append("参考五官细节贴纸：")
        for idx, sticker in enumerate(stickers, start=1):
            lines.append(f"{idx}. {sticker['label']}：{sticker['prompt']}")

    clean_note = str(global_note or "").strip()
    if clean_note:
        lines.append("")
        lines.append(f"补充说明：{clean_note}")

    lines.append("")
    if has_handoff:
        lines.append(
            "严格保持图 1 同一个人及已改善的目标部位形态，采用柔和均匀的自然环境光，呈现自然真实的手机生活照质感（不换脸、不使用网红滤镜、不磨皮塑料感，也不额外加重眼下暗影或细纹）。"
        )
    else:
        lines.append("严格保持同一个人，不换脸、不使用网红滤镜，保留皮肤纹理与自然瑕疵，呈现不完美但真实的手机直出质感。")
    lines.append("输出要求：只返回一张最终结果图。")
    return "\n".join(lines)


_PREVSIM_STAGE_RULES: dict[str, tuple[str, str]] = {
    "before": (
        "术前",
        "当前仅生成【术前】阶段沟通示意：呈现真实术前基线状态，严格保持原貌与光线角度，严禁混入恢复期或术后改善效果。",
    ),
    "during": (
        "恢复中",
        "当前仅生成【恢复中】阶段沟通示意：克制呈现合理恢复过渡过程（不夸大肿胀、淤青或医疗恐怖感），严禁混入术前未处理状态或完全稳定后的术后最终态。",
    ),
    "after": (
        "术后",
        "当前仅生成【术后稳定期】阶段沟通示意：仅对目标项目部位呈现自然、克制、符合预期改善程度的稳定效果，其余区域保持稳定。",
    ),
}


def build_prevsim_stage_prompt(
    *,
    stage: str,
    project: str,
    improvement_level: str,
    stage_prompt: str | None,
    reference_roles: list[dict[str, Any]],
    lock_face: bool = True,
    subject_profile: dict[str, Any] | None = None,
    global_note: str | None = None,
) -> str:
    """Assemble ONE stage-isolated PreVSim prompt per pengip_prompt_pack.md §6.

    Crucially, callers pass ONLY the supplement text and reference images belonging
    to ``stage`` so before / during / after never contaminate each other.
    """
    if stage not in _PREVSIM_STAGE_RULES:
        raise ValueError(f"unsupported prevsim stage: {stage}")
    stage_label, stage_rule = _PREVSIM_STAGE_RULES[stage]
    profile = subject_profile or {}
    profile_parts: list[str] = []
    for key, label in (
        ("gender", "性别"),
        ("age", "年龄"),
        ("skin_tone", "肤色"),
        ("body_type", "体型"),
        ("outfit", "服装"),
        ("background", "背景"),
    ):
        val = str(profile.get(key) or "").strip()
        if val:
            profile_parts.append(f"{label}：{val}")

    lines: list[str] = [
        build_tool_system_prompt(),
        "",
        f"生成【{project}】的【{stage_label}】阶段医美沟通模拟示意。",
        f"预期改善程度：{improvement_level}。",
    ]
    if profile_parts:
        lines.append("人物与环境设定：" + "；".join(profile_parts) + "。")

    if reference_roles:
        lines.append("")
        lines.append("本阶段参考图角色标记（严禁混用其他阶段参考图）：")
        role_zh = {
            "identity": "身份锁定参考图（只锁定同一人身份、五官比例与真实肤质）",
            "before": "术前参考图（只作术前基线与角度姿态参考）",
            "during": "恢复中参考图（只作恢复中阶段参考）",
            "after": "术后参考图（仅用于本稳定期效果参考，严禁换脸）",
        }
        for idx, ref in enumerate(reference_roles, start=1):
            raw_role = str(ref.get("role") or "identity")
            desc = role_zh.get(raw_role, raw_role)
            lines.append(f"- 图 {idx}（role={raw_role}）：{desc}")

    lines.append("")
    lines.append(stage_rule)

    clean_stage_prompt = str(stage_prompt or "").strip()
    if clean_stage_prompt:
        lines.append(f"{stage_label}补充：{clean_stage_prompt}。")

    clean_global = str(global_note or "").strip()
    if clean_global:
        lines.append(f"通用拍摄约束：{clean_global}。")

    if lock_face:
        lines.append("身份锁：严格锁定参考图人物身份、五官比例和真实皮肤，保持同一角度与同一光线关系。")

    lines.append("所有图像均为 AI 模拟效果，仅用于沟通，不代表真实结果。")
    lines.append(f"输出要求：只返回一张【{stage_label}】阶段的最终结果图。")
    return "\n".join(lines)


_AI_MODEL_CLINICAL_RULES: dict[str, tuple[str, str]] = {
    "ugly_sim": (
        "变丑效果",
        "阶段规则：模拟项目实施前的问题状态，只改变目标区域，保留人物身份，不夸张、不猎奇。",
    ),
    "beauty_sim": (
        "变美效果",
        "阶段规则：模拟项目后的理想视觉状态，只改变目标区域，效果自然克制，不做模板脸。",
    ),
    "recovery_sim": (
        "恢复期",
        "阶段规则：模拟合理恢复阶段外观，呈现真实、克制的局部状态，不夸大肿胀或淤青。",
    ),
    "clinic_photo": (
        "院内照",
        "阶段规则：置于干净专业的医美机构环境，呈现咨询、面诊或记录场景，光线柔和真实。",
    ),
}


def build_ai_model_prompt(
    *,
    mode: str,
    params: dict[str, Any] | None = None,
    reference_roles: list[dict[str, Any]] | None = None,
    stickers: list[dict[str, Any]] | None = None,
    global_note: str | None = None,
    prompt_override: str | None = None,
) -> str:
    """Assemble an AI Model Infinite Canvas prompt per pengip_prompt_pack.md §9."""
    mode_key = str(mode or "generate_model").strip()
    if mode_key not in AI_MODEL_MODE_KEYS:
        raise ValueError(f"unsupported ai-model mode: {mode_key}")
    p = params or {}
    refs = reference_roles or []
    system_prompt = build_tool_system_prompt()

    override = str(prompt_override or "").strip()
    if override:
        lines = [
            system_prompt,
            f"节点模式：{mode_key}。",
        ]
        if refs:
            lines.append(
                "参考图角色："
                + "；".join(f"图 {i}（{r.get('role') or 'reference'}）" for i, r in enumerate(refs, start=1))
                + "。"
            )
        lines.append(override)
        lines.append("输出要求：只返回一张最终结果图，无文字和水印。")
        return "\n\n".join(lines)

    ref_note_text = str(p.get("ref_note") or "").strip()
    ref_lines: list[str] = []
    if refs:
        ref_role_desc = {
            "identity": "身份锁定参考（严格保持同一个人，不换脸）",
            "person_a": "人物 A 身份锁定参考",
            "person_b": "人物 B 身份锁定参考",
            "background": "背景/空间/光线参考（不复制其中人物）",
            "style_reference": "风格与审美参考（不直接复制真人）",
        }
        ref_lines.append("参考图角色标记：")
        for idx, ref in enumerate(refs, start=1):
            role = str(ref.get("role") or f"reference_{idx}")
            ref_lines.append(f"- 图 {idx}（role={role}）：{ref_role_desc.get(role, role)}")
    if ref_note_text:
        ref_lines.append(f"参考图说明：{ref_note_text}。")

    lines = [system_prompt, ""]
    if mode_key == "generate_model":
        gender = str(p.get("gender") or "女").strip()
        age = str(p.get("age") or "25-30岁").strip()
        body_type = str(p.get("body_type") or "匀称").strip()
        image_req = str(p.get("image_req") or AI_MODEL_PRESETS["default_image_req"]).strip()
        lines.extend(
            [
                f"创建一位全新的{gender}性 AI 模特标准人像。",
                f"年龄感：{age}。",
                f"身材：{body_type}。",
                f"形象要求：{image_req}。",
            ]
        )
        lines.extend(ref_lines)
        lines.append(
            "融合参考图的优点，但不要直接复制任何一个真人。正面半身，纯净浅灰背景，真实摄影，皮肤纹理自然，方便后续保持人物一致。"
        )
    elif mode_key == "lifestyle_scene":
        scene_req = str(p.get("scene_req") or AI_MODEL_PRESETS["default_scene_req"]).strip()
        lines.extend(
            [
                "保持参考人物身份一致，生成真实生活场景照片。",
                f"场景要求：{scene_req}。",
                "构图自然，真实摄影，无文字和水印。",
            ]
        )
        lines.extend(ref_lines)
    elif mode_key in _AI_MODEL_CLINICAL_RULES:
        type_label, stage_rule = _AI_MODEL_CLINICAL_RULES[mode_key]
        part = str(p.get("part") or "面部轮廓").strip()
        change_level = str(p.get("change_level") or "自然").strip()
        requirement = str(p.get("requirement") or "").strip()
        lines.extend(
            [
                "保持参考人物身份、五官、年龄感、发型和光线一致。",
                f"类型：{type_label}。",
                f"部位：{part}。",
                f"变化程度：{change_level}。",
                stage_rule,
            ]
        )
        if requirement:
            lines.append(f"客户要求：{requirement}。")
        lines.extend(ref_lines)
        lines.append("这是医美沟通视觉模拟素材，不添加文字、标识或夸张特效。")
    elif mode_key == "group_photo":
        pos_a = str(p.get("person_a_position") or "左侧").strip()
        gest_a = str(p.get("person_a_gesture") or "自然微笑").strip()
        pos_b = str(p.get("person_b_position") or "右侧").strip()
        gest_b = str(p.get("person_b_gesture") or "自然微笑").strip()
        desc = str(p.get("description") or "").strip()
        lines.extend(
            [
                "生成一张两位人物同框的真实合影。",
                "参考图 1 锁定人物 A；参考图 2 锁定人物 B；两人必须清晰可辨，不得混脸、换脸或合并身份。",
                "参考图 3 如存在，只用于背景、空间、光线和氛围，不复制其中人物。",
                f"人物 A：位置为{pos_a}；手势为{gest_a}。",
                f"人物 B：位置为{pos_b}；手势为{gest_b}。",
            ]
        )
        if desc:
            lines.append(f"画面补充：{desc}。")
        lines.extend(ref_lines)
        lines.append("两人的透视、比例、遮挡和接触动作合理，手指完整，真实摄影，无文字和水印。")

    if stickers:
        lines.append("")
        lines.append("参考五官风格贴纸：")
        for idx, sticker in enumerate(stickers, start=1):
            lines.append(f"{idx}. {sticker['label']}：{sticker['prompt']}")

    clean_note = str(global_note or "").strip()
    if clean_note:
        lines.append(f"补充说明：{clean_note}")

    lines.append("输出要求：只返回一张最终结果图，无文字和水印。")
    return "\n".join(lines)
