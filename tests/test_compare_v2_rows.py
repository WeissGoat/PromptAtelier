"""Compare Studio uses the same cases and recipes on both storage paths."""
from copy import deepcopy

import pytest

from tags_machine_core.web.services import compare_v2 as v2
from tags_machine_core.web.services import compare_v2_rows as rows


def create(store, artist, n):
    cases = [
        dict(id=f"c{i}", name=f"row{i}", character=f"Actor{i}",
             template=dict(prompt="sky", negative="", seed=1100+i, width=1024,
                           height=1024, model="nai-diffusion-3", steps=28, scale=5))
        for i in range(n)
    ]
    variants = [
        dict(id="a", name="Source", role="baseline", order=0, visible=True),
        dict(id="b", name="Steps", role="variant", order=1, visible=True,
             paramOverrides={"steps": 22}),
    ]
    return store.create_experiment(artist, "Trial", cases=cases, variants=variants)


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    store = v2.CompareV2Store(tmp_path)
    artist = store.create_artist("Studio")["id"]
    monkeypatch.setattr(rows, "PAGE_THRESHOLD", 4)
    exp = create(store, artist, 6)
    return store, artist, exp["id"]


def test_read_and_patch_single_cell(workspace, monkeypatch):
    store, _, eid = workspace
    assert store._experiment_path(eid).suffix == ".sqlite3"
    page = store.get_experiment(eid, offset=2, limit=2, stats=True)
    assert page["page"]["ids"] == ["c2", "c3"]
    assert page["page"]["pendingCount"] == 12
    assert page["page"]["columns"]["b"]["runnable"] == 6
    assert store.get_experiment(eid, limit=2, query="actor5")["page"]["ids"] == ["c5"]
    assert store.get_experiment(eid, limit=2, query="1104")["page"]["ids"] == ["c4"]
    assert store.get_experiment(eid, limit=2, query="none")["cases"] == []
    assert store.list_experiment_cases(eid, offset=7, limit=2)["total"] == 6
    assert store.get_experiment(eid, limit=2, offset=8)["page"]["offset"] == 4

    def fail(*args, **kwargs):
        raise AssertionError("rating must not read or recalculate a whole experiment")
    monkeypatch.setattr(v2, "resolve_cell_effective", fail)
    monkeypatch.setattr(store, "_load_experiment_unlocked", fail)
    store.patch_cell(eid, "c5", "b", {"rating": "star", "note": "keep"})
    store.patch_cell(eid, "c5", "b", {"note": None})
    page["name"] = "Renamed"
    saved = store.save_experiment(eid, page)
    assert saved["page"]["columns"]["b"]["star"] == 1
    assert saved["page"]["total"] == 6
    cell = store.get_experiment(eid, offset=4, limit=2)["cells"]["c5"]["b"]
    assert cell["rating"] == "star" and "note" not in cell
    with pytest.raises(KeyError):
        store.patch_cell(eid, "gone", "a", {"rating": "pass"})


def test_partial_save_preserves_other_pages_and_newer_ratings(workspace):
    store, _, eid = workspace
    old = store.get_experiment(eid, limit=2, offset=2)
    page = deepcopy(old)
    store.patch_cell(eid, "c2", "b", dict(rating="star"))
    store.patch_cell(eid, "c4", "a", dict(note="off page"))
    page["removedCaseIds"] = ["c4"]
    with pytest.raises(ValueError):
        store.save_experiment(eid, page)
    page["removedCaseIds"] = ["c3"]
    page["cases"].pop()
    page["variants"][1]["paramOverrides"]["steps"] = 31
    next_page = store.save_experiment(eid, page)
    assert next_page["page"]["ids"] == ["c2", "c4"]
    assert next_page["page"]["total"] == 5
    full = store.get_experiment(eid)
    assert full["cells"]["c2"]["b"]["rating"] == "star"
    assert full["cells"]["c4"]["a"]["note"] == "off page"
    assert set(full["cells"]) == {"c0", "c1", "c2", "c4", "c5"}
    assert full["cells"]["c0"]["b"]["actualDiff"] == full["cells"]["c5"]["b"]["actualDiff"]
    with pytest.raises(ValueError):
        store.save_experiment(eid, old)
    next_page.pop("page")
    with pytest.raises(ValueError):
        store.save_experiment(eid, next_page)


@pytest.mark.parametrize("group_by", ["actual_diff", "variant"])
def test_group_counts_and_continuation_across_storage_formats(workspace, group_by):
    store, artist, eid = workspace
    small = create(store, artist, 3)
    assert "page" not in store.get_experiment(small["id"], limit=1)
    store.patch_cell(eid, "c5", "b", dict(rating="star"))
    store.patch_cell(small["id"], "c1", "a", dict(rating="pass"))
    expected = store.get_artist_diff_groups(artist, group_by=group_by)["groups"]
    paging = dict(offset=0, limit=1, group_key=None, item_offset=0, item_limit=2,
                  kind="all", sort="default")
    result = store.get_artist_diff_groups(artist, group_by=group_by, paging=paging)
    assert result["totalGroups"] == len(expected)
    assert len(result["groups"]) == 1
    for group in expected:
        seen = []
        for offset in range(0, group["totalCount"], 2):
            query = dict(paging, item_offset=offset, group_key=group["key"])
            got = store.get_artist_diff_groups(artist, group_by=group_by, paging=query)["groups"][0]
            for key in ("key", "totalCount", "ratings", "succeededCount", "isBaseline", "diffKinds"):
                assert got[key] == group[key]
            assert 1 <= len(got["items"]) <= 2
            seen.extend(got["items"])
        assert seen == group["items"]


