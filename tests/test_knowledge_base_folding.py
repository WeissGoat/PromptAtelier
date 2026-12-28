from __future__ import annotations

import json
import random
from collections import Counter
from contextlib import redirect_stdout
from io import BytesIO, TextIOWrapper

import pytest
import yaml

from tags_machine_core.cli import main
from tags_machine_core.knowledge_base import (
    ActionSearchFilters, CatalogStore, find_similar_actions, import_catalog,
    load_default_knowledge_base_config, related_actions, search_actions, show_collection,
)
from tags_machine_core.knowledge_base.folding import group_ranked, jaccard
from tests.knowledge_base_fixtures import write_action


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for var in ("TAGS_MACHINE_KB_CONFIG", "TAGS_MACHINE_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs/local.yaml").write_text("legacy: {design_root: design}\n", encoding="utf-8")
    root = tmp_path / "design/动作改2"
    base = ["tea", "window", "tree", "rain"]
    entries = {
        "a": (base, ["noise"]),
        "b": (["1.5::tea::", *base[1:], "sun"], ["glare"]),
        "c": (["chair", "book"], ["noise"]),
        "d": (list(reversed(base)), ["noise"]),
        "e": (base, ["blur"]),
    }
    for name, (tags, negative) in entries.items():
        node = write_action(root, f"new/{name}", prompt=tags, negative=negative, domain="sfw")
        if name == "e":
            path = node / "classify.yaml"
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            path.write_text(json.dumps({**data, "pose": ["sitting"]}), encoding="utf-8")
        with (node / "tags.txt").open("a", encoding="utf-8") as prompt:
            prompt.write("\n=uc, " + ", ".join(negative))
    # One position without a source and two occurrences of a. The last variants
    # of a come after the first two representatives.
    names = ["a", "b", "c", "absent", "d", "e", "a"]
    rows = [{"source": "new/" + k, "dest": f"stn_book/{i:02}_{k}"} for i, k in enumerate(names, 1)]
    rows += [{"source": "new/" + k, "dest": "pn_book/" + k} for k in entries]
    (root / "category_view_manifest.json").write_text(json.dumps({"items": rows}), encoding="utf-8")
    cfg = load_default_knowledge_base_config()
    import_catalog(cfg)
    return CatalogStore.from_config(cfg).open_current()


def test_prefix_filter_matches_exhaustive_greedy():
    rng = random.Random(109)
    tags = {str(i): set(rng.sample(range(40), rng.randrange(1, 24))) for i in range(175)}
    tags["blank"] = set()
    refs = [*tags, None, "blank", "12", "12", None]
    for threshold in [0.01, 0.25, 1 / 3, 0.49, 0.8, 1.0]:
        expected = {}
        for i, ref in enumerate(refs):
            choices = [(jaccard(tags.get(ref, set()), tags.get(refs[j], set())), -j) for j in expected]
            similarity, nearest = max(choices, default=(0, 0))
            if similarity >= threshold:
                expected[-nearest].append((i, similarity))
            else:
                expected[i] = []
        actual = group_ranked(refs, tags, threshold)
        assert [(g.index, g.variants) for g in actual] == list(expected.items())


def test_threshold_diff_exact_aliases_and_paging(library):
    def page(**kw):
        return search_actions(library, ActionSearchFilters(collection="stn_book", **kw))

    first = page(limit=1)
    assert (first["total"], first["representative_count"], first["folded"]) == (5, 2, 3)
    rep, = first["results"]
    assert rep["ref"] == "new/a"
    variants = {v["ref"]: v for v in rep["variants"]}
    assert set(variants) == {"new/b", "new/d", "new/e"}
    assert all(set(v) == {"ref", "similarity", "diff"} for v in variants.values())
    assert variants["new/b"]["similarity"] == 0.8
    assert variants["new/b"]["diff"] == {"added": ["1.5::tea::", "sun"], "removed": ["tea"]}
    assert variants["new/d"]["diff"] == {"order_changed": True}
    # e differs in negative terms and classification only.
    assert variants["new/e"]["diff"] == {}
    second = page(offset=1, limit=1)
    assert second["results"][0]["ref"] == "new/c"
    assert second["folded"] == 0 and second["folded_total"] == 3
    assert not second["truncated"]
    assert first["results"] + second["results"] == page()["results"]
    assert page(fold_threshold=0.81)["representative_count"] == 3
    assert page(text="sun")["total"] == 1
    assert page(text="sun")["results"][0]["ref"] == "new/b"


