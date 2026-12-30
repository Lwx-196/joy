from __future__ import annotations

import json

from backend.services import prompt_library


def test_prompt_library_loads_all_single_area_and_presets():
    all_presets = prompt_library.list_presets()
    counts = all_presets["counts"]
    assert counts["parts"] == 29
    assert counts["views"] == 5
    assert counts["strengths"] == 3
    assert counts["stickers"] == 60
    assert counts["second_life"] == 200
    assert counts["presets_total"] == 260

    part = prompt_library.get_part_prompt("nose_bridge")
    assert part is not None
    assert part["label"] == "鼻梁/山根"
    assert "鼻梁" in part["instruction"]
    assert "source" not in part and "file" not in part
    assert prompt_library.get_part_prompt("does_not_exist") is None

    view = prompt_library.get_view_prompt("three_quarter_left")
    assert view is not None
    assert "45 度左侧" in view["label"]

    strength = prompt_library.get_strength_prompt("light")
    assert strength is not None
    assert "轻度" in strength["label"]

    stickers = prompt_library.get_sticker_prompts(
        ["face-petite-oval", "face-petite-oval", "missing-key"]
    )
    assert len(stickers) == 1
    assert stickers[0]["key"] == "face-petite-oval"
    assert stickers[0]["label"] == "小巧鹅蛋脸"
    assert "file" not in stickers[0]

    opt = prompt_library.get_second_life_option("scene", "coffee_shop")
    assert opt is not None
    assert opt["label"] == "咖啡店"
    assert "coffee shop" in opt["prompt"]
    assert "file" not in opt
    assert prompt_library.get_second_life_option("outfit", "coffee_shop") is None


def test_presets_endpoint_sanitizes_internal_paths(client):
    resp = client.get("/api/tool-runs/presets?tool=single-area-adjustment")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["tool"] == "single-area-adjustment"
    assert len(body["parts"]) == 29
    assert len(body["views"]) == 5
    assert len(body["strengths"]) == 3
    assert {"key", "label", "hint", "placeholder", "instruction"} == set(body["parts"][0].keys())
    raw_text = json.dumps(body, ensure_ascii=False)
    assert ".js" not in raw_text
    assert "/Users/" not in raw_text
    assert '"source"' not in raw_text
    assert '"file"' not in raw_text

    sl_resp = client.get("/api/tool-runs/presets?tool=second-life")
    assert sl_resp.status_code == 200
    sl_body = sl_resp.json()
    assert len(sl_body["items"]) == 200
    assert set(sl_body["categories"].keys()) == {"scene", "outfit", "hairstyle", "pose"}
    assert all(len(sl_body["categories"][cat]) == 50 for cat in ("scene", "outfit", "hairstyle", "pose"))
    assert '"file"' not in json.dumps(sl_body, ensure_ascii=False)

    all_resp = client.get("/api/tool-runs/presets")
    assert all_resp.status_code == 200
    assert all_resp.json()["counts"]["presets_total"] == 260
    assert ".js" not in json.dumps(all_resp.json(), ensure_ascii=False)

    missing_resp = client.get("/api/tool-runs/presets?tool=nonexistent-tool")
    assert missing_resp.status_code == 404


def test_single_area_visual_actions_cover_all_29_parts():
    parts = prompt_library.list_presets("single-area-adjustment")["parts"]
    part_keys = {part["key"] for part in parts}
    action_keys = set(prompt_library._SINGLE_AREA_VISUAL_ACTIONS.keys())
    assert part_keys.issubset(action_keys), f"missing={part_keys - action_keys}"
    for key, action in prompt_library._SINGLE_AREA_VISUAL_ACTIONS.items():
        assert action.strip(), f"empty visual action for {key}"
    # Strength directives must remain direction-neutral so filling parts (lips/temple/apple_cheeks)
    # do not collide with slimming/tightening wording.
    for tier, (_, directive) in prompt_library._SINGLE_AREA_STRENGTH_DIRECTIVES.items():
        lowered = directive.lower()
        assert "slim" not in lowered, f"strength {tier} must not hardcode 'slim'"
        assert "tighten" not in lowered, f"strength {tier} must not hardcode 'tighten'"
    assert "hydrated" not in prompt_library._SINGLE_AREA_VISUAL_ACTIONS["lips"].lower()


