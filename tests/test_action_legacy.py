"""Regression tests use only temporary action and source checkouts."""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tags_machine_core.batch.models import SelectorSpec
from tags_machine_core.batch.selectors import SelectorContext, expand_selector, matching_directories
from tags_machine_core.compose_contracts.sources import ActionGroup, ContractSources
from tags_machine_core.knowledge_base.importer import _discover_node_dirs
from tags_machine_core.knowledge_base import CatalogStore, import_catalog, load_default_knowledge_base_config, show_action
from tags_machine_core.node_pools.models import NodePoolSource
from tags_machine_core.node_pools.selectors import NodePoolSelectorContext, expand_node_pool_source
from tags_machine_core.nodes.action_legacy import discovery_dirs, discovery_glob, is_legacy_source
from tags_machine_core.style_lab.library import iter_node_dirs
from tags_machine_core.tools.action_resolver.index import ActionNodeIndex
from tags_machine_core.web.clothing_pool import _newest_source_mtime
from tags_machine_core.web.services.node_pool_service import NodePoolService
from tags_machine_core.web.services.node_workspace import NodeWorkspace


def link(directory: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(directory))
    else:
        directory.symlink_to(target, target_is_directory=True)


def node(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "tags.txt").write_text("example", encoding="utf-8")
    return folder


class ActionLegacyTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "design" / "动作改2"
        self.source = self.base / "original"
        self.raw = node(self.source / "original-name")
        self.other = node(self.source / "second")
        self.image = self.raw / "original.jpg"
        self.image.write_bytes(b"original")
        self.member = node(self.root / "st_first" / "renamed")
        self.shared = node(self.root / "story2" / "alias")
        self.new = node(self.root / "new" / "renamed")
        self.visible = {self.member, self.shared, self.new, node(self.root / "new_repeat" / "one")}
        for group in ("pn_pose", "stn_queue"):
            alias = self.root / group / "renamed"
            alias.parent.mkdir()
            link(alias, self.new)
            self.visible.add(alias)
        self.mount = self.root / "legacy"
        link(self.mount, self.source)
        self.manifest = self.root / "legacy_manifest.json"
        self.write_manifest(self.raw.name)
        self.workspace = NodeWorkspace(design_root=self.root.parent)
        self.service = NodePoolService(workspace=self.workspace, project_requires=[], base_dir=self.base)

    def write_manifest(self, source, schema="action-legacy/v1"):
        data = {"schema": schema, "groups": [
            {"name": "st_first", "members": [{"name": "renamed", "source": source, "override": "ignored.txt"}]},
            {"name": "story2", "members": [{"name": "alias", "source": source}]},
        ]}
        tmp = self.manifest.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(self.manifest)

    def pool(self, **kwargs):
        result = expand_node_pool_source(role="action", source=NodePoolSource(**kwargs),
                                         context=NodePoolSelectorContext(base_dir=self.root, collections={}))
        return {Path(p) for p in result}

    def batch(self, **kwargs):
        result = expand_selector(role="action", spec=SelectorSpec(**kwargs),
                                 context=SelectorContext(base_dir=self.root, collections={}))
        return {Path(p) for p in result}

    def test_contract_resolves_same_named_originals_by_mount_and_preserves_group_positions(self):
        new = node(self.root / "new" / self.raw.name)
        for group, target in (("st_old", self.raw), ("stn_new", new), ("st_another", self.raw)):
            folder = self.root / group
            folder.mkdir()
            link(folder / "01_scene", target)
        sources = ContractSources(self.root.parent)
        old = sources.load_action_group("st_old")
        current = sources.load_action_group("stn_new")
        combined = ActionGroup.combine([old, current])
        self.assertEqual(combined.find_member("legacy/original-name").index, 1)
        self.assertEqual(combined.find_member("new/original-name").index, 2)
        self.assertIsNone(old.find_member("new/original-name"))
        repeated = ActionGroup.combine([old, sources.load_action_group("st_another")])
        self.assertIsNone(repeated.find_member("legacy/original-name"))
        self.assertEqual(repeated.find_member("st_another/01_scene").index, 2)

    def test_kb_originals_without_manifests_use_junctions_only_as_relations(self):
        self.manifest.unlink()
        (self.base / "configs").mkdir()
        (self.base / "configs/local.yaml").write_text("legacy: {design_root: design}", encoding="utf-8")
        for directory in (self.new, self.raw):
            (directory / "classify.yaml").write_text("cast: solo", encoding="utf-8")
        group = self.root / "st_shared"
        group.mkdir()
        link(group / "01_original", self.raw)
        with patch.dict(os.environ, {"TAGS_MACHINE_CONFIG": "", "TAGS_MACHINE_KB_CONFIG": ""}):
            cfg = load_default_knowledge_base_config(cwd=self.base)
        summary = import_catalog(cfg)
        self.assertEqual(summary.record_count, 2)
        db = CatalogStore.from_config(cfg).open_current()
        self.assertEqual(show_action(db, "st_shared/01_original", compact=True)["ref"], "legacy/original-name")
        self.assertEqual(show_action(db, "new/renamed", compact=True)["categories"], ["pn_pose"])
        self.assertEqual(show_action(db, "pn_pose/renamed", compact=True)["memberships"],
                         [{"ref": "stn_queue", "position": 1, "total": 1}])

    def test_registered_collection_and_category_links_keep_their_identity(self):
        from tags_machine_core.knowledge_base.legacy_identity import matches_legacy_id

        if not (self.root / "legacy").exists():
            link(self.root / "legacy", self.source)
        for folder in ("pn_legacy_human", "st_linked"):
            directory = self.root / folder
            directory.mkdir()
            link(directory / "alias", self.other)
        (self.root / "legacy_manifest.json").write_text(json.dumps({
            "schema": "action-legacy/v1", "source": {"commit": "1" * 40},
            "derived_from": {"second": "original-name"},
            "groups": [{"name": "st_linked", "members": [{"name": "alias", "source": "second"}]}]
        }), encoding="utf-8")
        (self.root / "legacy_category_view_manifest.json").write_text(json.dumps({
            "source_root": "legacy", "source_commit": "1" * 40,
            "items": [{"dest": "pn_legacy_human/alias", "source": "legacy/second", "source_id": "second"}]
        }), encoding="utf-8")
        workspace = NodeWorkspace(design_root=self.root.parent)
        for folder in ("pn_legacy_human", "st_linked"):
            view = self.root / folder / "alias"
            self.assertTrue(matches_legacy_id(view, "second"))
            self.assertFalse(matches_legacy_id(view, "stale_id"))
            result = workspace.read_node(view, role="action")
            self.assertEqual(result["ref"], str(view))
            self.assertEqual(workspace.preview_image(result["ref"]).resolve(), self.image.resolve())
        self.assertFalse(matches_legacy_id(self.member, "second"))

    def test_implicit_scans_prune_before_traversal_and_keep_each_view(self):
        scan = os.scandir
        def guarded(path="."):
            if isinstance(path, (str, Path)):
                self.assertNotIn(Path(path), (self.mount, self.source))
            return scan(path)

        with patch("os.scandir", guarded):
            self.assertEqual(set(self.workspace._iter_node_dirs(self.root)), self.visible)
            self.assertEqual({p for p, _ in iter_node_dirs(self.root)}, self.visible)
            self.assertEqual(set(_discover_node_dirs(self.root)), self.visible)
            self.assertNotIn("legacy", ActionNodeIndex(self.root.parent).category_by_root)
            self.assertEqual(self.pool(type="folder", value=str(self.root), recursive=True), self.visible)
            self.assertEqual(self.pool(type="folder", value=str(self.root), include_names=["*"]), self.visible)
            self.assertEqual(self.batch(selector="folder", root=str(self.root), recursive=True), self.visible)
            self.assertNotIn(self.mount, matching_directories(self.root, SelectorSpec(selector="folder")))
            for pattern in ("**/tags.txt", "*/*/tags.txt"):
                self.assertEqual(self.pool(type="glob", value=pattern), self.visible)
                self.assertEqual(self.batch(selector="glob", pattern=pattern), self.visible)
            self.assertEqual({Path(n["ref"]) for n in self.service.catalog("action")["nodes"]}, self.visible)
            _newest_source_mtime(self.root)

    def test_explicit_sources_and_unrelated_names_remain_usable(self):
        expected = {self.mount / path.name for path in (self.raw, self.other)}
        self.assertEqual(self.pool(type="folder", value="legacy"), expected)
        self.assertEqual(self.batch(selector="glob", pattern="legacy/*/tags.txt"), expected)
        self.assertEqual(self.batch(selector="explicit", refs=["legacy/second"]), {self.mount / "second"})
        ordinary = node(self.base / "design" / "背景" / "legacy")
        self.assertFalse(is_legacy_source(ordinary))
        self.assertIn(ordinary, discovery_dirs(ordinary.parent, True))
        self.assertIn(str(ordinary), discovery_glob(str(ordinary.parent / "*")))
        self.manifest.unlink()
        self.assertTrue(is_legacy_source(self.mount))
        self.assertEqual(set(self.workspace._iter_node_dirs(self.root)), self.visible)
        self.assertIsNone(self.workspace.preview_image(self.member))

    def test_previews_by_member_local_first_and_manifest_invalidation(self):
        preview = self.workspace.preview_image
        for member in [self.member, self.shared]:
            self.assertEqual(preview(member).resolve(), self.image)
        self.assertIsNone(preview(self.new))
        flags = {Path(row["ref"]) for row in self.service.catalog("action")["nodes"] if row["has_preview"]}
        self.assertEqual(flags, {self.shared, self.member})
        self.assertEqual({Path(n["ref"]) for n in self.workspace.list_nodes("action") if n["has_preview"]}, flags)
        local = self.member / "gen_x.png"
        local.write_bytes(b"local")
        os.utime(self.member, (300, 300))
        self.assertEqual(preview(self.member), local)
        self.assertEqual(preview(self.shared).resolve(), self.image)
        self.write_manifest(self.other.name)
        self.assertIsNone(preview(self.shared))
        self.assertEqual({Path(n["ref"]) for n in self.service.catalog("action")["nodes"] if n["has_preview"]},
                         {self.member})
        replacement = self.other / "new.webp"
        replacement.write_bytes(b"new")
        os.utime(self.other, (400, 400))
        self.assertEqual(preview(self.shared).resolve(), replacement)
        self.assertEqual(preview(self.member), local)
        self.manifest.write_text("{", encoding="utf-8")
        self.assertIsNone(preview(self.shared))
        self.assertEqual(preview(self.member), local)

    def test_derived_action_prefers_own_media_then_falls_back_one_level(self):
        self.write_manifest(self.other.name)
        manifest = json.loads(self.manifest.read_bytes())
        manifest["derived_from"] = {self.other.name: self.raw.name}
        self.manifest.write_text(json.dumps(manifest), encoding="utf-8")
        preview = self.workspace.preview_image
        self.assertEqual(preview(self.member).resolve(), self.image)
        own = self.other / "own.webp"
        own.write_bytes(b"independent")
        os.utime(self.other, (500, 500))
        self.assertEqual(preview(self.member).resolve(), own)
        local = self.member / "gen_1.png"
        local.write_bytes(b"local")
        os.utime(self.member, (600, 600))
        self.assertEqual(preview(self.member), local)
        self.assertEqual(preview(self.shared).resolve(), own)

    def test_invalid_fallbacks_do_not_escape_the_mount(self):
        self.write_manifest(self.other.name)
        manifest = json.loads(self.manifest.read_bytes())
        link(self.source / "redirected", self.raw)
        for origins in ([], {"second": "../original-name"}, {"second": "second"},
                        {"second": "original-name", "original-name": "second"},
                        {"second": "redirected"}, {"second": "_views"}):
            manifest["derived_from"] = origins
            tmp = self.manifest.with_suffix(".tmp")
            tmp.write_text(json.dumps(manifest), encoding="utf-8")
            tmp.replace(self.manifest)
            self.assertIsNone(self.workspace.preview_image(self.member))

    def test_missing_mount_bad_mapping_and_linked_child_do_not_leak(self):
        preview = self.workspace.preview_image
        outside = node(self.base / "private")
        (outside / "private.png").write_bytes(b"unrelated")
        link(self.source / "outside", outside)
        for name in ("..", "../private", r"..\private", str(outside), "outside", "A:alternate", "missing", None):
            self.write_manifest(name)
            self.assertIsNone(preview(self.member))
        self.write_manifest(self.raw.name, schema="unknown")
        self.assertIsNone(preview(self.member))
        self.write_manifest(self.raw.name)
        self.assertEqual(preview(self.member).resolve(), self.image)
        self.assertTrue(any(n["has_preview"] for n in self.service.catalog("action")["nodes"]))
        self.mount.rename(self.root / "removed")
        self.assertIsNone(preview(self.member))
        self.assertFalse(any(n["has_preview"] for n in self.service.catalog("action")["nodes"]
                             if Path(n["ref"]) in (self.shared, self.member)))