def test_group_preference_applies_to_representatives_before_paging(library):
    cfg = load_default_knowledge_base_config()
    base = ["ranktest", "blue", "clouds", "sky"]
    refs = [f"new/20261225_7_{i:02}_scene" for i in range(1, 5)] + ["new/other"]
    for ref, tags in zip(refs, [base, [*base, "sun"], ["ranktest", "hat"],
                                ["ranktest", "desk"], ["ranktest", "door"]]):
        write_action(cfg.action_root, ref, prompt=tags)
    import_catalog(cfg)
    db = CatalogStore.from_config(cfg).open_current()

    def page(**kw):
        return search_actions(db, ActionSearchFilters(text="ranktest", **kw))

    a, b, c, d, other = refs
    first = page(limit=2)
    assert [r["ref"] for r in first["results"]] == [a, c]
    assert first["results"][0]["variants"][0]["ref"] == b
    assert first["next_offset"] == 2
    last = page(limit=2, offset=first["next_offset"])
    assert [r["ref"] for r in last["results"]] == [other, d]
    assert last["next_offset"] is None
    assert first["results"] + last["results"] == page()["results"]
    assert [r["ref"] for r in page(max_per_group=0)["results"]] == [a, c, d, other]
    assert [r["ref"] for r in page(full=True)["results"]] == [a, b, other, c, d]


def test_ordered_members_and_windows_are_lossless(library):
    raw = show_collection(library, "stn_book", full=True)
    assert [r["order"] for r in raw["items"]] == list(range(1, 8))
    assert raw["items"][0]["positive"] == "tea, window, tree, rain"
    assert raw["items"][1]["positive"] == "1.5::tea::, window, tree, rain, sun"
    assert raw["items"][3]["action_ref"] is None and "positive" not in raw["items"][3]
    folded = show_collection(library, "stn_book")
    assert [r["order"] for r in folded["items"]] == [1, 3, 4]
    assert [v["ref"] for v in folded["items"][0]["variants"]] == ["new/b", "new/d", "new/e", "new/a"]
    assert folded["items"][0]["variants"][-1]["diff"] == {}
    for by in ("collection", "category"):
        result = related_actions(library, "new/c", by=by)
        assert result["representative_count"] == 1
        assert result["folded"] == 3
    adjacent = related_actions(library, "new/c", neighbors=3)
    assert adjacent["returned_count"] == 1
    assert len(adjacent["results"][0]["variants"]) == 3
    windows = related_actions(library, "new/c", neighbors=3, full=True)["results"]
    assert [(r["anchor_position"], r["distance"]) for r in windows] == [(3, -2), (3, -1), (3, 2), (3, 3)]


def test_similarity_input_and_representative_are_distinct(library):
    opts = {"tags": "tea, tree", "min_sim": 0.3}
    result = find_similar_actions(library, **opts)
    rep, = result["results"]
    assert rep["similarity"] == 0.5
    variant = next(v for v in rep["variants"] if v["ref"] == "new/b")
    assert variant["similarity"] == 0.8
    assert result["folded"] == 3
    expanded = find_similar_actions(library, full=True, **opts)["results"]
    assert len(expanded) == 4
    assert next(v for v in expanded if v["ref"] == "new/b")["similarity"] == 0.4
    assert find_similar_actions(library, fold_threshold=0.9, **opts)["representative_count"] == 2
    assert find_similar_actions(library, tags="tea, tree", min_sim=0.45)["total"] == 3


def _check_payload(payload):
    if isinstance(payload, list):
        for element in payload:
            _check_payload(element)
    if isinstance(payload, dict):
        forbidden = {
            "positive_preview", "aliases", "alias_group", "canonical_ref",
            "score", "query_similarity", "source", "id", "negative", "negative_text",
        }
        assert not (forbidden & payload.keys())
        assert all("hash" not in key for key in payload)
        for element in payload.values():
            _check_payload(element)
        for variant in payload.get("variants", []):
            assert set(variant) == {"ref", "similarity", "diff"}
            assert set(variant["diff"]) <= {"added", "removed", "order_changed"}


