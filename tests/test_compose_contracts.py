from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from tags_machine_core.cli import main
from tags_machine_core.compose_contracts import ContractConflictError, ContractService, parse_contract
from tags_machine_core.compose_contracts.parser import (
    ContractParseError,
    extract_import_frames,
    replace_frame_prompts,
    set_front_matter_fields,
)
from tags_machine_core.compose_contracts.profiles import load_format_profiles
from tags_machine_core.compose_contracts.service import prompt_hash
from tags_machine_core.compose_contracts.tokens import tokenize_prompt
from tags_machine_core.execution import write_png_text_chunks


CONTRACT = """---
schema: tags-machine.compose-contract/v1
id: demo
title: ""
status: pending
target_format: nai-v4.5
nodes:
  characters:
    c1: { ref: "series/char_a", content_hash: "x" }
  action_group: { ref: stn_20260101_0001 }
requirements: |
  夜晚教室
options: { keep_order: true, allow_new_frames: true, max_new_frames: 1 }
---

前言

## f01 站立
source: new/20260101_0001_01_站立
characters: c1
size: portrait

```positive
char_a, black_hair,
1girl, solo, standing
```

```negative
red_glasses
```

备注一行

## f01b 回头
source: custom
inspired_by: new/20260101_0001_02_坐下

```positive
1girl, looking back
```
"""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_design_root(base: Path, *, external_store: bool = False) -> Path:
    """external_store=True 模拟 Windows 的布局：动作放在外部目录（如 G:/GoogleDrive/action），
    `new` 和组成员都是指向它的绝对链接（Windows 上实际是 junction）。"""
    design = base / "design"
    actions = design / "动作改2"
    store = base / "drive" / "action" if external_store else actions / "new"
    _write(
        store / "20260101_0001_01_站立" / "meta.yaml",
        yaml.safe_dump(
            {
                "kind": "action",
                "id": "20260101_0001_01_站立",
                "tags": {"action": ["1girl", "solo", "standing", "white background"]},
                "negative_prompt": ["bad hands"],
                "character_scope": "full_body",
                "clothing": {"state": "clothed"},
            },
            allow_unicode=True,
        ),
    )
    _write(store / "20260101_0001_01_站立" / "classify.yaml", "phase: start\ncast: solo\npose: [standing]\n")
    _write(
        store / "20260101_0001_02_坐下" / "meta.yaml",
        yaml.safe_dump({"kind": "action", "id": "20260101_0001_02_坐下", "tags": {"action": ["1girl", "sitting"]}}, allow_unicode=True),
    )
    group = actions / "stn_20260101_0001"
    group.mkdir(parents=True)
    if external_store:
        os.symlink(store, actions / "new", target_is_directory=True)
    for name, member in (("20260101_0001_01_站立", "01_站立"), ("20260101_0001_02_坐下", "02_坐下")):
        target = store / name if external_store else Path("..") / "new" / name
        os.symlink(target, group / member, target_is_directory=True)
    _write(actions / "st_demo" / "2_second" / "tags.txt", "2girls, kiss\n=uc, bad\n")
    _write(actions / "st_demo" / "10_tenth" / "tags.txt", "1girl\n")
    _write(
        design / "角色" / "series" / "char_a" / "meta.yaml",
        yaml.safe_dump(
            {
                "kind": "character",
                "id": "char_a",
                "tags": {"character": ["char_a"], "hair": ["black_hair"]},
            }
        ),
    )
    return design


class ContractParserTest(unittest.TestCase):
    def test_stage_is_optional_free_text_between_metadata_lines(self):
        for label in ("03", "第二幕 · 重逢", "Part A: 2/3, #4", ""):
            text = CONTRACT.replace("characters: c1", f"stage: {label}  \ncharacters: c1")
            first, second = parse_contract(text).frames
            self.assertEqual(first.stage, label or None)
            self.assertEqual(first.characters, ["c1"])
            self.assertEqual(first.notes, "备注一行")
            self.assertIsNone(second.stage)

    def test_parses_front_matter_frames_blocks_and_notes(self):
        contract = parse_contract(CONTRACT)
        self.assertEqual(contract.request.requirements, "夜晚教室")
        self.assertEqual(contract.request.options.max_new_frames, 1)
        self.assertEqual(contract.preamble, "前言")
        self.assertEqual([frame.id for frame in contract.frames], ["f01", "f01b"])
        first = contract.frames[0]
        self.assertEqual(first.title, "站立")
        self.assertEqual(first.size, "portrait")
        self.assertEqual(first.characters, ["c1"])
        self.assertEqual(first.positive, "char_a, black_hair,\n1girl, solo, standing")
        self.assertEqual(first.negative, "red_glasses")
        self.assertEqual(first.notes, "备注一行")
        self.assertTrue(contract.frames[1].is_custom)
        self.assertEqual(contract.frames[1].inspired_by, ["new/20260101_0001_02_坐下"])

    def test_headers_inside_code_blocks_do_not_start_frames(self):
        text = CONTRACT.replace("1girl, looking back", "## not a frame\n1girl")
        contract = parse_contract(text)
        self.assertEqual(len(contract.frames), 2)
        self.assertIn("## not a frame", contract.frames[1].positive)

    def test_replace_frame_prompts_only_touches_target_blocks(self):
        updated = replace_frame_prompts(
            CONTRACT,
            "f01",
            {"positive": "1girl,\nsitting", "negative": "", "positive c2": "1boy"},
        )
        contract = parse_contract(updated)
        frame = contract.frame("f01")
        self.assertEqual(frame.positive, "1girl,\nsitting")
        self.assertIsNone(frame.block("negative"))
        self.assertEqual(frame.block("positive", "c2").text, "1boy")
        self.assertEqual(frame.notes, "备注一行")
        self.assertEqual(contract.frame("f01b").positive, "1girl, looking back")
        self.assertIn("前言", updated)

    def test_replace_adds_blocks_to_frame_without_code(self):
        text = CONTRACT.replace("```positive\n1girl, looking back\n```\n", "")
        updated = replace_frame_prompts(text, "f01b", {"positive": "1girl"})
        frame = parse_contract(updated).frame("f01b")
        self.assertEqual(frame.positive, "1girl")
        self.assertEqual(frame.source, "custom")

    def test_set_front_matter_fields_keeps_other_lines(self):
        updated = set_front_matter_fields(CONTRACT, {"status": "done", "author": "agent x"})
        contract = parse_contract(updated)
        self.assertEqual(contract.request.status, "done")
        self.assertEqual(contract.request.author, "agent x")
        self.assertIn("requirements: |\n  夜晚教室", updated)

    def test_extract_import_frames_handles_wrappers(self):
        raw = "```markdown\n---\ntitle: 夜晚\n---\n说明\n## f01 a\nsource: x\n\n```positive\n1girl\n```\n```"
        body, extra = extract_import_frames(raw)
        self.assertTrue(body.startswith("说明\n## f01 a"))
        self.assertEqual(extra, {"title": "夜晚"})

    def test_import_preserves_plan_and_ignores_quoted_or_fenced_headers(self):
        plan = "### 用户自定义要求\n> ## 用户标题\n> 保持戒备\n\n### 阶段安排\n1. 进入\n2. 交谈\n\n```text\n## fake 示例\n```"
        body, _ = extract_import_frames("````markdown\n" + plan + "\n\n## f01 进入\nsource: #1\n```positive\n1girl\n```\n````")
        parsed = parse_contract("---\nid: example\n---\n" + body)
        self.assertEqual(parsed.preamble, plan)
        self.assertEqual([frame.id for frame in parsed.frames], ["f01"])
        self.assertEqual(parsed.frames[0].positive, "1girl")
        with self.assertRaises(ContractParseError):
            extract_import_frames("### 计划\n```text\n## fake 示例\n```")


