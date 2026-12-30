"""Regression tests for Case Archive audit fixes (Batch 1 + Batch 2)."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from backend import ai_generation_adapter, db, render_quality, scanner, skill_bridge, source_selection
from backend.services import prompt_library


def test_prompt_unification_split_track_strengths_and_spatial_lock():
    view = prompt_library.get_view_prompt("front")
    strength = prompt_library.get_strength_prompt("standard")
    sel = [{"key": "tear_trough", "label": "泪沟", "instruction": "泪沟精修"}]

    postop_prompt = prompt_library.build_single_area_prompt(
        resolved_selections=sel,
        view=view,
        strength=strength,
        simulation_track="postop_refine",
        include_pose_alignment=False,
    )
    assert "8–12%" in postop_prompt
    assert "~22%" not in postop_prompt
    assert "Spatial pixel lock" in postop_prompt
    assert "postoperative redness/erythema" in postop_prompt

    aligned_postop = prompt_library.build_single_area_prompt(
        resolved_selections=sel,
        view=view,
        strength=strength,
        simulation_track="postop_refine",
        include_pose_alignment=True,
    )
    assert "Comparison-board framing alignment" in aligned_postop

    preop_prompt = prompt_library.build_single_area_prompt(
        resolved_selections=sel,
        view=view,
        strength=strength,
        simulation_track="preop_simulation",
    )
    assert "~22%" in preop_prompt


def test_exif_upright_copy_and_roi_difference_analysis(tmp_path: Path):
    # Create sideways 120x80 image with EXIF Orientation=6 (rotate 90 CW -> 80x120 portrait)
    src = tmp_path / "rotated.jpg"
    im = Image.new("RGB", (120, 80), (160, 140, 130))
    exif = im.getexif()
    exif[274] = 6
    im.save(src, format="JPEG", exif=exif)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    copied = Path(ai_generation_adapter._copy_reference(src, out_dir, "after-original"))
    with Image.open(copied) as check:
        assert check.size == (80, 120)
        assert int(check.getexif().get(274, 1)) == 1

    # Verify difference heatmap ROI scope behavior
    gen = tmp_path / "gen.jpg"
    gen_img = Image.new("RGB", (80, 120), (160, 140, 130))
    # Modify only eye_area band
    for y in range(36, 58):
        for x in range(20, 60):
            gen_img.putpixel((x, y), (220, 200, 190))
    gen_img.save(gen, format="JPEG")

    eval_boxes = prompt_library.build_subregion_eval_boxes(["tear_trough"])
    assert len(eval_boxes) == 1
    roi_metrics = ai_generation_adapter._create_difference_heatmap(
        copied, gen, out_dir / "hm_roi.png", [], eval_regions=eval_boxes
    )
    assert roi_metrics["mask_scope"] == "subregion_roi"
    assert roi_metrics["target_region_change_score"] > 0
    assert roi_metrics["non_target_change_score"] is not None
    assert roi_metrics["target_region_change_score"] > roi_metrics["non_target_change_score"]

    full_metrics = ai_generation_adapter._create_difference_heatmap(
        copied, gen, out_dir / "hm_full.png", []
    )
    assert full_metrics["mask_scope"] == "full_frame"
    assert full_metrics["non_target_change_score"] is None


def test_skill_bridge_extracts_dict_pose_delta_and_sharp_ratio():
    groups = [
        {
            "selected_slots": {
                "front": {
                    "pose_delta": {"yaw": 0.06, "pitch": 0.36, "roll": 0.21, "weighted": 0.53},
                    "before": {"sharpness_score": 25.0},
                    "after": {"sharpness_score": 50.0},
                },
                "oblique": {
                    "pose_delta": {"yaw": 1.33, "pitch": 0.81, "roll": 3.44, "weighted": 3.86},
                    "before": {"sharpness_score": 40.0},
                    "after": {"sharpness_score": 44.0},
                },
            }
        }
    ]
    pose_max, sharp_min = skill_bridge._extract_geometric_aggregates(groups)
    assert pose_max == 3.86
    assert sharp_min == 0.5


def test_source_selection_ear_prefers_open_eyes_and_arcface_blocks_mismatch():
    # Open-eyed oblique pair (3) should beat downcast-eye oblique pair (5)
    same_emb = [1.0, 0.0, 0.0, 0.0]
    diff_emb = [0.0, 1.0, 0.0, 0.0]

    def _cand(name, direction, ear, look_down, emb):
        c = {
            "case_id": 1,
            "source_role": "primary",
            "filename": name,
            "render_filename": name,
            "phase": "before" if "术前" in name else "after",
            "phase_source": "filename",
            "view": "oblique",
            "view_source": "pose",
            "angle_confidence": 0.92,
            "direction": direction,
            "pose": {"yaw": 20.0, "pitch": 6.0, "roll": 1.0},
            "sharpness_score": 40.0,
            "eye_min_ear": ear,
            "eye_blink_score": 0.04,
            "eye_look_down_score": look_down,
            "face_embedding": emb,
        }
        c.update(source_selection.candidate_quality(c, "primary"))
        return c

    b3 = _cand("术前3.jpg", "right", 0.281, 0.046, same_emb)
    a3 = _cand("术后3.jpg", "right", 0.277, 0.060, same_emb)
    b5 = _cand("术前5.jpg", "left", 0.267, 0.046, same_emb)
    a5 = _cand("术后5.jpg", "left", 0.220, 0.230, same_emb)

    sel_b, sel_a, pq = source_selection.select_best_pair("oblique", [b5, b3], [a5, a3])
    assert sel_b["filename"] == "术前3.jpg"
    assert sel_a["filename"] == "术后3.jpg"
    assert pq["metrics"]["primary_judge"]["identity"]["status"] == "ok"
    assert pq["metrics"]["primary_judge"]["identity"]["similarity"] == 1.0

    # Different-person embedding must hard-block
    bad_id = source_selection.identity_embedding_component({"face_embedding": same_emb}, {"face_embedding": diff_emb})
    assert bad_id["status"] == "block"
    assert bad_id["code"] == "identity_embedding_mismatch"


def test_persist_render_quality_enforces_open_publish_blocking_tickets(client, seed_case):
    case_id = seed_case(category="standard_face", template_tier="tri")
    with db.connect() as conn:
        job_id = int(
            conn.execute(
                """
                INSERT INTO render_jobs (case_id, brand, template, status, enqueued_at)
                VALUES (?, 'fumei', 'tri-compare', 'done', '2026-12-29T00:00:00Z')
                """,
                (case_id,),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO review_tickets
              (case_id, ticket_type, stage, status, blocks_render, blocks_publish,
               reason_code, slot, message, created_at, updated_at)
            VALUES (?, 'identity_review', 'pre_render_gate', 'open', 1, 1,
                    'identity_embedding_mismatch', 'front', '非同一人', '2026-12-29T00:00:00Z', '2026-12-29T00:00:00Z')
            """,
            (case_id,),
        )
        quality = {
            "quality_status": "done",
            "quality_score": 97.0,
            "can_publish": True,
            "artifact_mode": "real_layout",
            "manifest_status": "ok",
            "blocking_count": 0,
            "warning_count": 0,
            "metrics": {},
        }
        render_quality.persist_render_quality(conn, job_id, quality)
        row = conn.execute(
            "SELECT quality_status, can_publish, metrics_json FROM render_quality WHERE render_job_id = ?",
            (job_id,),
        ).fetchone()
    assert row["can_publish"] == 0
    assert row["quality_status"] == "done_with_issues"
    metrics = json.loads(row["metrics_json"])
    assert metrics["open_publish_blocking_tickets"] == 1


