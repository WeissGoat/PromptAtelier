"""No paid generation: verify preparation isolation, group persistence and snapshot tests."""

import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tags_machine_core.contracts import GeneratedImage, GenerationResult
from tags_machine_core.services.novelai_usage import NovelAIUsageInfo
from tags_machine_core.style_lab.anlas import single_image_anlas
from tags_machine_core.style_lab.recipe import RecipeStore, block_from_text, tokens_from_text
from tags_machine_core.web import create_app
from tests.test_style_lab import write_nai_png


@pytest.fixture
def lab(tmp_path):
    design = tmp_path / "design"
    design.mkdir()
    config = tmp_path / "config.yaml"
    config.write_text(
        json.dumps(
            {
                "legacy": {"tags_machine_root": str(tmp_path), "design_root": str(design)},
                "runtime": {
                    "output_dir": str(tmp_path / "outputs"),
                    "cache_dir": str(tmp_path / "cache"),
                },
            }
        ),
        encoding="utf-8",
    )
    calls = []
    colors = {}

    def executor(request, options):
        calls.append(request.model_dump(mode="json"))
        output = Path(options["output_dir"]) / f"generated_{len(calls)}.png"
        # NovelAI's returned PNG omits this request-only count, as in the existing API fixture.
        params = {key: value for key, value in request.params.items() if key != "n_samples"}
        write_nai_png(output, size=(request.size.width, request.size.height), color=colors.get(len(calls), "white"), **params)
        return GenerationResult(
            backend="novelai", images=[GeneratedImage(path=output, filename=output.name)]
        )

    app = create_app(
        config_path=config, generation_executor=executor, style_lab_dir=tmp_path / "stylelab"
    )
    corpus = tmp_path / "corpus"
    write_nai_png(corpus / "origin/2026-01-01_1_one/a.png", size=(128, 192), width=64, height=96)
    write_nai_png(corpus / "origin/2026-01-01_1_one/b.png", seed=5678)
    write_nai_png(corpus / "origin/2026-01-02_2_two/c.png", seed=910)
    with TestClient(app) as client:
        opened = client.post("/api/style-lab/workspaces", json={"root": str(corpus)}).json()
        yield {
            "client": client,
            "app": app,
            "calls": calls,
            "colors": colors,
            "root": corpus,
            "opened": opened,
            "base": f"/api/style-lab/workspaces/{opened['workspace']['id']}",
        }


def groups(lab):
    images = lab["opened"]["images"]
    return {
        "revision": 0,
        "groups": [
            {"id": "cg_family", "name": "清晰漫画"},
            {
                "id": "cg_main",
                "parent_id": "cg_family",
                "name": "主流",
                "reason": "跨投稿画师栈稳定",
            },
            {"id": "cg_other", "parent_id": "cg_family", "name": "变体"},
        ],
        "membership": {
            image["id"]: "cg_main" if index < 2 else "cg_other"
            for index, image in enumerate(images)
        },
    }


def prepare(lab, count=2, identifier="prepare_one", *, preparation=None):
    client, base = lab["client"], lab["base"]
    doc = groups(lab)
    recipes = []
    for index, image in enumerate(lab["opened"]["images"][:count]):
        recipe = client.post(
            base + "/recipes", json={"image_id": image["id"], "draft": True}
        ).json()["recipe"]
        parts = [token.model_dump() for token in tokens_from_text(recipe["subject"][0]["text"])]
        recipe.update(
            id=f"recipe_{index}",
            name=f"配方{index}",
            prefix=parts[:1],
            subject=parts[1:],
            stage="edit",
            locked=True,
            source_group={"kind": "custom", "id": doc["membership"][image["id"]]},
            preparation=preparation or {"status": "ready"},
        )
        recipes.append(recipe)
    payload = {
        "id": identifier,
        "custom_groups": doc,
        "recipes": recipes,
        "summary": "投稿级分析与画风划分",
    }
    response = client.post(base + "/preparations", json=payload)
    assert response.status_code == 200, response.text
    return payload, response.json()


def wait(lab, plan):
    lab["app"].state.style_lab_service.job_manager.wait(plan["job_id"], 10)
    result = lab["client"].get(lab["base"] + f"/test-plans/{plan['id']}").json()
    assert result["status"] not in {"queued", "running"}, result
    return result


