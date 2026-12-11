import unittest

from tags_machine_core.composers import ScriptComposer
from tags_machine_core.clients import NovelAIClient
from tags_machine_core.nodes.models import NodeDocument
from tags_machine_core.nodes.resolved import ResolvedNode, ResolvedNodeSet
from tags_machine_core.renderers import NovelAIRenderAdapter
from tags_machine_core.renderers.novelai import _extract_character_blocks


class NovelAICharacterPromptsTest(unittest.TestCase):
    def test_explicit_character_prompts_keep_base_and_add_male_caption(self):
        bundle = ScriptComposer().compose_full_prompt(prompt="1girl, 1boy, sitting, smooth shading")
        request = NovelAIRenderAdapter().build_request(
            bundle,
            seed=1,
            model="nai-diffusion-4-5-full",
            params={
                "character_prompts": {
                    "mode": "explicit",
                    "captions": [{"positive": "girl, silver hair", "negative": "bad hands"}, {"positive": "  "}],
                }
            },
        )
        caption = request.params["v4_prompt"]["caption"]
        self.assertEqual(caption["base_caption"], "1girl, 1boy, sitting, smooth shading")
        self.assertEqual(
            [item["char_caption"] for item in caption["char_captions"]], ["girl, silver hair", "boy, "]
        )
        self.assertEqual(
            [item["char_caption"] for item in request.params["v4_negative_prompt"]["caption"]["char_captions"]],
            ["bad hands", ""],
        )
        self.assertEqual(request.meta["character_prompts"], {"mode": "explicit", "count": 2, "male_caption_added": True})

    def test_explicit_character_prompts_merge_into_base_on_unsupported_model(self):
        bundle = ScriptComposer().compose_full_prompt(prompt="2girls, sitting")
        params = {
            "character_prompts": {
                "mode": "explicit",
                "unsupported": "merge",
                "captions": [{"positive": "girl, black hair", "negative": "glasses"}, {"positive": "girl, pink hair"}],
            }
        }
        request = NovelAIRenderAdapter().build_request(bundle, seed=1, model="nai-diffusion-3", params=params)
        self.assertEqual(request.prompt, "2girls, sitting, girl, black hair, girl, pink hair")
        self.assertEqual(request.params["negative_prompt"], "glasses")
        self.assertEqual(request.meta["character_prompts"], {"mode": "explicit", "status": "merged_unsupported_model"})
        # 没有 unsupported: merge（Style Lab 的用法）时保持原行为：不支持就不提交角色提示词。
        del params["character_prompts"]["unsupported"]
        request = NovelAIRenderAdapter().build_request(bundle, seed=1, model="nai-diffusion-3", params=params)
        self.assertEqual(request.prompt, "2girls, sitting")

    def test_explicit_character_prompts_without_male_caption(self):
        bundle = ScriptComposer().compose_full_prompt(prompt="1girl, 1boy")
        request = NovelAIRenderAdapter().build_request(
            bundle,
            seed=1,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "explicit", "captions": [{"positive": "girl"}], "add_male_caption": False}},
        )
        self.assertEqual(len(request.params["v4_prompt"]["caption"]["char_captions"]), 1)
        self.assertFalse(request.params["v4_prompt"]["use_coords"])

    def test_explicit_character_prompts_keep_positions(self):
        bundle = ScriptComposer().compose_full_prompt(prompt="1girl, 1boy")
        request = NovelAIRenderAdapter().build_request(
            bundle,
            seed=1,
            model="nai-diffusion-4-5-full",
            params={
                "character_prompts": {
                    "mode": "explicit",
                    "captions": [{"positive": "girl"}, {"positive": "boy", "negative": "face", "center": {"x": 0.3, "y": 0.7}}],
                    "use_coords": True,
                    "add_male_caption": False,
                }
            },
        )
        prompt = request.params["v4_prompt"]
        self.assertTrue(prompt["use_coords"])
        self.assertEqual([item["centers"] for item in prompt["caption"]["char_captions"]], [[{"x": 0.5, "y": 0.5}], [{"x": 0.3, "y": 0.7}]])
        self.assertEqual(
            [(item["prompt"], item["uc"], item["center"]) for item in request.params["characterPrompts"]],
            [("girl", "", {"x": 0.5, "y": 0.5}), ("boy", "face", {"x": 0.3, "y": 0.7})],
        )

    def test_v45_auto_character_prompts_move_character_tags_to_char_captions(self):
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"], "hair": ["black hair"]},
        )
        madoka = NodeDocument(
            kind="character",
            id="madoka",
            tags={"character": ["kaname madoka"], "hair": ["pink hair"]},
        )
        action = NodeDocument(
            kind="action",
            id="duo",
            tags={"action": ["2girls, standing side by side"]},
        )
        resolved = ResolvedNodeSet(
            [
                ResolvedNode(role="character", ref="homura", index=0, node=homura),
                ResolvedNode(role="character", ref="madoka", index=1, node=madoka),
                ResolvedNode(role="action", ref="duo", index=0, node=action),
            ]
        )
        bundle = ScriptComposer().compose_resolved_nodes(resolved)

        request = NovelAIRenderAdapter().build_request(
            bundle,
            seed=123,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )

        caption = request.params["v4_prompt"]["caption"]
        self.assertEqual(caption["base_caption"], "2girls, standing side by side")
        self.assertEqual(
            caption["char_captions"],
            [
                {
                    "char_caption": "girl, akemi homura",
                    "centers": [{"x": 0.5, "y": 0.5}],
                },
                {
                    "char_caption": "girl, kaname madoka",
                    "centers": [{"x": 0.5, "y": 0.5}],
                },
            ],
        )
        self.assertEqual(request.prompt, "2girls, standing side by side")
        self.assertEqual(request.meta["character_prompts"]["mode"], "auto")
        self.assertEqual(
            request.params["characterPrompts"],
            [
                {
                    "prompt": "girl, akemi homura",
                    "uc": "",
                    "center": {"x": 0.5, "y": 0.5},
                    "enabled": True,
                },
                {
                    "prompt": "girl, kaname madoka",
                    "uc": "",
                    "center": {"x": 0.5, "y": 0.5},
                    "enabled": True,
                },
            ],
        )
        negative_caption = request.params["v4_negative_prompt"]["caption"]
        self.assertEqual(
            negative_caption["char_captions"],
            [
                {"char_caption": "", "centers": [{"x": 0.5, "y": 0.5}]},
                {"char_caption": "", "centers": [{"x": 0.5, "y": 0.5}]},
            ],
        )

    def test_shared_character_tags_are_copied_to_each_matching_character_prompt(self):
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"], "clothes": ["white dress"]},
        )
        madoka = NodeDocument(
            kind="character",
            id="madoka",
            tags={"character": ["kaname madoka"], "clothes": ["white dress"]},
        )
        resolved = ResolvedNodeSet(
            [
                ResolvedNode(role="character", ref="homura", index=0, node=homura),
                ResolvedNode(role="character", ref="madoka", index=1, node=madoka),
            ]
        )
        bundle = ScriptComposer().compose_full_prompt(
            prompt="akemi homura, kaname madoka, 2girls, white dress, standing side by side",
        )

        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )

        caption = request.params["v4_prompt"]["caption"]
        char_captions = [item["char_caption"] for item in caption["char_captions"]]
        self.assertEqual(
            char_captions,
            [
                "girl, akemi homura, white dress",
                "girl, kaname madoka, white dress",
            ],
        )
        self.assertEqual(caption["base_caption"], "2girls, standing side by side")
        self.assertNotIn("white dress", caption["base_caption"])

    def test_script_composer_character_materials_prevent_duplicate_character_caption_tags(self):
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={
                "character": ["akemi_homura"],
                "role": ["magical_girl"],
                "upper_clothes": ["magical_girl", "purple_capelet"],
            },
        )
        action = NodeDocument(
            kind="action",
            id="action",
            tags={"action": ["1girl, standing"]},
        )
        resolved = ResolvedNodeSet(
            [
                ResolvedNode(role="character", ref="homura", index=0, node=homura),
                ResolvedNode(role="action", ref="action", index=0, node=action),
            ]
        )
        bundle = ScriptComposer().compose_resolved_nodes(resolved)

        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )

        caption = request.params["v4_prompt"]["caption"]
        self.assertEqual(
            caption["char_captions"][0]["char_caption"],
            "girl, akemi_homura, magical_girl",
        )
        self.assertNotIn("purple_capelet", caption["char_captions"][0]["char_caption"])
        self.assertEqual(caption["base_caption"], "1girl, standing")

    def test_male_prompt_adds_extra_boy_character_caption_by_default(self):
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"], "hair": ["black hair"]},
        )
        madoka = NodeDocument(
            kind="character",
            id="madoka",
            tags={"character": ["kaname madoka"], "hair": ["pink hair"]},
        )
        resolved = ResolvedNodeSet(
            [
                ResolvedNode(role="character", ref="homura", index=0, node=homura),
                ResolvedNode(role="character", ref="madoka", index=1, node=madoka),
            ]
        )
        bundle = ScriptComposer().compose_full_prompt(
            prompt=(
                "akemi homura, kaname madoka, black hair, pink hair, "
                "2girls, 1boy, threesome"
            ),
        )

        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )

        positive_caption = request.params["v4_prompt"]["caption"]
        negative_caption = request.params["v4_negative_prompt"]["caption"]
        self.assertEqual(
            [item["char_caption"] for item in positive_caption["char_captions"]],
            [
                "girl, akemi homura, black hair",
                "girl, kaname madoka, pink hair",
                "boy, ",
            ],
        )
        self.assertEqual(positive_caption["base_caption"], "2girls, 1boy, threesome")
        self.assertEqual(len(negative_caption["char_captions"]), 3)
        self.assertEqual(negative_caption["char_captions"][2]["char_caption"], "")
        self.assertEqual(
            request.params["characterPrompts"][2],
            {
                "prompt": "boy, ",
                "uc": "",
                "center": {"x": 0.5, "y": 0.5},
                "enabled": True,
            },
        )
        self.assertTrue(request.meta["character_prompts"]["male_caption_added"])

    def test_male_caption_is_in_novelai_payload_parameters(self):
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"]},
        )
        resolved = ResolvedNodeSet(
            [ResolvedNode(role="character", ref="homura", index=0, node=homura)]
        )
        bundle = ScriptComposer().compose_full_prompt(
            prompt="akemi homura, 1boy, group scene",
        )
        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )

        payload = NovelAIClient(access_token="token", retry=1).build_payload(request)
        parameters = payload["parameters"]

        self.assertEqual(
            parameters["v4_prompt"]["caption"]["char_captions"],
            [
                {
                    "char_caption": "girl, akemi homura",
                    "centers": [{"x": 0.5, "y": 0.5}],
                },
                {"char_caption": "boy, ", "centers": [{"x": 0.5, "y": 0.5}]},
            ],
        )
        self.assertEqual(
            parameters["v4_negative_prompt"]["caption"]["char_captions"],
            [
                {"char_caption": "", "centers": [{"x": 0.5, "y": 0.5}]},
                {"char_caption": "", "centers": [{"x": 0.5, "y": 0.5}]},
            ],
        )
        self.assertEqual(
            parameters["characterPrompts"],
            [
                {
                    "prompt": "girl, akemi homura",
                    "uc": "",
                    "center": {"x": 0.5, "y": 0.5},
                    "enabled": True,
                },
                {
                    "prompt": "boy, ",
                    "uc": "",
                    "center": {"x": 0.5, "y": 0.5},
                    "enabled": True,
                },
            ],
        )
        self.assertNotIn("_character_prompt_meta", parameters)

    def test_male_caption_can_be_disabled(self):
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"]},
        )
        resolved = ResolvedNodeSet(
            [ResolvedNode(role="character", ref="homura", index=0, node=homura)]
        )
        bundle = ScriptComposer().compose_full_prompt(
            prompt="akemi homura, 1boy, standing",
        )

        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto", "add_male_caption": False}},
            resolved_nodes=resolved,
        )

        caption = request.params["v4_prompt"]["caption"]
        self.assertEqual(
            [item["char_caption"] for item in caption["char_captions"]],
            ["girl, akemi homura"],
        )
        self.assertEqual(caption["base_caption"], "1boy, standing")
        self.assertFalse(request.meta["character_prompts"]["male_caption_added"])

    def test_penis_and_erection_do_not_add_male_caption_without_male_subject(self):
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"]},
        )
        resolved = ResolvedNodeSet(
            [ResolvedNode(role="character", ref="homura", index=0, node=homura)]
        )
        bundle = ScriptComposer().compose_full_prompt(
            prompt="akemi homura, penis, erection, interactive pose",
        )

        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )

        caption = request.params["v4_prompt"]["caption"]
        self.assertEqual(
            [item["char_caption"] for item in caption["char_captions"]],
            ["girl, akemi homura"],
        )
        self.assertEqual(caption["base_caption"], "penis, erection, interactive pose")
        self.assertFalse(request.meta["character_prompts"]["male_caption_added"])

    def test_existing_male_character_caption_is_not_duplicated(self):
        male = NodeDocument(
            kind="character",
            id="male_extra",
            tags={"character": ["boy"]},
        )
        resolved = ResolvedNodeSet(
            [ResolvedNode(role="character", ref="male_extra", index=0, node=male)]
        )
        bundle = ScriptComposer().compose_full_prompt(prompt="boy, 1boy, standing")

        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto", "default_caption_prefix": ""}},
            resolved_nodes=resolved,
        )

        caption = request.params["v4_prompt"]["caption"]
        self.assertEqual(
            [item["char_caption"] for item in caption["char_captions"]],
            ["boy"],
        )
        self.assertEqual(caption["base_caption"], "1boy, standing")
        self.assertFalse(request.meta["character_prompts"]["male_caption_added"])

    def test_character_prompts_stay_disabled_without_explicit_mode(self):
        character = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"]},
        )
        resolved = ResolvedNodeSet(
            [ResolvedNode(role="character", ref="homura", index=0, node=character)]
        )
        bundle = ScriptComposer().compose_resolved_nodes(resolved)

        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            resolved_nodes=resolved,
        )

        self.assertEqual(request.params["v4_prompt"]["caption"]["char_captions"], [])
        self.assertIn("akemi homura", request.prompt)

    def test_full_prompt_character_prompts_respect_action_scope(self):
        character = NodeDocument(
            kind="character",
            id="homura",
            tags={
                "character": ["akemi homura"],
                "hair": ["black hair"],
                "eyes": ["purple eyes"],
                "feet": ["bare soles"],
            },
        )
        action = NodeDocument(
            kind="action",
            id="foot_closeup",
            tags={"action": ["foot focus"]},
            character_scope="foot_detail",
        )
        resolved = ResolvedNodeSet(
            [
                ResolvedNode(role="character", ref="homura", index=0, node=character),
                ResolvedNode(role="action", ref="foot_closeup", index=0, node=action),
            ]
        )
        bundle = ScriptComposer().compose_full_prompt(
            prompt="akemi homura, bare soles, foot focus",
        )

        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )

        char_caption = request.params["v4_prompt"]["caption"]["char_captions"][0][
            "char_caption"
        ]
        self.assertIn("akemi homura", char_caption)
        self.assertIn("bare soles", char_caption)
        self.assertNotIn("black hair", char_caption)
        self.assertNotIn("purple eyes", char_caption)

    def test_character_prompts_apply_after_legacy_style_prompt_composition(self):
        character = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"], "feet": ["bare soles"]},
        )
        action = NodeDocument(
            kind="action",
            id="foot_closeup",
            tags={"action": ["foot focus"]},
            character_scope="foot_detail",
        )
        artist = NodeDocument(
            kind="artist",
            id="legacy_artist",
            renderers={
                "novelai": {
                    "legacy_compat": True,
                    "model": "nai-diffusion-4-5-full",
                    "prompt_suffix": ["artist style"],
                }
            },
        )
        resolved = ResolvedNodeSet(
            [
                ResolvedNode(role="character", ref="homura", index=0, node=character),
                ResolvedNode(role="action", ref="foot_closeup", index=0, node=action),
            ]
        )
        bundle = ScriptComposer().compose_full_prompt(
            prompt="akemi homura, bare soles, foot focus",
        )

        request = NovelAIRenderAdapter().build_request(
            bundle,
            artist=artist,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )

        caption = request.params["v4_prompt"]["caption"]
        self.assertEqual(
            caption["char_captions"][0]["char_caption"],
            "girl, akemi homura, bare soles",
        )
        self.assertNotIn("akemi homura", caption["base_caption"])
        self.assertIn("foot focus", caption["base_caption"])
        self.assertIn("artist style", caption["base_caption"])
        self.assertIn("very aesthetic", caption["base_caption"])

    def test_novelai_character_blocks_matching_and_fallback(self):
        """测试底层识别 ::character A/B:: 分块并追加至对应的 char_captions。"""
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"], "hair": ["black hair"]},
        )
        madoka = NodeDocument(
            kind="character",
            id="madoka",
            tags={"character": ["kaname madoka"], "hair": ["pink hair"]},
        )
        resolved = ResolvedNodeSet(
            [
                ResolvedNode(role="character", ref="homura", index=0, node=homura),
                ResolvedNode(role="character", ref="madoka", index=1, node=madoka),
            ]
        )

        # 包含 1个男角色块 + 3个女角色块（女角色块数量为 3，大于传入的 2 个 character 节点）
        prompt = (
            "akemi homura, kaname madoka, outdoors, autumn, "
            "::character A: boy, faceless male, grabbing ::, "
            "::character B: girl, smile, blush ::, "
            "::character C: girl, arched back, tears ::, "
            "::character D: girl, lying down, skirt lift ::"
        )
        bundle = ScriptComposer().compose_full_prompt(prompt=prompt)

        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )

        caption = request.params["v4_prompt"]["caption"]
        # base_caption 中应剥离所有的 ::character ... :: 定界符
        self.assertNotIn("::character", caption["base_caption"])
        self.assertIn("outdoors", caption["base_caption"])
        self.assertIn("autumn", caption["base_caption"])

        char_captions = caption["char_captions"]
        # 3 个女角色块 + 1 个男角色块 = 4 个 char_captions
        self.assertEqual(len(char_captions), 4)

        # 女角色块 1：匹配到 homura
        self.assertIn("girl, smile, blush", char_captions[0]["char_caption"])
        self.assertIn("akemi homura", char_captions[0]["char_caption"])
        self.assertIn("black hair", char_captions[0]["char_caption"])

        # 女角色块 2：匹配到 madoka
        self.assertIn("girl, arched back, tears", char_captions[1]["char_caption"])
        self.assertIn("kaname madoka", char_captions[1]["char_caption"])
        self.assertIn("pink hair", char_captions[1]["char_caption"])

        # 女角色块 3：超出角色数量保底，保留匿名动作，不注入前两个角色的特征
        self.assertEqual(char_captions[2]["char_caption"], "girl, lying down, skirt lift")

        # 男角色块：独立存在，不追加女角色特征
        self.assertEqual(char_captions[3]["char_caption"], "boy, faceless male, grabbing")

    def test_male_count_adds_matching_boy_character_captions(self):
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"]},
        )
        resolved = ResolvedNodeSet(
            [ResolvedNode(role="character", ref="homura", index=0, node=homura)]
        )
        bundle = ScriptComposer().compose_full_prompt(
            prompt="akemi homura, 2boys, threesome",
        )
        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )
        caption = request.params["v4_prompt"]["caption"]
        self.assertEqual(
            [item["char_caption"] for item in caption["char_captions"]],
            [
                "girl, akemi homura",
                "boy, ",
                "boy, ",
            ],
        )
        self.assertTrue(request.meta["character_prompts"]["male_caption_added"])

    def test_3boys_adds_three_boy_character_captions(self):
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"]},
        )
        resolved = ResolvedNodeSet(
            [ResolvedNode(role="character", ref="homura", index=0, node=homura)]
        )
        bundle = ScriptComposer().compose_full_prompt(
            prompt="akemi homura, 3boys, group scene",
        )
        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )
        caption = request.params["v4_prompt"]["caption"]
        self.assertEqual(
            [item["char_caption"] for item in caption["char_captions"]],
            [
                "girl, akemi homura",
                "boy, ",
                "boy, ",
                "boy, ",
            ],
        )

    def test_unspecified_boys_or_multiple_boys_adds_no_boy_captions(self):
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"]},
        )
        resolved = ResolvedNodeSet(
            [ResolvedNode(role="character", ref="homura", index=0, node=homura)]
        )
        for tag in ["multiple boys", "boys", "6+boys"]:
            bundle = ScriptComposer().compose_full_prompt(
                prompt=f"akemi homura, {tag}, standing",
            )
            request = NovelAIRenderAdapter().build_request(
                bundle,
                model="nai-diffusion-4-5-full",
                params={"character_prompts": {"mode": "auto"}},
                resolved_nodes=resolved,
            )
            caption = request.params["v4_prompt"]["caption"]
            self.assertEqual(
                [item["char_caption"] for item in caption["char_captions"]],
                ["girl, akemi homura"],
                f"Failed for tag {tag}",
            )
            self.assertFalse(
                request.meta["character_prompts"]["male_caption_added"],
                f"male_caption_added should be False for {tag}",
            )

    def test_male_count_is_capped_at_max_characters(self):
        homura = NodeDocument(
            kind="character",
            id="homura",
            tags={"character": ["akemi homura"]},
        )
        resolved = ResolvedNodeSet(
            [ResolvedNode(role="character", ref="homura", index=0, node=homura)]
        )
        bundle = ScriptComposer().compose_full_prompt(
            prompt="akemi homura, 10boys, crowd",
        )
        request = NovelAIRenderAdapter().build_request(
            bundle,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto", "max_characters": 4}},
            resolved_nodes=resolved,
        )
        caption = request.params["v4_prompt"]["caption"]
        # 1 girl + 3 boys = max 4
        self.assertEqual(len(caption["char_captions"]), 4)
        self.assertEqual(caption["char_captions"][0]["char_caption"], "girl, akemi homura")
        for i in range(1, 4):
            self.assertEqual(caption["char_captions"][i]["char_caption"], "boy, ")

    def test_legacy_quality_and_style_suffix_stay_in_base_caption(self):
        """画风后缀与质量词不能被塞进最后一个角色框。

        NAI 把最后一个角色块闭合 `::` 之后的文本并入该角色框，所以追加在整串末尾的
        质量词会变成最后一个角色的 caption（实测 Character 3 尾部出现
        `::,very aesthetic,masterpiece,no text`）。
        """
        homura = NodeDocument(
            kind="character", id="homura", tags={"character": ["akemi homura"]}
        )
        madoka = NodeDocument(
            kind="character", id="madoka", tags={"character": ["kaname madoka"]}
        )
        artist = NodeDocument(
            kind="artist",
            id="legacy_artist",
            renderers={
                "novelai": {
                    "legacy_compat": True,
                    "model": "nai-diffusion-4-5-full",
                    "prompt_prefix": ["official style"],
                    "prompt_suffix": ["artist style"],
                }
            },
        )
        resolved = ResolvedNodeSet(
            [
                ResolvedNode(role="character", ref="homura", index=0, node=homura),
                ResolvedNode(role="character", ref="madoka", index=1, node=madoka),
            ]
        )
        bundle = ScriptComposer().compose_full_prompt(
            prompt=(
                "2girls, on bed, "
                "::character A: girl, akemi homura, head tilted ::, "
                "::character B: girl, kaname madoka, looking up ::"
            )
        )

        request = NovelAIRenderAdapter().build_request(
            bundle,
            artist=artist,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )

        caption = request.params["v4_prompt"]["caption"]
        self.assertIn("official style", caption["base_caption"])
        self.assertIn("artist style", caption["base_caption"])
        self.assertIn("very aesthetic", caption["base_caption"])
        for item in caption["char_captions"]:
            self.assertNotIn("artist style", item["char_caption"])
            self.assertNotIn("very aesthetic", item["char_caption"])
            self.assertNotIn("no text", item["char_caption"])
        # legacy 通道走 `_join_legacy_prompt_parts`，逗号后不带空格；角色框只保留
        # 角色块自身内容，画风后缀与质量词一律留在 base_caption。
        self.assertEqual(
            [item["char_caption"] for item in caption["char_captions"]],
            ["girl,akemi homura,head tilted", "girl,kaname madoka,looking up"],
        )


