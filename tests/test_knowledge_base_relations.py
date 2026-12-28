"""Source identity, view membership and query invariants on temporary libraries."""
import json
from pathlib import Path

import pytest
import yaml

from tags_machine_core.cli import main
from tags_machine_core.knowledge_base import (
    ActionSearchFilters, CatalogStore, build_facets, catalog_status, find_similar_actions, import_catalog,
    list_categories, load_default_knowledge_base_config, related_actions, search_actions,
    show_action, show_actions, show_collection,
)
from tests.knowledge_base_fixtures import write_action


def _write(path, doc):
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def library(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TAGS_MACHINE_CONFIG", raising=False)
    monkeypatch.delenv("TAGS_MACHINE_KB_CONFIG", raising=False)
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs/local.yaml").write_text("legacy:\n  design_root: design\n", encoding="utf-8")
    root = tmp_path / "design/动作改2"
    for ref, tags in [
        ("new/copy", ["fan", "tree"]),
        ("new/standing", ["umbrella", "rain"]),
        ("new/no_category", ["tea"]),
        ("legacy/a", ["tree", "fan"]),
        ("legacy/b", ["window", "seated"]),
        ("legacy/c", ["window", "standing"]),
    ]:
        node = write_action(root, ref, domain="sfw", prompt=tags, include_meta=ref.startswith("new"))
        if ref == "legacy/b":
            path = node / "classify.yaml"
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            _write(path, {**doc, "pose": ["sitting"]})
    for missing in ("new", "legacy"):
        path = root / missing / "unclassified"
        path.mkdir()
        (path / "tags.txt").write_text("tea", encoding="utf-8")
    write_action(root, "legacy/_views/hidden")
    write_action(root, "st_not_source/01_unrelated")
    _write(root / "category_view_manifest.json", {"source_root": "new", "items": [
        {"dest": "pn_solo/01", "source": "new/standing"},
        {"dest": "stn_demo/01", "source": "new/standing"},
        {"dest": "stn_demo/02", "source": "new/unclassified"},
        {"dest": "stn_demo/03", "source": "new/copy"},
    ]})
    _write(root / "legacy_category_view_manifest.json", {"source_root": "legacy", "items": [
        {"dest": "pn_legacy_standing/one", "source": "legacy\\a"},
        {"dest": "pn_legacy_standing/two", "source": "legacy/b"},
        {"dest": "pn_legacy_elsewhere/three", "source": "legacy/c"},
    ]})
    _write(root / "legacy_manifest.json", {"groups": [
        {"name": "st_demo", "members": [
            {"name": "10_last", "source": "a"}, {"name": "01_first", "source": "a"},
            {"name": "02_second", "source": "b"}, {"name": "03_third", "source": "c"},
        ]},
        {"name": "story2", "members": [{"name": "01_alias", "source": "a"}]},
    ]})
    cfg = load_default_knowledge_base_config()
    import_catalog(cfg)
    return cfg, CatalogStore.from_config(cfg).open_current()


def test_sources_and_derived_relations(library):
    cfg, db = library
    status = catalog_status(cfg)
    assert status["record_count"] == 6
    assert status["stats"]["searchable_count"] == 6
    assert status["stats"]["canonical_count"] == 5
    assert "new_missing_classify" not in status["stats"]
    assert status["stats"]["unmapped_members"] == 1
    assert status["skipped_unclassified"] == {"new": 1, "legacy": 1}
    assert status["stats"]["category_count"] == 3
    facets = build_facets(db)
    assert facets["record_count"] == 6
    assert facets["facets"]["source"] == {"legacy": 3, "new": 3}
    assert show_action(db, "new/no_category", compact=True)["categories"] == []
    for ref in ["new/unclassified", "legacy/unclassified", "st_not_source/01_unrelated"]:
        with pytest.raises(KeyError):
            show_action(db, ref)
    for alias in ("legacy/a", "st_demo/10_last", "story2/01_alias", "pn_legacy_standing\\one"):
        shown = show_action(db, alias, compact=True)
        assert shown["ref"] == "legacy/a"
        assert shown["categories"] == ["pn_legacy_standing"]
        assert [(m["ref"], m["position"]) for m in shown["memberships"]] == [
            ("st_demo", 1), ("st_demo", 4), ("story2", 1),
        ]
    assert show_action(db, "st_demo/10_last")["tags_text"] == "tree, fan"
    group = show_collection(db, "stn_demo")
    assert [m["action_ref"] for m in group["items"]] == ["new/standing", None, "new/copy"]
    assert group["items"][0]["categories"] == ["pn_solo"]
    assert [m["action_ref"] for m in show_collection(db, "st_demo", full=True)["items"]] == [
        "legacy/a", "legacy/b", "legacy/c", "legacy/a",
    ]


def test_batch_show_keeps_input_shape_and_deduplicates_original_refs(library, capsys):
    cfg, db = library
    capsys.readouterr()
    assert main(["kb", "show", "legacy/a", "legacy/a"]) == 0
    repeated = json.loads(capsys.readouterr().out)
    assert repeated["schema"] == "tags-machine-core.action-show-batch/v1"
    assert (repeated["requested_count"], repeated["returned_count"]) == (2, 1)
    assert repeated["results"][0]["ref"] == "legacy/a"

    # The two different originals are prompt aliases, but remain distinct sources.
    inputs = ["story2/01_alias", "new/copy", "legacy/a", "st_demo/01_first",
              "pn_legacy_standing\\one", "./new/copy", "new/missing", "legacy/b"]
    memory = CatalogStore.from_config(cfg).load_current().model_copy(update={"db_path": None})
    for catalog in (db, memory):
        for compact in (True, False):
            result = show_actions(catalog, inputs, compact=compact)
            assert result["requested_count"] == len(inputs)
            assert result["returned_count"] == 3
            assert result["missing"] == ["new/missing"]
            refs = [r["ref"] if compact else r["item"]["ref"] for r in result["results"]]
            assert refs == ["legacy/a", "new/copy", "legacy/b"]
            assert all("schema" not in r for r in result["results"])


def test_scope_before_dedup_and_neighbors(library):
    _, db = library
    def refs(**filters):
        result = search_actions(db, ActionSearchFilters(**filters))
        return [r["ref"] for r in result["results"]]
    assert refs(text="fan") == ["new/copy"]
    assert refs(source="legacy", text="fan") == ["legacy/a"]
    assert refs(collection="st_demo") == ["legacy/a", "legacy/b", "legacy/c"]
    assert refs(collection="st_demo", offset=1, limit=1) == ["legacy/b"]
    assert refs(collection="st_demo", category="pn_legacy_standing") == ["legacy/a", "legacy/b"]
    assert refs(collection="st_demo", category="pn_legacy_standing", pose="standing") == ["legacy/a"]
    assert refs(collection="stn_demo", category="pn_legacy_standing") == []
    assert refs(category="pn_legacy_standing,pn_solo", source="new") == ["new/standing"]
    assert list_categories(db, source="legacy", cast="solo", text="standing")["results"] == [
        {"ref": "pn_legacy_standing", "member_count": 2}
    ]
    assert related_actions(db, "new/no_category", by="category")["results"] == []
    assert related_actions(db, "st_demo/10_last", by="category")["results"][0]["ref"] == "legacy/b"
    assert related_actions(db, "legacy/a", by="collection")["total"] == 2
    adjacent = related_actions(db, "legacy/a", collection="st_demo", neighbors=1)["results"]
    assert [(r["anchor_position"], r["position"], r["distance"]) for r in adjacent] == [(1, 2, 1), (4, 3, -1)]
    assert not related_actions(db, "new/standing", neighbors=1)["results"]
    assert related_actions(db, "new/standing", neighbors=2)["results"][0]["position"] == 3


def test_reimport_views_preserves_former_aliases_and_new_originals(library):
    cfg, db = library
    assert import_catalog(cfg).reused_build
    old_key = "pn_legacy_standing/one"
    root = cfg.action_root
    path = root / "legacy_category_view_manifest.json"
    data = json.loads(path.read_bytes())
    data["items"][0]["dest"] = "pn_legacy_moved/renamed"
    _write(path, data)
    write_action(root, "legacy/added", prompt=["ladder"])
    result = import_catalog(cfg)
    assert result.catalog_hash != db.manifest.catalog_hash
    updated = CatalogStore.from_config(cfg).open_current()
    hit = show_action(updated, old_key, compact=True)
    assert hit["ref"] == "legacy/a"
    assert hit["categories"] == ["pn_legacy_moved"]
    assert show_action(updated, "legacy/added", compact=True)["categories"] == []
    assert import_catalog(cfg).reused_build
    data["items"].append({"dest": old_key, "source": "legacy/unclassified"})
    _write(path, data)
    stable = import_catalog(cfg)
    with pytest.raises(KeyError):
        show_action(CatalogStore.from_config(cfg).open_current(), old_key)
    data["items"][0]["source"] = "legacy/../escape"
    _write(path, data)
    with pytest.raises(ValueError):
        import_catalog(cfg)
    assert CatalogStore.from_config(cfg).open_current().manifest.catalog_hash == stable.catalog_hash


def test_similar_modes_scope_and_full(library):
    cfg, _ = library
    base = ["tree", "birds", "rain", "sky", "sun", "leaves", "hill", "grass", "path"]
    for name, extra in [("c1", ["spring"]), ("c2", ["autumn"]), ("c3", ["river", "winter", "snow", "ice"])]:
        write_action(cfg.action_root, "new/" + name, prompt=base + extra)
    import_catalog(cfg)
    db = CatalogStore.from_config(cfg).open_current()
    tags = ", ".join(base)
    assert find_similar_actions(db, tags=tags, limit=2, full=True)["results"][1]["ref"] == "new/c2"
    diverse = find_similar_actions(db, tags=tags, limit=2)
    assert diverse["total"] == 3 and diverse["folded"] == 1
    assert [r["ref"] for r in diverse["results"]] == ["new/c1", "new/c3"]
    assert "only_in_candidate" not in diverse["results"][0]
    dup = find_similar_actions(db, ref="new/copy", mode="duplicate")
    assert [r["ref"] for r in dup["results"]] == ["legacy/a"]
    assert dup["results"][0]["similarity"] == 1.0
    # Resolving the alias excludes the input itself, but the copy in new/ remains a candidate.
    assert [r["ref"] for r in find_similar_actions(db, ref="story2/01_alias")["results"]] == ["new/copy"]
    scoped = find_similar_actions(db, tags="tree, fan", source="legacy", collection="st_demo")
    assert scoped["results"][0]["ref"] == "legacy/a"
    assert find_similar_actions(db, ref="legacy/b", min_sim=0.3, cross_collection=True)["total"] == 0


def test_relation_cli(library, capsys):
    capsys.readouterr()
    def run(*args):
        assert main(["kb", *args]) == 0
        return json.loads(capsys.readouterr().out)
    hits = run("search", "--collection", "st_demo", "--category", "pn_legacy_standing")
    assert hits["total"] == 2 and hits["results"][0]["ref"] == "legacy/a"
    assert "alias_group" not in hits["results"][0]
    assert run("categories", "--source", "legacy", "--collection", "st_demo")["total"] == 2
    assert run("collections", "--kind", "story")["total"] == 1
    assert run("related", "legacy/a", "--neighbors", "1", "--full")["total"] == 2
    assert run("similar", "new/copy", "--mode", "duplicate")["total"] == 1
    assert main(["kb", "related", "new/copy", "--neighbors", "0"]) != 0