@pytest.mark.parametrize(("request_type", "add_original", "old_reason"), [
    ("NativeInfillingRequest", False, "局部重绘缺底图和蒙版。"),
    ("NativeInfillingRequest", True, "原参复现受限：add_original, inpaint"),
    ("Img2ImgRequest", False, "图生图缺底图。"),
    ("Img2ImgRequest", False, "原参复现受限：img2img"),
    ("NativeInfillingRequest", False, None),
])
def test_missing_base_warns_and_preserves_single_regeneration(lab, request_type, add_original, old_reason):
    client, base = lab["client"], lab["base"]
    path = Path(lab["opened"]["images"][0]["path"])
    write_nai_png(path, request_type=request_type, add_original_image=add_original, seed=858462734)
    lab["opened"] = client.post(base + "/scan").json()
    image_id = lab["opened"]["images"][0]["id"]
    old = {"status": "needs_review", "reason": old_reason} if old_reason else None
    prepare(lab, count=1, preparation=old)
    state = client.get(base + "/recipes").json()["recipes"][0]["preparation"]
    assert state["status"] == "ready" and not state.get("reason")
    assert "无法完全复现" in state["warnings"][0]
    groups = client.get(base + "/custom-groups").json()["groups"]
    assert next(g for g in groups if g["id"] == "cg_main")["usable_count"] == 2

    body = {"group_ids": ["cg_main"], "include_baseline": False, "variant_limit": 0}
    response = client.post(base + "/test-plans/preview", json=body)
    assert response.status_code == 200, response.text
    item, = response.json()["items"]
    assert item["preview"]["seed"] == 858462734
    assert item["role"] == "regenerate" and lab["calls"] == []
    if old:
        saved = client.get(base + "/recipes/recipe_0").json()["recipe"]["preparation"]
        assert saved["status"] == "needs_review" and saved["reason"] == old_reason
    # The fixture's executor is local. The same request must be produced by both entry points.
    run = client.post(base + "/regenerate", json={"image_id": image_id, "settings": {}}).json()["run"]
    lab["app"].state.style_lab_service.job_manager.wait(run["job_id"], 10)
    assert run["request_hash"] == item["request_hash"]
    assert run["warnings"] == item["warnings"] == state["warnings"]
    assert run["source_fingerprint"] == item["source_fingerprint"]
    preview = client.post(base + "/test-plans/preview", json=body).json()
    assert preview["reuse_count"] == 1 and preview["anlas_estimate"]["max_anlas"] == 0


def test_legacy_manual_regeneration_reuse_in_preview_and_execution(lab):
    client, base = lab["client"], lab["base"]
    prepare(lab, count=1)
    image_id = lab["opened"]["images"][0]["id"]
    run = client.post(base + "/regenerate", json={"image_id": image_id, "settings": {}}).json()["run"]
    lab["app"].state.style_lab_service.job_manager.wait(run["job_id"], 10)
    store = lab["app"].state.style_lab_store
    info = store.get(lab["opened"]["workspace"]["id"])
    saved = store.get_run(info, run["id"])
    saved.pop("source_fingerprint")
    body = {"recipe_ids": ["recipe_0"], "include_baseline": False, "variant_limit": 0}
    store.save_run(info, {**saved, "created_at": 0})
    assert client.post(base + "/test-plans/preview", json=body).json()["reuse_count"] == 0
    store.save_run(info, {**saved, "source_fingerprint": "different"})
    assert client.post(base + "/test-plans/preview", json=body).json()["reuse_count"] == 0
    store.save_run(info, saved)
    plan = client.post(base + "/test-plans/preview", json=body).json()
    assert plan["reuse_count"] == 1 and plan["anlas_estimate"]["max_anlas"] == 0
    result = wait(lab, client.post(base + f"/test-plans/{plan['id']}/start").json())
    assert result["status"] == "succeeded" and result["items"][0]["reused"]
    assert len(lab["calls"]) == 1


@pytest.mark.parametrize(("reason", "extra", "expected"), [
    ("图生图缺底图，画师归属待复核", {}, "画师归属待复核"),
    ("图生图缺底图", {"reference_strength_multiple": [0.5]}, "vibe_missing"),
])
def test_missing_base_does_not_clear_other_review_reasons(lab, reason, extra, expected):
    client, base = lab["client"], lab["base"]
    write_nai_png(Path(lab["opened"]["images"][0]["path"]), request_type="Img2ImgRequest", **extra)
    lab["opened"] = client.post(base + "/scan").json()
    prepare(lab, count=1, preparation={"status": "needs_review", "reason": reason})
    state = client.get(base + "/recipes").json()["recipes"][0]["preparation"]
    assert state["status"] == "needs_review" and expected in state["reason"]
    response = client.post(base + "/test-plans/preview", json={"recipe_ids": ["recipe_0"]})
    assert response.status_code == 400 and expected in response.text
    assert lab["calls"] == []