def test_cli_two_views_all_queries(library, capsys):
    capsys.readouterr()

    def run(*args):
        assert main(["kb", *args]) == 0
        text = capsys.readouterr().out
        assert all(word not in text for word in ('"noise"', '"blur"', '"glare"'))
        payload = json.loads(text)
        _check_payload(payload)
        return payload.get("results", payload.get("items", [payload]))

    def ref(row):
        return row.get("ref", row.get("action_ref"))

    cases = [
        ["search", "--category", "pn_book"],
        ["similar", "--tags", "tea, tree"],
        ["related", "new/c", "--by", "category"],
        ["related", "new/c", "--by", "collection"],
        ["related", "new/c", "--neighbors", "3"],
        ["show-collection", "stn_book"],
    ]
    for args in cases:
        grouped = run(*args, "--all")
        full = run(*args, "--full", "--all")
        stricter = run(*args, "--fold-threshold", "0.9", "--all")
        assert len(grouped) < len(stricter) < len(full)
        assert Counter(ref(x) for x in full) == Counter(
            ref(x) for top in grouped for x in [top, *top.get("variants", [])]
        )
        for r in grouped + full:
            if ref(r):
                assert r["positive"]
                assert {"character_scope", "clothing_state", "categories", "memberships"} <= r.keys()
                assert set(r["classification"]) == {
                    "phase", "species", "cast", "domain", "subtype", "pose",
                    "environment", "tone", "flags", "clothing",
                }
        assert all("variants" not in r for r in full)
        assert run(*args, "--full", "--offset", "1", "--limit", "1") == full[1:2]
    assert run("show", "stn_book/02_b")[0]["positive"] == "1.5::tea::, window, tree, rain, sun"
    assert [r["ref"] for r in run("show", "stn_book/02_b", "new/b", "new/a")] == ["new/b", "new/a"]
    assert run("search", "--compact") == run("search")
    assert len(run("search", "--fold-threshold", "1")) == 3
    assert len(run("similar", "--tags", "tea, tree", "--mode", "duplicate", "--min-sim", "0.4", "--full")) == 4
    for args in [("search", "--fold-threshold", "0"), ("related", "new/c", "--neighbors", "2", "--fold-threshold", "1.1")]:
        assert main(["kb", *args]) == 2
    for flag in ("--expand", "--no-fold"):
        with pytest.raises(SystemExit) as invalid:
            main(["kb", "search", flag])
        assert invalid.value.code == 2


def test_long_prompt_and_yaml_keep_weights_and_classification(library, capsys):
    cfg = load_default_knowledge_base_config()
    tags = ["masterpiece", "1.3::hand fan::", *[f"long tag {i}" for i in range(60)], "important final pose"]
    node = write_action(cfg.action_root, "new/long_5star", prompt=tags, domain="sfw")
    with (node / "tags.txt").open("a", encoding="utf-8") as f:
        f.write("\n=uc, secret_test_negative")
    import_catalog(cfg)
    capsys.readouterr()
    for extra in ([], ["--full"]):
        assert main(["kb", "search", "--text", "important", "--format", "yaml", *extra]) == 0
        text = capsys.readouterr().out
        assert "secret_test_negative" not in text
        data = yaml.safe_load(text)
        _check_payload(data)
        entry, = data["results"]
        assert entry["positive"] == ", ".join(tags)
        assert entry["classification"]["subtype"] == {"sfw": ["detail"]}
        assert entry["character_scope"] == "foot_detail"
        assert entry["clothing_state"] == "clothed"
        assert entry["star_rating"] == 5
        assert "style_noise" in entry["hygiene_notes"]


@pytest.fixture
def kb(library, capsys):
    capsys.readouterr()

    def run(*args):
        assert main(["kb", *args]) == 0
        text = capsys.readouterr().out
        data = yaml.safe_load(text) if "yaml" in args else json.loads(text)
        _check_payload(data)
        if "max_chars" in data:
            assert data["output_chars"] == len(text)
            assert data["remaining"] == data["representative_count"] + data["folded_total"]
            assert data["truncated"] == (data["next_offset"] is not None)
            if data["max_chars"] and len(text) > data["max_chars"]:
                assert data["over_budget"] and data["returned_count"] <= 1
        return data

    return run


@pytest.mark.parametrize("fmt", ["json", "yaml"])
def test_budget_measures_actual_page_and_returns_exact_next_offset(kb, fmt):
    args = ["search", "--collection", "stn_book", "--format", fmt, "--full"]
    all_rows = kb(*args, "--all")
    assert all_rows["max_chars"] is None
    two = kb(*args, "--limit", "2")
    assert two["max_chars"] == 8000 and two["truncated_by"] == "limit"
    budget = two["output_chars"] + 30
    page = kb(*args, "--all", "--max-chars", str(budget))
    assert page["truncated_by"] == "max_chars"
    assert page["next_offset"] == 2 and page["returned_count"] == 2
    assert page["output_chars"] <= budget
    found = list(page["results"])
    while page["next_offset"] is not None:
        page = kb(*args, "--offset", str(page["next_offset"]), "--max-chars", str(budget))
        found.extend(page["results"])
    assert found == all_rows["results"]
    assert page["truncated_by"] is None
    assert kb(*args, "--offset", "10")["next_offset"] is None


def test_windows_pipe_preserves_measured_yaml_length(library):
    with TextIOWrapper(BytesIO(), encoding="utf-8", newline="\r\n") as pipe:
        with redirect_stdout(pipe):
            assert main(["kb", "search", "--format", "yaml", "--max-chars", "2300"]) == 0
        pipe.flush()
        text = pipe.buffer.getvalue().decode("utf-8")
    assert yaml.safe_load(text)["output_chars"] == len(text) <= 2300


