"""Cross-character recipes from Web preview through persisted grouping and render construction."""
from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tags_machine_core.web.routes.compare import router
from tags_machine_core.web.services import compare_v2 as v2, compare_v2_rows as rows

BASE = dict(id="base", name="source", role="baseline", order=0, visible=True)
EDIT = dict(source=dict(role="<name>", work="<work>"), target=dict(role="{{{<name>}}}", work=""))
V = dict(id="v", name="weight", role="variant", order=1, visible=True, roleEdit=EDIT)


def sample(i, name, work):
    return dict(id=str(i), name=f"row {i}", character=f"Person {i}", template=dict(
        prompt=f"{name}, {work}, light", negative="fog", model="nai-diffusion-3", width=64, height=64,
        steps=25, scale=5, seed=200+i, sampler="k_euler"))


@pytest.mark.parametrize("threshold", [1, 9999])
def test_cross_character_preview_persistence_manual_pick_and_groups(tmp_path, monkeypatch, threshold):
    monkeypatch.setattr(rows, "PAGE_THRESHOLD", threshold)
    cases = [sample(0, "first_hero", "work_a"), sample(1, "second hero", "work b"), sample(2, "third", "book")]
    for i in range(2):
        node = tmp_path / "character" / f"Person {i}"
        node.mkdir(parents=True)
        (node / "tags.txt").write_text(cases[i]["template"]["prompt"].rsplit(",", 1)[0] + "\nhair", "utf8")
    store = v2.CompareV2Store(tmp_path / "lib", design_root=tmp_path)
    artist = store.create_artist("Sketch")["id"]
    eid = store.create_experiment(artist, "test", cases=cases, variants=[BASE])["id"]
    app = FastAPI()
    app.state.compare_v2_store = store
    app.include_router(router, prefix="/api")
    client = TestClient(app)
    url = "/api/compare/v2/experiments/" + eid
    result = client.post(url + "/positions/preview", json={"variant": V, "caseId": "1"}).json()
    assert result["rolePreview"]
    assert result["sample"]["prompt"] == "{{{second hero}}}, light"
    assert result["sample"]["roleBinding"]["source"] == "node"
    assert result["counts"] == dict(total=3, ready=2, pending=1, duplicate=0, noop=0, done=0)
    page = store.get_experiment(eid, limit=1)
    assert "roleBinding" not in page["cases"][0]
    page["variants"].append(deepcopy(V))
    saved = client.put(url, json=page)
    assert saved.status_code == 200, saved.text
    assert saved.json()["cases"][0]["roleBinding"]["source"] == "node"
    duplicate = store.preview_positions(eid, dict(V, id="repeat", order=2))
    assert duplicate["counts"]["duplicate"] == 2
    pending = store.get_experiment(eid, offset=2, limit=1)
    third = pending["cases"][-1]
    assert pending["cells"]["2"]["v"]["actualDiffKey"].startswith("PENDING:")
    with pytest.raises(ValueError, match="角色待确认"):
        store._build_render_prepared(exp=pending, case=third, variant=V, cell={}, output_dir="")
    third["roleBinding"] = dict(name="third", at=0, work="book", source="manual")
    store.save_experiment(eid, pending)
    exp = store.get_experiment(eid)
    assert exp["cases"][-1]["roleBinding"] == third["roleBinding"]
    assert store.preview_experiment_run(eid, skip_completed=True)["positionPendingCount"] == 0
    assert store._build_render_prepared(exp=exp, case=third, variant=V, cell={}, output_dir="")[
        "render_request"]["prompt"] == "{{{third}}}, light"
    groups = store.get_artist_diff_groups(artist, paging=dict(
        offset=0, limit=10, group_key=None, item_offset=0, item_limit=10, kind="all", sort="default"))["groups"]
    assert len(groups) == 2
    assert groups[1]["label"] == "角色, 作品 → {{{角色}}}"
    assert groups[1]["totalCount"] == 3
    assert {item["actualDiff"]["promptRemoved"][0] for item in groups[1]["items"]} == {
        "first_hero", "second hero", "third"}
    assert store.import_cases(eid, source="experiment", options={
        "sourceExperimentId": eid, "dryRun": True, "dedupe": False, "caseIds": ["2"],
    })["previewItems"][0]["positionIssues"] == []


def test_role_group_preserves_other_operations_and_spelling_override():
    case = dict(sample(1, "first hero", "book"), roleBinding=dict(name="first hero", work="book"))
    resolve = v2.resolve_cell_effective
    key = resolve(case, V)["actualDiffKey"]
    spelling = resolve(case, V, {"prompt": "{{{first_hero}}},light"})
    assert spelling["actualDiffKey"] == key
    assert spelling["effectivePrompt"] == "{{{first_hero}}},light"
    assert resolve(case, V, {"prompt": "other, light"})["actualDiffKey"] != key
    assert resolve(case, dict(V, roleEdit=dict(EDIT, target=EDIT["source"])))["isNoOp"]
    assert resolve(case, dict(V, paramOverrides={"scale": {"mode": "set", "value": 6}}))["actualDiffKey"] != key
    assert resolve(case, dict(V, negativeDiff={"added": ["cloud"]}))["actualDiffKey"] != key
    assert resolve(case, dict(V, promptDiff={"added": ["other"]}))["actualDiffKey"] != key
    plus = dict(V, roleEdit=dict(EDIT, edit=[[["light"], ["shade"]]]))
    assert resolve(case, plus)["effectivePrompt"] == "{{{first hero}}}, shade"
    assert resolve(case, plus)["actualDiffKey"] != key
    case["positionLayout"] = {"artist.2": [2, 3]}
    pos = dict(V, promptDiff={"positionEdits": [dict(op="insert", block=["sky"],
                                                    to=dict(section="artist", index=2, edge="after"))]})
    assert resolve(case, pos)["effectivePrompt"] == "{{{first hero}}}, light, sky"


def test_mismatches_never_guess():
    case = dict(sample(1, "hero", "book"), roleBinding=dict(name="hero", work="other"))
    assert "不一致" in v2.resolve_cell_effective(case, V)["actualDiff"]["positionIssue"]
    case["roleBinding"]["work"] = "book"
    case["template"]["prompt"] += ", hero"
    assert "不唯一" in v2.resolve_cell_effective(case, V)["actualDiff"]["positionIssue"]
    case["roleBinding"]["at"] = 0
    assert v2.resolve_cell_effective(case, V)["effectivePrompt"] == "{{{hero}}}, light, hero"
    bad = dict(V, roleEdit=dict(EDIT, target=dict(role="first hero", work="")))
    assert v2.resolve_cell_effective(case, bad)["actualDiff"]["positionIssue"]