@pytest.mark.parametrize("seed", [6_193_685_524, 2**32 - 1])
def test_v5_source_seed_is_preserved_in_preview_and_every_request(lab, monkeypatch, seed):
    from tags_machine_core.web.routes import style_lab_workflow

    client, base = lab["client"], lab["base"]
    path = Path(lab["opened"]["images"][0]["path"])
    write_nai_png(path, source="NovelAI Diffusion V5 657484A5", seed=seed)
    lab["opened"] = client.post(base + "/scan").json()
    prepare(lab, count=1)
    client.put("/api/style-lab/shelf", json={"materials": [{"role": "action", "ref": "a", "name": "A"}]})
    monkeypatch.setattr(style_lab_workflow, "library_node",
                        lambda *args: {"sections": [{"tags": ["standing"]}]})
    body = {"recipe_ids": ["recipe_0"], "images_per_combination": 3}
    response = client.post(base + "/test-plans/preview", json=body)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert lab["calls"] == []
    assert [i["role"] for i in plan["items"]] == ["regenerate", "baseline", "variant"]
    assert [i["preview"]["seed"] for i in plan["items"]] == [seed] * 3
    assert plan["items"][-1]["seeds"] == [seed, seed + 1, seed + 2]
    result = wait(lab, client.post(base + f"/test-plans/{plan['id']}/start").json())
    assert result["status"] == "succeeded"
    expected = [seed, seed, seed, seed + 1, seed + 2]
    assert [req["seed"] for req in lab["calls"]] == expected
    assert [req["params"]["seed"] for req in lab["calls"]] == expected
    assert [req["params"]["extra_noise_seed"] for req in lab["calls"][1:]] == expected[1:]
    assert client.post(base + "/test-plans/preview", json=body).json()["reuse_count"] == 5


def test_large_seeds_are_exact_on_web_and_in_saved_plans(lab):
    client, base = lab["client"], lab["base"]
    seed = 2**64 - 1
    path = Path(lab["opened"]["images"][0]["path"])
    write_nai_png(path, source="NovelAI Diffusion V5 657484A5", seed=seed)
    lab["opened"] = client.post(base + "/scan").json()
    image = lab["opened"]["images"][0]
    assert image["seed"] == str(seed)
    detail = client.get(base + f"/images/{image['id']}").json()
    assert detail["raw_parameters"]["seed"] == str(seed)
    prepare(lab, count=1)
    body = {"recipe_ids": ["recipe_0"], "variant_limit": 0}
    plan = client.post(base + "/test-plans/preview", json=body).json()
    assert [item["preview"]["seed"] for item in plan["items"]] == [str(seed)] * 2
    result = wait(lab, client.post(base + f"/test-plans/{plan['id']}/start").json())
    assert result["status"] == "succeeded"
    assert [req["params"]["seed"] for req in lab["calls"]] == [seed, seed]
    assert result["items"][0]["results"][0]["seed"] == str(seed)
    assert client.get(base + "/runs").json()["runs"][0]["items"][0]["seed"] == str(seed)


def test_black_test_result_fails_and_is_never_reused(lab):
    prepare(lab, count=1)
    client, base = lab["client"], lab["base"]
    payload = {"recipe_ids": ["recipe_0"], "include_materials": False}
    lab["colors"][2] = "black"
    plan = client.post(base + "/test-plans", json=payload).json()
    result = wait(lab, client.post(base + f"/test-plans/{plan['id']}/start").json())
    assert result["status"] == "partial"
    baseline = result["items"][1]
    assert baseline["status"] == "failed"
    assert baseline["results"][0]["error_code"] == "black_output"
    assert client.post(base + "/test-plans", json=payload).json()["reuse_count"] == 1


def test_failed_regeneration_still_skips_dependent_baseline(lab):
    prepare(lab, count=1)
    client, base = lab["client"], lab["base"]
    lab["colors"][1] = "black"
    plan = client.post(base + "/test-plans/preview", json={"recipe_ids": ["recipe_0"], "variant_limit": 0}).json()
    result = wait(lab, client.post(base + f"/test-plans/{plan['id']}/start").json())
    assert [item["status"] for item in result["items"]] == ["failed", "skipped"]
    assert len(lab["calls"]) == 1


