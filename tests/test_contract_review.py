"""契约 CLI 的分段读取、新建 / 复制、新校验器（identity_anchor、frame_novelty）和出图复核。"""

from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import yaml
from PIL import Image

from tags_machine_core.cli import main
from tags_machine_core.compose_contracts import ContractService
from tags_machine_core.compose_contracts.review import results_report, review_contract, short_error
from tags_machine_core.compose_contracts.selection import select_frames, select_frames_with_context, select_indexes
from tags_machine_core.execution import write_png_text_chunks
from tests.test_compose_contracts import make_design_root


def _frames(*ids: str) -> list[dict]:
    return [{"id": frame_id} for frame_id in ids]


class SelectionTest(unittest.TestCase):
    def test_index_ranges(self):
        self.assertEqual(select_indexes("1-3,5", 10), {1, 2, 3, 5})
        self.assertEqual(select_indexes("8-", 10), {8, 9, 10})
        self.assertEqual(select_indexes("3-1，20", 5), {1, 2, 3})
        self.assertEqual(select_indexes(None, 3), {1, 2, 3})
        with self.assertRaises(ValueError):
            select_indexes("a-b", 3)

    def test_frame_ranges_follow_contract_order(self):
        frames = _frames("f01", "f02", "f02b", "f03", "f04")
        self.assertEqual([f["id"] for f in select_frames(frames, "f02-f03")], ["f02", "f02b", "f03"])
        self.assertEqual([f["id"] for f in select_frames(frames, "f04,f01")], ["f01", "f04"])
        self.assertEqual([f["id"] for f in select_frames(frames, "f03-")], ["f03", "f04"])
        with self.assertRaisesRegex(ValueError, "f09"):
            select_frames(frames, "f01-f09")

    def test_select_frames_with_context(self):
        frames = _frames("f01", "f02", "f02b", "f03", "f04")
        all_f, targets, ctx = select_frames_with_context(frames, None, context=1)
        self.assertEqual([f["id"] for f in all_f], ["f01", "f02", "f02b", "f03", "f04"])
        self.assertEqual(targets, ["f01", "f02", "f02b", "f03", "f04"])
        self.assertEqual(ctx, [])

        inc, targets, ctx = select_frames_with_context(frames, "f02b", context=1)
        self.assertEqual([f["id"] for f in inc], ["f02", "f02b", "f03"])
        self.assertEqual(targets, ["f02b"])
        self.assertEqual(ctx, ["f02", "f03"])

        inc, targets, ctx = select_frames_with_context(frames, "f01,f04", context=1)
        self.assertEqual([f["id"] for f in inc], ["f01", "f02", "f03", "f04"])
        self.assertEqual(targets, ["f01", "f04"])
        self.assertEqual(ctx, ["f02", "f03"])

        inc, targets, ctx = select_frames_with_context(frames, "f02", context=0)
        self.assertEqual([f["id"] for f in inc], ["f02"])
        self.assertEqual(targets, ["f02"])
        self.assertEqual(ctx, [])


class ContractToolingTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.design = make_design_root(base)
        self.output = base / "outputs"
        self.service = ContractService(root=self.design / "动作改2" / "contracts", design_root=self.design, output_dir=self.output)
        self.config = base / "config.yaml"
        self.config.write_text(
            yaml.safe_dump({
                "legacy": {"tags_machine_root": str(base), "design_root": str(self.design)},
                "runtime": {"output_dir": str(self.output), "cache_dir": str(base / "cache")},
            }),
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def _create(self, requirements: str = "夜晚教室", body: str | None = None) -> dict:
        detail = self.service.create({
            "action_group": "stn_20260101_0001",
            "characters": ["series/char_a"],
            "requirements": requirements,
            "options": {"keep_order": False},
        })
        if body is not None:
            detail = self.service.import_frames(detail["id"], body)
        return detail

    def _cli(self, *argv: str) -> tuple[int, dict]:
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([*argv, "--config", str(self.config)])
        return code, json.loads(out.getvalue()) if out.getvalue().strip() else {}

    # ---- 分段读取 ----

    def test_show_and_context_can_be_read_in_pieces(self):
        body = "".join(f"## f0{i} t{i}\nsource: #{1 + i % 2}\ncharacters: c1\n\n```positive\nchar_a, 1girl, pose{i}\n```\n\n" for i in range(1, 5))
        detail = self._create(body=body)
        shown = self.service.show(detail["id"], frames="f02-f03", summary=True)
        self.assertEqual(shown["frame_count"], 4)
        self.assertEqual([frame["id"] for frame in shown["frames"]], ["f02", "f03"])
        self.assertNotIn("prompts", shown["frames"][0])
        self.assertIn("tokens", shown["frames"][0])

        context = self.service.context(detail["id"], members="2-", summary=True)
        members = context["action_group"]["members"]
        self.assertEqual([m["index"] for m in members], [2])
        self.assertNotIn("positive", members[0])
        full = self.service.context(detail["id"], members="1")
        self.assertIn("positive", full["action_group"]["members"][0])
        with self.assertRaises(ValueError):
            self.service.context(detail["id"], members="9")

    # ---- 新建 / 复制 ----

    def test_cli_create_and_clone(self):
        code, created = self._cli(
            "contract", "create", "--action-group", "stn_20260101_0001", "--character", "series/char_a",
            "--requirements", "雨夜", "--no-keep-order", "--max-new-frames", "5",
        )
        self.assertEqual(code, 0, created)
        detail = self.service.detail(created["id"])
        self.assertEqual(detail["request"]["requirements"], "雨夜")
        self.assertEqual(detail["request"]["options"]["keep_order"], False)
        self.assertEqual(detail["request"]["options"]["max_new_frames"], 5)
        self.assertIn("contract prompt", created["next"])

        self.service.import_frames(created["id"], "## f01 a\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl\n```\n")
        code, cloned = self._cli("contract", "clone", created["id"], "--requirements", "雪夜")
        self.assertEqual(code, 0, cloned)
        copy = self.service.detail(cloned["id"])
        self.assertNotEqual(cloned["id"], created["id"])
        self.assertEqual(copy["request"]["requirements"], "雪夜")
        self.assertEqual(copy["request"]["options"]["max_new_frames"], 5)  # 没写的选项沿用
        self.assertEqual(copy["request"]["status"], "pending")
        self.assertEqual(copy["frames"], [])

        with_frames = self.service.clone(created["id"], with_frames=True)
        self.assertEqual([frame["id"] for frame in with_frames["frames"]], ["f01"])
        self.assertEqual(with_frames["request"]["requirements"], "雨夜")

    # ---- 校验器 ----

    def test_identity_anchor_flags_frames_without_character_tags(self):
        body = (
            "## f01 全身\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl, standing\n```\n\n"
            "## f02 特写\nsource: #2\ncharacters: c1\n\n```positive\n1girl, close-up, hand, sitting\n```\n\n"
            "## f03 发色\nsource: custom\ncharacters: c1\n\n```positive\nblack hair, 1girl, looking back\n```\n"
        )
        detail = self._create(body=body)
        flagged = [issue["frame_id"] for issue in detail["issues"] if issue["validator"] == "identity_anchor"]
        self.assertEqual(flagged, ["f02"])

    def test_frame_novelty_flags_near_duplicate_neighbours(self):
        def frame(frame_id: str, tags: str, source: str = "#1") -> str:
            return f"## {frame_id} x\nsource: {source}\ncharacters: c1\n\n```positive\nchar_a, 1girl, {tags}\n```\n\n"

        body = (
            frame("f01", "standing, from side, smile")
            + frame("f02", "standing, from side, smile, blush")    # 只多一个词
            + frame("f03", "sitting, from above, crying, tears")   # 真的变化
            + frame("f04", "sitting, from above, crying, tears")   # 完全相同
        )
        detail = self._create(body=body)
        novelty = {issue["frame_id"]: issue["message"] for issue in detail["issues"] if issue["validator"] == "frame_novelty"}
        self.assertEqual(sorted(novelty), ["f02", "f04"])
        self.assertIn("+blush", novelty["f02"])
        self.assertIn("完全相同", novelty["f04"])

    def test_prompts_keep_request_options_with_or_without_requirements(self):
        for requirements in ("保持戒备", ""):
            detail = self._create(requirements=requirements)
            for kind in ("tools", "standalone"):
                prompt = self.service.prompt(detail["id"], kind)["text"]
                self.assertIn("保持动作组顺序 否", prompt)
                self.assertIn(requirements or "无（按动作组原样逐帧拼接角色）", prompt)

    # ---- 出图结果与复核 ----

    def _image(self, run: str, frame: dict, contract_id: str, name: str, *, phash: str | None = None, size=(64, 96), uc: str = "") -> Path:
        path = self.output / "compares" / run / frame["id"] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", size, (120, 80, 60)).save(path)
        core = {"model": "nai-diffusion-4-5-full",
                "contract": {"id": contract_id, "frame_id": frame["id"], "prompt_hash": phash or frame["prompt_hash"], "artist": "style_a"}}
        comment = {"steps": 23, "scale": 5.0, "cfg_rescale": 0.0, "sampler": "k_euler_ancestral", "width": size[0], "height": size[1],
                   "seed": 7, "uc": uc}
        write_png_text_chunks(path, {"tags_machine_core": json.dumps(core), "Comment": json.dumps(comment)})
        return path

    def _job(self, job_id: str, run: str, contract_id: str, items: list[tuple[str, str, str | None]], status: str = "succeeded") -> None:
        jobs = self.output / ".web" / "jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        request = {"label": "x", "kind": "contract", "output_dir": str(self.output / "compares" / run), "items": [
            {"compose_request": {"compose": {"contract": {"id": contract_id, "frame_id": frame_id, "artist": "style_a"}}}}
            for frame_id, _, _ in items
        ]}
        result = {"items": [
            {"index": index, "status": item_status, "error": error, "finished_at": time.time() + 5}
            for index, (_, item_status, error) in enumerate(items)
        ]}
        (jobs / f"{job_id}.request.json").write_text(json.dumps(request), encoding="utf-8")
        (jobs / f"{job_id}.json").write_text(json.dumps({"id": job_id, "status": status, "result": result}), encoding="utf-8")

    def test_results_and_review_report_frame_status(self):
        body = (
            "## f01 a\nsource: #1\ncharacters: c1\nsize: portrait\n\n```positive\nchar_a, 1girl, standing, nsfw, blush\n```\n\n"
            "## f02 b\nsource: #2\ncharacters: c1\n\n```positive\nchar_a, 1girl, sitting\n```\n\n"
            "## f03 c\nsource: custom\ncharacters: c1\n\n```positive\nchar_a, 1girl, lying\n```\n\n"
            "## f04 d\nsource: custom\ncharacters: c1\n\n```positive\nchar_a, 1girl, kneeling\n```\n"
        )
        detail = self._create(body=body)
        cid = detail["id"]
        f01, f02, f03, f04 = detail["frames"]
        run = "contract_20260101_0001"
        self._image(run, f01, cid, "a.png", uc="nsfw, blush, lowres")
        self._image(run, f01, cid, "wide.png", size=(96, 64))
        self._image(run, f02, cid, "old.png", phash="sha256:old")
        self._job("job1", run, cid, [("f01", "succeeded", None), ("f03", "failed", "HTTP 403: <!DOCTYPE html><title>Just a moment...</title>")])
        self._job("job2", "contract_20260101_0002", cid, [("f04", "queued", None)], status="running")

        report = results_report(self.service, cid)
        status = {frame["id"]: frame["status"] for frame in report["frames"]}
        self.assertEqual(status, {"f01": "ok", "f02": "stale", "f03": "failed", "f04": "pending"})
        failed = next(frame for frame in report["frames"] if frame["id"] == "f03")
        self.assertIn("Cloudflare", failed["failure"]["error"])
        self.assertEqual(report["counts"]["failed"], 1)
        self.assertEqual(len(next(f for f in report["frames"] if f["id"] == "f01")["latest_round"]), 2)
        self.assertEqual(results_report(self.service, cid, current_only=True, frames="f02")["frames"][0]["status"], "stale")

        review = review_contract(self.service, cid, sheets=True)
        checks = {(warning["check"], warning["message"].split("：")[0]) for warning in review["audit"]["warnings"]}
        self.assertIn(("size", "画幅是 landscape，帧要求 portrait"), checks)
        self.assertTrue(any(w["check"] == "negative" and "nsfw" in w["message"] for w in review["audit"]["warnings"]))
        self.assertTrue(any(w["check"] == "negative" and "blush" in w["message"] for w in review["audit"]["warnings"]))
        self.assertTrue(review["audit"]["adult"])
        self.assertTrue(any("f03" in line for line in review["todo"]))
        self.assertTrue(review["frames"][0]["representative"].endswith(".png"))
        sheets = [Path(path) for path in review["sheets"]]
        self.assertEqual([path.name for path in sheets], ["overview_01.jpg", "frames_01.jpg"])
        self.assertTrue(all(path.is_file() for path in sheets))
        self.assertTrue((Path(review["out_dir"]) / "review.json").is_file())

        code, payload = self._cli("contract", "results", cid, "--frames", "f03")
        self.assertEqual(code, 0)
        self.assertEqual([frame["id"] for frame in payload["frames"]], ["f03"])

    def test_short_error_trims_html(self):
        self.assertEqual(short_error("ConnectError"), "ConnectError")
        self.assertIsNone(short_error(None))
        self.assertIn("HTML", short_error("HTTP 500: <html><body>" + "x" * 500))

    def test_cli_pack_review_prompt_and_report_increment(self):
        body = (
            "### 用户自定义要求\n> 夜晚教室\n\n### 阶段安排\n1. 进门到坐下\n\n"
            "## f01 进门\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl, standing\n```\n\n"
            "## f02 坐下\nsource: #2\ncharacters: c1\n\n```positive\nchar_a, 1girl, sitting\n```\n\n"
            "## f03 回头\nsource: custom\ncharacters: c1\n\n```positive\nchar_a, 1girl, looking back\n```\n"
        )
        detail = self._create(body=body)
        cid = detail["id"]

        reports_dir = self.output / ".contract_review" / cid / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        r1 = reports_dir / "prompt_r1.md"
        r1.write_text("# 第一轮审词报告\n", encoding="utf-8")

        code, packed = self._cli(
            "contract", "pack-review", cid, "--kind", "prompt", "--frames", "f02",
            "--context-frames", "1", "--prev-report", str(r1),
        )
        self.assertEqual(code, 0, packed)
        self.assertEqual(packed["kind"], "prompt")
        self.assertEqual(packed["target_frames"], ["f02"])
        self.assertEqual(packed["context_frames"], ["f01", "f03"])
        self.assertEqual(packed["included_frames"], ["f01", "f02", "f03"])
        self.assertTrue(packed["suggested_report_path"].endswith("prompt_r2.md"))
        self.assertIn(str(r1), packed["existing_reports"])

        md = Path(packed["pack_path"]).read_text(encoding="utf-8")
        self.assertIn("# 契约复核材料包（提示词复核）", md)
        self.assertIn("## 复核执行指令", md)
        self.assertIn("缺陷审计器", md)
        self.assertIn("零评价", md)
        self.assertIn("红线质检清单（词块视角）", md)
        self.assertNotIn("## 提示词修订与重出流程", md)
        self.assertNotIn("止损规则", md)
        self.assertNotIn("逐张候选", md)
        self.assertNotIn("红线质检清单（画面视角）", md)
        self.assertIn("夜晚教室", md)
        self.assertIn("1. 进门到坐下", md)
        self.assertIn("### f02 坐下 [本次复核目标]", md)
        self.assertIn("### f01 进门 [衔接上下文]", md)
        self.assertIn("### f03 回头 [衔接上下文]", md)
        self.assertIn("char_a, 1girl, sitting", md)
        self.assertIn("## 校验摘要（contract check）", md)
        self.assertIn("prompt_r2.md", md)

    def test_cli_pack_review_image_with_sheets(self):
        body = (
            "## f01 站立\nsource: #1\ncharacters: c1\nsize: portrait\n\n```positive\nchar_a, 1girl, standing\n```\n\n"
            "## f02 坐下\nsource: #2\ncharacters: c1\nsize: portrait\n\n```positive\nchar_a, 1girl, sitting\n```\n"
        )
        detail = self._create(body=body)
        cid = detail["id"]
        f01, f02 = detail["frames"]
        self._image("contract_20260101_0001", f01, cid, "a.png")
        self._image("contract_20260101_0001", f02, cid, "b.png")

        code, packed = self._cli(
            "contract", "pack-review", cid, "--kind", "image", "--sheets", "--frames", "f01",
        )
        self.assertEqual(code, 0, packed)
        self.assertEqual(packed["kind"], "image")
        self.assertEqual(packed["included_frames"], ["f01", "f02"])
        self.assertTrue(packed.get("sheets"))
        self.assertTrue(all(Path(p).is_file() for p in packed["sheets"]))
        self.assertTrue(packed["suggested_report_path"].endswith("image_r1.md"))

        md = Path(packed["pack_path"]).read_text(encoding="utf-8")
        self.assertIn("# 契约复核材料包（图片复核）", md)
        self.assertIn("## 复核执行指令", md)
        self.assertIn("缺陷审计器", md)
        self.assertIn("逐张候选", md)
        self.assertIn("红线质检清单（画面视角）", md)
        self.assertNotIn("## 提示词修订与重出流程", md)
        self.assertNotIn("止损规则", md)
        self.assertNotIn("红线质检清单（词块视角）", md)
        self.assertIn("## 出图总览与审计", md)
        self.assertIn("overview_01.jpg", md)
        self.assertIn("a.png", md)

    def test_show_frames_only_omits_contract_header(self):
        body = (
            "### 全局要求\n保持夜晚\n\n"
            "## f01 站立\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl, standing\n```\n\n"
            "## f02 坐下\nsource: #2\ncharacters: c1\n\n```positive\nchar_a, 1girl, sitting\n```\n"
        )
        detail = self._create(body=body)
        code, payload = self._cli("contract", "show", detail["id"], "--frames", "f02", "--frames-only")
        self.assertEqual(code, 0, payload)
        self.assertEqual(set(payload.keys()), {"id", "frame_count", "frames"})
        self.assertEqual(payload["frame_count"], 2)
        self.assertEqual([frame["id"] for frame in payload["frames"]], ["f02"])

    def test_cli_set_frame_updates_only_target_frame_and_supports_blocks_and_json(self):
        body = (
            "### 阶段安排\n1. 进门\n\n"
            "## f01 进门\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl, standing\n```\n\n"
            "f01 备注保留\n\n"
            "## f02 坐下\nsource: #2\ncharacters: c1\n\n```positive\nchar_a, 1girl, sitting\n```\n\n```negative\nglasses\n```\n\nf02 备注保留\n"
        )
        detail = self._create(body=body)
        cid = detail["id"]

        code, updated = self._cli(
            "contract", "set-frame", cid, "f02",
            "--positive", "char_a, 1girl, sitting, smile",
            "--block", "positive c1=girl, char_a, smile",
            "--negative", "hat",
        )
        self.assertEqual(code, 0, updated)
        self.assertEqual(updated["frame_id"], "f02")
        self.assertEqual(updated["frame"]["prompts"]["positive"], "char_a, 1girl, sitting, smile")
        self.assertEqual(updated["frame"]["prompts"]["positive c1"], "girl, char_a, smile")
        self.assertEqual(updated["frame"]["prompts"]["negative"], "hat")
        self.assertIn("token_usage", updated["frame"])
        self.assertIsInstance(updated["frame_issues"], list)

        # 不破坏计划区、备注与其他帧
        after = self.service.detail(cid)
        self.assertIn("1. 进门", after["preamble"])
        self.assertEqual(after["frames"][0]["prompts"]["positive"], "char_a, 1girl, standing")
        self.assertEqual(after["frames"][0]["notes"], "f01 备注保留")
        self.assertEqual(after["frames"][1]["notes"], "f02 备注保留")

        # 空字符串删除 negative 块
        code, cleared = self._cli("contract", "set-frame", cid, "f02", "--block", "negative=")
        self.assertEqual(code, 0, cleared)
        self.assertNotIn("negative", cleared["frame"]["prompts"])

        # JSON 文件写入多行内容
        json_file = Path(self.temp.name) / "frame_patch.json"
        json_file.write_text(json.dumps({"positive": "char_a, 1girl,\nlooking back", "positive c1": ""}), encoding="utf-8")
        code, from_json = self._cli("contract", "set-frame", cid, "f02", "--json-file", str(json_file))
        self.assertEqual(code, 0, from_json)
        self.assertEqual(from_json["frame"]["prompts"]["positive"], "char_a, 1girl,\nlooking back")
        self.assertNotIn("positive c1", from_json["frame"]["prompts"])

        # hash 冲突返回退出码 2 且不修改原文件
        before_text = Path(after["file"]["path"]).read_text(encoding="utf-8")
        code, _ = self._cli(
            "contract", "set-frame", cid, "f02", "--positive", "should_not_write", "--expected-hash", "sha256:wrong",
        )
        self.assertEqual(code, 2)
        self.assertEqual(Path(after["file"]["path"]).read_text(encoding="utf-8"), before_text)

    def test_reuse_manifest_same_contract_deduplicates_candidate_paths(self):
        body = "## f01 站立\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl, standing\n```\n"
        detail = self._create(body=body)
        cid = detail["id"]
        f01 = detail["frames"][0]
        img = self._image("contract_20260101_0001", f01, cid, "a.png")
        reuse_dir = self.output / "compares" / "contract_20260101_0002" / "f01"
        reuse_dir.mkdir(parents=True, exist_ok=True)
        (reuse_dir / "generation.reuse.json").write_text(
            json.dumps({
                "created_at": time.time(),
                "contract": {"id": cid, "frame_id": "f01", "prompt_hash": f01["prompt_hash"], "artist": "style_a"},
                "images": [{"path": str(img)}],
            }),
            encoding="utf-8",
        )
        reviewed = review_contract(self.service, cid)
        self.assertEqual(len(reviewed["frames"][0]["candidates"]), 1)
        self.assertEqual(reviewed["frames"][0]["images"], 1)

    def test_cli_pack_review_image_defaults_to_current_only_and_include_stale(self):
        body = "## f01 站立\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl, standing\n```\n"
        detail = self._create(body=body)
        cid = detail["id"]
        f01 = detail["frames"][0]
        cur = self._image("contract_20260101_0002", f01, cid, "cur.png")
        stale = self._image("contract_20260101_0001", f01, cid, "old.png", phash="sha256:old")

        code, packed = self._cli("contract", "pack-review", cid, "--kind", "image")
        self.assertEqual(code, 0, packed)
        md = Path(packed["pack_path"]).read_text(encoding="utf-8")
        self.assertIn(cur.name, md)
        self.assertNotIn(stale.name, md)
        self.assertIn("当前词版", md)

        code, packed_all = self._cli("contract", "pack-review", cid, "--kind", "image", "--include-stale")
        self.assertEqual(code, 0, packed_all)
        md_all = Path(packed_all["pack_path"]).read_text(encoding="utf-8")
        self.assertIn(cur.name, md_all)
        self.assertIn(stale.name, md_all)
        self.assertIn("旧词版", md_all)

    def test_cli_pack_review_image_explicit_images_and_job_json(self):
        body = (
            "## f01 进门\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl, standing\n```\n\n"
            "## f02 坐下\nsource: #2\ncharacters: c1\n\n```positive\nchar_a, 1girl, sitting\n```\n\n"
            "## f03 回头\nsource: custom\ncharacters: c1\n\n```positive\nchar_a, 1girl, looking back\n```\n"
        )
        detail = self._create(body=body)
        cid = detail["id"]
        f01, f02, f03 = detail["frames"]
        ctx1_rep = self._image("contract_20260101_0002", f01, cid, "f01_rep.png")
        ctx1_old = self._image("contract_20260101_0001", f01, cid, "f01_old.png", phash="sha256:old")
        target_a = self._image("contract_20260101_0002", f02, cid, "f02_pick_a.png")
        target_b = self._image("contract_20260101_0001", f02, cid, "f02_pick_b.png", phash="sha256:old")
        ignored_c = self._image("contract_20260101_0002", f02, cid, "f02_skip.png")
        ctx3_rep = self._image("contract_20260101_0002", f03, cid, "f03_rep.png")
        self.service.update_picks(cid, "f01", add=[str(ctx1_rep.resolve())])

        # 1) --image 自动推断目标帧 f02：f01 已采用所以带 1 张衔接代表图，f03 未采用所以不带图片，不带 f01_old 与 f02_skip
        code, packed = self._cli(
            "contract", "pack-review", cid, "--kind", "image", "--sheets",
            "--image", str(target_a), "--image", str(target_b),
        )
        self.assertEqual(code, 0, packed)
        self.assertTrue(packed["explicit_images"])
        self.assertEqual(packed["specified_image_count"], 2)
        self.assertEqual(packed["target_frames"], ["f02"])
        self.assertEqual(packed["context_frames"], ["f01", "f03"])
        self.assertTrue(all(Path(p).is_file() for p in packed["sheets"]))
        self.assertTrue(all("image_f02_sheets" in p for p in packed["sheets"]))

        md = Path(packed["pack_path"]).read_text(encoding="utf-8")
        self.assertIn(target_a.name, md)
        self.assertIn(target_b.name, md)
        self.assertIn(ctx1_rep.name, md)
        self.assertNotIn(ctx3_rep.name, md)
        self.assertIn("指定审片", md)
        self.assertIn("衔接代表图", md)
        self.assertNotIn(ignored_c.name, md)
        self.assertNotIn(ctx1_old.name, md)

        # 2) --images-file 支持 contract job 输出 JSON、{frame_id: [...]} 映射与纯文本行
        job_json = Path(self.temp.name) / "job.json"
        job_json.write_text(
            json.dumps({"id": "job_1", "status": "succeeded", "result": {"items": [{"images": [{"path": str(target_a)}]}]}}),
            encoding="utf-8",
        )
        code, from_job = self._cli("contract", "pack-review", cid, "--kind", "image", "--images-file", str(job_json))
        self.assertEqual(code, 0, from_job)
        self.assertEqual(from_job["target_frames"], ["f02"])
        self.assertEqual(from_job["specified_image_count"], 1)

        map_json = Path(self.temp.name) / "map.json"
        map_json.write_text(json.dumps({"f02": [str(target_b)]}), encoding="utf-8")
        code, from_map = self._cli("contract", "pack-review", cid, "--kind", "image", "--images-file", str(map_json))
        self.assertEqual(code, 0, from_map)
        self.assertEqual(from_map["target_frames"], ["f02"])

        txt_file = Path(self.temp.name) / "images.txt"
        txt_file.write_text(f"# comment\n{target_a}\n\n{target_b}\n", encoding="utf-8")
        code, from_txt = self._cli("contract", "pack-review", cid, "--kind", "image", "--images-file", str(txt_file))
        self.assertEqual(code, 0, from_txt)
        self.assertEqual(from_txt["specified_image_count"], 2)

    def test_cli_pack_review_image_segmented_sheets_do_not_overwrite(self):
        body = (
            "## f01 站立\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl, standing\n```\n\n"
            "## f02 坐下\nsource: #2\ncharacters: c1\n\n```positive\nchar_a, 1girl, sitting\n```\n"
        )
        detail = self._create(body=body)
        cid = detail["id"]
        f01, f02 = detail["frames"]
        self._image("contract_20260101_0001", f01, cid, "a.png")
        self._image("contract_20260101_0001", f02, cid, "b.png")

        code1, p1 = self._cli("contract", "pack-review", cid, "--kind", "image", "--sheets", "--frames", "f01")
        code2, p2 = self._cli("contract", "pack-review", cid, "--kind", "image", "--sheets", "--frames", "f02")
        self.assertEqual(code1, 0, p1)
        self.assertEqual(code2, 0, p2)
        self.assertNotEqual(set(p1["sheets"]), set(p2["sheets"]))
        self.assertTrue(all(Path(p).is_file() for p in p1["sheets"] + p2["sheets"]))

    def test_cli_pack_review_image_filters_to_latest_run_by_default(self):
        import os

        detail = self._create(
            body="## f01 站立\nsource: #1\ncharacters: c1\n\n```positive\nchar_a, 1girl, standing\n```\n"
        )
        cid = detail["id"]
        f01 = detail["frames"][0]
        old_img = self._image("contract_20260101_0001", f01, cid, "old_same_hash.png")
        new_img = self._image("contract_20260101_0002", f01, cid, "new_same_hash.png")
        os.utime(old_img, (1000, 1000))
        os.utime(new_img, (2000, 2000))

        # 默认只看最新 run（不把同 prompt_hash 的旧 run 混进来）
        code, packed = self._cli("contract", "pack-review", cid, "--kind", "image", "--frames", "f01")
        self.assertEqual(code, 0, packed)
        md = Path(packed["pack_path"]).read_text(encoding="utf-8")
        self.assertIn(new_img.name, md)
        self.assertNotIn(old_img.name, md)
        self.assertIn("latest_run", md)

        # --run 指定看旧 run
        code_run, packed_run = self._cli("contract", "pack-review", cid, "--kind", "image", "--frames", "f01", "--run", "contract_20260101_0001")
        self.assertEqual(code_run, 0, packed_run)
        md_run = Path(packed_run["pack_path"]).read_text(encoding="utf-8")
        self.assertIn(old_img.name, md_run)
        self.assertNotIn(new_img.name, md_run)

        # --all-rounds 合并同词版全部历史轮次
        code_all, packed_all = self._cli("contract", "pack-review", cid, "--kind", "image", "--frames", "f01", "--all-rounds")
        self.assertEqual(code_all, 0, packed_all)
        md_all = Path(packed_all["pack_path"]).read_text(encoding="utf-8")
        self.assertIn(old_img.name, md_all)
        self.assertIn(new_img.name, md_all)


if __name__ == "__main__":
    unittest.main()