def test_status_and_run_selection_are_row_scoped(workspace, monkeypatch):
    store, _, eid = workspace
    store.patch_cell(eid, "c4", "a", dict(status="succeeded", resultImage={"path": "a.jpg"}))
    store.patch_cell(eid, "c4", "b", dict(status="succeeded", resultImage={"path": "b.jpg"}))
    monkeypatch.setattr(store, "_load_experiment_unlocked", lambda *a: pytest.fail("full read"))
    store._active_job(eid, "running")
    store._update_cell_status(eid, "c5", "b", status="failed", error="no result")
    store._active_job(eid, None, expected="another")
    assert store.get_experiment(eid, limit=1)["activeJobId"] == "running"
    store._active_job(eid, None, expected="running")
    summary = store.get_index()["experiments"][0]
    assert summary["pendingCount"] == 10 and summary["succeededCount"] == 2
    selected = store._load_run_selection(eid, None, [{"caseId": "c5", "variantId": "b"}], False)
    assert list(selected["cells"]) == ["c5"]
    assert selected["cells"]["c5"]["b"]["error"] == "no result"
    assert "c4" not in store._load_run_selection(eid, None, None, True)["cells"]
    assert len(store._load_run_selection(eid, None, None, False)["cases"]) == 6


def test_promote_json_and_keep_original(workspace, monkeypatch):
    store, artist, _ = workspace
    small = create(store, artist, 3)
    path = store._experiment_path(small["id"])
    backup = path.read_bytes()
    monkeypatch.setattr(rows, "CELL_THRESHOLD", 6)
    first = store.get_experiment(small["id"], limit=2)
    assert len(first["cases"]) == 2
    assert not path.exists() and path.with_suffix(".json.bak").read_bytes() == backup
    assert store.get_experiment(small["id"])["cells"] == small["cells"]


def test_stats_and_row_edits_use_saved_cell_data(workspace, monkeypatch):
    store, _, eid = workspace
    page = store.get_experiment(eid, limit=2)
    case = deepcopy(page["cases"][0])
    case.update(id="extra", name="extra")
    case["template"]["seed"] = 9394
    page["cases"].append(case)
    page["removedCaseIds"] = ["c0"]
    monkeypatch.setattr(rows.RowFile, "replace", lambda *a: pytest.fail("unexpected full rewrite"))
    store.save_experiment(eid, page)
    assert store.get_experiment(eid, offset=4, limit=2)["page"]["ids"] == ["c5", "extra"]
    with monkeypatch.context() as block:
        block.setattr(v2, "resolve_cell_effective", lambda *a: pytest.fail("unexpected full resolve"))
        summary = store.get_experiment_summary(eid)
    assert summary["caseCount"] == 6 and summary["statusCounts"]["idle"] == 12
    assert sum(g["totalCount"] for g in summary["diffGroups"]) == 12
    assert summary["variants"][0]["total"] == 6
    malformed = store.get_experiment(eid, limit=1)
    malformed["page"]["ids"] = ["extra"]
    malformed["removedCaseIds"] = ["extra"]
    with pytest.raises(ValueError):
        store.save_experiment(eid, malformed)
    assert store.get_experiment(eid, offset=4, limit=2)["page"]["ids"] == ["c5", "extra"]


def test_unlisted_duplicate_source_and_override(workspace, monkeypatch):
    store, _, eid = workspace
    store.patch_cell(eid, "c5", "b", {"cellOverride": {"prompt": "sky, cloud"}})
    assert "prompt" in store.get_index()["experiments"][0]["experimentTags"]
    page = store.get_experiment(eid, limit=2)
    extra = dict(page["cases"][0], id="new")
    extra["template"] = dict(extra["template"], sourceImage={"sourcePath": "other.png"})
    page["cases"].append(extra)
    store.save_experiment(eid, page)
    page = store.get_experiment(eid, limit=2)
    page["cases"].append(dict(extra, id="duplicate"))
    store.save_experiment(eid, page)
    assert store.get_experiment(eid, limit=1)["page"]["total"] == 7
    store.patch_cell(eid, "c5", "b", {"cellOverride": None})
    assert "prompt" not in store.get_index()["experiments"][0]["experimentTags"]


@pytest.mark.parametrize("selection", [
    {}, {"only_failed": True}, {"case_ids": ["c1", "c5"]}, {"variant_ids": ["b"]},
    {"cell_keys": [{"caseId": "c4", "variantId": "b"}], "skip_completed": False},
    {"sample_limit": 0},
])
def test_preview_matches_full_selection_and_resolves_only_samples(workspace, monkeypatch, selection):
    store, _, eid = workspace
    full = store.get_experiment(eid)
    full["variants"].append(dict(full["variants"][1], id="same"))
    full["variants"].append(dict(id="noop", name="no change", role="variant", order=3))
    store.save_experiment(eid, full)
    store.patch_cell(eid, "c4", "b", {"status": "succeeded", "resultImage": {"path": "a.png"}})
    store.patch_cell(eid, "c1", "a", {"status": "failed"})
    with monkeypatch.context() as small:
        small.setattr(store, "_rows", lambda eid: None)
        expected = store.preview_experiment_run(eid, **selection)
    monkeypatch.setattr(store, "_load_experiment_unlocked", lambda *a: pytest.fail("full read"))
    calls = []
    original = v2.resolve_cell_effective

    def trace(*args):
        calls.append(args[0]["id"])
        return original(*args)

    monkeypatch.setattr(v2, "resolve_cell_effective", trace)
    actual = store.preview_experiment_run(eid, **selection)
    assert actual == expected
    assert len(calls) == len(expected["samples"])