class TokenizeTest(unittest.TestCase):
    def test_weights_span_multiple_tags(self):
        tags = tokenize_prompt("1.2::leaning forward, bent over::, {smile, blush}, [sad], (night:1.3), plain")
        by_key = {tag.key: tag for tag in tags}
        self.assertEqual(by_key["leaning_forward"].weight, 1.2)
        self.assertEqual(by_key["bent_over"].weight, 1.2)
        self.assertAlmostEqual(by_key["smile"].weight, 1.05)
        self.assertAlmostEqual(by_key["blush"].weight, 1.05)
        self.assertAlmostEqual(by_key["sad"].weight, round(1 / 1.05, 4))
        self.assertEqual(by_key["night"].weight, 1.3)
        self.assertEqual(by_key["plain"].weight, 1.0)
        self.assertIn("paren", by_key["night"].syntaxes)

    def test_newlines_split_and_positions_point_into_text(self):
        text = "a b,\nc-d"
        tags = tokenize_prompt(text)
        self.assertEqual([tag.key for tag in tags], ["a_b", "c_d"])
        self.assertEqual(text[tags[1].start:tags[1].end], "c-d")
        self.assertEqual(tags[1].line, 1)


class ContractServiceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.design = make_design_root(base)
        self.output = base / "outputs"
        self.service = ContractService(
            root=self.design / "动作改2" / "contracts",
            design_root=self.design,
            output_dir=self.output,
        )

    def tearDown(self):
        self.temp.cleanup()

    def _create(self, **extra):
        payload = {
            "action_group": "stn_20260101_0001",
            "characters": [str(self.design / "角色" / "series" / "char_a")],
            "requirements": "夜晚教室\n第二行",
            **extra,
        }
        return self.service.create(payload)

    def test_builtin_profiles_load(self):
        profiles = load_format_profiles()
        self.assertTrue({"nai-v4.5", "nai-v4", "sdxl-danbooru"} <= set(profiles))
        self.assertEqual(profiles["nai-v4.5"].prompt_for_submit("a,\n\nb ,c"), "a, b, c")

    def test_action_group_members_follow_node_reader(self):
        group = self.service.action_group("stn_20260101_0001")
        first = group["members"][0]
        self.assertEqual(first["ref"], "new/20260101_0001_01_站立")
        self.assertEqual(first["positive"], "1girl, solo, standing, white background")
        self.assertEqual(first["negative"], "bad hands")
        self.assertEqual(first["source_file"], "meta.yaml")
        self.assertEqual(first["classify"]["cast"], "solo")
        st_group = self.service.action_group("st_demo")
        self.assertEqual([m["name"] for m in st_group["members"]], ["2_second", "10_tenth"])
        self.assertEqual(st_group["members"][0]["positive"], "2girls, kiss")
        self.assertEqual(st_group["members"][0]["negative"], "bad")
        self.assertEqual(st_group["members"][0]["source_file"], "tags.txt")
        refs = [group["ref"] for group in self.service.action_groups()]
        self.assertEqual(sorted(refs), ["st_demo", "stn_20260101_0001"])

    def test_ordered_groups_keep_separate_positions_and_round_trip(self):
        refs = ["st_demo", "stn_20260101_0001"]
        detail = self.service.create({"action_groups": [*refs, "st_demo"], "characters": ["series/char_a"]})
        identifier = detail["id"]
        self.assertEqual(detail["summary"]["nodes"]["action_groups"], refs)
        self.assertEqual([row["id"] for row in self.service.list(node=refs[1])], [identifier])
        self.assertEqual(detail["coverage"]["total"], 4)
        context = self.service.context(identifier, members="2-3", summary=True)["action_group"]
        self.assertEqual([m["index"] for m in context["members"]], [2, 3])
        self.assertEqual([m["ref"] for m in context["members"]], ["st_demo/10_tenth", "stn_20260101_0001/01_站立"])
        for kind in ("tools", "standalone"):
            self.assertIn(" → ".join(refs), self.service.prompt(identifier, kind)["text"])
        body = "## f01 A\nsource: #3\n```positive\nstanding\n```\n\n## f02 B\nsource: st_demo/2_second\n```positive\nsolo\n```\n"
        saved = self.service.import_frames(identifier, body)
        self.assertEqual([frame["member_index"] for frame in saved["frames"]], [3, 1])
        self.assertEqual(len(saved["coverage"]["missing"]), 2)
        self.assertTrue(any("keep_order" in item["message"] for item in saved["issues"]))
        clone = self.service.clone(identifier, with_frames=True)
        self.assertEqual(clone["coverage"], saved["coverage"])
        self.assertEqual(self.service.clone(identifier, {"action_group": ""})["coverage"], None)
        _write(self.design / "动作改2" / "st_demo" / "10_tenth" / "tags.txt", "changed")
        self.assertEqual(self.service.detail(identifier)["stale"], [{"node": "action_group", "ref": "st_demo"}])

    def test_shared_linked_member_is_counted_once_per_selected_group(self):
        actions = self.design / "动作改2"
        os.symlink(Path("..") / "new" / "20260101_0001_01_站立", actions / "st_demo" / "01_站立", target_is_directory=True)
        detail = self.service.create({"action_groups": ["st_demo", "stn_20260101_0001"], "characters": ["series/char_a"]})
        saved = self.service.import_frames(detail["id"], "## f01 A\nsource: stn_20260101_0001/01_站立\n```positive\nstanding\n```\n")
        self.assertEqual(saved["frames"][0]["member_index"], 4)
        self.assertEqual(saved["coverage"]["missing"][0]["ref"], "st_demo/01_站立")
        self.assertEqual(len(saved["coverage"]["missing"]), 4)

    def test_groups_without_action_nodes_are_not_offered(self):
        _write(self.design / "动作改2" / "st_album_plan" / "AlbumPlan.yaml", "frames: []\n")
        self.assertNotIn("st_album_plan", [group["ref"] for group in self.service.action_groups()])
        with self.assertRaisesRegex(ValueError, "没有动作节点"):
            self._create(action_group="st_album_plan")

    def test_contract_ids_keep_cjk_group_names(self):
        group = self.design / "动作改2" / "stn_铃兰x忍冬"
        group.mkdir()
        os.symlink(Path("..") / "new" / "20260101_0001_01_站立", group / "01_站立", target_is_directory=True)
        detail = self._create(action_group="stn_铃兰x忍冬")
        self.assertTrue(detail["id"].endswith("_stn_铃兰x忍冬"))
        self.assertEqual(self.service.detail(detail["id"])["id"], detail["id"])
        with self.assertRaises(ValueError):
            self.service.detail("../stn_铃兰x忍冬")

    def test_member_refs_and_hash_match_across_link_layouts(self):
        # Linux 用相对符号链接 ../new/<id>，Windows 是指向外部目录的 junction；两边的 ref 和组 hash 要一致，
        # 否则在一台机器写的契约到另一台找不到成员、显示「来源已更新」。
        with tempfile.TemporaryDirectory() as other:
            external = ContractService(
                root=Path(other) / "contracts",
                design_root=make_design_root(Path(other), external_store=True),
                output_dir=Path(other) / "outputs",
            )
            linux = self.service.action_group("stn_20260101_0001")
            windows = external.action_group("stn_20260101_0001")
            self.assertEqual([m["ref"] for m in windows["members"]], [m["ref"] for m in linux["members"]])
            self.assertEqual(windows["content_hash"], linux["content_hash"])
            group = external.sources.load_action_group("stn_20260101_0001")
            self.assertEqual(group.find_member("new/20260101_0001_02_坐下").index, 2)
            # 本机换算不出 new/ 时（例如没有 new 目录），按链接目标的目录名也能找到。
            self.assertEqual(group.find_member("elsewhere/20260101_0001_02_坐下").index, 2)

    def test_create_writes_pending_contract_with_relative_refs(self):
        detail = self._create()
        self.assertEqual(detail["request"]["status"], "pending")
        self.assertEqual(detail["request"]["nodes"]["characters"]["c1"]["ref"], "series/char_a")
        self.assertEqual(detail["request"]["requirements"], "夜晚教室\n第二行")
        self.assertEqual(detail["frames"], [])
        self.assertEqual(detail["stale"], [])
        self.assertTrue(detail["id"].endswith("_stn_20260101_0001"))
        again = self._create()
        self.assertNotEqual(again["id"], detail["id"])

    def test_import_marks_done_and_reports_issues(self):
        detail = self._create()
        body = """## f01 站立
source: new/20260101_0001_01_站立
characters: c1

```positive
char_a, 1girl, solo, standing, by window, masterpiece, artist:someone, 教室, (night:1.2), barefoot, socks
```

## f02 新增
source: custom
inspired_by: new/missing

```positive
1girl, smile, smile
```
"""
        detail = self.service.import_frames(detail["id"], f"```markdown\n---\ntitle: 夜晚\n---\n{body}```")
        self.assertEqual(detail["request"]["status"], "done")
        self.assertEqual(detail["request"]["title"], "夜晚")
        found = {(issue["validator"], issue["severity"]) for issue in detail["issues"]}
        for expected in [
            ("forbidden_tags", "error"),
            ("forbidden_tags", "warn"),
            ("language", "error"),
            ("weight_syntax", "error"),
            ("tag_conflict", "warn"),
            ("duplicate_tags", "warn"),
            ("source_exists", "warn"),
            ("coverage", "warn"),
        ]:
            self.assertIn(expected, found)
        artist_issues = [i for i in detail["issues"] if i["validator"] == "forbidden_tags" and i["severity"] == "error"]
        self.assertEqual([i["tag"] for i in artist_issues], ["artist:someone"])
        self.assertEqual(detail["coverage"]["missing"][0]["ref"], "new/20260101_0001_02_坐下")
        self.assertEqual(detail["frames"][0]["member_index"], 1)
        self.assertTrue(detail["frames"][1]["is_custom"])

    def test_create_without_action_group_and_cross_group_sources(self):
        default_detail = self.service.create(
            {"characters": [str(self.design / "角色" / "series" / "char_a")], "requirements": "自由编排"}
        )
        self.assertTrue(default_detail["id"].endswith("_custom"))
        self.assertIsNone(default_detail["request"]["nodes"]["action_group"])
        self.assertIsNone(default_detail["coverage"])

        detail = self.service.create(
            {
                "slug": "free_story",
                "characters": [str(self.design / "角色" / "series" / "char_a")],
                "requirements": "无主动作组自由编排",
            }
        )
        self.assertTrue(detail["id"].endswith("_free_story"))
        tools_prompt = self.service.prompt(detail["id"], "tools")["text"]
        self.assertIn("无主动作组", tools_prompt)
        self.assertIn("contract action-group", tools_prompt)

        body = """## f01 跨组借用带辅助参考
source: new/20260101_0001_01_站立
inspired_by: st_demo/2_second
characters: c1

```positive
char_a, 1girl, solo, standing, moonlight
```

## f02 跨组动作组节点
source: st_demo/2_second
characters: c1

```positive
char_a, 2girls, kiss, classroom
```

## f03 纯原创
source: custom
characters: c1

```positive
char_a, 1girl, solo, looking at viewer, night
```
"""
        imported = self.service.import_frames(detail["id"], body)
        self.assertEqual(imported["issue_counts"]["error"], 0, imported["issues"])
        self.assertIsNone(imported["coverage"])
        self.assertEqual(imported["frames"][0]["source_kind"], "external")
        self.assertIsNone(imported["frames"][0]["member_index"])
        self.assertEqual(imported["frames"][0]["member_ref"], "new/20260101_0001_01_站立")
        self.assertEqual(imported["frames"][1]["source_kind"], "external")
        self.assertEqual(imported["frames"][2]["source_kind"], "custom")
        self.assertIn("new/20260101_0001_01_站立", imported["sources"]["references"])
        self.assertIn("st_demo/2_second", imported["sources"]["references"])
        # 非 custom 帧带 inspired_by 不再报无意义 info
        self.assertFalse(any("只对 source: custom" in i["message"] for i in imported["issues"]))

        # 不存在的外部 source 仍报 error
        bad = self.service.import_frames(detail["id"], "## f01 坏引用\nsource: new/not_exists\n\n```positive\nchar_a, 1girl\n```\n")
        self.assertTrue(any(i["validator"] == "source_exists" and i["severity"] == "error" for i in bad["issues"]))

    def test_cross_group_source_in_grouped_contract_isolated_from_custom_and_checked_for_cast(self):
        # 给 st_demo/2_second 补一个 classify.yaml (cast: 1boy1girl) 用于验证外部源也会跑 character_count 校验
        _write(self.design / "动作改2" / "st_demo" / "2_second" / "classify.yaml", "cast: 1boy1girl\nphase: pre\n")
        detail = self._create(options={"keep_order": True, "allow_new_frames": False, "max_new_frames": 0})
        body = """## f01 主组1
source: #1
characters: c1

```positive
char_a, 1girl, solo, standing
```

## f02 跨组借用
source: st_demo/2_second
characters: c1

```positive
char_a, 2girls, kiss
```

## f03 主组2
source: #2
characters: c1

```positive
char_a, 1girl, solo, sitting
```
"""
        imported = self.service.import_frames(detail["id"], body)
        self.assertEqual(imported["issue_counts"]["error"], 0, imported["issues"])
        self.assertEqual(imported["coverage"]["custom_frames"], [])
        self.assertEqual(imported["coverage"]["external_frames"], ["f02"])
        self.assertEqual(imported["frames"][1]["source_kind"], "external")
        self.assertIsNone(imported["frames"][1]["member_index"])
        # 不触发 allow_new_frames / max_new_frames / keep_order 告警
        self.assertFalse(any(i["validator"] == "coverage" for i in imported["issues"]), imported["issues"])
        # 外部动作节点的 classify.cast 也会触发 character_count 校验
        self.assertTrue(
            any(i["validator"] == "character_count" and i.get("frame_id") == "f02" for i in imported["issues"]),
            imported["issues"],
        )
        checked = self.service.check(detail["id"])
        self.assertEqual(checked["coverage"]["external_frames"], ["f02"])
        # clone 传空 action_group 可脱离主动作组
        cloned = self.service.clone(detail["id"], {"action_group": "", "slug": "detached"})
        self.assertTrue(cloned["id"].endswith("_detached"))
        self.assertIsNone(cloned["request"]["nodes"]["action_group"])

    def test_unknown_source_and_missing_positive_are_errors(self):
        detail = self._create()
        detail = self.service.import_frames(detail["id"], "## f01 x\nsource: new/nope\n\n")
        messages = [issue for issue in detail["issues"] if issue["severity"] == "error"]
        validators = {issue["validator"] for issue in messages}
        self.assertIn("source_exists", validators)
        self.assertIn("frame_structure", validators)

    def test_save_frame_detects_conflicts(self):
        detail = self._create()
        detail = self.service.import_frames(detail["id"], "## f01 x\nsource: #1\n\n```positive\n1girl\n```\n")
        saved = self.service.save_frame(detail["id"], "f01", {"positive": "1girl, solo"}, expected_hash=detail["file"]["hash"])
        self.assertEqual(saved["frames"][0]["prompts"]["positive"], "1girl, solo")
        with self.assertRaises(ContractConflictError):
            self.service.save_frame(detail["id"], "f01", {"positive": "x"}, expected_hash=detail["file"]["hash"])

    def test_plan_survives_partial_reads_edits_import_and_clone(self):
        detail = self._create()
        cid = detail["id"]
        plan = "### 用户自定义要求\n> 夜晚教室\n> 第二行\n\n### 阶段安排\n1. 进入\n2. 交谈\n\n### 状态变化规划\n表情由戒备逐渐放松。"
        frames = "\n\n".join(
            f"## f{i:02} 帧{i}\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl, standing\n```"
            for i in range(1, 101)
        )
        detail = self.service.import_frames(cid, plan + "\n\n" + frames)
        hashes = [frame["prompt_hash"] for frame in detail["frames"]]
        self.assertEqual(len(hashes), 100)
        self.assertEqual(detail["preamble"], plan)
        for summary in (True, False):
            part = self.service.show(cid, summary=summary, frames="f11-f20")
            self.assertEqual(part["preamble"], plan)
            self.assertEqual(len(part["frames"]), 10)
        self.assertEqual(self.service.context(cid, members="1", summary=True)["preamble"], plan)
        for kind in ("tools", "standalone"):
            self.assertIn(plan, self.service.prompt(cid, kind)["text"])
        saved = self.service.save_frame(cid, "f01", {"positive": "char_a, 1girl, sitting"}, expected_hash=detail["file"]["hash"])
        self.assertEqual(saved["preamble"], plan)
        self.assertNotEqual(saved["frames"][0]["prompt_hash"], hashes[0])
        legacy = self.service.import_frames(cid, frames)
        self.assertEqual(legacy["preamble"], plan)
        self.assertEqual([frame["prompt_hash"] for frame in legacy["frames"]], hashes)
        new_plan = plan.replace("戒备逐渐放松", "保持戒备")
        updated = self.service.import_frames(cid, new_plan + "\n\n" + frames)
        self.assertEqual(updated["preamble"], new_plan)
        self.assertEqual([frame["prompt_hash"] for frame in updated["frames"]], hashes)
        self.assertEqual(self.service.clone(cid, with_frames=True)["preamble"], new_plan)

    def test_stale_sources_are_reported(self):
        detail = self._create()
        meta = self.design / "角色" / "series" / "char_a" / "meta.yaml"
        meta.write_text(meta.read_text(encoding="utf-8") + "variant: changed\n", encoding="utf-8")
        detail = self.service.detail(detail["id"])
        self.assertEqual(detail["stale"], [{"node": "characters.c1", "ref": "series/char_a"}])

    def test_prompts_include_requirements_and_materials(self):
        detail = self._create()
        tools = self.service.prompt(detail["id"], "tools")["text"]
        self.assertIn(detail["file"]["path"], tools)
        self.assertIn("contract check", tools)
        self.assertIn("夜晚教室", tools)
        self.assertIn("compose-contract-author", tools)
        self.assertIn("SKILL.md", tools)
        self.assertIn("authoring_guide.md", tools)
        self.assertIn("review_guide.md", tools)
        self.assertIn("## 目标格式要点", tools)
        self.assertNotIn("## 红线质检清单", tools)
        self.assertNotIn("缺陷审计器", tools)
        standalone = self.service.prompt(detail["id"], "standalone")["text"]
        self.assertIn("1girl, solo, standing, white background", standalone)
        self.assertIn("hair: black_hair", standalone)
        self.assertIn("### 红线质检清单（词块视角）", standalone)
        self.assertIn("### 红线质检清单（画面视角）", standalone)
        self.assertIn("## 主 Agent 派单方式", standalone)
        self.assertIn("核验轨迹", standalone)
        self.assertIn("分级评审", standalone)
        self.assertIn("零评价", standalone)
        self.assertIn("缺陷审计器", standalone)

    def test_results_group_images_by_frame_and_track_picks(self):
        from PIL import Image

        detail = self._create()
        detail = self.service.import_frames(detail["id"], "## f01 x\nsource: #1\n\n```positive\n1girl\n```\n")
        frame = detail["frames"][0]
        run = self.output / "compares" / "contract_20260101_abcd" / "f01"
        run.mkdir(parents=True)
        current = run / "a.png"
        old = run / "b.png"
        for path, phash in ((current, frame["prompt_hash"]), (old, "sha256:old")):
            Image.new("RGB", (4, 4)).save(path)
            core = {"contract": {"id": detail["id"], "frame_id": "f01", "prompt_hash": phash, "artist": "style_a"}}
            write_png_text_chunks(path, {"tags_machine_core": json.dumps(core)})
        results = self.service.results(detail["id"])
        images = results["frames"]["f01"]
        self.assertEqual({image["current"] for image in images}, {True, False})
        self.assertEqual(images[0]["artist"], "style_a")
        picks = self.service.update_picks(detail["id"], "f01", add=[images[0]["path"]])
        self.assertEqual(picks, {"f01": [images[0]["path"]]})
        self.assertTrue(any(image["picked"] for image in self.service.results(detail["id"])["frames"]["f01"]))
        self.assertEqual(self.service.update_picks(detail["id"], "f01", remove=[images[0]["path"]]), {})
        self.assertEqual(prompt_hash("1girl", ""), frame["prompt_hash"])


