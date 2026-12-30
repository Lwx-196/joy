"""Local deterministic face biometrics: InsightFace ArcFace embeddings + MediaPipe EAR/gaze.

Runs out-of-process via the host CV Python interpreter (with insightface + onnxruntime
+ mediapipe + cv2) so the FastAPI backend venv stays lightweight, and caches results
per case in `<case_dir>/.case-workbench-biometrics.json` keyed by (mtime_ns, size).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

CACHE_FILENAME = ".case-workbench-biometrics.json"
CACHE_VERSION = 1
DEFAULT_MODEL_NAME = os.environ.get("CASE_WORKBENCH_ARCFACE_MODEL", "buffalo_l").strip() or "buffalo_l"

PUBLIC_BIOMETRIC_KEYS: tuple[str, ...] = (
    "identity_provider",
    "face_det_score",
    "face_count",
    "eye_ear_left",
    "eye_ear_right",
    "eye_min_ear",
    "eye_blink_score",
    "eye_look_down_score",
)

_WORKER_SCRIPT = r"""
import json
import os
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

payload = json.loads(sys.stdin.read())
model_name = payload.get("model_name") or "buffalo_l"
files = payload.get("files") or []

import cv2
import numpy as np
from PIL import Image, ImageOps

face_app = None
identity_provider = None
try:
    from insightface.app import FaceAnalysis

    # Redirect noisy insightface stdout prints to stderr so stdout stays pure JSON
    _orig_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        face_app = FaceAnalysis(
            name=model_name,
            allowed_modules=["detection", "recognition"],
            providers=["CPUExecutionProvider"],
        )
        face_app.prepare(ctx_id=-1, det_size=(640, 640))
        identity_provider = f"insightface_{model_name}"
    finally:
        sys.stdout = _orig_stdout
except Exception as exc:
    sys.stderr.write(f"insightface init skipped: {exc}\n")
    face_app = None

landmarker = None
try:
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision as mp_vision

    task_path = Path.home() / ".cache" / "feishu-claude" / "mediapipe" / "face_landmarker.task"
    if task_path.is_file():
        opts = mp_vision.FaceLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=str(task_path)),
            output_face_blendshapes=True,
            num_faces=1,
        )
        landmarker = mp_vision.FaceLandmarker.create_from_options(opts)
except Exception as exc:
    sys.stderr.write(f"mediapipe face_landmarker init skipped: {exc}\n")
    landmarker = None

LEFT_EYE = (33, 160, 158, 133, 153, 144)
RIGHT_EYE = (362, 385, 387, 263, 373, 380)


def _ear(lms, ids):
    pts = [np.array([lms[i].x, lms[i].y], dtype=np.float64) for i in ids]
    v1 = float(np.linalg.norm(pts[1] - pts[5]))
    v2 = float(np.linalg.norm(pts[2] - pts[4]))
    h = float(np.linalg.norm(pts[0] - pts[3]))
    return (v1 + v2) / (2.0 * max(h, 1e-6))


results = {}
for item in files:
    rel = str(item["rel"])
    fpath = Path(item["path"])
    rec = {
        "identity_provider": identity_provider,
        "face_count": 0,
        "face_det_score": None,
        "face_embedding": None,
        "eye_ear_left": None,
        "eye_ear_right": None,
        "eye_min_ear": None,
        "eye_blink_score": None,
        "eye_look_down_score": None,
    }
    try:
        with Image.open(fpath) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((1280, 1280))
            rgb = np.ascontiguousarray(np.array(im))
    except Exception:
        results[rel] = rec
        continue

    if face_app is not None:
        try:
            bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
            faces = face_app.get(bgr)
            rec["face_count"] = len(faces)
            if faces:
                primary = max(
                    faces,
                    key=lambda f: max(0.0, float(f.bbox[2] - f.bbox[0])) * max(0.0, float(f.bbox[3] - f.bbox[1])),
                )
                rec["face_det_score"] = round(float(primary.det_score), 4)
                emb = getattr(primary, "normed_embedding", None)
                if emb is not None:
                    rec["face_embedding"] = [round(float(x), 5) for x in emb.tolist()]
        except Exception as exc:
            sys.stderr.write(f"insightface failed for {rel}: {exc}\n")

    if landmarker is not None:
        try:
            mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            lm_res = landmarker.detect(mp_img)
            if lm_res.face_landmarks:
                lms = lm_res.face_landmarks[0]
                el = _ear(lms, LEFT_EYE)
                er = _ear(lms, RIGHT_EYE)
                rec["eye_ear_left"] = round(el, 4)
                rec["eye_ear_right"] = round(er, 4)
                rec["eye_min_ear"] = round(min(el, er), 4)
                if lm_res.face_blendshapes:
                    bs = {b.category_name: float(b.score) for b in lm_res.face_blendshapes[0]}
                    rec["eye_blink_score"] = round(max(bs.get("eyeBlinkLeft", 0.0), bs.get("eyeBlinkRight", 0.0)), 4)
                    rec["eye_look_down_score"] = round(max(bs.get("eyeLookDownLeft", 0.0), bs.get("eyeLookDownRight", 0.0)), 4)
        except Exception as exc:
            sys.stderr.write(f"mediapipe failed for {rel}: {exc}\n")

    results[rel] = rec