class ExtractCharacterBlocksTest(unittest.TestCase):
    """`::character X: ... ::` 的边界解析。"""

    def test_weighted_tags_inside_block_are_not_truncated(self):
        base, blocks = _extract_character_blocks(
            "base, ::character A: boy,3::trembling,face in ass::,1.2::sweating,2::lying on back ::"
        )
        self.assertEqual(base, "base")
        self.assertEqual(
            [block["raw_content"] for block in blocks],
            ["boy,3::trembling,face in ass::,1.2::sweating,2::lying on back"],
        )

    def test_trailing_text_after_last_block_returns_to_base(self):
        base, blocks = _extract_character_blocks("base, ::character A: girl, smile ::, tail tags")
        self.assertEqual([block["raw_content"] for block in blocks], ["girl, smile"])
        self.assertIn("tail tags", base)
        self.assertNotIn("::", base)

    def test_appended_quality_tail_is_not_absorbed_by_last_block(self):
        base, blocks = _extract_character_blocks(
            "base, ::character A: girl, x ::, ::character B: girl, y ::,"
            "::,very aesthetic, masterpiece, no text,"
        )
        self.assertEqual(
            [block["raw_content"] for block in blocks], ["girl, x", "girl, y"]
        )
        self.assertIn("very aesthetic", base)

    def test_block_without_closing_delimiter_still_parses(self):
        base, blocks = _extract_character_blocks(
            "base, ::character A: girl, x ::character B: girl, y"
        )
        self.assertEqual(base, "base")
        self.assertEqual(
            [block["raw_content"] for block in blocks], ["girl, x", "girl, y"]
        )