def test_facial_subregions_taxonomy_guardrails_and_dual_track(client):
    taxonomy = prompt_library.list_subregions()
    assert len(taxonomy["zones"]) == 6
    assert taxonomy["count"] == 35
    nose_keys = {item["key"] for item in taxonomy["by_zone"]["nose"]}
    assert {"nose_radix", "nose_dorsum", "nose_bridge", "nose_tip", "columella", "nose_wing", "nose_base"} == nose_keys

    required_fields = {
        "key",
        "parent_zone",
        "label",
        "aliases",
        "boundary_anchor",
        "forbidden_drift",
        "postop_refine_action",
        "preop_sim_action",
        "anti_artifact_guard",
    }
    for item in taxonomy["items"]:
        assert required_fields.issubset(item.keys())
        for field in ("boundary_anchor", "forbidden_drift", "postop_refine_action", "preop_sim_action", "anti_artifact_guard"):
            assert item[field].strip(), f"{item['key']} missing {field}"

    # Verify alias resolution for Chinese & English clinical terms
    assert prompt_library.resolve_subregion_key("鼻背") == "nose_dorsum"
    assert prompt_library.resolve_subregion_key("鼻小柱") == "columella"
    assert prompt_library.resolve_subregion_key("缩鼻翼") == "nose_wing"
    assert prompt_library.resolve_subregion_key("双下巴") == "double_chin"
    assert prompt_library.resolve_subregion_key("不存在的部位") is None

    # Nasolabial fold must avoid prompting the model to draw "creases"
    nlf = prompt_library.get_subregion("nasolabial_fold")
    assert nlf is not None
    assert "crease" not in nlf["preop_sim_action"].lower()
    assert "never draw" in nlf["anti_artifact_guard"].lower()

    # Dual-track prompt differentiation + anatomical guardrails
    dorsum = prompt_library.get_part_prompt("nose_dorsum")
    assert dorsum is not None
    view = prompt_library.get_view_prompt("front")
    strength = prompt_library.get_strength_prompt("standard")
    assert view is not None and strength is not None

    postop_prompt = prompt_library.build_single_area_prompt(
        resolved_selections=[dorsum],
        view=view,
        strength=strength,
        simulation_track="postop_refine",
    )
    preop_prompt = prompt_library.build_single_area_prompt(
        resolved_selections=[dorsum],
        view=view,
        strength=strength,
        simulation_track="preop_simulation",
    )
    assert "Postoperative refinement" in postop_prompt
    assert "Preoperative outcome simulation" in preop_prompt
    assert "Boundary:" in postop_prompt and "Do NOT drift:" in postop_prompt and "Guard:" in postop_prompt
    assert dorsum["postop_refine_action"] in postop_prompt
    assert dorsum["preop_sim_action"] in preop_prompt

    # HTTP endpoints expose subregions cleanly
    resp = client.get("/api/tool-runs/subregions")
    assert resp.status_code == 200
    assert resp.json()["count"] == 35
    nose_resp = client.get("/api/tool-runs/subregions?zone=nose")
    assert nose_resp.status_code == 200
    assert nose_resp.json()["count"] == 7
    assert client.get("/api/tool-runs/subregions?zone=invalid").status_code == 404