def test_session_records_only_emitted_refs_across_commands(kb):
    session = ["--session", "project-雨景.01"]
    first = kb("search", "--collection", "stn_book", "--max-chars", "1", *session)
    assert first["over_budget"] and first["truncated_by"] == "max_chars"
    assert first["next_offset"] == 0 and first["returned_count"] == 1
    assert first["folded"] == 3 and first["session_seen_count"] == 4
    assert first["results"] == kb("search", "--collection", "stn_book", "--limit", "1")["results"]
    assert kb("show", "pn_book/b")["ref"] == "new/b"
    empty = kb("similar", "--tags", "tea,tree", "--full", *session)
    assert empty["total"] == empty["excluded_seen"] == 4 and empty["remaining"] == 0
    assert empty["next_offset"] is None and empty["results"] == []
    # Neither a manually excluded candidate nor a candidate past the budget has been seen.
    skipped = kb("search", "--exclude-ref", "stn_book/03_c", *session)
    assert skipped["excluded_manual"] == 1 and skipped["session_seen_count"] == 4
    last = kb("related", "new/a", "--by", "category", *session)
    assert last["excluded_seen"] == 3 and last["session_seen_count"] == 5
    assert [r["ref"] for r in last["results"]] == ["new/c"]
    assert last["next_offset"] is None
    assert kb("related", "new/c", "--neighbors", "3", *session)["results"] == []
    assert kb("search", "--all", "--full", *session)["excluded_seen"] == 5
    assert kb("search", "--session", "other")["excluded_seen"] == 0
    assert kb("search", "--all")["remaining"] == 5


def test_manual_exclusions_precede_folding_and_resolve_aliases(kb):
    exclude = ["--exclude-ref", "stn_book/01_a", "--exclude-ref", "pn_book/d",
               "--exclude-ref", "new/a"]
    for args in (
        ["search", "--collection", "stn_book"], ["similar", "--tags", "tea,tree"],
        ["related", "new/c", "--by", "collection"], ["related", "new/c", "--neighbors", "3"],
    ):
        page = kb(*args, *exclude)
        assert page["excluded_manual"] == 2
        assert page["remaining"] == page["total"] - 2
        assert page["folded"] == 1
        assert {r["ref"] for hit in page["results"] for r in [hit, *hit.get("variants", [])]} == (
            {"new/b", "new/e", "new/c"} if args[0] == "search" else {"new/b", "new/e"}
        )
    adjacent = kb("related", "new/c", "--neighbors", "3", *exclude, "--full")
    assert [r["distance"] for r in adjacent["results"]] == [-1, 3]
    collection = kb("show-collection", "stn_book", *exclude, "--full")
    assert collection["excluded_manual"] == 3
    assert [r["order"] for r in collection["items"]] == [2, 3, 4, 6]


def test_session_progresses_through_holes_and_repeated_positions(kb):
    args = ["show-collection", "stn_book", "--session", "book", "--full"]
    first = kb(*args, "--limit", "3")
    assert first["next_offset"] == 0
    second = kb(*args, "--limit", "1")
    assert second["items"][0]["order"] == 4 and not second["items"][0]["has_action"]
    assert second["next_offset"] == 0
    last = kb(*args)
    assert [r["order"] for r in last["items"]] == [5, 6]
    assert last["next_offset"] is None and kb(*args)["items"] == []
    assert len(kb("show-collection", "stn_book", "--full", "--all")["items"]) == 7


def test_session_skips_do_not_count_as_views(kb):
    args = ["search", "--session", "jump", "--full", "--all", "--collection", "stn_book"]
    beyond = kb(*args, "--offset", "100")
    assert beyond["session_seen_count"] == 0 and beyond["next_offset"] == 0
    last = kb(*args, "--offset", "4")
    assert last["session_seen_count"] == 1 and last["truncated_by"] == "offset"
    assert last["next_offset"] == 0
    remaining = kb(*args, "--exclude-ref", "new/e")
    assert remaining["excluded_manual"] == 1 and remaining["excluded_seen"] == 0
    assert remaining["returned_count"] == 4 and remaining["next_offset"] is None


def test_invalid_or_failed_requests_do_not_advance_session(kb, monkeypatch):
    from tags_machine_core.knowledge_base import cli

    for opt in (["--max-chars", "0"], ["--max-chars", "-1"], ["--session", "../escape"],
                ["--session", "x\\y"], ["--session", "CON"], ["--session", ""]):
        assert main(["kb", "search", *opt]) == 2
    args = ["--session", "retry", "--limit", "1", "--full"]
    first = kb("search", *args)

    def fail(text):
        raise OSError("output error")

    with monkeypatch.context() as patch:
        patch.setattr(cli, "_write_text", fail)
        assert main(["kb", "search", *args]) == 2
    second = kb("search", *args)
    assert first["session_seen_count"] == 1 and second["session_seen_count"] == 2
    assert second["results"] == kb("search", "--limit", "1", "--offset", "1", "--full")["results"]