def test_legacy_black_result_corrects_saved_plan_and_reuse_count(lab):
    prepare(lab, count=1)
    client, base = lab["client"], lab["base"]
    payload = {"recipe_ids": ["recipe_0"], "include_materials": False}
    plan = client.post(base + "/test-plans", json=payload).json()
    result = wait(lab, client.post(base + f"/test-plans/{plan['id']}/start").json())
    assert result["status"] == "succeeded"
    baseline = result["items"][1]
    write_nai_png(Path(baseline["results"][0]["image_path"]), color="black")
    data_dir = Path(lab["opened"]["workspace"]["data_dir"])
    for path, items_of in (
        (data_dir / "test_plans" / f"{plan['id']}.json", lambda d: d["items"][1]["results"]),
        (data_dir / "runs" / baseline["run_id"] / "run.json", lambda d: d["items"]),
    ):
        saved = json.loads(path.read_text(encoding="utf-8"))
        items_of(saved)[0].pop("output_checked")
        path.write_text(json.dumps(saved), encoding="utf-8")
    corrected = client.get(base + f"/test-plans/{plan['id']}").json()
    assert corrected["status"] == "partial"
    assert corrected["items"][1]["results"][0]["error_code"] == "black_output"
    assert client.post(base + "/test-plans", json=payload).json()["reuse_count"] == 1
    assert len(lab["calls"]) == 2


def test_custom_groups_stable_stats_conflicts_locks_and_rescan(lab):
    client, base = lab["client"], lab["base"]
    response = client.put(base + "/custom-groups", json=groups(lab))
    assert response.status_code == 200, response.text
    saved = response.json()
    by_id = {group["id"]: group for group in saved["groups"]}
    assert by_id["cg_family"]["post_count"] == 2
    assert by_id["cg_main"]["post_count"] == 1
    assert by_id["cg_main"]["image_count"] == 2
    assert client.put(base + "/custom-groups", json=groups(lab)).status_code == 409
    by_id["cg_main"]["name"] = "人工命名"
    by_id["cg_main"]["locked"] = True
    saved = client.put(base + "/custom-groups", json=saved).json()
    agent = copy.deepcopy(saved)
    next(group for group in agent["groups"] if group["id"] == "cg_main")["name"] = "覆盖人工"
    assert client.put(base + "/custom-groups", json={**agent, "actor": "agent"}).status_code == 409
    moved = copy.deepcopy(saved)
    moved["membership"][lab["opened"]["images"][0]["id"]] = "cg_other"
    assert client.put(base + "/custom-groups", json={**moved, "actor": "agent"}).status_code == 409
    write_nai_png(lab["root"] / "origin/new.png")
    client.post(base + "/scan", json={})
    after = client.get(base + "/custom-groups").json()
    assert after["membership"] == saved["membership"]
    assert len(after["ungrouped_image_ids"]) == 1
    assert (
        next(group for group in after["groups"] if group["id"] == "cg_main")["name"] == "人工命名"
    )
    assert lab["calls"] == []


def test_invalid_group_tree_members_and_representative_are_rejected(lab):
    client, base = lab["client"], lab["base"]
    doc = groups(lab)
    doc["groups"][0]["parent_id"] = "cg_main"
    assert client.put(base + "/custom-groups", json=doc).status_code == 400
    doc = groups(lab)
    doc["membership"]["not_in_workspace"] = "cg_main"
    assert client.put(base + "/custom-groups", json=doc).status_code == 400
    doc = groups(lab)
    doc["groups"][1]["representative_image_id"] = lab["opened"]["images"][-1]["id"]
    assert client.put(base + "/custom-groups", json=doc).status_code == 400