def test_ai_model_presets_and_seven_prompt_modes(client):
    resp = client.get("/api/tool-runs/presets?tool=ai-model")
    assert resp.status_code == 200
    body = resp.json()
    mode_keys = {m["key"] for m in body["modes"]}
    assert mode_keys == {
        "generate_model",
        "lifestyle_scene",
        "ugly_sim",
        "beauty_sim",
        "recovery_sim",
        "clinic_photo",
        "group_photo",
    }

    gen_prompt = prompt_library.build_ai_model_prompt(
        mode="generate_model",
        params={"gender": "女", "age": "25-30岁", "body_type": "匀称"},
        reference_roles=[],
    )
    assert "创建一位全新的女性 AI 模特标准人像" in gen_prompt
    assert "自然、高级、亲和，适合医美品牌内容" in gen_prompt

    life_prompt = prompt_library.build_ai_model_prompt(
        mode="lifestyle_scene",
        params={},
        reference_roles=[{"role": "identity", "path": "a.png"}],
    )
    assert "自然地坐在采光良好的咖啡店靠窗位置" in life_prompt

    for mode, label in (
        ("ugly_sim", "变丑效果"),
        ("beauty_sim", "变美效果"),
        ("recovery_sim", "恢复期"),
        ("clinic_photo", "院内照"),
    ):
        p = prompt_library.build_ai_model_prompt(
            mode=mode,
            params={"part": "鼻背", "change_level": "自然", "requirement": "保留自然纹理"},
            reference_roles=[{"role": "identity", "path": "a.png"}],
        )
        assert f"类型：{label}" in p
        assert "部位：鼻背" in p
        assert "客户要求：保留自然纹理" in p

    group_prompt = prompt_library.build_ai_model_prompt(
        mode="group_photo",
        params={
            "person_a_position": "左侧",
            "person_a_gesture": "自然微笑",
            "person_b_position": "右侧",
            "person_b_gesture": "轻抬手比心",
            "description": "柔和自然光咖啡馆",
        },
        reference_roles=[
            {"role": "person_a", "path": "a.png"},
            {"role": "person_b", "path": "b.png"},
            {"role": "background", "path": "bg.png"},
        ],
    )
    assert "参考图 1 锁定人物 A；参考图 2 锁定人物 B" in group_prompt
    assert "参考图 3 如存在，只用于背景、空间、光线和氛围" in group_prompt
    assert "轻抬手比心" in group_prompt


def test_second_life_prompt_handoff_continuity_lock():
    plain_prompt = prompt_library.build_second_life_prompt(
        scene={"key": "coffee_shop", "label": "咖啡店", "prompt": "warm indoor cafe light"},
    )
    assert "步骤 2 生活态预览锁定" not in plain_prompt
    assert "自然瑕疵" in plain_prompt

    locked_prompt = prompt_library.build_second_life_prompt(
        scene={"key": "coffee_shop", "label": "咖啡店", "prompt": "warm indoor cafe light"},
        handoff_lineage={"source_run_id": 12, "source_targets": ["鼻背", "下颌线"]},
    )
    assert "步骤 2 生活态预览锁定" in locked_prompt
    assert "鼻背、下颌线" in locked_prompt
    assert "不得冒充真实术后实拍" in locked_prompt
    assert "已成型部位保真细则" in locked_prompt
    assert "自然瑕疵" not in locked_prompt
    assert "不完美" not in locked_prompt
    assert "mask 覆盖区域" not in locked_prompt

    subregion_locked = prompt_library.build_second_life_prompt(
        scene={"key": "coffee_shop", "label": "咖啡店", "prompt": "warm indoor cafe light"},
        handoff_lineage={
            "source_run_id": 2,
            "source_targets": ["泪沟", "下巴"],
            "source_subregion_keys": ["tear_trough", "chin"],
            "source_simulation_track": "preop_simulation",
        },
    )
    assert "tear-trough" in subregion_locked
    assert "chin" in subregion_locked
    assert "柔和均匀的自然环境漫射光" in subregion_locked
    assert "自然瑕疵" not in subregion_locked
    assert "不完美" not in subregion_locked
    assert "mask 覆盖区域" not in subregion_locked

    override_locked = prompt_library.build_second_life_prompt(
        prompt_override="午后咖啡馆窗边抓拍",
        handoff_lineage={"source_run_id": 12, "source_targets": ["鼻尖"]},
    )
    assert "步骤 2 生活态预览锁定" in override_locked
    assert "鼻尖" in override_locked
    assert "午后咖啡馆窗边抓拍" in override_locked
    assert "自然瑕疵" not in override_locked
    assert "不完美" not in override_locked