def test_scanner_env_roots_and_auto_exact_customer(client, monkeypatch, tmp_path: Path):
    case_dir = tmp_path / "郭若煊" / "2026.4.1弗缦1.0注射泪沟"
    case_dir.mkdir(parents=True)
    (case_dir / "术前1.jpg").write_bytes(b"img")
    (case_dir / "术后1.jpg").write_bytes(b"img")

    monkeypatch.setenv("CASE_WORKBENCH_SCAN_ROOTS", str(tmp_path))
    resp = client.post("/api/scan", params={"mode": "full"})
    assert resp.status_code == 200
    assert resp.json()["new_count"] == 1

    customers = client.get("/api/customers").json()
    assert len(customers) == 1
    assert customers[0]["canonical_name"] == "郭若煊"
    assert customers[0]["case_count"] == 1


def test_pre_render_gate_auto_resolves_stale_open_tickets_when_identity_passes(client, seed_case, tmp_path: Path):
    from backend.services import face_biometrics, pre_render_gate

    case_dir = tmp_path / "stale_ticket_case"
    case_dir.mkdir()
    Image.new("RGB", (64, 64), (180, 160, 150)).save(case_dir / "术前1.jpg", format="JPEG")
    Image.new("RGB", (64, 64), (185, 165, 155)).save(case_dir / "术后1.jpg", format="JPEG")
    case_id = seed_case(abs_path=str(case_dir), category="standard_face", template_tier="single")

    skill_meta = [
        {"filename": "术前1.jpg", "relative_path": "术前1.jpg", "phase": "before", "angle": "front", "angle_confidence": 0.95, "sharpness_score": 40.0, "pose": {"yaw": 0.0, "pitch": 0.0, "roll": 0.0}},
        {"filename": "术后1.jpg", "relative_path": "术后1.jpg", "phase": "after", "angle": "front", "angle_confidence": 0.95, "sharpness_score": 42.0, "pose": {"yaw": 0.5, "pitch": 0.2, "roll": 0.0}},
    ]
    with db.connect() as conn:
        conn.execute(
            "UPDATE cases SET meta_json = ?, skill_image_metadata_json = ? WHERE id = ?",
            (json.dumps({"image_files": ["术前1.jpg", "术后1.jpg"]}), json.dumps(skill_meta), case_id),
        )

    # First run without embeddings -> creates open identity_not_verified ticket
    g1 = pre_render_gate.evaluate_pre_render_gate(case_id, template="single-compare", persist_tickets=True)
    assert g1["gate"]["passed"] is False
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM review_tickets WHERE case_id = ? AND status = 'open'", (case_id,)).fetchone()[0] == 1

    # Add matching ArcFace cache -> re-running gate must pass AND auto-resolve stale ticket!
    emb = [1.0, 0.0, 0.0, 0.0]
    face_biometrics._save_cache_raw(
        case_dir,
        {
            "术前1.jpg": {"identity_provider": "insightface_buffalo_l", "face_count": 1, "face_embedding": emb},
            "术后1.jpg": {"identity_provider": "insightface_buffalo_l", "face_count": 1, "face_embedding": emb},
        },
    )
    g2 = pre_render_gate.evaluate_pre_render_gate(case_id, template="single-compare", persist_tickets=True)
    assert g2["gate"]["passed"] is True
    with db.connect() as conn:
        open_cnt = conn.execute("SELECT COUNT(*) FROM review_tickets WHERE case_id = ? AND status = 'open'", (case_id,)).fetchone()[0]
        resolved_cnt = conn.execute("SELECT COUNT(*) FROM review_tickets WHERE case_id = ? AND status = 'resolved'", (case_id,)).fetchone()[0]
    assert open_cnt == 0
    assert resolved_cnt == 1