TWO_CHARACTER_FRAME = """## f01 并排
source: custom
characters: c1, c2

```positive
2girls, sitting,
night
```

```positive c2
girl, char_b, pink_hair
```

```negative c2
glasses
```

```positive c1
girl, char_a,
black_hair
```
"""


class MultiCharacterContractTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.design = make_design_root(base)
        _write(
            self.design / "角色" / "series" / "char_b" / "meta.yaml",
            yaml.safe_dump({"kind": "character", "id": "char_b", "tags": {"character": ["char_b"], "hair": ["pink_hair"]}}),
        )
        self.service = ContractService(root=self.design / "动作改2" / "contracts", design_root=self.design, output_dir=base / "out")
        self.contract_id = self.service.create(
            {"action_group": "stn_20260101_0001", "characters": ["series/char_a", "series/char_b"], "requirements": "r"}
        )["id"]

    def tearDown(self):
        self.temp.cleanup()

    def _import(self, body: str) -> dict:
        return self.service.import_frames(self.contract_id, body)

    def _issues(self, detail: dict, validator: str = "character_blocks") -> list[tuple[str, str]]:
        return [(item["severity"], item["message"]) for item in detail["issues"] if item["validator"] == validator]

    def test_character_prompts_follow_frame_order_and_enter_prompt_hash(self):
        detail = self._import(TWO_CHARACTER_FRAME)
        frame = detail["frames"][0]
        self.assertEqual(
            frame["character_prompts"],
            [
                {"id": "c1", "positive": "girl, char_a, black_hair", "negative": ""},
                {"id": "c2", "positive": "girl, char_b, pink_hair", "negative": "glasses"},
            ],
        )
        self.assertNotEqual(frame["prompt_hash"], prompt_hash("2girls, sitting,\nnight", ""))
        self.assertEqual(self._issues(detail), [])
        changed = self._import(TWO_CHARACTER_FRAME.replace("pink_hair", "pink_hair, twintails"))
        self.assertNotEqual(changed["frames"][0]["prompt_hash"], frame["prompt_hash"])

    def test_frame_order_can_interleave_local_character_and_versions_only_effective_changes(self):
        local = "\n```positive c3\ngirl, green_hair\n```\n\n```negative c3\nhat\n```\n"
        body = TWO_CHARACTER_FRAME.replace("2girls", "3girls").replace("c1, c2", "c1, c3, c2")
        frame = self._import(body + local)["frames"][0]
        self.assertEqual(
            [(c["id"], c["negative"]) for c in frame["character_prompts"]],
            [("c1", ""), ("c3", "hat"), ("c2", "glasses")],
        )
        moved = self._import(body.replace("```positive c2", local + "\n```positive c2"))["frames"][0]
        self.assertEqual(moved["character_prompts"], frame["character_prompts"])
        self.assertEqual(moved["prompt_hash"], frame["prompt_hash"])
        reordered = self._import(body.replace("c1, c3, c2", "c2, c1, c3") + local)["frames"][0]
        self.assertEqual([c["id"] for c in reordered["character_prompts"]], ["c2", "c1", "c3"])
        self.assertNotEqual(reordered["prompt_hash"], frame["prompt_hash"])

    def test_missing_or_partial_cast_keeps_node_order_then_local_block_order(self):
        body = TWO_CHARACTER_FRAME.replace("characters: c1, c2\n", "") + (
            "\n```positive c4\ngirl, red_hair\n```\n\n```positive c3\ngirl, green_hair\n```\n"
        )
        legacy = self._import(body)["frames"][0]
        self.assertEqual([c["id"] for c in legacy["character_prompts"]], ["c1", "c2", "c4", "c3"])
        partial = self._import(body.replace("source: custom", "source: custom\ncharacters: c3, c3"))["frames"][0]
        self.assertEqual([c["id"] for c in partial["character_prompts"]], ["c3", "c1", "c2", "c4"])

    def test_single_block_frames_keep_previous_hash(self):
        detail = self._import("## f01 x\nsource: custom\ncharacters: c1\n\n```positive\n1girl\n```\n")
        frame = detail["frames"][0]
        self.assertEqual(frame["character_prompts"], [])
        self.assertEqual(frame["prompt_hash"], prompt_hash("1girl", ""))

        portrait = self._import("## f01 x\nsource: custom\ncharacters: c1\nsize: portrait\n\n```positive\n1girl\n```\n")
        self.assertEqual(portrait["frames"][0]["prompt_hash"], frame["prompt_hash"])
        landscape = self._import("## f01 x\nsource: custom\ncharacters: c1\nsize: landscape\n\n```positive\n1girl\n```\n")
        self.assertNotEqual(landscape["frames"][0]["prompt_hash"], frame["prompt_hash"])

    def test_inline_character_blocks_mixed_with_code_blocks_is_an_error(self):
        body = TWO_CHARACTER_FRAME.replace("night\n", "night, ::character A: girl, smile ::\n", 1)
        issues = self._issues(self._import(body))
        self.assertEqual([severity for severity, _ in issues], ["error"])
        only_inline = "## f01 x\nsource: custom\ncharacters: c1, c2\n\n```positive\n2girls, ::character A: girl, char_a ::, ::character B: girl, char_b ::\n```\n"
        self.assertEqual([severity for severity, _ in self._issues(self._import(only_inline))], ["info"])

    def test_misplaced_character_tags_and_missing_blocks_warn(self):
        body = (
            "## f01 x\nsource: custom\ncharacters: c1, c2\n\n"
            "```positive\n2girls, pink_hair\n```\n\n"
            "```positive c1\ngirl, char_a, black_hair, char_b\n```\n"
        )
        messages = [message for _, message in self._issues(self._import(body))]
        self.assertTrue(any("没有 ```positive c2" in message for message in messages), messages)
        self.assertTrue(any("「char_b」是 c2 的角色词，写在了 c1 的块里" in message for message in messages), messages)
        # pink_hair 属于 c2，但本帧没有 c2 的块，主提示词里写它不算错。
        self.assertFalse(any("pink_hair" in message for message in messages), messages)
        with_c2 = body + "\n```positive c2\ngirl, char_b\n```\n"
        messages = [message for _, message in self._issues(self._import(with_c2))]
        self.assertTrue(any("「pink_hair」是 c2 的角色词，写在了主提示词里" in message for message in messages), messages)

    def test_shared_role_tag_in_other_section_does_not_false_warn(self):
        from tags_machine_core.compose_contracts.validators import character_tag_keys

        # c1 在 upper_clothes 里写了 magical_girl，同时 c1/c2 的 role 分区都含 magical_girl，不应误判为 c1 专属词
        keys = character_tag_keys(
            {
                "c1": {
                    "sections": {
                        "character": ["akemi_homura"],
                        "role": ["magical_girl"],
                        "upper_clothes": ["magical_girl", "purple_capelet"],
                    }
                },
                "c2": {
                    "sections": {
                        "character": ["kaname_madoka"],
                        "role": ["magical_girl"],
                        "upper_clothes": ["pink_dress"],
                    }
                },
            }
        )
        self.assertNotIn("magical_girl", keys["c1"])
        self.assertIn("purple_capelet", keys["c1"])
        self.assertIn("pink_dress", keys["c2"])

    def test_lock_unlock_and_batch_set_frames(self):
        body = (
            "## f01 First\nsource: custom\ncharacters: c1\n\n```positive\nchar_a, 1girl, standing\n```\n\n"
            "## f02 Second\nsource: custom\ncharacters: c1\n\n```positive\nchar_a, 1girl, sitting\n```\n"
        )
        self._import(body)

        # 锁定 f01 后，set-frame 与 batch-set-frames 均被拒绝且文件保持原样
        locked = self.service.set_frames_locked(self.contract_id, frames="f01", locked=True)
        self.assertEqual(locked["frames"], ["f01"])
        summary = self.service.show(self.contract_id, summary=True)
        self.assertTrue(summary["frames"][0].get("locked"))
        self.assertFalse(summary["frames"][1].get("locked", False))

        with self.assertRaisesRegex(ValueError, "已锁定"):
            self.service.set_frame(self.contract_id, "f01", {"positive": "char_a, 1girl, running"})
        with self.assertRaisesRegex(ValueError, "已锁定"):
            self.service.batch_set_frames(
                self.contract_id,
                {"f02": {"positive": "char_a, 1girl, jumping"}, "f01": {"positive": "char_a, 1girl, running"}},
            )
        # 原子性：因 f01 失败，f02 也不应被改动
        self.assertEqual(self.service.show(self.contract_id, frames="f02")["frames"][0]["prompts"]["positive"], "char_a, 1girl, sitting")

        # 解锁后 batch-set-frames 一次更新两帧
        self.service.set_frames_locked(self.contract_id, frames="f01", locked=False)
        res = self.service.batch_set_frames(
            self.contract_id,
            {
                "f01": {"positive": "char_a, 1girl, running", "negative": "blurry"},
                "f02": {"positive": "char_a, 1girl, jumping"},
            },
        )
        self.assertEqual(res["updated_frames"], ["f01", "f02"])
        after = self.service.show(self.contract_id)
        self.assertEqual(after["frames"][0]["prompts"]["positive"], "char_a, 1girl, running")
        self.assertEqual(after["frames"][0]["prompts"]["negative"], "blurry")
        self.assertEqual(after["frames"][1]["prompts"]["positive"], "char_a, 1girl, jumping")

    def test_requirement_prompts_explain_character_blocks(self):
        for kind in ("tools", "standalone"):
            text = self.service.prompt(self.contract_id, kind)["text"]
            self.assertIn("## 多角色", text)
            self.assertIn("```positive c1", text)
            self.assertIn("characters: c1, c3, c2", text)


class ContractCliAndRouteTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.design = make_design_root(base)
        self.config = base / "config.yaml"
        self.config.write_text(
            yaml.safe_dump(
                {
                    "legacy": {"tags_machine_root": str(base), "design_root": str(self.design)},
                    "runtime": {"output_dir": str(base / "outputs"), "cache_dir": str(base / "cache")},
                }
            ),
            encoding="utf-8",
        )
        self.client = TestClient(create_app_for(self.config, base))

    def tearDown(self):
        self.client.app.state.output_history.close()
        self.temp.cleanup()

    def test_frame_stage_round_trip_preserves_prompts_and_image_identity(self):
        created = self.client.post("/api/contracts", json={
            "action_group": "stn_20260101_0001", "characters": ["series/char_a"],
        }).json()
        url = f"/api/contracts/{created['id']}"
        original = self.client.post(f"{url}/import", json={"text": CONTRACT}).json()
        endpoint = f"{url}/frames/f01"
        detail = original
        for label in ("第二幕 · 重逢", "03", ""):
            response = self.client.put(endpoint, json={"prompts": {}, "stage": label, "hash": detail["file"]["hash"]})
            self.assertEqual(response.status_code, 200, response.text)
            detail = response.json()
            frame = detail["frames"][0]
            self.assertEqual(frame["stage"], label or None)
            self.assertEqual(frame["meta"].get("stage"), label or None)
            preview = self.client.get(f"{url}/preview").json()["frames"][0]
            self.assertEqual(preview.get("stage"), label or None)
            for key in ("notes", "submit", "prompts", "prompt_hash"):
                self.assertEqual(frame[key], original["frames"][0][key])
            self.assertEqual(detail["frames"][1], original["frames"][1])
        self.assertEqual(detail["file"]["hash"], original["file"]["hash"])
        invalid = self.client.put(endpoint, json={"prompts": {}, "stage": "A\nlocked: true", "hash": detail["file"]["hash"]})
        self.assertEqual(invalid.status_code, 400)

    def test_edit_requirements_preserves_plan_and_frames_and_checks_hash(self):
        created = self.client.post(
            "/api/contracts",
            json={"action_group": "stn_20260101_0001", "characters": ["series/char_a"], "requirements": "旧要求\n第二行"},
        ).json()
        url = f"/api/contracts/{created['id']}"
        body = "### 全局要求\n已有计划\n\n## f01 a\nsource: #1\n\n```positive\n1girl\n```\n"
        original = self.client.post(f"{url}/import", json={"text": body}).json()
        requirements = "新要求：保持连续 🎬\n---\n# 保留这行"
        response = self.client.put(
            f"{url}/requirements", json={"requirements": requirements, "hash": original["file"]["hash"]},
        )
        self.assertEqual(response.status_code, 200, response.text)
        saved = response.json()
        self.assertEqual(saved["request"], {**original["request"], "requirements": requirements})
        self.assertEqual(saved["preamble"], original["preamble"])
        self.assertEqual(saved["frames"], original["frames"])
        stale = self.client.put(
            f"{url}/requirements", json={"requirements": "", "hash": original["file"]["hash"]},
        )
        self.assertEqual(stale.status_code, 409)
        cleared = self.client.put(
            f"{url}/requirements", json={"requirements": "", "hash": saved["file"]["hash"]},
        )
        self.assertEqual(cleared.json()["request"]["requirements"], "")

    def test_multi_group_web_and_cli(self):
        refs = ["stn_20260101_0001", "st_demo"]
        response = self.client.post("/api/contracts", json={"action_groups": refs, "characters": ["series/char_a"]})
        self.assertEqual(response.status_code, 200, response.text)
        detail = response.json()
        self.assertEqual([row["ref"] for row in detail["request"]["nodes"]["action_groups"]], refs)
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["contract", "create", "--character", "series/char_a", "--action-group", refs[1],
                         "--action-group", refs[0], "--config", str(self.config)])
        self.assertEqual(code, 0, out.getvalue())
        clone = self.client.get("/api/contracts/" + json.loads(out.getvalue())["id"]).json()
        self.assertEqual(clone["summary"]["nodes"]["action_groups"], refs[::-1])

    def test_routes_and_cli_round_trip(self):
        formats = self.client.get("/api/formats").json()["formats"]
        self.assertIn("nai-v4.5", [item["id"] for item in formats])
        groups = self.client.get("/api/contracts/action-groups").json()["groups"]
        self.assertEqual(len(groups), 2)
        created = self.client.post(
            "/api/contracts",
            json={"action_group": "stn_20260101_0001", "characters": ["series/char_a"], "requirements": "r"},
        )
        self.assertEqual(created.status_code, 200, created.text)
        contract_id = created.json()["id"]
        listing = self.client.get("/api/contracts", params={"node": str(self.design / "角色" / "series" / "char_a")}).json()
        self.assertEqual([item["id"] for item in listing["contracts"]], [contract_id])
        index = self.client.get("/api/contracts/index", params={"since": 0}).json()
        self.assertEqual(index["changed"][0]["status"], "pending")
        prompt = self.client.get(f"/api/contracts/{contract_id}/prompt", params={"kind": "standalone"})
        self.assertEqual(prompt.status_code, 200)
        imported = self.client.post(
            f"/api/contracts/{contract_id}/import",
            json={"text": "## f01 a\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl, solo, standing\n```\n\n## f02 b\nsource: #2\n\n```positive\n1girl, sitting\n```\n"},
        ).json()
        self.assertEqual(imported["issue_counts"]["error"], 0, imported["issues"])
        conflict = self.client.put(
            f"/api/contracts/{contract_id}/frames/f01",
            json={"prompts": {"positive": "x"}, "hash": "sha256:stale"},
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(self.client.get("/api/contracts/missing").status_code, 404)

        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["contract", "check", contract_id, "--config", str(self.config)])
        self.assertEqual(code, 0, out.getvalue())
        self.assertTrue(json.loads(out.getvalue())["ok"])
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["contract", "context", contract_id, "--member", "2", "--config", str(self.config)])
        self.assertEqual(code, 0)
        context = json.loads(out.getvalue())
        self.assertEqual([m["index"] for m in context["action_group"]["members"]], [2])

        # 无主动作组创建（API & CLI）+ 跨组 action-group 分段读取 + clone --no-action-group
        api_free = self.client.post(
            "/api/contracts",
            json={"action_group": None, "characters": ["series/char_a"], "requirements": "自由编排"},
        )
        self.assertEqual(api_free.status_code, 200, api_free.text)
        self.assertIsNone(api_free.json()["request"]["nodes"]["action_group"])

        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["contract", "create", "--character", "series/char_a", "--slug", "solo_arc", "--config", str(self.config)])
        self.assertEqual(code, 0, out.getvalue())
        created_cli = json.loads(out.getvalue())
        self.assertTrue(created_cli["id"].endswith("_solo_arc"))

        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["contract", "action-group", "st_demo", "--summary", "--config", str(self.config)])
        self.assertEqual(code, 0, out.getvalue())
        group_summary = json.loads(out.getvalue())
        self.assertEqual(group_summary["ref"], "st_demo")
        self.assertEqual(len(group_summary["members"]), 2)
        self.assertNotIn("positive", group_summary["members"][0])

        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["contract", "action-group", "st_demo", "--members", "2", "--config", str(self.config)])
        self.assertEqual(code, 0, out.getvalue())
        group_member = json.loads(out.getvalue())
        self.assertEqual([m["index"] for m in group_member["members"]], [2])
        self.assertIn("positive", group_member["members"][0])

        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["contract", "clone", contract_id, "--no-action-group", "--slug", "unlinked", "--config", str(self.config)])
        self.assertEqual(code, 0, out.getvalue())
        cloned_cli = json.loads(out.getvalue())
        self.assertTrue(cloned_cli["id"].endswith("_unlinked"))

    def test_prompt_pitfalls_warns_without_errors(self):
        created = self.client.post(
            "/api/contracts",
            json={"action_group": None, "characters": ["series/char_a"], "slug": "pitfalls"},
        )
        self.assertEqual(created.status_code, 200, created.text)
        cid = created.json()["id"]
        body = (
            "## f01 负权与词根对冲\n"
            "source: custom\n"
            "characters: c1\n\n"
            "```positive\n"
            "char_a, 1girl, solo, soul_gem, after_sex, imminent_penetration, knees_up, wide_shot, face_focus\n"
            "```\n\n"
            "```negative\n"
            "-2::text::, wedding ring, sex, penetration, tears\n"
            "```\n\n"
            "## f02 裁切与共享词误封\n"
            "source: custom\n"
            "characters: c1, c2\n\n"
            "```positive\n"
            "1girl, 1boy, pov, from_above, reaching_in_from_bottom_edge, penis, cowboy_shot, checkerboard_floor\n"
            "```\n\n"
            "```positive c1\n"
            "girl, char_a, nude, discarded_clothes\n"
            "```\n\n"
            "```negative c1\n"
            "penis\n"
            "```\n\n"
            "```positive c2\n"
            "boy, headless_male, prone_bone\n"
            "```\n\n"
            "## f03 单女局部特写误带男主\n"
            "source: custom\n"
            "characters: c1\n\n"
            "```positive\n"
            "char_a, 1girl, 1boy, pussy_focus, on_bed, close_up, checkerboard_floor\n"
            "```\n"
        )
        checked = self.client.post(f"/api/contracts/{cid}/import", json={"text": body}).json()
        self.assertEqual(checked["issue_counts"]["error"], 0, checked["issues"])
        pitfalls = [i for i in checked["issues"] if i["validator"] == "prompt_pitfalls"]
        self.assertTrue(pitfalls)
        self.assertTrue(all(i["severity"] == "warn" for i in pitfalls), pitfalls)
        messages = "\n".join(i["message"] for i in pitfalls)
        for keyword in (
            "双重否定",
            "soul_gem",
            "after_sex",
            "penetration",
            "knees_up",
            "远景词",
            "tears/crying",
            "共享词「penis」",
            "discarded_clothes",
            "近景裁切",
            "headless_male",
            "from_bottom_edge",
            "pussy_focus",
            "贴床近景",
        ):
            self.assertIn(keyword, messages)


