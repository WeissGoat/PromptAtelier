from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from tags_machine_core import background as bg
from tags_machine_core import background_views as views
from tags_machine_core.batch.models import SelectorSpec
from tags_machine_core.batch.selectors import SelectorContext, expand_selector
from tags_machine_core.node_pools import NodePoolResolver, NodePoolSpec
from tags_machine_core.style_lab.library import iter_node_dirs
from tags_machine_core.web.app import create_app
from tags_machine_core.web.services.node_workspace import NodeWorkspace


@pytest.fixture
def library(tmp_path: Path):
    root = tmp_path / "背景"
    src = root / "nodes/bg_0001__original"
    src.mkdir(parents=True)
    (src / "tags.txt").write_bytes(b"original\r\n")
    (root / "collections").mkdir()
    for index, name in enumerate(["one", "two"], 1):
        group = dict(schema="background-collection/v1", id=f"bgset_{index:03d}", folder=name,
                     members=[dict(name=f"alias{index}", ref="bg_0001")])
        (root / "collections" / (group["id"] + ".yaml")).write_text(yaml.safe_dump(group), "utf-8")
    assert views.sync(root, "generate")["changed"] == 2
    yield root
    views._reconcile(root, None)


def test_public_paths_and_selection(library):
    root, design = library, library.parent
    a, b = root / "one/alias1", root / "two/alias2"
    assert views.sync(root)["changed"] == 0
    workspace = NodeWorkspace(design_root=design)
    assert list(workspace._iter_node_dirs(root)) == [a, b]
    assert [p for p, _ in iter_node_dirs(root)] == [a, b]
    node = workspace.read_node(b, role="background")
    assert node["ref"] == str(b) and node["node"]["id"] == b.name and node["background_id"] == "bg_0001"
    resolver = NodePoolResolver(design_root=design, collections={}, node_loader=lambda *_: None)
    folder = dict(type="folder", value=".", recursive=True)
    spec = NodePoolSpec(source=folder, selection={"refs": [str(b)]}, unique_backgrounds=True)
    assert [c.ref for c in resolver.scan("background", spec).candidates] == [str(b)]
    for unique, expected in [(False, [str(a), str(b)]), (True, [str(a)])]:
        spec = NodePoolSpec(source=folder, unique_backgrounds=unique)
        assert [c.ref for c in resolver.scan("background", spec).candidates] == expected
        for selector in [dict(selector="folder", root="背景", recursive=True),
                         dict(selector="glob", pattern="背景/*/*/tags.txt")]:
            result = expand_selector(role="background", spec=SelectorSpec(**selector, unique_backgrounds=unique),
                                     context=SelectorContext(base_dir=design, collections={}))
            assert result == expected
    with pytest.raises(ValueError):
        workspace.save_node(b, node["node"])
    with pytest.raises(ValueError):
        workspace.source_files(b.resolve())


def test_repair_without_overwriting(library):
    root = library
    dst = root / "one/alias1"
    src = dst.resolve()
    views._detach(dst, src)
    with pytest.raises(ValueError):
        views.sync(root, "validate")
    dst.mkdir()
    occupied = dst / "user.txt"
    occupied.write_bytes(b"keep")
    with pytest.raises(ValueError):
        views.sync(root)
    assert occupied.read_bytes() == b"keep"
    occupied.unlink()
    dst.rmdir()
    assert views.sync(root)["changed"] == 1
    assert dst.resolve() == src
    other = root / "two/alias2"
    views._detach(other, src)
    views._link(root / "collections", other)
    with pytest.raises(ValueError):
        bg.entry(other)
    with pytest.raises(ValueError):
        views.sync(root)
    views._detach(other, root / "collections")
    views.sync(root)


def test_collection_updates(library):
    root = library
    path = root / "collections/bgset_001.yaml"
    group = yaml.safe_load(path.read_bytes())
    group["members"][0]["name"] = "../outside"
    path.write_text(yaml.safe_dump(group), "utf-8")
    with pytest.raises(ValueError):
        views.sync(root, "generate")
    group["members"][0]["name"] = "moved"
    path.write_text(yaml.safe_dump(group), "utf-8")
    with pytest.raises(ValueError):
        views.sync(root)
    assert views.sync(root, "generate")["changed"] == 2
    assert not (root / "one/alias1").exists()
    assert (root / "one/moved").resolve() == (root / "two/alias2").resolve()


@pytest.mark.parametrize("scope", ["shared", "entry"])
def test_scoped_save_and_expired_preview(library, scope):
    a, b = library / "one/alias1", library / "two/alias2"
    client = TestClient(create_app(node_workspace=NodeWorkspace(design_root=library.parent)))
    response = client.get("/api/nodes/source-files", params={"ref": str(b)}).json()
    info = response["background"]
    assert info["affected"] == ["one/alias1", "two/alias2"]
    data = dict(role="background", ref=str(b), version=info["version"],
                files=[dict(name="tags.txt", text="edited\n", sha256=response["files"][0]["sha256"])])
    endpoint = "/api/nodes/source-save-preview"
    assert client.post(endpoint, json=data).status_code == 400
    data["scope"] = scope
    pending = [client.post(endpoint, json=data).json()["preview_id"] for _ in range(2)]
    result = client.put("/api/nodes/save-commit", json={"preview_id": pending[0]})
    assert result.status_code == 200 and result.json()["ref"] == str(b)
    assert (b / "tags.txt").read_bytes() == b"edited\r\n"
    assert (a / "tags.txt").read_bytes() == (b"original\r\n" if scope == "entry" else b"edited\r\n")
    assert views.sync(library, "validate")["sources"] == (2 if scope == "entry" else 1)
    assert client.put("/api/nodes/save-commit", json={"preview_id": pending[1]}).status_code == 409
    assert client.post(endpoint, json=data).status_code == 400