def test_prepare_never_generates_and_is_idempotent_and_paginated(lab):
    payload, result = prepare(lab)
    assert result["status"] == "succeeded"
    assert lab["calls"] == []
    client, base = lab["client"], lab["base"]
    again = client.post(base + "/preparations", json=payload)
    assert again.json() == result
    assert len(client.get(base + "/recipes").json()["recipes"]) == 2
    assert client.get(base + "/custom-groups").json()["revision"] == 1
    context = client.get(base + "/analysis-context?limit=1").json()
    assert context["total_posts"] == 2
    assert context["next_offset"] == 1
    summaries = client.get(base + "/recipes").json()["recipes"]
    assert all(recipe["preparation"]["status"] == "ready" for recipe in summaries)
    assert all(recipe["source_group"]["kind"] == "custom" for recipe in summaries)
    saved = client.get(base + "/recipes/recipe_0").json()["recipe"]
    service = lab["app"].state.style_lab_service
    from tags_machine_core.style_lab.recipe import Recipe

    assert (
        len(
            service._group_image_ids(
                Recipe.model_validate(saved),
                service.store.load_index(
                    lab["app"].state.style_lab_store.get(lab["opened"]["workspace"]["id"])
                ).images,
                lab["app"].state.style_lab_store.get(lab["opened"]["workspace"]["id"]),
            )
        )
        == 2
    )


def test_prepare_resumes_without_duplicating_groups_or_overwriting_recipes(lab, monkeypatch):
    original = RecipeStore.create
    failure = {"first": True}

    def interrupted(store, recipe):
        if recipe.id == "recipe_1" and failure["first"]:
            failure["first"] = False
            raise OSError("simulated interrupted write")
        return original(store, recipe)

    monkeypatch.setattr(RecipeStore, "create", interrupted)
    payload, record = prepare(lab)
    assert record["status"] == "partial"
    response = lab["client"].post(lab["base"] + "/preparations", json=payload)
    assert response.json()["status"] == "succeeded"
    assert lab["client"].get(lab["base"] + "/custom-groups").json()["revision"] == 1
    assert len(lab["client"].get(lab["base"] + "/recipes").json()["recipes"]) == 2
    assert lab["calls"] == []


def test_snapshot_plan_only_tests_selected_recipe_and_preserves_saved_content(lab):
    prepare(lab)
    client, base = lab["client"], lab["base"]
    original = client.get(base + "/recipes/recipe_0").json()["recipe"]
    variant = copy.deepcopy(original)
    variant["subject"] = [
        token.model_dump() for token in block_from_text("1girl, solo, standing", "manual")
    ]
    variant["character"]["captions"][0]["tokens"] = [
        token.model_dump() for token in block_from_text("girl, black hair", "manual")
    ]
    payload = {
        "recipe_ids": ["recipe_0"],
        "variants": [{"recipe_id": "recipe_0", "recipe": variant, "label": "站姿黑发"}],
    }
    response = client.post(base + "/test-plans", json=payload)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert lab["calls"] == []
    assert plan["estimated_count"] == 3
    result = wait(lab, client.post(base + f"/test-plans/{plan['id']}/start").json())
    assert result["status"] == "succeeded", result
    assert len(lab["calls"]) == 3
    assert client.get(base + "/recipes/recipe_0").json()["recipe"] == original
    assert all(item["recipe_id"] == "recipe_0" for item in result["items"])
    for request in lab["calls"]:
        assert request["seed"] == 1234
        assert request["size"] == {"width": 64, "height": 96}
    assert "standing" in lab["calls"][-1]["prompt"]
    assert "sitting" not in lab["calls"][-1]["prompt"]
    client.post(base + f"/test-plans/{plan['id']}/start")
    assert len(lab["calls"]) == 3
    second = client.post(base + "/test-plans", json=payload).json()
    assert second["reuse_count"] == 3
    assert (
        wait(lab, client.post(base + f"/test-plans/{second['id']}/start").json())["status"]
        == "succeeded"
    )
    assert len(lab["calls"]) == 3


@pytest.mark.parametrize(("width", "height", "params", "prices"), [
    (1216, 832, {"steps": 28}, (0, 20)),
    (1024, 1024, {"steps": 28}, (0, 20)),
    (1216, 832, {"steps": 29}, (20, 20)),
    (1536, 1024, {"steps": 28, "sm_dyn": True, "uncond_scale": 0}, (55, 55)),
])
def test_base_anlas_prices(width, height, params, prices):
    assert single_image_anlas({"params": params, "size": {"width": width, "height": height}}) == prices