def create_app_for(config: Path, base: Path):
    from tags_machine_core.web.app import create_app

    return create_app(config_path=config, style_lab_dir=base / "stylelab")


class ContractTraceTest(unittest.TestCase):
    def test_agent_compose_carries_contract_trace_into_render_meta(self):
        from tags_machine_core.execution import build_core_png_text
        from tags_machine_core.services import GenerationJsonApi

        api = GenerationJsonApi()
        plan = api.resolve_compose_render_plan(
            {
                "compose": {
                    "composer": "agent",
                    "nodes": [{"role": "character", "ref": "c", "node": {"id": "c", "kind": "character"}}],
                    "agent_result": {"positive": "1girl", "negative": ""},
                    "contract": {"id": "demo", "frame_id": "f01", "prompt_hash": "h", "artist": "a"},
                },
                "render": {"backend": "novelai", "width": 832, "height": 1216},
            }
        )
        self.assertEqual(plan["status"], "ready")
        meta = plan["render_request"]["meta"]
        self.assertEqual(meta["contract"], {"id": "demo", "frame_id": "f01", "prompt_hash": "h", "artist": "a"})
        from tags_machine_core.contracts import RenderRequest

        png = build_core_png_text(RenderRequest.model_validate(plan["render_request"]))
        self.assertEqual(json.loads(png["tags_machine_core"])["contract"]["frame_id"], "f01")


if __name__ == "__main__":
    unittest.main()
