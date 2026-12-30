"""Per-brand custom logo storage, upload history, and resolution for case-workbench."""
from __future__ import annotations

import base64
import binascii
import io
import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from .. import db

BRAND_META: dict[str, dict[str, str]] = {
    "fumei": {
        "label": "芙美",
        "default_logo_path": "/Users/a1234/Desktop/芙美&莳美/芙美logo.png",
    },
    "shimei": {
        "label": "莳美",
        "default_logo_path": "/Users/a1234/Desktop/芙美&莳美/莳美设计/莳美LOGO:二维码/莳美LOGO白.jpg",
    },
}

BRAND_ALIASES: dict[str, str] = {
    "fumei": "fumei",
    "芙美": "fumei",
    "shimei": "shimei",
    "莳美": "shimei",
}

ALLOWED_FORMATS: dict[str, str] = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "WEBP": ".webp",
}

MAX_LOGO_BYTES = 10 * 1024 * 1024  # 10 MB
_LOGO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MANIFEST_LOCK = threading.Lock()


def normalize_brand_key(raw: str) -> str:
    key = BRAND_ALIASES.get(str(raw or "").strip().lower()) or BRAND_ALIASES.get(str(raw or "").strip())
    if not key or key not in BRAND_META:
        raise ValueError(f"unsupported brand: {raw!r} (expected one of {sorted(BRAND_META)})")
    return key


def _validate_logo_id(logo_id: str) -> str:
    cleaned = str(logo_id or "").strip()
    if not _LOGO_ID_RE.fullmatch(cleaned):
        raise ValueError(f"invalid logo_id: {logo_id!r}")
    return cleaned


def _sanitize_display_filename(raw_name: str | None, fallback: str) -> str:
    normalized = str(raw_name or "").replace("\\", "/").strip()
    name = Path(normalized).name.strip() if normalized else ""
    if not name or name in {".", ".."}:
        return fallback
    return name[:120]


