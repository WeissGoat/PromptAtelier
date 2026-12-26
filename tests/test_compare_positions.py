"""Web position recipes use the same decisions in preview, persistence and render planning."""
from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tags_machine_core.web.routes.compare import router
from tags_machine_core.web.services import compare_v2 as v2, compare_v2_rows as rows
from tags_machine_core.web.services.compare_position_nodes import Resolver
from tags_machine_core.web.services.compare_positions import apply

LATE = {"section": "action.main", "edge": "after"}
EARLY = {"section": "artist", "index": 2, "after": ["detailed"], "before": ["light"]}
BASE = dict(id="base", name="source", role="baseline", order=0, visible=True)


def variant(name="v", *, to=EARLY, source=None, block=None, op="insert"):
    edit = dict(op=op, block=block or ["blue", "blue"], to=to)
    if source:
        edit["from"] = source
    return dict(id=name, name=name, role="variant", order=1, visible=True,
                promptDiff=dict(added=[], removed=[], positionEdits=[edit]))


def sample(i, *, prompt=None):
    return dict(id=str(i), name=f"row {i}", action="Wave", character=f"Person {i}", template=dict(
        prompt=prompt or f"ink, name {i}, sharp, detailed, light, hand, wave, trees, hair {i}, film",
        negative="noise, haze", model="nai-diffusion-4-5-full", width=64, height=64,
        steps=25, scale=5, seed=200+i, sampler="k_euler"))


@pytest.fixture
def studio(tmp_path):
    def node(role, name, text):
        folder = tmp_path / role / name
        folder.mkdir(parents=True)
        (folder / "tags.txt").write_text(text, encoding="utf8")
    node("artist", "Sketch", "ink\nsharp, detailed, light\nfilm")
    node("action", "Wave", "hand, wave")
    node("character", "Person 1", "name 1\nhair 1")
    store = v2.CompareV2Store(tmp_path / "cases", design_root=tmp_path)
    return store, store.create_artist("Sketch")["id"]


def test_absolute_and_relative_references_respect_configured_root(studio, tmp_path):
    linked = tmp_path / "artist" / "Sketch"
    resolver = Resolver(tmp_path, {"nodeRef": str(linked)})
    assert resolver.read({}, "artist")[0][1] == ["sharp", "detailed", "light"]
    assert resolver.find("artist", "artist/Sketch") == linked.resolve()
    assert not resolver.find("action", str(linked))
    assert not resolver.find("artist", "../other")
    assert not resolver.find("artist", str(tmp_path.parent / "Sketch"))


def test_legacy_names_use_archive_and_explicit_references_stay_in_workspace(studio, tmp_path):
    old = tmp_path / "archive"
    for role, name, text in [("action", "Wave", "walk, turn"), ("artist", "Sketch", "old")]:
        folder = old / role / name
        folder.mkdir(parents=True)
        (folder / "tags.txt").write_text(text, encoding="utf8")
    resolver = Resolver(tmp_path, {"name": "Sketch"}, old)
    case = sample(1)
    assert resolver.read(case, "artist")[0][0] == ["ink"]
    assert resolver.read(case, "action")[0] == [["walk", "turn"]]
    case["template"]["nodeRefs"] = {"action": [{"ref": "action/Wave"}]}
    assert resolver.read(case, "action")[0] == [["hand", "wave"]]
    case["template"]["nodeRefs"]["action"][0]["hash"] = "different-version"
    assert resolver.read(case, "action")[0] == []


def test_missing_action_read_only_from_matching_registered_source(tmp_path, monkeypatch):
    from tags_machine_core.web.services import compare_position_nodes as nodes
    source = tmp_path / "source.png"
    source.write_bytes(b"mock")
    calls = []

    def resolve(path):
        calls.append(path)
        return source

    monkeypatch.setattr(nodes, "read_png_text_chunks_fast", lambda *a, **kw: {
        "Comment": '{"seed":201,"prompt":"ink, hand, wave"}', "action": "Wave"})
    case = sample(1, prompt="ink, hand, wave")
    case["template"]["sourceImage"] = {"sourcePath": str(source)}
    case["action"] = None
    resolver = Resolver(None, resolve_image=resolve)
    resolver.prepare(case, {"artist.2"})
    assert not calls
    wrong = deepcopy(case)
    wrong["template"]["seed"] += 1
    resolver.prepare(wrong, {"action.main"})
    assert not wrong["action"]
    resolver.prepare(case, {"action.main"})
    assert case["action"] == "Wave"


def test_artist_only_then_action_on_demand(studio, monkeypatch):
    store, artist = studio
    calls = []
    read = Resolver.read

    def track(self, case, role):
        calls.append(role)
        return read(self, case, role)

    monkeypatch.setattr(Resolver, "read", track)
    exp = store.create_experiment(artist, "test", cases=[sample(1)], variants=[BASE, variant()])
    assert calls == ["artist"]
    case = exp["cases"][0]
    assert case["positionLayout"] == {"artist.1": [0, 1], "artist.2": [2, 5], "artist.3": [9, 10]}
    assert v2.resolve_cell_effective(case, variant())["effectivePrompt"].startswith(
        "ink, name 1, sharp, detailed, blue, blue, light")
    store.patch_cell(exp["id"], "1", "v", {"note": "keep snapshot"})
    assert calls == ["artist"]
    before = store._experiment_path(exp["id"]).read_bytes()
    preview = store.preview_positions(exp["id"], variant(to=LATE))
    assert calls == ["artist", "artist", "action"]
    assert "wave, blue, blue, trees" in preview["sample"]["prompt"]
    assert before == store._experiment_path(exp["id"]).read_bytes()
    assert store.preview_positions(exp["id"], variant(to={"section": "character.traits", "edge": "before"}))[
        "sample"]["prompt"].endswith("trees, blue, blue, hair 1, film")


