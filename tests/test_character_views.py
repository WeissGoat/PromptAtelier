from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from tags_machine_core.batch.selectors import SelectorContext, SelectorSpec, expand_selector
from tags_machine_core.compose_contracts.sources import ContractSources
from tags_machine_core.node_pools.selectors import NodePoolSelectorContext, NodePoolSource, expand_node_pool_source
from tags_machine_core.nodes.reader import NodeReader
from tags_machine_core.web.services.node_pool_service import NodePoolService
from tags_machine_core.web.services.node_workspace import NodeWorkspace


def junction(target, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(dest))
    else:
        dest.symlink_to(target, target_is_directory=True)


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "角色"
    source = root / "nodes" / "c_01"
    source.mkdir(parents=True)
    (source / "tags.txt").write_text("one, two", encoding="utf8")
    (source / "meta.yaml").write_text(
        "schema: tags-machine.character/v1\nkind: character\nid: source_name\n"
        "character_id: stable\nvariant: base\ntags:\n  hair: [one]\n  eyes: [two]\n",
        encoding="utf8",
    )
    rows = [{"source": "c_01", "dest": "group/First"},
            {"source": "c_01", "dest": "other/sub/Second", "tag_order": ["eyes", "hair"]}]
    for row in rows:
        junction(source, root / row["dest"])
    (root / "character_view_manifest.json").write_text(
        json.dumps({"schema": "character-views/v1", "items": rows}), encoding="utf8"
    )
    return root


def test_shared_character_aliases_keep_runtime_identity_and_order(library):
    web = NodeWorkspace(design_root=library.parent)
    sources = ContractSources(design_root=library.parent)
    for path, tags in [("group/First", ["one", "two"]), ("other/sub/Second", ["two", "one"])]:
        ref = library / path
        for node in [NodeReader().read(ref), NodeReader().read(ref / "meta.yaml"),
                     sources.load_node("character", path), web.read_runtime_node(ref, role="character")]:
            assert node.id == ref.name
            assert node.character_id == "stable"
            assert node.all_tags() == tags
            assert node.path == ref
        result = web.read_node(ref, role="character")
        assert Path(result["ref"]) == ref
        assert result["editor"]["values"]["id"] == ref.name


def test_implicit_scanners_do_not_offer_storage(library):
    web = NodeWorkspace(design_root=library.parent)
    service = NodePoolService(workspace=web, project_requires=[], base_dir=library.parent)
    expected = {str(library / "group/First"), str(library / "other/sub/Second")}
    for rows in (service.catalog("character")["nodes"], web.list_nodes(role="character")):
        assert {r["ref"] for r in rows} == expected
    for source in [NodePoolSource(type="folder", value=str(library), recursive=True),
                   NodePoolSource(type="glob", value=str(library / "**" / "*"))]:
        assert set(expand_node_pool_source(role="character", source=source,
                    context=NodePoolSelectorContext(base_dir=library.parent, collections={}))) == expected
    spec = SelectorSpec(selector="folder", root=str(library), recursive=True)
    result = expand_selector(role="character", spec=spec,
                             context=SelectorContext(base_dir=library.parent, collections={}))
    assert set(result) == expected


def test_alias_editor_preserves_source_id_and_section_order(library):
    web = NodeWorkspace(design_root=library.parent)
    ref = library / "other/sub/Second"
    values = web.read_node(ref, role="character")["editor"]["values"]
    values["tags"]["hair"] = ["blue"]
    _, edits = web.preview_file_mutations(ref, role="character", values=values)
    raw = yaml.safe_load(edits[0].after_text)
    assert raw["id"] == "source_name"
    assert list(raw["tags"]) == ["hair", "eyes"]
    web.commit_file_mutations(edits)
    for name in ["group/First", "other/sub/Second"]:
        node = web.read_runtime_node(library / name, role="character")
        assert node.id == Path(name).name
        assert node.tags["hair"] == ["blue"]
    with pytest.raises(ValueError):
        web.preview_file_mutations(ref, role="character", values={**values, "id": "renamed"})


def test_refuse_redirected_members_and_keep_traditional_libraries(library):
    web = NodeWorkspace(design_root=library.parent)
    manifest = library / "character_view_manifest.json"
    doc = json.loads(manifest.read_bytes())
    (library / "nodes/wrong").mkdir()
    doc["items"][0]["source"] = "wrong"
    manifest.write_text(json.dumps(doc), encoding="utf8")
    with pytest.raises(ValueError, match="Incorrect character link"):
        web.read_node(library / "group/First", role="character")
    old = library.parent / "characters" / "nodes" / "regular"
    old.mkdir(parents=True)
    (old / "tags.txt").write_text("ordinary", encoding="utf8")
    assert str(old) in [r["ref"] for r in web.list_nodes(role="character")]
