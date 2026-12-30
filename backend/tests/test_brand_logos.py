"""Tests for custom per-brand logo upload, serving, reset, and render injection."""
from __future__ import annotations

import base64
import io

from PIL import Image


def _png_bytes(color: tuple[int, int, int, int], size: tuple[int, int] = (48, 24)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _data_url(raw: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


def test_brand_logo_upload_serve_and_reset(client, monkeypatch, tmp_path):
    from backend.services import brand_logos

    logo_dir = tmp_path / "brand-logos"
    monkeypatch.setenv("CASE_WORKBENCH_BRAND_LOGO_DIR", str(logo_dir))

    # 1) List logos initially
    resp = client.get("/api/brands/logos")
    assert resp.status_code == 200
    brands = {item["brand"]: item for item in resp.json()["brands"]}
    assert set(brands.keys()) == {"fumei", "shimei"}
    assert brands["fumei"]["has_custom_logo"] is False

    # 2) Upload a valid RGBA PNG logo for fumei
    raw_png = _png_bytes((10, 140, 180, 255))
    up = client.post(
        "/api/brands/fumei/logo",
        json={"filename": "my-brand-logo.png", "data_url": _data_url(raw_png)},
    )
    assert up.status_code == 200, up.text
    up_body = up.json()
    assert up_body["brand"] == "fumei"
    assert up_body["source"] == "custom"
    assert up_body["has_custom_logo"] is True
    assert up_body["logo_url"] and up_body["logo_url"].startswith("/api/brands/fumei/logo")

    # 3) Serving GET /api/brands/fumei/logo returns exact uploaded bytes
    served = client.get("/api/brands/fumei/logo")
    assert served.status_code == 200
    assert served.content == raw_png
    assert served.headers.get("cache-control") == "no-store"

    # 4) Custom logo lookup resolves the saved file
    custom_path = brand_logos.find_custom_logo_path("fumei")
    assert custom_path is not None and custom_path.is_file()
    assert custom_path.read_bytes() == raw_png

    # 5) Invalid image payload is rejected with 400
    bad = client.post(
        "/api/brands/fumei/logo",
        json={"filename": "broken.png", "data_url": "data:image/png;base64,bm90LWFuLWltYWdl"},
    )
    assert bad.status_code == 400

    # 6) Unknown brand is rejected with 400
    unknown = client.post(
        "/api/brands/unknown_brand/logo",
        json={"filename": "x.png", "data_url": _data_url(raw_png)},
    )
    assert unknown.status_code == 400

    # 7) DELETE resets active custom logo cleanly while keeping history available
    reset = client.delete("/api/brands/fumei/logo")
    assert reset.status_code == 200
    reset_body = reset.json()
    assert reset_body["has_custom_logo"] is False
    assert reset_body["active_logo_id"] is None
    assert len(reset_body["history"]) == 1
    assert reset_body["history"][0]["is_active"] is False
    assert brand_logos.find_custom_logo_path("fumei") is None


def test_brand_logo_history_switch_delete_and_legacy_migration(client, monkeypatch, tmp_path):
    from backend.services import brand_logos

    logo_dir = tmp_path / "brand-logos"
    monkeypatch.setenv("CASE_WORKBENCH_BRAND_LOGO_DIR", str(logo_dir))

    # Seed a legacy pre-history top-level logo file to verify seamless adoption
    logo_dir.mkdir(parents=True, exist_ok=True)
    legacy_png = _png_bytes((220, 60, 60, 255))
    (logo_dir / "shimei.png").write_bytes(legacy_png)
    listed = client.get("/api/brands/logos")
    assert listed.status_code == 200
    shimei = {item["brand"]: item for item in listed.json()["brands"]}["shimei"]
    assert shimei["has_custom_logo"] is True
    assert len(shimei["history"]) == 1
    assert shimei["history"][0]["is_active"] is True
    assert client.get(shimei["history"][0]["logo_url"]).content == legacy_png

    # Upload 2 logos for fumei; newest becomes active and both appear in history
    png_v1 = _png_bytes((10, 120, 200, 255))
    png_v2 = _png_bytes((30, 190, 80, 255))
    r1 = client.post(
        "/api/brands/fumei/logo",
        json={"filename": "logo-v1.png", "data_url": _data_url(png_v1)},
    )
    assert r1.status_code == 200
    id1 = r1.json()["active_logo_id"]
    assert id1

    r2 = client.post(
        "/api/brands/fumei/logo",
        json={"filename": "logo-v2.png", "data_url": _data_url(png_v2)},
    )
    assert r2.status_code == 200
    b2 = r2.json()
    id2 = b2["active_logo_id"]
    assert id2 and id2 != id1
    assert [item["id"] for item in b2["history"]] == [id2, id1]
    assert [item["filename"] for item in b2["history"]] == ["logo-v2.png", "logo-v1.png"]
    assert b2["history"][0]["is_active"] is True
    assert b2["history"][1]["is_active"] is False

    # Historical files serve their exact original bytes
    assert client.get(f"/api/brands/fumei/logo/history/{id1}").content == png_v1
    assert client.get(f"/api/brands/fumei/logo/history/{id2}").content == png_v2

    # Switch back to historical logo v1
    act = client.post(f"/api/brands/fumei/logo/history/{id1}/activate")
    assert act.status_code == 200
    assert act.json()["active_logo_id"] == id1
    assert client.get("/api/brands/fumei/logo").content == png_v1

    # Delete non-active historical logo v2 -> file removed, v1 remains active
    v2_path = brand_logos.resolve_history_logo_path("fumei", id2)
    assert v2_path is not None and v2_path.is_file()
    del2 = client.delete(f"/api/brands/fumei/logo/history/{id2}")
    assert del2.status_code == 200
    assert del2.json()["active_logo_id"] == id1
    assert [item["id"] for item in del2.json()["history"]] == [id1]
    assert not v2_path.exists()
    assert client.get(f"/api/brands/fumei/logo/history/{id2}").status_code == 404
    assert client.delete(f"/api/brands/fumei/logo/history/{id2}").status_code == 404

    # Delete currently active historical logo v1 -> clears active custom logo and history
    v1_path = brand_logos.resolve_history_logo_path("fumei", id1)
    assert v1_path is not None and v1_path.is_file()
    del1 = client.delete(f"/api/brands/fumei/logo/history/{id1}")
    assert del1.status_code == 200
    b_after = del1.json()
    assert b_after["has_custom_logo"] is False
    assert b_after["active_logo_id"] is None
    assert b_after["history"] == []
    assert not v1_path.exists()
    assert brand_logos.find_custom_logo_path("fumei") is None

    # Invalid logo_id rejected cleanly
    assert client.delete("/api/brands/fumei/logo/history/bad.id!").status_code == 400


def test_render_runner_compiles_with_custom_brand_logo_hook():
    from backend import render_executor, skill_bridge

    runner_src = render_executor._build_render_runner()
    preview_src = render_executor._build_manual_preview_runner()
    skill_src = skill_bridge._build_skill_runner()
    compile(runner_src, "<render-runner>", "exec")
    compile(preview_src, "<manual-preview-runner>", "exec")
    compile(skill_src, "<skill-runner>", "exec")
    assert "CASE_WORKBENCH_CUSTOM_BRAND_LOGO_PATH" in runner_src
    assert "CASE_WORKBENCH_CUSTOM_BRAND_LOGO_PATH" in preview_src
    assert "CASE_WORKBENCH_CUSTOM_BRAND_LOGO_PATH" in skill_src