def test_group_selection_expands_and_shared_source_regenerates_once(lab, monkeypatch):
    from tags_machine_core.web.routes import style_lab_workflow

    usage = NovelAIUsageInfo(tier=3, tier_name="Opus", active=False)
    monkeypatch.setattr(style_lab_workflow, "get_novelai_usage", lambda request: usage)
    prepare(lab)
    client, base = lab["client"], lab["base"]
    recipe = client.get(base + "/recipes/recipe_0").json()["recipe"]
    recipe.update(id="recipe_same_source", name="同源另一配方")
    assert client.post(base + "/recipes", json={"recipe": recipe}).status_code == 200
    plan = client.post(
        base + "/test-plans",
        json={
            "group_ids": ["cg_main"],
            "recipe_ids": ["recipe_0"],
            "include_materials": False,
            "continue_on_drift": True,
        },
    ).json()
    assert len(plan["recipe_ids"]) == 3
    assert sum(item["kind"] == "regenerate" for item in plan["items"]) == 2
    assert plan["estimated_count"] == 5
    estimate = plan["anlas_estimate"]
    assert estimate["is_opus"] is False
    rows = {row["recipe_id"]: row["max_anlas"] for row in estimate["recipes"]}
    assert rows == {"recipe_0": 6, "recipe_1": 6, "recipe_same_source": 4}
    assert estimate["min_anlas"] == estimate["max_anlas"] == sum(rows.values())
    usage.active = True
    new = client.post(base + "/test-plans/preview", json={"group_ids": ["cg_main"], "variant_limit": 0}).json()
    assert new["anlas_estimate"]["is_opus"] is True
    assert new["anlas_estimate"]["max_anlas"] == 0
    assert client.get(base + f"/test-plans/{plan['id']}").json()["anlas_estimate"] == estimate
    assert lab["calls"] == []


def test_content_change_without_version_increment_invalidates_plan(lab):
    prepare(lab, count=1)
    client, base = lab["client"], lab["base"]
    plan = client.post(
        base + "/test-plans", json={"recipe_ids": ["recipe_0"], "include_materials": False}
    ).json()
    recipe = client.get(base + "/recipes/recipe_0").json()["recipe"]
    version = recipe["version"]
    recipe["subject"] = [
        token.model_dump() for token in block_from_text("1girl, standing", "manual")
    ]
    saved = client.put(
        base + "/recipes/recipe_0", json={"recipe": recipe, "base_version": version}
    ).json()["recipe"]
    assert saved["version"] == version
    assert client.post(base + f"/test-plans/{plan['id']}/start").status_code == 409
    assert lab["calls"] == []


def test_shelf_requires_prepared_variants_and_keeps_exclusions_snapshot(lab):
    prepare(lab, count=1)
    client, base = lab["client"], lab["base"]
    shelf = {
        "materials": [
            {"role": "character", "ref": "characters/test", "name": "测试角色", "excluded": ["hat"]}
        ]
    }
    client.put("/api/style-lab/shelf", json=shelf)
    plan = client.post(base + "/test-plans", json={"recipe_ids": ["recipe_0"]}).json()
    assert plan["status"] == "awaiting_content"
    assert plan["shelf"]["materials"][0]["excluded"] == ["hat"]
    assert client.post(base + f"/test-plans/{plan['id']}/start").status_code == 400
    client.put("/api/style-lab/shelf", json={"materials": []})
    assert client.get(base + f"/test-plans/{plan['id']}").json()["shelf"] == plan["shelf"]
    assert lab["calls"] == []


def test_web_matrix_preview_checks_shelf_and_merges_identical_render_requests(lab):
    prepare(lab, count=1)
    client, base = lab["client"], lab["base"]
    card = {"role": "character", "ref": "characters/test", "name": "测试角色", "excluded": ["hat"]}
    client.put("/api/style-lab/shelf", json={"materials": [card]})
    recipe = client.get(base + "/recipes/recipe_0").json()["recipe"]
    variant = {**recipe, "materials": [card]}
    body = {
        "recipe_ids": [recipe["id"]],
        "expected_materials": [card],
        "merge_duplicate_variants": True,
        "variants": [{"recipe_id": recipe["id"], "label": card["name"], "recipe": variant}],
    }
    response = client.post(base + "/test-plans", json=body)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["status"] == "draft" and plan["estimated_count"] == 2
    assert plan["items"][1]["matching_variants"] == [card["name"]]
    assert not plan["missing_variants"]
    client.put("/api/style-lab/shelf", json={"materials": []})
    assert client.post(base + "/test-plans", json=body).status_code == 409
    assert lab["calls"] == []