def brand_logo_dir() -> Path:
    configured = os.environ.get("CASE_WORKBENCH_BRAND_LOGO_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return db.DB_PATH.parent / "brand-logos"


def _brand_history_dir(key: str) -> Path:
    return brand_logo_dir() / key


def _manifest_path(key: str) -> Path:
    return _brand_history_dir(key) / "history.json"


def _safe_item_file(key: str, stored_name: str) -> Path | None:
    if not stored_name or "/" in stored_name or "\\" in stored_name:
        return None
    hist_dir = _brand_history_dir(key)
    candidate = hist_dir / stored_name
    try:
        resolved_dir = hist_dir.resolve()
        resolved_file = candidate.resolve()
    except OSError:
        return None
    if resolved_file.parent != resolved_dir or not resolved_file.is_file():
        return None
    return resolved_file


def _write_manifest_unlocked(key: str, manifest: dict[str, Any]) -> None:
    hist_dir = _brand_history_dir(key)
    hist_dir.mkdir(parents=True, exist_ok=True)
    target = _manifest_path(key)
    tmp = target.with_name(f".history.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def _find_legacy_logo_files(key: str) -> list[Path]:
    root = brand_logo_dir()
    if not root.is_dir():
        return []
    found: list[Path] = []
    for ext in (".png", ".webp", ".jpg", ".jpeg"):
        candidate = root / f"{key}{ext}"
        if candidate.is_file():
            found.append(candidate)
    return found


def _load_manifest_unlocked(key: str) -> dict[str, Any]:
    manifest_file = _manifest_path(key)
    active_id: str | None = None
    raw_items: list[dict[str, Any]] = []
    manifest_existed = manifest_file.is_file()
    dirty = False

    if manifest_existed:
        try:
            data = json.loads(manifest_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw_active = data.get("active_id")
                active_id = str(raw_active) if isinstance(raw_active, str) and raw_active else None
                if isinstance(data.get("items"), list):
                    raw_items = [item for item in data["items"] if isinstance(item, dict)]
        except (OSError, json.JSONDecodeError):
            dirty = True

    # Self-heal: drop entries whose files were removed on disk
    valid_items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_items:
        item_id = str(item.get("id") or "").strip()
        stored_name = str(item.get("stored_name") or "").strip()
        if not item_id or not _LOGO_ID_RE.fullmatch(item_id) or item_id in seen_ids:
            dirty = True
            continue
        item_file = _safe_item_file(key, stored_name)
        if item_file is None:
            dirty = True
            continue
        seen_ids.add(item_id)
        try:
            stat = item_file.stat()
            size_bytes = int(item.get("size_bytes") or stat.st_size)
            uploaded_at = str(
                item.get("uploaded_at")
                or datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
            )
        except OSError:
            dirty = True
            continue
        valid_items.append(
            {
                "id": item_id,
                "filename": _sanitize_display_filename(item.get("filename"), stored_name),
                "stored_name": stored_name,
                "uploaded_at": uploaded_at,
                "size_bytes": size_bytes,
            }
        )

    # Seamlessly adopt any pre-history top-level `<brand>.<ext>` file
    legacy_files = _find_legacy_logo_files(key)
    if legacy_files:
        hist_dir = _brand_history_dir(key)
        hist_dir.mkdir(parents=True, exist_ok=True)
        for legacy in legacy_files:
            try:
                stat = legacy.stat()
                ts_ms = int(stat.st_mtime * 1000)
                item_id = f"legacy_{ts_ms}_{uuid.uuid4().hex[:6]}"
                stored_name = f"{item_id}{legacy.suffix.lower()}"
                dest = hist_dir / stored_name
                shutil.move(str(legacy), str(dest))
                entry = {
                    "id": item_id,
                    "filename": legacy.name,
                    "stored_name": stored_name,
                    "uploaded_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                    "size_bytes": int(stat.st_size),
                }
                valid_items.insert(0, entry)
                seen_ids.add(item_id)
                if active_id is None and not manifest_existed:
                    active_id = item_id
                dirty = True
            except OSError:
                continue

    if active_id is not None and active_id not in seen_ids:
        active_id = None
        dirty = True

    manifest = {"active_id": active_id, "items": valid_items}
    if dirty and (manifest_existed or valid_items):
        try:
            _write_manifest_unlocked(key, manifest)
        except OSError:
            pass
    return manifest


def find_custom_logo_path(brand: str) -> Path | None:
    try:
        key = normalize_brand_key(brand)
    except ValueError:
        return None
    with _MANIFEST_LOCK:
        manifest = _load_manifest_unlocked(key)
        active_id = manifest["active_id"]
        if not active_id:
            return None
        for item in manifest["items"]:
            if item["id"] == active_id:
                return _safe_item_file(key, item["stored_name"])
    return None


def find_default_logo_path(brand: str) -> Path | None:
    try:
        key = normalize_brand_key(brand)
    except ValueError:
        return None
    candidate = Path(BRAND_META[key]["default_logo_path"])
    return candidate if candidate.is_file() else None


def resolve_effective_logo_path(brand: str) -> tuple[Path | None, str]:
    custom = find_custom_logo_path(brand)
    if custom is not None:
        return custom, "custom"
    default = find_default_logo_path(brand)
    if default is not None:
        return default, "default"
    return None, "none"


def resolve_history_logo_path(brand: str, logo_id: str) -> Path | None:
    key = normalize_brand_key(brand)
    cleaned_id = _validate_logo_id(logo_id)
    with _MANIFEST_LOCK:
        manifest = _load_manifest_unlocked(key)
        for item in manifest["items"]:
            if item["id"] == cleaned_id:
                return _safe_item_file(key, item["stored_name"])
    return None


def _build_brand_logo_info_unlocked(key: str, manifest: dict[str, Any]) -> dict[str, Any]:
    meta = BRAND_META[key]
    active_id: str | None = manifest["active_id"]
    active_item: dict[str, Any] | None = None
    active_custom_path: Path | None = None

    history_payload: list[dict[str, Any]] = []
    for item in manifest["items"]:
        is_active = item["id"] == active_id
        if is_active:
            active_item = item
            active_custom_path = _safe_item_file(key, item["stored_name"])
        history_payload.append(
            {
                "id": item["id"],
                "filename": item["filename"],
                "logo_url": f"/api/brands/{key}/logo/history/{item['id']}",
                "uploaded_at": item["uploaded_at"],
                "size_bytes": item["size_bytes"],
                "is_active": is_active,
            }
        )

    default = find_default_logo_path(key)
    active_path = active_custom_path or default
    source = "custom" if active_custom_path else ("default" if default else "none")

    updated_at: str | None = None
    version_token: str | None = None
    filename: str | None = None
    if active_custom_path is not None and active_item is not None:
        updated_at = active_item["uploaded_at"]
        version_token = active_item["id"]
        filename = active_item["filename"]
    elif default is not None:
        filename = default.name
        try:
            mtime = default.stat().st_mtime
            version_token = str(int(mtime * 1000))
            updated_at = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
        except OSError:
            pass

    logo_url = (
        f"/api/brands/{key}/logo?v={version_token}"
        if active_path is not None and version_token
        else (f"/api/brands/{key}/logo" if active_path is not None else None)
    )
    return {
        "brand": key,
        "label": meta["label"],
        "source": source,
        "has_custom_logo": active_custom_path is not None,
        "has_default_logo": default is not None,
        "active_logo_id": active_id if active_custom_path is not None else None,
        "filename": filename,
        "logo_url": logo_url,
        "updated_at": updated_at,
        "history": history_payload,
    }


def get_brand_logo_info(brand: str) -> dict[str, Any]:
    key = normalize_brand_key(brand)
    with _MANIFEST_LOCK:
        manifest = _load_manifest_unlocked(key)
        return _build_brand_logo_info_unlocked(key, manifest)


def list_brand_logos() -> list[dict[str, Any]]:
    return [get_brand_logo_info(key) for key in BRAND_META]


def _decode_data_url(data_url: str) -> bytes:
    raw = str(data_url or "").strip()
    if not raw:
        raise ValueError("logo data_url is required")
    if "," in raw and raw.lower().startswith("data:"):
        _, b64_part = raw.split(",", 1)
    else:
        b64_part = raw
    try:
        decoded = base64.b64decode(b64_part, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"invalid base64 image data: {exc}") from exc
    if not decoded:
        raise ValueError("uploaded logo file is empty")
    if len(decoded) > MAX_LOGO_BYTES:
        raise ValueError("uploaded logo exceeds 10MB limit")
    return decoded


def save_custom_brand_logo(brand: str, *, data_url: str, filename: str | None = None) -> dict[str, Any]:
    key = normalize_brand_key(brand)
    raw_bytes = _decode_data_url(data_url)

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            img.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError(f"unsupported or corrupted image file: {exc}") from exc

    ext = ALLOWED_FORMATS.get(fmt)
    if not ext:
        raise ValueError(f"unsupported logo image format: {fmt or 'unknown'} (use PNG, JPG, or WebP)")

    now = datetime.now(tz=timezone.utc)
    item_id = f"{int(now.timestamp() * 1000)}_{uuid.uuid4().hex[:8]}"
    stored_name = f"{item_id}{ext}"
    display_name = _sanitize_display_filename(filename, f"{key}{ext}")

    with _MANIFEST_LOCK:
        manifest = _load_manifest_unlocked(key)
        hist_dir = _brand_history_dir(key)
        hist_dir.mkdir(parents=True, exist_ok=True)
        target = hist_dir / stored_name
        target.write_bytes(raw_bytes)

        manifest["items"].insert(
            0,
            {
                "id": item_id,
                "filename": display_name,
                "stored_name": stored_name,
                "uploaded_at": now.isoformat(),
                "size_bytes": len(raw_bytes),
            },
        )
        manifest["active_id"] = item_id
        _write_manifest_unlocked(key, manifest)
        return _build_brand_logo_info_unlocked(key, manifest)


def delete_custom_brand_logo(brand: str) -> dict[str, Any]:
    """Deactivate the active custom logo (reverts to default/none while keeping upload history)."""
    key = normalize_brand_key(brand)
    with _MANIFEST_LOCK:
        manifest = _load_manifest_unlocked(key)
        if manifest["active_id"] is not None:
            manifest["active_id"] = None
            _write_manifest_unlocked(key, manifest)
        return _build_brand_logo_info_unlocked(key, manifest)


def activate_brand_logo_history(brand: str, logo_id: str) -> dict[str, Any]:
    """Switch the active brand logo to a previously uploaded historical item."""
    key = normalize_brand_key(brand)
    cleaned_id = _validate_logo_id(logo_id)
    with _MANIFEST_LOCK:
        manifest = _load_manifest_unlocked(key)
        matched = next((item for item in manifest["items"] if item["id"] == cleaned_id), None)
        if matched is None:
            raise FileNotFoundError(f"historical logo {cleaned_id!r} not found for brand {key}")
        manifest["active_id"] = cleaned_id
        _write_manifest_unlocked(key, manifest)
        return _build_brand_logo_info_unlocked(key, manifest)


def delete_brand_logo_history(brand: str, logo_id: str) -> dict[str, Any]:
    """Permanently delete a single historical logo from disk and manifest."""
    key = normalize_brand_key(brand)
    cleaned_id = _validate_logo_id(logo_id)
    with _MANIFEST_LOCK:
        manifest = _load_manifest_unlocked(key)
        matched = next((item for item in manifest["items"] if item["id"] == cleaned_id), None)
        if matched is None:
            raise FileNotFoundError(f"historical logo {cleaned_id!r} not found for brand {key}")

        file_path = _safe_item_file(key, matched["stored_name"])
        if file_path is not None:
            try:
                file_path.unlink()
            except OSError:
                pass

        manifest["items"] = [item for item in manifest["items"] if item["id"] != cleaned_id]
        if manifest["active_id"] == cleaned_id:
            manifest["active_id"] = None
        _write_manifest_unlocked(key, manifest)
        return _build_brand_logo_info_unlocked(key, manifest)