def test_move_inside_artist_and_back_without_reusing_word_numbers(studio):
    store, artist = studio
    early = variant(op="move", source=LATE)
    late = variant(op="move", source=EARLY, to=LATE)
    cases = [sample(i, prompt="extra, " * i + "ink, sharp, detailed, light, hand, wave, blue, blue, trees, film")
             for i in (1, 3)]
    exp = store.create_experiment(artist, "test", cases=cases, variants=[BASE, early])
    keys = set()
    for case in exp["cases"]:
        resolved = v2.resolve_cell_effective(case, early)
        assert not resolved["isNoOp"] and resolved["diffKinds"] == ["prompt"]
        assert not resolved["actualDiff"]["promptAdded"] and not resolved["actualDiff"]["promptRemoved"]
        keys.add(resolved["actualDiffKey"])
        assert "detailed, blue, blue, light" in resolved["effectivePrompt"]
        changed = deepcopy(case)
        changed["template"]["prompt"] = resolved["effectivePrompt"]
        store._prepare_positions(exp, [changed], [late])
        assert v2.resolve_cell_effective(changed, late)["effectivePrompt"] == case["template"]["prompt"]
    assert len(keys) == 1


@pytest.mark.parametrize("threshold", [4, 99999])
def test_all_pages_pending_not_duplicate_manual_pick_and_render_guard(studio, monkeypatch, threshold):
    store, artist = studio
    monkeypatch.setattr(rows, "PAGE_THRESHOLD", threshold)
    n = 103
    cases = [sample(i) for i in range(n-1)] + [sample(n-1, prompt="ink, question, film")]
    v = variant()
    exp = store.create_experiment(artist, "test", cases=cases, variants=[BASE, v, variant("same")])
    eid = exp["id"]
    app = FastAPI()
    app.state.compare_v2_store = store
    app.include_router(router, prefix="/api")
    response = TestClient(app).post(f"/api/compare/v2/experiments/{eid}/positions/preview",
                                    json={"variant": v, "caseId": "102"})
    assert response.status_code == 200
    gaps = TestClient(app).get(f"/api/compare/v2/experiments/{eid}/positions/layout",
                               params={"case_id": "101", "section": "action.main"})
    assert gaps.json() == {"span": [5, 7]}
    data = response.json()
    assert data["counts"] == dict(total=103, ready=102, pending=1, duplicate=0, done=0, noop=0)
    assert data["sample"]["id"] == "102" and data["issues"][0]["id"] == "102"
    plan = store.preview_experiment_run(eid, skip_completed=True, sample_limit=0)
    assert plan["positionPendingCount"] == 2 and plan["duplicateEffectiveCount"] == n-1
    assert plan["runnableCount"] == 2*n-1
    with pytest.raises(ValueError, match="待确认"):
        store._build_render_prepared(exp=exp, case=cases[-1], variant=v, cell={}, output_dir="")
    pick = dict(index=0, text=cases[-1]["template"]["prompt"], edits=v["promptDiff"]["positionEdits"], at=1)
    override = {"positionPicks": {"prompt": pick}}
    store.patch_cell(eid, "102", "v", {"cellOverride": override})
    assert store.preview_experiment_run(eid, skip_completed=True, sample_limit=0)["positionPendingCount"] == 1
    assert store.preview_positions(eid, v, "102")["sample"]["prompt"] == "ink, blue, blue, question, film"
    assert "失效" in store.preview_positions(eid, variant(block=["orange"]), "102")["sample"]["diff"]["positionIssue"]
    assert store.get_experiment(eid)["cells"]["102"]["same"]["actualDiff"]["positionIssue"]


def test_order_negative_and_full_override():
    case = sample(1)
    v = variant()
    v["negativeDiff"] = dict(positionEdits=[dict(op="move", block=["haze"], to={"section": "prompt", "edge": "before"})])
    result = v2.resolve_cell_effective(case, v, {"prompt": case["template"]["prompt"]})
    assert result["effectiveNegative"] == "haze, noise"
    assert result["diffKinds"] == ["negative"]
    assert not result["isNoOp"] and result["actualDiff"]["positions"][0]["channel"] == "negative"
    assert not v2.resolve_cell_effective(case, variant(), {"prompt": "name 1, " + case["template"]["prompt"].replace("name 1, ", "")})["isNoOp"]


def test_token_boundaries_and_unique_source():
    end = {"section": "prompt", "edge": "after"}
    edit = dict(op="move", block=["sky"], to=end)
    assert apply("a, sky", [edit]) == ("a, sky", [])
    for text in ("a, sky, sky", "a, {sky, fog}", "a, ||sky, fog||", "a, 1.2::sky, fog::"):
        with pytest.raises(ValueError, match="待移动"):
            apply(text, [edit])
    chosen = dict(edit, **{"from": {"section": "phrase", "after": ["a"]}})
    assert apply("a, sky, sky, b", [chosen])[0] == "a, sky, b, sky"
    assert apply("a, {sky, fog}, b", [dict(edit, block=["{sky, fog}"])])[0] == "a, b, {sky, fog}"
    with pytest.raises(ValueError, match="多个"):
        apply("a, a", [dict(op="insert", block=["x"], to={"section": "phrase", "after": ["a"]})])