def test_snapshot_cannot_relabel_version_or_change_group_and_bad_requests_are_400(lab):
    prepare(lab, count=1)
    client, base = lab["client"], lab["base"]
    recipe = client.get(base + "/recipes/recipe_0").json()["recipe"]
    recipe["version"] += 1
    response = client.post(
        base + "/test-plans",
        json={
            "recipe_ids": ["recipe_0"],
            "variants": [{"recipe_id": "recipe_0", "recipe": recipe}],
        },
    )
    assert response.status_code == 400
    assert (
        client.post(base + "/test-plans", json={"variants": {"wrong": "shape"}}).status_code == 400
    )
    assert lab["calls"] == []


@pytest.mark.parametrize("verdict", ["drift", "param_diff"])
@pytest.mark.parametrize("strict", [False, True])
def test_comparison_only_blocks_in_strict_mode(lab, monkeypatch, verdict, strict):
    prepare(lab, count=1)
    client, base = lab["client"], lab["base"]
    import tags_machine_core.style_lab.service as service_module

    monkeypatch.setattr(
        service_module, "compare_with_source", lambda *args, **kwargs: {"verdict": verdict}
    )
    body = {"recipe_ids": ["recipe_0"], "variant_limit": 0}
    if strict:
        body["continue_on_drift"] = False
    endpoint = "/test-plans" if strict else "/test-plans/preview"
    plan = client.post(base + endpoint, json=body).json()
    result = wait(lab, client.post(base + f"/test-plans/{plan['id']}/start").json())
    assert result["items"][0]["results"][0]["compare"]["verdict"] == verdict
    assert result["status"] == ("partial" if strict else "succeeded")
    assert len(lab["calls"]) == (1 if strict else 2)
    assert result["items"][1]["status"] == ("skipped" if strict else "succeeded")
    source = Path(lab["opened"]["images"][0]["path"])
    write_nai_png(source, seed=1)
    summary = client.get(base + "/recipes").json()["recipes"][0]
    assert summary["preparation"]["status"] == "stale"


@pytest.mark.parametrize(("regenerate", "baseline", "mode", "width", "height"), [
    (True, False, "portrait", 832, 1216),
    (False, True, "landscape", 1216, 832),
    (False, False, "square", 1024, 1024),
])
def test_material_size_and_optional_stages(lab, monkeypatch, regenerate, baseline, mode, width, height):
    from tags_machine_core.web.routes import style_lab_workflow

    prepare(lab, count=1)
    client, base = lab["client"], lab["base"]
    card = {"role": "action", "ref": "a", "name": "A"}
    client.put("/api/style-lab/shelf", json={"materials": [card]})
    monkeypatch.setattr(style_lab_workflow, "library_node",
                        lambda *args: {"sections": [{"tags": ["standing"]}]})
    body = {
        "recipe_ids": ["recipe_0"], "material_size": mode,
        "include_regenerate": regenerate, "include_baseline": baseline,
    }
    plan = client.post(base + "/test-plans/preview", json=body).json()
    roles = (["regenerate"] if regenerate else []) + (["baseline"] if baseline else [])
    assert [i["role"] for i in plan["items"]] == roles + ["variant"]
    assert plan["estimated_count"] == len(roles) + 1
    assert plan["items"][0]["dependency"] is None
    if roles:
        assert plan["items"][0]["preview"]["size"] == {"width": 64, "height": 96}
        assert plan["items"][1]["dependency"] == plan["items"][0]["id"]
    assert plan["items"][-1]["preview"]["size"] == {"width": width, "height": height}
    result = wait(lab, client.post(base + f"/test-plans/{plan['id']}/start").json())
    assert result["status"] == "succeeded"
    assert len(lab["calls"]) == len(roles) + 1
    assert lab["calls"][-1]["size"] == {"width": width, "height": height}
    assert client.post(base + "/test-plans/preview", json=body).json()["reuse_count"] == len(roles) + 1
    body["material_size"] = "source"
    assert client.post(base + "/test-plans/preview", json=body).json()["reuse_count"] == len(roles)