def test_case_simulate_after_postop_locks_pixels_and_keeps_before_audit_only(
    client, seed_case, monkeypatch, tmp_path: Path
):
    case_dir = tmp_path / "postop_lock_case"
    case_dir.mkdir()
    Image.new("RGB", (96, 128), (185, 160, 150)).save(case_dir / "术前1.jpg", format="JPEG")
    Image.new("RGB", (96, 128), (190, 168, 158)).save(case_dir / "术后1.jpg", format="JPEG")
    case_id = seed_case(abs_path=str(case_dir), category="standard_face", template_tier="single")

    captured: dict[str, object] = {}

    def _fake_post_with_retry(**kwargs):
        captured["prompt"] = kwargs["prompt"]
        captured["image_paths"] = [Path(p) for p in kwargs["image_paths"]]
        out_buf = tmp_path / "fake_out.jpg"
        Image.new("RGB", (96, 128), (192, 170, 160)).save(out_buf, format="JPEG")

        class _Resp:
            headers = {"x-request-id": "req-lock-1"}

        return (
            {"usage": {"image_count": 1}},
            out_buf.read_bytes(),
            "image/jpeg",
            _Resp(),
            "gemini-3.1-flash-image-preview",
            [{"model": "gemini-3.1-flash-image-preview", "attempt": 1, "ok": True}],
            120,
        )

    monkeypatch.setattr(
        ai_generation_adapter,
        "direct_images_edits_status",
        lambda: {
            "provider": ai_generation_adapter.DIRECT_IMAGES_EDITS_PROVIDER,
            "ready": True,
            "status": "ready",
            "reason": "",
            "model": "gemini-3.1-flash-image-preview",
            "fallback_models": [],
            "base_url": "https://example.invalid/v1",
            "endpoint": "https://example.invalid/v1/images/edits",
        },
    )
    monkeypatch.setattr(ai_generation_adapter, "_direct_post_with_retry", _fake_post_with_retry)

    resp = client.post(
        f"/api/cases/{case_id}/simulate-after",
        json={
            "after_image_path": "术后1.jpg",
            "before_image_path": "术前1.jpg",
            "subregion_keys": ["tear_trough"],
            "simulation_track": "postop_refine",
            "strength": "standard",
            "view_angle": "oblique",
            "provider": "direct_images_edits",
            "ai_generation_authorized": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done"
    assert len(captured["image_paths"]) == 1
    assert captured["image_paths"][0].name.startswith("after-original")
    prompt = str(captured["prompt"])
    assert "Spatial pixel lock" in prompt
    assert "Comparison-board framing alignment" not in prompt
    assert "3/4 left-angle" in prompt
    assert body["audit"]["before_attached_to_model"] is False
    kinds = {ref["kind"] for ref in body["output_refs"]}
    assert "before_reference" in kinds


def test_simulation_review_decision_accepts_subregion_keys_without_focus_regions(
    client, seed_case, monkeypatch, tmp_path: Path
):
    from datetime import datetime, timezone

    case_id = seed_case(abs_path=str(tmp_path / "case-subregion-gate"), category="standard_face", template_tier="single")
    sim_root = tmp_path / "simulation_jobs"
    monkeypatch.setattr(ai_generation_adapter, "SIMULATION_ROOT", sim_root)
    now = datetime.now(timezone.utc).isoformat()

    out_dir_ok = sim_root / "1"
    out_dir_ok.mkdir(parents=True)
    out_ok = out_dir_ok / "after-ai-enhanced.jpg"
    out_ok.write_bytes(b"img-ok")

    out_dir_bad = sim_root / "2"
    out_dir_bad.mkdir(parents=True)
    out_bad = out_dir_bad / "after-ai-enhanced.jpg"
    out_bad.write_bytes(b"img-bad")

    with db.connect() as conn:
        ok_job_id = int(
            conn.execute(
                """
                INSERT INTO simulation_jobs
                  (id, case_id, status, focus_targets_json, policy_json, model_plan_json,
                   input_refs_json, output_refs_json, watermarked, audit_json,
                   error_message, created_at, updated_at)
                VALUES (1, ?, 'done', ?, '{}', ?, '[]', ?, 0, ?, NULL, ?, ?)
                """,
                (
                    case_id,
                    json.dumps(["泪沟"], ensure_ascii=False),
                    json.dumps({"provider": "direct_images_edits", "subregion_keys": ["tear_trough"]}, ensure_ascii=False),
                    json.dumps([{"kind": "ai_after_simulation", "path": str(out_ok), "watermarked": False}], ensure_ascii=False),
                    json.dumps(
                        {
                            "subregion_keys": ["tear_trough"],
                            "difference_analysis": {
                                "mask_scope": "subregion_roi",
                                "full_frame_change_score": 1.2,
                                "target_region_change_score": 3.5,
                                "non_target_change_score": 0.4,
                                "p95_change_score": 4.0,
                                "changed_pixel_ratio_8pct": 0.02,
                            },
                        },
                        ensure_ascii=False,
                    ),
                    now,
                    now,
                ),
            ).lastrowid
        )
        bad_job_id = int(
            conn.execute(
                """
                INSERT INTO simulation_jobs
                  (id, case_id, status, focus_targets_json, policy_json, model_plan_json,
                   input_refs_json, output_refs_json, watermarked, audit_json,
                   error_message, created_at, updated_at)
                VALUES (2, ?, 'done', ?, '{}', '{}', '[]', ?, 0, '{}', NULL, ?, ?)
                """,
                (
                    case_id,
                    json.dumps(["泪沟"], ensure_ascii=False),
                    json.dumps([{"kind": "ai_after_simulation", "path": str(out_bad), "watermarked": False}], ensure_ascii=False),
                    now,
                    now,
                ),
            ).lastrowid
        )

    queue = client.get("/api/cases/simulation-jobs/quality-queue").json()["items"]
    by_id = {item["job"]["id"]: item["job"] for item in queue}
    assert by_id[ok_job_id]["review_decision"]["recommended_verdict"] == "approved"
    assert by_id[ok_job_id]["review_decision"]["can_approve"] is True
    assert by_id[bad_job_id]["review_decision"]["recommended_verdict"] == "rejected"
    assert by_id[bad_job_id]["review_decision"]["can_approve"] is False


def test_build_after_enhancement_prompt_no_pose_conflict_and_no_duplicate_md_cinematic():
    prompt_regions = ai_generation_adapter.build_after_enhancement_prompt(
        ["泪沟"],
        [{"x": 0.2, "y": 0.3, "width": 0.3, "height": 0.2, "label": "泪沟"}],
        brand="meiji_ai",
    )
    assert "姿态对齐与差异化规范" not in prompt_regions
    assert prompt_regions.count("High-fidelity clinical restoration") == 1

    prompt_subregion = ai_generation_adapter.build_after_enhancement_prompt(
        ["泪沟"],
        [],
        brand="fumei",
        subregion_keys=["tear_trough"],
    )
    assert "姿态对齐与差异化规范" not in prompt_subregion

    prompt_whole = ai_generation_adapter.build_after_enhancement_prompt(["整体肤质"], [], brand="fumei")
    assert "姿态对齐与差异化规范" in prompt_whole


def test_run_after_simulation_passes_unified_prompt_to_ps_router_and_comfyui(monkeypatch, tmp_path: Path):
    after_img = tmp_path / "after.jpg"
    before_img = tmp_path / "before.jpg"
    Image.new("RGB", (64, 64), (180, 160, 150)).save(after_img, format="JPEG")
    Image.new("RGB", (64, 64), (175, 155, 145)).save(before_img, format="JPEG")

    captured: dict[str, dict[str, object]] = {}

    def _capture(name: str):
        def _fn(**kwargs):
            captured[name] = kwargs
            return {"status": "done", "output_refs": [], "audit": {"provider": name}, "watermarked": False}

        return _fn

    monkeypatch.setattr(ai_generation_adapter, "run_ps_model_router_after_simulation", _capture("ps"))
    monkeypatch.setattr(ai_generation_adapter, "run_comfyui_local_after_simulation", _capture("comfy"))

    ai_generation_adapter.run_after_simulation(
        provider=ai_generation_adapter.DEFAULT_PROVIDER,
        job_id=101,
        after_image_path=after_img,
        before_image_path=before_img,
        focus_targets=["泪沟"],
        subregion_keys=["tear_trough"],
        simulation_track="postop_refine",
        attach_before_to_model=False,
    )
    ai_generation_adapter.run_after_simulation(
        provider=ai_generation_adapter.COMFYUI_PROVIDER,
        job_id=102,
        after_image_path=after_img,
        before_image_path=before_img,
        focus_targets=["泪沟"],
        subregion_keys=["tear_trough"],
        simulation_track="postop_refine",
        attach_before_to_model=False,
    )

    for key in ("ps", "comfy"):
        call = captured[key]
        assert "Spatial pixel lock" in str(call["custom_prompt"])
        assert isinstance(call["eval_regions"], list) and len(call["eval_regions"]) == 1
        assert call["attach_before_to_model"] is False


def test_ps_router_simulation_no_nameerror_and_respects_custom_prompt(monkeypatch, tmp_path: Path):
    fake_script = tmp_path / "enhance.js"
    fake_script.write_text("// stub", encoding="utf-8")
    monkeypatch.setattr(ai_generation_adapter, "PS_ENHANCE_SCRIPT", fake_script)
    monkeypatch.setattr(ai_generation_adapter, "SIMULATION_ROOT", tmp_path / "sim")

    after_img = tmp_path / "after.jpg"
    before_img = tmp_path / "before.jpg"
    gen_img = tmp_path / "gen.jpg"
    Image.new("RGB", (64, 64), (180, 160, 150)).save(after_img, format="JPEG")
    Image.new("RGB", (64, 64), (175, 155, 145)).save(before_img, format="JPEG")
    Image.new("RGB", (64, 64), (184, 164, 154)).save(gen_img, format="JPEG")

    seen_cmd: list[str] = []

    def _fake_subprocess_run(cmd, **kwargs):
        del kwargs
        seen_cmd.extend(cmd)

        class _Proc:
            returncode = 0
            stderr = ""
            stdout = json.dumps({"success": True, "imagePath": str(gen_img), "usedModel": "stub-model"})

        return _Proc()

    monkeypatch.setattr(ai_generation_adapter.subprocess, "run", _fake_subprocess_run)

    res = ai_generation_adapter.run_ps_model_router_after_simulation(
        job_id=201,
        after_image_path=after_img,
        before_image_path=before_img,
        focus_targets=["泪沟"],
        custom_prompt="UNIFIED_CUSTOM_PROMPT_TOKEN",
        eval_regions=prompt_library.build_subregion_eval_boxes(["tear_trough"]),
        attach_before_to_model=False,
    )
    assert res["status"] == "done"
    assert res["audit"]["before_attached_to_model"] is False
    assert res["audit"]["prompt"] == "UNIFIED_CUSTOM_PROMPT_TOKEN"
    assert res["audit"]["difference_analysis"]["mask_scope"] == "subregion_roi"
    assert "--pose-ref" not in seen_cmd
    assert "UNIFIED_CUSTOM_PROMPT_TOKEN" in seen_cmd


def test_classify_existing_profile_omits_missing_generated_samples(tmp_path: Path):
    from backend import source_images

    case_dir = tmp_path / "gen-only"
    case_dir.mkdir()
    present = "final-board-present.jpg"
    missing = "final-board-missing.jpg"
    (case_dir / present).write_bytes(b"img")

    profile = source_images.classify_existing_case_source_profile(str(case_dir), [present, missing])
    assert profile["generated_artifact_count"] == 2
    assert profile["missing_generated_count"] == 1
    assert profile["generated_artifact_samples"] == [present]


def test_image_workbench_queue_nulls_preview_url_for_missing_files(client, seed_case, tmp_path: Path):
    case_dir = tmp_path / "wb-missing-preview"
    case_dir.mkdir()
    existing_file = "术前1.jpg"
    missing_file = "术后1.jpg"
    Image.new("RGB", (32, 32), (180, 160, 150)).save(case_dir / existing_file, format="JPEG")
    case_id = seed_case(abs_path=str(case_dir), category="standard_face", template_tier="single")

    with db.connect() as conn:
        conn.execute(
            "UPDATE cases SET meta_json = ? WHERE id = ?",
            (json.dumps({"image_files": [existing_file, missing_file]}), case_id),
        )

    resp = client.get("/api/image-workbench/queue?status=all&limit=50")
    assert resp.status_code == 200
    by_name = {item["filename"]: item for item in resp.json()["items"] if item["case_id"] == case_id}
    assert by_name[existing_file]["preview_url"] is not None
    assert by_name[existing_file]["preview_url"].startswith(f"/api/cases/{case_id}/files?")
    assert by_name[missing_file]["preview_url"] is None


def test_render_quality_queue_flags_output_visible_for_missing_or_disallowed_paths(client, seed_case, tmp_path: Path):
    case_dir = tmp_path / "rq-vis-case"
    case_dir.mkdir()
    real_out = case_dir / "final-board.jpg"
    Image.new("RGB", (32, 32), (180, 160, 150)).save(real_out, format="JPEG")
    missing_out = case_dir / "missing-board.jpg"
    outside_out = tmp_path / "outside-board.jpg"
    Image.new("RGB", (32, 32), (180, 160, 150)).save(outside_out, format="JPEG")
    case_id = seed_case(abs_path=str(case_dir), category="standard_face", template_tier="tri")

    with db.connect() as conn:
        for idx, path in enumerate((real_out, missing_out, outside_out), start=1):
            conn.execute(
                """
                INSERT INTO render_jobs (id, case_id, brand, template, status, output_path, enqueued_at, finished_at)
                VALUES (?, ?, 'fumei', 'tri-compare', 'done', ?, '2026-12-30T00:00:00Z', '2026-12-30T00:01:00Z')
                """,
                (900 + idx, case_id, str(path)),
            )

    items = client.get("/api/render/quality-queue?status=all&limit=20").json()["items"]
    by_id = {it["job"]["id"]: it for it in items}
    assert by_id[901]["output_visible"] is True
    assert by_id[902]["output_visible"] is False
    assert by_id[903]["output_visible"] is False

