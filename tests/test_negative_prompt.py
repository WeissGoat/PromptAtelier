import unittest

from tags_machine_core.clients.novelai import NovelAIClient
from tags_machine_core.composers import ScriptComposer
from tags_machine_core.renderers import NovelAIRenderAdapter
from tags_machine_core.renderers.negative_prompt import filter_negative, positive_tag_keys


class NegativePromptTest(unittest.TestCase):
    def test_matches_whole_tags_without_rewriting_remaining_tokens(self):
        keys = positive_tag_keys(r"{{Blue   Hair}}, [smile], (portrait:1.2), name_\(series\)")
        negative = "blue-hair，1.3::SMILE::, blue_hair, [[portrait]], name (series), hair,\nno smile|:3, [Bad Hands],"
        expected = "hair,\nno smile|:3, [Bad Hands],"
        self.assertEqual(filter_negative(negative, keys), expected)
        self.assertEqual(filter_negative(expected, keys), expected)
        self.assertEqual(filter_negative("16:9, year:2023", positive_tag_keys("16, year")), "16:9, year:2023")

    def test_preserves_partial_groups_and_drops_empty_groups(self):
        keys = positive_tag_keys("1.3::a, [b]::, {{c, d}}")
        for source, expected in [
            ("1.25::a, x, b::, {c, d}, y", "1.25::x::, y"),
            ("-1::a, {b, x}, [c], ::, (d, y:0.8)", "-1::{x}, ::, (y:0.8)"),
            ("1.2::a, 0.8::x, b::, c::", "1.2::0.8::x::::"),
            ("(a:1.1, x:1.2, b:0.9)", "(x:1.2)"),
            ("{a, b}, c, (d:1.1),", ""),
            ("1.2::a,:: -2::b, x,::", "-2::x,::"),
        ]:
            with self.subTest(source=source):
                self.assertEqual(filter_negative(source, keys), expected)
                self.assertEqual(filter_negative(expected, keys), expected)
        self.assertEqual(positive_tag_keys("1.2::0.8::x::::"), {"x"})

    def test_preserves_choices_and_non_conflicting_text_exactly(self):
        keys = positive_tag_keys("||sky|tree||, 1.2::x,:: -2::y, z,::")
        original = "  tree, sky, ||x,y|z||, (text:1.2), [broken,  :3,\n"
        self.assertEqual(filter_negative(original, keys), original)
        self.assertEqual(filter_negative("x, y, z, ||x,y|z||", keys), "||x,y|z||")

    def test_artist_and_character_scopes_and_wire_payload(self):
        bundle = ScriptComposer().compose_full_prompt(
            prompt="sunlight", negative="red_hair, blue hair, {line art}, blur"
        )
        captions = [
            {"positive": "girl, 1.2::red hair::", "negative": "[red hair], blue hair, sunlight"},
            {"positive": "girl, blue hair", "negative": "red hair, (blue hair:1.2), line_art"},
        ]
        for model in ("nai-diffusion-4-5-full", "nai-diffusion-5-full"):
            with self.subTest(model=model):
                request = NovelAIRenderAdapter().build_request(
                    bundle, model=model, seed=1,
                    artist={"renderers": {"novelai": {
                        "prompt_suffix": ["{Line Art}"], "after_negative_prompt": ["sunlight"],
                    }}},
                    params={"character_prompts": {"mode": "explicit", "captions": captions}},
                )
                self.assertEqual(request.prompt, "sunlight, {Line Art}")
                self.assertEqual(request.negative_prompt, "blur")
                payload = NovelAIClient(access_token="test").build_payload(request)
                for params in (request.params, payload["parameters"]):
                    self.assertEqual(params["negative_prompt"], "blur")
                    self.assertEqual(params["uc"], "blur")
                    negative = params["v4_negative_prompt"]["caption"]
                    self.assertEqual(negative["base_caption"], "blur")
                    self.assertEqual(
                        [c["char_caption"] for c in negative["char_captions"]],
                        ["blue hair", "red hair"],
                    )
                self.assertEqual(
                    [c["uc"] for c in request.params["characterPrompts"]], ["blue hair", "red hair"]
                )
        self.assertEqual(bundle.prompt.negative, "red_hair, blue hair, {line art}, blur")
        self.assertEqual(captions[0]["negative"], "[red hair], blue hair, sunlight")

    def test_empty_negative_cannot_fall_back_to_stale_uc(self):
        bundle = ScriptComposer().compose_full_prompt(prompt="sunlight", negative="[sunlight]")
        adapter = NovelAIRenderAdapter()
        request = adapter.build_request(bundle, params={"uc": "sunlight"})
        self.assertEqual(request.negative_prompt, "")
        params = NovelAIClient(access_token="test").build_payload(request)["parameters"]
        self.assertEqual(params["uc"], "")
        self.assertEqual(params["v4_negative_prompt"]["caption"]["base_caption"], "")
        replay = adapter.build_request(bundle, params={"prompt_mode": "legacy-final"})
        self.assertEqual(replay.negative_prompt, "[sunlight]")

    def test_uc_only_input_is_filtered_like_an_explicit_negative(self):
        bundle = ScriptComposer().compose_full_prompt(prompt="sunlight")
        request = NovelAIRenderAdapter().build_request(bundle, params={"uc": "sunlight, [blur]"})
        self.assertEqual(request.negative_prompt, "[blur]")
        self.assertEqual(request.params["uc"], "[blur]")