sys.stdout.write(json.dumps({"results": results}, ensure_ascii=False))
"""


def biometrics_cache_path(case_dir: Path | str) -> Path:
    return Path(case_dir).expanduser().resolve() / CACHE_FILENAME


def _resolve_cv_python(explicit: str | None = None) -> str | None:
    candidates = [
        explicit,
        os.environ.get("CASE_WORKBENCH_BIOMETRICS_PYTHON"),
        os.environ.get("CASE_LAYOUT_SKILL_PYTHON"),
        "/opt/homebrew/bin/python3.12",
        "/usr/bin/python3",
        shutil.which("python3"),
    ]
    for cand in candidates:
        if cand and Path(cand).is_file():
            return str(cand)
    return None


def _file_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def _load_cache_raw(case_dir: Path) -> dict[str, dict[str, Any]]:
    cache_file = biometrics_cache_path(case_dir)
    if not cache_file.is_file():
        return {}
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return {}
    items = data.get("files")
    if not isinstance(items, dict):
        return {}
    return {str(k): v for k, v in items.items() if isinstance(v, dict)}


def _save_cache_raw(case_dir: Path, entries: dict[str, dict[str, Any]]) -> None:
    cache_file = biometrics_cache_path(case_dir)
    payload = {
        "version": CACHE_VERSION,
        "model_name": DEFAULT_MODEL_NAME,
        "files": entries,
    }
    tmp = cache_file.with_name(f".biometrics.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, cache_file)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def public_biometrics_fields(record: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(record, dict):
        return {}
    return {key: record.get(key) for key in PUBLIC_BIOMETRIC_KEYS if record.get(key) is not None}


def load_cached_biometrics(case_dir: Path | str) -> dict[str, dict[str, Any]]:
    """Read-only lookup of cached biometrics keyed by relative path and bare filename."""
    root = Path(case_dir).expanduser().resolve()
    raw = _load_cache_raw(root)
    out: dict[str, dict[str, Any]] = {}
    for rel, rec in raw.items():
        if not isinstance(rec, dict):
            continue
        out[rel] = rec
        out.setdefault(Path(rel).name, rec)
    return out


def extract_case_biometrics(
    case_dir: Path | str,
    filenames: list[str],
    *,
    skill_python: str | None = None,
    timeout: int = 120,
) -> dict[str, dict[str, Any]]:
    """Extract and cache InsightFace ArcFace embeddings + MediaPipe EAR/gaze per image.

    Returns a dict keyed by both relative filename and basename.
    """
    root = Path(case_dir).expanduser().resolve()
    if not root.is_dir() or not filenames:
        return {}
    cached = _load_cache_raw(root)
    if os.environ.get("CASE_WORKBENCH_DISABLE_BIOMETRICS", "").strip() == "1":
        return load_cached_biometrics(root)

    pending: list[dict[str, str]] = []
    valid_sigs: dict[str, tuple[int, int]] = {}
    for raw_name in filenames:
        rel = str(raw_name or "").strip()
        if not rel:
            continue
        fpath = root / rel
        if not fpath.is_file():
            continue
        sig = _file_sig(fpath)
        if sig is None:
            continue
        valid_sigs[rel] = sig
        existing = cached.get(rel)
        if (
            isinstance(existing, dict)
            and existing.get("mtime_ns") == sig[0]
            and existing.get("size") == sig[1]
            and existing.get("identity_provider") is not None
        ):
            continue
        pending.append({"rel": rel, "path": str(fpath)})

    if pending:
        py_bin = _resolve_cv_python(skill_python)
        if py_bin:
            try:
                proc = subprocess.run(
                    [py_bin, "-c", _WORKER_SCRIPT],
                    input=json.dumps({"model_name": DEFAULT_MODEL_NAME, "files": pending}, ensure_ascii=False),
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    env={
                        "PATH": os.environ.get("PATH", ""),
                        "HOME": os.environ.get("HOME", ""),
                        "PYTHONIOENCODING": "utf-8",
                    },
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    parsed = json.loads(proc.stdout)
                    fresh = parsed.get("results") if isinstance(parsed, dict) else {}
                    if isinstance(fresh, dict):
                        for rel, rec in fresh.items():
                            if not isinstance(rec, dict):
                                continue
                            sig = valid_sigs.get(rel)
                            cached[rel] = {
                                **rec,
                                "mtime_ns": sig[0] if sig else None,
                                "size": sig[1] if sig else None,
                            }
                        _save_cache_raw(root, cached)
            except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
                pass

    out: dict[str, dict[str, Any]] = {}
    for rel, rec in cached.items():
        if not isinstance(rec, dict):
            continue
        out[rel] = rec
        out.setdefault(Path(rel).name, rec)
    return out
