from __future__ import annotations

import os
import tempfile
import textwrap
import unittest
from pathlib import Path

from tags_machine_core.web.clothing_pool import (
    _newest_source_mtime,
    _scan_exports,
    refresh_clothing_pool,
)

STUB_EXPORTER = textwrap.dedent(
    """
    import argparse
    import os
    import sys
    from pathlib import Path

    parser = argparse.ArgumentParser()
    parser.add_argument("--export", action="store_true")
    parser.add_argument("--export-dir", required=True)
    parser.add_argument("--min-tags", type=int, default=4)
    args = parser.parse_args()

    marker = Path(__file__).with_name("calls.txt")
    with marker.open("a", encoding="utf-8") as handle:
        handle.write("run\\n")

    if Path(__file__).with_name("fail").exists():
        sys.stderr.write("boom: exporter exploded\\n")
        raise SystemExit(3)

    root = Path(args.export_dir) / "st_2girls" / "node"
    root.mkdir(parents=True, exist_ok=True)
    if (root / "meta.yaml").exists():
        print("Exported Clothing Nodes   : 0")
        raise SystemExit(0)
    (root / "meta.yaml").write_text("schema: tags-machine.clothing/v1\\n", encoding="utf-8")
    print("Total Candidates Scanned  : 1")
    print("Exported Clothing Nodes   : 1")
    """
).strip()


class ClothingPoolTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = self.base / "动作改2"
        (self.root / "tools").mkdir(parents=True)
        (self.root / "tools" / "extract_action_clothes.py").write_text(
            STUB_EXPORTER, encoding="utf-8"
        )
        self.node = self.root / "new" / "20260101_1_测试动作"
        self.node.mkdir(parents=True)
        (self.node / "tags.txt").write_text("blue dress, standing\n", encoding="utf-8")
        self.export = self.base / "服装"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _calls(self) -> int:
        marker = self.root / "tools" / "calls.txt"
        return len(marker.read_text(encoding="utf-8").splitlines()) if marker.exists() else 0

    def test_scans_only_clothing_sources(self) -> None:
        (self.root / "new" / "x").mkdir()
        (self.root / "new" / "x" / "image.png").write_text("not a source", encoding="utf-8")
        self.assertGreater(_newest_source_mtime(self.root), 0)
        self.assertEqual(_scan_exports(self.export), (0.0, 0))

    def test_skips_when_export_is_newer(self) -> None:
        first = refresh_clothing_pool(self.root, export_root=self.export)
        self.assertTrue(first["ok"], first)
        self.assertEqual(self._calls(), 1)
        second = refresh_clothing_pool(self.root, export_root=self.export)
        self.assertTrue(second["ok"], second)
        self.assertEqual(second.get("skipped"), "up to date")
        self.assertEqual(second["nodes"], 1)
        self.assertEqual(self._calls(), 1)

    def test_reruns_when_source_changed(self) -> None:
        refresh_clothing_pool(self.root, export_root=self.export)
        tags = self.node / "tags.txt"
        os.utime(tags, (tags.stat().st_atime, tags.stat().st_mtime + 60))
        again = refresh_clothing_pool(self.root, export_root=self.export)
        self.assertTrue(again["ok"], again)
        self.assertNotIn("skipped", again)
        self.assertEqual(self._calls(), 2)
        self.assertEqual(again["stats"]["exported"], 0)
        # Existing nodes are deliberately not rewritten. A successful no-op still counts.
        cached = refresh_clothing_pool(self.root, export_root=self.export)
        self.assertEqual(cached["skipped"], "up to date")
        self.assertEqual(self._calls(), 2)

    def test_only_tag_inputs_trigger_export_even_when_cloud_files_are_backdated(self) -> None:
        refresh_clothing_pool(self.root, export_root=self.export)
        for name in ("meta.yaml", "classify.yaml"):
            (self.node / name).write_text("label: changed", encoding="utf-8")
        refresh_clothing_pool(self.root, export_root=self.export)
        self.assertEqual(self._calls(), 1)
        sibling = self.node.parent / "older"
        sibling.mkdir()
        tags = sibling / "tags.txt"
        tags.write_text("red coat", encoding="utf-8")
        os.utime(tags, (100, 100))
        refresh_clothing_pool(self.root, export_root=self.export)
        self.assertEqual(self._calls(), 2)

    def test_legacy_category_without_collection_is_still_a_clothing_source(self) -> None:
        refresh_clothing_pool(self.root, export_root=self.export)
        old = self.root / "pn_legacy_human" / "01"
        old.mkdir(parents=True)
        (old / "tags.txt").write_text("white coat", encoding="utf-8")
        refresh_clothing_pool(self.root, export_root=self.export)
        self.assertEqual(self._calls(), 2)

    def test_failed_export_is_retried_and_missing_output_is_restored(self) -> None:
        refresh_clothing_pool(self.root, export_root=self.export)
        (self.node / "tags.txt").write_text("pink scarf", encoding="utf-8")
        failure = self.root / "tools" / "fail"
        failure.touch()
        self.assertFalse(refresh_clothing_pool(self.root, export_root=self.export)["ok"])
        failure.unlink()
        self.assertTrue(refresh_clothing_pool(self.root, export_root=self.export)["ok"])
        self.assertEqual(self._calls(), 3)
        next(self.export.rglob("meta.yaml")).unlink()
        self.assertTrue(refresh_clothing_pool(self.root, export_root=self.export)["ok"])
        self.assertEqual(self._calls(), 4)

    def test_force_ignores_timestamps(self) -> None:
        refresh_clothing_pool(self.root, export_root=self.export)
        forced = refresh_clothing_pool(self.root, export_root=self.export, force=True)
        self.assertTrue(forced["ok"], forced)
        self.assertEqual(self._calls(), 2)

    def test_exporter_failure_is_reported_not_raised(self) -> None:
        (self.root / "tools" / "fail").touch()
        report = refresh_clothing_pool(self.root, export_root=self.export)
        self.assertFalse(report["ok"])
        self.assertEqual(report["returncode"], 3)
        self.assertIn("boom", report["error"])

    def test_missing_exporter_is_skipped(self) -> None:
        (self.root / "tools" / "extract_action_clothes.py").unlink()
        report = refresh_clothing_pool(self.root, export_root=self.export)
        self.assertFalse(report["ok"])
        self.assertIn("exporter not found", report["skipped"])


if __name__ == "__main__":
    unittest.main()