class StyleCharacterBlocksTest(unittest.TestCase):
    """画风里的 ::character: ...:: / :: character:girl, ...:: 只追加到 girl 角色块，无 girl 角色块时退回 base_caption。"""

    def _artist(self, *, prefix=None, suffix=None, legacy_compat=True):
        return NodeDocument(
            kind="artist",
            id="style_char_artist",
            renderers={
                "novelai": {
                    "legacy_compat": legacy_compat,
                    "model": "nai-diffusion-4-5-full",
                    "prompt_prefix": prefix or [],
                    "prompt_suffix": suffix or [],
                    "flags": ["not_quailty_prompts"],
                }
            },
        )

    def test_appends_to_all_girl_blocks_only_in_auto_mode_and_supports_space_after_colons(self):
        homura = NodeDocument(kind="character", id="homura", tags={"character": ["akemi homura"]})
        madoka = NodeDocument(kind="character", id="madoka", tags={"character": ["kaname madoka"]})
        resolved = ResolvedNodeSet(
            [
                ResolvedNode(role="character", ref="homura", index=0, node=homura),
                ResolvedNode(role="character", ref="madoka", index=1, node=madoka),
            ]
        )
        artist = self._artist(
            suffix=["year 2024, :: character:girl, 1.2::cel shading::, crisp lineart ::"],
            legacy_compat=False,
        )
        # 动作块里同时包含 `:: characterA:`（冒号后带空格）
        bundle = ScriptComposer().compose_full_prompt(
            prompt=(
                "1boy, 2girls, "
                ":: characterA: boy, faceless male, hugging ::, "
                "::character B: girl, akemi homura, smile ::, "
                ":: characterC: girl, kaname madoka, blush ::"
            )
        )
        request = NovelAIRenderAdapter().build_request(
            bundle,
            artist=artist,
            model="nai-diffusion-4-5-full",
            params={"character_prompts": {"mode": "auto"}},
            resolved_nodes=resolved,
        )
        caption = request.params["v4_prompt"]["caption"]
        self.assertNotIn(":: character", caption["base_caption"])
        self.assertNotIn("::character", caption["base_caption"])
        self.assertNotIn("cel shading", caption["base_caption"])
        self.assertIn("year 2024", caption["base_caption"])
        self.assertEqual(
            [item["char_caption"] for item in caption["char_captions"]],
            [
                "girl, akemi homura, smile, 1.2::cel shading::, crisp lineart",
                "girl, kaname madoka, blush, 1.2::cel shading::, crisp lineart",
                "boy, faceless male, hugging",
            ],
        )

    def test_appends_to_girl_captions_only_in_explicit_mode(self):
        artist = self._artist(suffix=["::character: anime coloring, soft lighting::"])
        bundle = ScriptComposer().compose_full_prompt(prompt="1boy, 1girl")
        request = NovelAIRenderAdapter().build_request(
            bundle,
            artist=artist,
            model="nai-diffusion-4-5-full",
            params={
                "character_prompts": {
                    "mode": "explicit",
                    "captions": [
                        {"positive": "girl, akemi homura, smile", "negative": ""},
                        {"positive": "boy, tall, standing", "negative": ""},
                    ],
                    "add_male_caption": False,
                }
            },
        )
        caption = request.params["v4_prompt"]["caption"]
        self.assertNotIn("anime coloring", caption["base_caption"])
        self.assertEqual(
            [item["char_caption"] for item in caption["char_captions"]],
            [
                "girl, akemi homura, smile, anime coloring, soft lighting",
                "boy, tall, standing",
            ],
        )

    def test_falls_back_to_base_caption_when_no_girl_character_captions_exist(self):
        artist = NodeDocument(
            kind="artist",
            id="legacy_fallback",
            renderers={
                "novelai": {
                    "legacy_compat": True,
                    "model": "nai-diffusion-4-5-full",
                    "prompt_prefix": ["artist:foo"],
                    "prompt_suffix": ["smooth shading, :: character:girl, 1.2::cel shading::, crisp lineart ::"],
                }
            },
        )
        bundle = ScriptComposer().compose_full_prompt(prompt="1girl, solo")
        # 情况 1：未开启 character_prompts
        request_off = NovelAIRenderAdapter().build_request(
            bundle,
            artist=artist,
            model="nai-diffusion-4-5-full",
        )
        base_off = request_off.params["v4_prompt"]["caption"]["base_caption"]
        self.assertNotIn(":: character", base_off)
        self.assertIn("1.2::cel shading::", base_off)
        self.assertIn("crisp lineart", base_off)
        # 应插在质量词之前
        self.assertLess(base_off.index("crisp lineart"), base_off.index("very aesthetic"))

        # 情况 2：explicit 只有男角色块，没有 girl 角色块，也退回 base_caption
        request_boy_only = NovelAIRenderAdapter().build_request(
            bundle,
            artist=artist,
            model="nai-diffusion-4-5-full",
            params={
                "character_prompts": {
                    "mode": "explicit",
                    "captions": [{"positive": "boy, standing", "negative": ""}],
                    "add_male_caption": False,
                }
            },
        )
        cap_boy_only = request_boy_only.params["v4_prompt"]["caption"]
        self.assertIn("crisp lineart", cap_boy_only["base_caption"])
        self.assertEqual([c["char_caption"] for c in cap_boy_only["char_captions"]], ["boy, standing"])


if __name__ == "__main__":
    unittest.main()
