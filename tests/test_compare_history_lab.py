import json
import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image, PngImagePlugin

from tools.compare_history_lab import analyse, save_pairs


class CompareHistoryLabTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def image(self, run, name, character, prompt, artist="style", seed=42, node_hash=None, steps=28):
        node = self.root / character
        node.mkdir(exist_ok=True)
        (node / "node.yaml").write_text(
            f"kind: character\nid: {character}\ntags:\n  identity: [{character}]\n", encoding="utf8"
        )
        ref = {"role": "character", "ref": str(node), "content_hash": node_hash}
        text = PngImagePlugin.PngInfo()
        text.add_text("tags_machine_core", json.dumps({"backend": "novelai", "nodes": [ref]}))
        text.add_text("Comment", json.dumps({"prompt": prompt, "seed": seed, "steps": steps}))
        text.add_text("artist", artist)
        directory = self.root / "compares" / run / "group_001_seed_42"
        directory.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (2, 2)).save(directory / name, pnginfo=text)

    def test_cross_character_match_with_raw_evidence_and_repeat_import(self):
        for who in ["alice", "betty"]:
            run = "compare_" + who
            self.image(run, "0.png", who, f"2.0::{who}::, smile")
            self.image(run, "1.png", who, "smile, sky")
        result = analyse(self.root)
        self.assertEqual(len(result["experiments"]), 1)
        group, = result["experiments"].values()
        change = group["prompts"]["正面"]
        self.assertEqual(change.get("插入位置", change.get("删除位置")), [["sky", -1]])
        self.assertEqual(group["pairs"][0]["excluded"], {"正面": {"-": ["2.0::alice::"]}})
        db = self.root / "experiments.db"
        self.assertEqual(save_pairs(result, db), (1, 2))
        self.assertEqual(save_pairs(result, db), (1, 2))

    def test_same_named_runs_in_both_locations_stay_separate(self):
        for name, prompt in [("a.png", "alice"), ("b.png", "alice, sky")]:
            self.image("compare_same", name, "alice", prompt)
        shutil.copytree(self.root / "compares" / "compare_same", self.root / "compare_same")
        result = analyse(self.root)
        self.assertEqual({run["run"] for run in result["runs"]}, {"compare_same", "compares/compare_same"})
        self.assertEqual(save_pairs(result, self.root / "experiments.db"), (1, 2))
        self.assertEqual(len(analyse(self.root, "compares/compare_same")["runs"]), 1)

    def test_keep_weight_changes_without_leaking_character_name_into_signature(self):
        self.image("compare_w", "a.png", "alice", "1.2::alice::")
        self.image("compare_w", "b.png", "alice", "1.8::alice::")
        exp, = analyse(self.root)["experiments"].values()
        change = exp["prompts"]["正面"]
        self.assertCountEqual(change["插入位置"] + change["删除位置"],
                              [["1.2::〈角色节点词〉::", 1], ["1.8::〈角色节点词〉::", 1]])

    def test_moves_group_across_backgrounds_and_reversed_baselines(self):
        for who, middle, reverse in [("alice", "one, two, three", False), ("betty", "four, five", True)]:
            a = f"start, mono, {middle}, end"
            b = f"start, {middle}, mono, end"
            self.image("compare_" + who, "a.png", who, b if reverse else a)
            self.image("compare_" + who, "b.png", who, a if reverse else b)
        exp, = analyse(self.root)["experiments"].values()
        self.assertCountEqual(exp["prompts"]["正面"]["移位"][0][1:], [2, -2])
        self.assertEqual({p["baselineSide"] for p in exp["pairs"]}, {"A", "B"})
        self.assertEqual([p["raw"]["正面"]["移位"] for p in exp["pairs"]],
                         [[["mono", 2, -2]], [["mono", -2, 2]]])

    def test_same_addition_at_different_positions_splits_groups(self):
        for path, prompt in [("a.png", "a, b, c"), ("b.png", "mono, a, b, c"), ("c.png", "a, b, c, mono")]:
            self.image("compare_insert", path, "alice", prompt)
        exps = analyse(self.root)["experiments"].values()
        edits = [e["prompts"]["正面"] for e in exps]
        self.assertEqual(sorted(d.get("插入位置", d.get("删除位置"))[0][1] for d in edits), [-1, 1])

    def test_whole_comparison_can_reverse_but_each_change_stays_paired(self):
        configs = [
            (("x, y", 20), ("x, y, z", 30)),
            (("x, y, z", 30), ("x, y", 20)),
            (("z, x, y", 30), ("x, y", 20)),
            (("x, y, z", 20), ("x, y", 30)),
        ]
        for index, ends in enumerate(configs):
            for name, (prompt, steps) in zip(("a.png", "b.png"), ends):
                self.image(f"compare_{index}", name, "alice", prompt, steps=steps)
        groups = list(analyse(self.root)["experiments"].values())
        self.assertEqual(sorted(len(e["pairs"]) for e in groups), [1, 1, 2])
        paired = next(e["pairs"] for e in groups if len(e["pairs"]) == 2)
        self.assertEqual({p["run"] for p in paired}, {"compares/compare_0", "compares/compare_1"})

    def test_separate_seeds_and_styles_and_keep_unverified_node_diffs(self):
        self.image("compare_styles", "a.png", "alice", "alice", artist="style1")
        self.image("compare_styles", "b.png", "alice", "alice", artist="style2")
        self.image("compare_styles", "c.png", "alice", "alice", artist="style2", seed=43)
        self.image("compare_version", "a.png", "alice", "alice", node_hash="old")
        self.image("compare_version", "b.png", "alice", "sky", node_hash="old")
        result = analyse(self.root)
        self.assertEqual(result["runs"][0]["styleOnly"], 1)
        self.assertEqual(result["runs"][0]["single"], 1)
        exp, = result["experiments"].values()
        raw = exp["pairs"][0]["raw"]["正面"]
        self.assertEqual(raw["删除位置"], [["alice", 1]])
        self.assertIn(["alice", 1], exp["prompts"]["正面"]["插入位置"] + exp["prompts"]["正面"]["删除位置"])
        self.assertTrue(result["runs"][1]["issues"])