def test_material_only_random_sizes_are_frozen_for_resume_and_pricing(lab, monkeypatch):
    from tags_machine_core.style_lab import test_plans
    from tags_machine_core.web.routes import style_lab_workflow

    prepare(lab, count=1)
    client, base = lab["client"], lab["base"]
    body = {"recipe_ids": ["recipe_0"], "include_regenerate": False, "include_baseline": False,
            "material_size": "random", "images_per_combination": 3}
    assert client.post(base + "/test-plans/preview", json=body).status_code == 400
    assert client.post(base + "/test-plans/preview", json={**body, "material_size": "bad"}).status_code == 422
    client.put("/api/style-lab/shelf", json={"materials": [{"role": "action", "ref": "a", "name": "A"}]})
    monkeypatch.setattr(style_lab_workflow, "library_node",
                        lambda *args: {"sections": [{"tags": ["standing"]}]})
    monkeypatch.setattr(style_lab_workflow, "get_novelai_usage",
                        lambda request: NovelAIUsageInfo(active=True, tier=1, tier_name="Tablet"))
    sizes = [(832, 1216), (1216, 832), (1024, 1024)]
    monkeypatch.setattr(test_plans, "plan_sizes", lambda mode, count: sizes)
    plan = client.post(base + "/test-plans/preview", json=body).json()
    assert plan["estimated_count"] == 3
    assert plan["anlas_estimate"]["min_anlas"] == 3 * 32
    assert plan["items"][0]["sizes"] == [{"width": w, "height": h} for w, h in sizes]
    monkeypatch.setattr(test_plans, "plan_sizes", lambda *args: pytest.fail("sizes redrawn"))
    lab["colors"][2] = "black"
    path = base + f"/test-plans/{plan['id']}/start"
    assert wait(lab, client.post(path).json())["status"] == "partial"
    assert wait(lab, client.post(path).json())["status"] == "succeeded"
    assert len(lab["calls"]) == 4
    for request, (w, h) in zip(lab["calls"], [*sizes, sizes[1]], strict=True):
        assert request["size"] == {"width": w, "height": h}
        assert (request["params"]["width"], request["params"]["height"]) == (w, h)


def test_round_generates_three_per_pair_and_resumes_only_missing_image(lab, monkeypatch):
    from tags_machine_core.web.routes import style_lab_workflow

    monkeypatch.setattr(style_lab_workflow, "get_novelai_usage",
                        lambda request: NovelAIUsageInfo(error="offline"))

    prepare(lab, count=1)
    client, base = lab["client"], lab["base"]
    cards = [
        {"role": role, "ref": f"{role}{n}", "name": f"{role}{n}", "excluded": []}
        for role, count in (("character", 3), ("action", 7))
        for n in range(count)
    ]
    client.put("/api/style-lab/shelf", json={"materials": cards})
    monkeypatch.setattr(style_lab_workflow, "library_node",
                        lambda ref, role, request: {"sections": [{"tags": [ref]}]})
    body = {"recipe_ids": ["recipe_0"], "variant_limit": None, "images_per_combination": 3}
    plan = client.post(base + "/test-plans/preview", json=body).json()
    assert plan["estimated_count"] == 23 and plan["reuse_count"] == 0
    estimate = plan["anlas_estimate"]
    assert estimate["is_opus"] is None and estimate["min_anlas"] == 0
    assert estimate["max_anlas"] == estimate["recipes"][0]["max_anlas"] == 2 + 22 * 4
    assert plan["variant_limit"] == 7 and len(plan["items"]) == 9
    variants = plan["items"][2:]
    for n, item in enumerate(variants):
        assert item["label"] == f"character{n % 3} × action{n}"
        assert item["seeds"] == [1234, 1235, 1236]
    lab["colors"][4] = "black"
    path = base + f"/test-plans/{plan['id']}"
    first = wait(lab, client.post(path + "/start").json())
    assert first["status"] == "partial"
    assert len(lab["calls"]) == 23
    assert [r["status"] for r in first["items"][2]["results"]] == ["succeeded", "failed", "succeeded"]
    final = wait(lab, client.post(path + "/start").json())
    assert final["status"] == "succeeded"
    assert len(lab["calls"]) == 24 and lab["calls"][-1]["seed"] == 1235
    for item in final["items"][2:]:
        assert [r["seed"] for r in item["results"]] == [1234, 1235, 1236]
        run = client.get(base + "/runs/" + item["run_id"]).json()["run"]
        assert run["items"] == item["results"] and run["settings"]["count"] == 3
        for row in item["results"]:
            assert client.get(base + "/file", params={"path": row["image_path"], "size": 160}).status_code == 200
    again = client.post(base + "/test-plans/preview", json=body).json()
    assert again["reuse_count"] == 23
    assert again["anlas_estimate"]["max_anlas"] == 0
    assert wait(lab, client.post(base + f"/test-plans/{again['id']}/start").json())["status"] == "succeeded"
    assert len(lab["calls"]) == 24
