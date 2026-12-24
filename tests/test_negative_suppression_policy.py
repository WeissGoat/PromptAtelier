from pathlib import Path

import pytest

from tags_machine_core.batch import BatchPlanner, BatchSpec
from tags_machine_core.batch.executor import BatchExecutor
from tags_machine_core.clients.novelai import NovelAIClient
from tags_machine_core.composers import ScriptComposer
from tags_machine_core.config import AppConfig, LegacyConfig
from tags_machine_core.policies import PromptPolicyProvider
from tags_machine_core.services import GenerationService
from tags_machine_core.services.json_api import GenerationJsonApi


def _policy(*rules):
    return {"rules": {"negative_suppression": {"enabled": True, "options": {"rules": list(rules)}}}}


BLUR = {"id": "blur", "when_any": ["Motion Blur", "depth_of_field"], "remove": ["blur", "blurry"]}


@pytest.mark.parametrize(("positive", "expected"), [
    ("comic, speech bubble, motion_blur", "keep"),
    ("comic, speech bubble, depth_of_field", "keep"),
    ("comic, motion_blur", "blur, keep"),
    ("comic, speech bubble", "blur, keep"),
    ("comic, speech bubble, depth_of_field, sharp", "blur, keep"),
    ("comic, speech bubble, ||motion_blur|sharp||", "blur, keep"),
    ("comic, speech bubble, fake_motion_blur", "blur, keep"),
])
def test_combined_conditions(positive, expected):
    bundle = ScriptComposer().compose_full_prompt(positive, negative="blur, keep")
    request = GenerationService().build_render_request(
        bundle, prompt_policy=_policy({
            **BLUR, "when_all": ["comic", "speech_bubble"], "unless_any": ["sharp"],
        }),
    )
    assert request.negative_prompt == expected
    assert ("novelai_render_policy_trace" in request.meta) == (expected == "keep")


@pytest.mark.parametrize("model", ["nai-diffusion-4-5-full", "nai-diffusion-5-full"])
def test_artist_and_character_scope_syncs_all_payload_fields(model):
    bundle = ScriptComposer().compose_full_prompt("running", negative="1.3::BLUR, keep::, running")
    policy = _policy(
        {**BLUR, "when_all": ["sunlight"], "remove": ["blur", "blurry", "running"]},
        {"id": "other", "when_any": ["running"], "remove": ["blurry", "out of focus"]},
    )
    request = GenerationService().build_render_request(
        bundle, model=model, prompt_policy=policy,
        artist={"renderers": {"novelai": {
            "prompt_suffix": ["{Sunlight}"], "negative_prompt": ["[blurry]"],
            "after_negative_prompt": ["out_of_focus", "motion blur effect"],
        }}},
        params={"character_prompts": {"mode": "explicit", "captions": [
            {"positive": "girl, 1.2::Motion Blur::", "negative": "(blur:1.2), hair"},
            {"positive": "boy", "negative": "blur, ||blur|hair||"},
        ]}},
    )
    assert bundle.prompt.negative == "1.3::BLUR, keep::, running"
    assert request.negative_prompt == "1.3::keep::, motion blur effect"
    expected = ["hair", "blur, ||blur|hair||"]
    payload = NovelAIClient(access_token="test").build_payload(request)
    for params in (request.params, payload["parameters"]):
        caption = params["v4_negative_prompt"]["caption"]
        assert params["uc"] == params["negative_prompt"] == caption["base_caption"] == request.negative_prompt
        assert [c["char_caption"] for c in caption["char_captions"]] == expected
    assert [c["uc"] for c in request.params["characterPrompts"]] == expected
    trace = request.meta["novelai_render_policy_trace"]
    assert [(e["rule_id"], e["token"], e.get("character_index")) for e in trace] == [
        ("blur", "blur", 0), ("blur", "blur", None),
        ("blur", "blurry", None), ("other", "out_of_focus", None),
    ]


def test_project_default_template_override_and_replay():
    provider = PromptPolicyProvider(project_default_source=_policy(
        {"id": "speech", "when_all": ["comic", "speech_bubble"], "remove": ["text"]}
    ))
    service = GenerationService(policy_provider=provider)
    bundle = ScriptComposer().compose_full_prompt("comic, speech_bubble", negative="comic, text, blur")
    assert service.build_render_request(bundle).negative_prompt == "blur"
    override = _policy({"id": "other", "when_all": ["comic"], "remove": ["blur"]})
    assert service.build_render_request(bundle, prompt_policy=override).negative_prompt == "text"
    for kwargs in [
        {"policy_target": "agent"}, {"policy_target": "full_prompt"},
        {"prompt_policy": {"disabled_rules": ["negative_suppression"]}},
        {"prompt_policy": {"enabled": False}},
        {"prompt_policy": {"rules": {"negative_suppression": False}}},
    ]:
        request = service.build_render_request(bundle, **kwargs)
        assert request.negative_prompt == "text, blur"
        assert "novelai_render_policy_trace" not in request.meta
    replay = service.build_render_request(bundle, params={"prompt_mode": "legacy-final"})
    assert replay.negative_prompt == bundle.prompt.negative


@pytest.mark.parametrize(("prompt", "no_text", "multiple_views"), [
    ("portrait", True, True),
    ("comic, empty speech bubble", True, True),
    ("{speech bubble}", False, True),
    ("2koma, split screen", True, False),
    ("1.2::sound effects::, 2panels", False, False),
    ("portrait, ::character A: girl, speech bubble ::", False, True),
    ("no text, sound effects, 4koma", True, False),
])
@pytest.mark.parametrize("negative", ["", "lowres, logo", "lowres, logo, multiple views"])
def test_manga_rules_only_remove_existing_tags(prompt, no_text, multiple_views, negative):
    example = Path(__file__).resolve().parents[1] / "examples/prompt_policies/negative_suppression.yaml"
    provider = PromptPolicyProvider(project_default_source={"require": str(example)})
    service = GenerationService(policy_provider=provider)
    artist = {"novelai": {
        "artist_ref": "design/画风/first",
        "prompt_prefix": ["1.2::ink, no_text::"],
        "prompt_suffix": ["masterpiece, no text"],
        "negative_prompt": [negative],
    }}
    bundle = ScriptComposer().compose_full_prompt(prompt)
    for target, ref in (("script", "design/画风/first"), ("agent", "other")):
        artist["novelai"]["artist_ref"] = ref
        request = service.build_render_request(bundle, artist=artist, policy_target=target)
        assert ("no text" in request.prompt) == no_text
        assert ("no_text" in request.prompt) == no_text
        if not no_text:
            assert "1.2::ink::" in request.prompt
        expected = negative if multiple_views else negative.removesuffix(", multiple views")
        assert request.negative_prompt == request.params["uc"] == expected
        assert "masterpiece" in request.prompt
    assert artist["novelai"]["prompt_suffix"] == ["masterpiece, no text"]
    assert artist["novelai"]["prompt_prefix"] == ["1.2::ink, no_text::"]


def test_artist_positive_filters_all_sources_and_keeps_user_captions():
    service = GenerationService()
    artist = {"novelai": {
        "legacy_compat": True, "model": "nai-diffusion-4-5-full",
        "prompt_prefix": ["{No Text}, ink"],
        "prompt_suffix": ["line art, [no text]", "::character:girl, no text, sketch::"],
    }}
    policy = _policy({
        "id": "dialogue", "when_any": ["speech_bubble"],
        "remove_artist_positive": ["no text"],
    })
    bundle = ScriptComposer().compose_full_prompt("portrait, no text")
    params = {"character_prompts": {"mode": "explicit", "captions": [
        {"positive": "girl, speech bubble, no text"},
    ]}}
    request = service.build_render_request(
        bundle, prompt_policy=policy, artist=artist, params=params
    )
    caption = request.params["v4_prompt"]["caption"]
    assert request.prompt == caption["base_caption"]
    assert request.prompt == "ink,portrait,no text,line art,::,very aesthetic,masterpiece,"
    assert caption["char_captions"][0]["char_caption"] == "girl, speech bubble, no text, sketch"
    assert {entry["scope"] for entry in request.meta["novelai_render_policy_trace"]} == {
        "artist_prefix", "artist_suffix", "artist_quality", "artist_character",
    }
    replay = service.build_render_request(
        bundle, prompt_policy=policy, artist=artist, params={"prompt_mode": "legacy-final"}
    )
    assert replay.prompt == bundle.prompt.positive


def test_optional_artist_scope_and_disabled_quality():
    service = GenerationService()
    bundle = ScriptComposer().compose_full_prompt("text")
    policy = _policy({
        "id": "scoped", "artist_ref": "first",
        "when_any": ["text"], "remove_artist_positive": ["no_text"],
    })
    for ref in ("first", "other"):
        artist = {"novelai": {
            "artist_ref": "design/画风/" + ref, "legacy_compat": True,
            "flags": ["not_quality_prompts"], "prompt_prefix": ["no text"],
        }}
        request = service.build_render_request(bundle, prompt_policy=policy, artist=artist)
        assert ("no text" in request.prompt) == (ref == "other")
        assert "masterpiece" not in request.prompt


def test_batch_uses_relative_template_and_full_prompt_target(tmp_path):
    examples = Path(__file__).resolve().parents[1] / "examples"
    spec = BatchSpec.model_validate({
        "name": "negative-suppression",
        "defaults": {"composer": "full", "prompt_policy": {
            "require": "../prompt_policies/negative_suppression.yaml",
            "apply_to": {"full_prompt": True},
            **_policy(BLUR),
        }},
        "expand": {"mode": "manual"},
        "tasks": [{"id": "action", "prompt": "motion blur", "negative": "blurry, lowres"}],
    })
    task = BatchPlanner(base_dir=examples / "batches").plan(spec)[0]
    result = BatchExecutor().execute(
        task, mock=True, output_dir=tmp_path,
        config=AppConfig(legacy=LegacyConfig(tags_machine_root=tmp_path, design_root=tmp_path)),
    )
    assert result.prompt_bundle.prompt.negative == "blurry, lowres"
    assert result.render_request.negative_prompt == "lowres"
    assert result.generation_result.request_body["parameters"]["uc"] == "lowres"


def test_full_prompt_json_api_and_empty_uc_with_vibe(tmp_path):
    image = tmp_path / "ref.png"
    image.write_bytes(b"reference")
    policy = _policy(BLUR)
    policy.update(require="off", enabled=True, apply_to={"full_prompt": True})
    policy["rules"]["novelai_vibe"] = {"enabled": True, "options": {
        "source": {"type": "image", "path": str(image)},
        "strength": 0.2, "information_extracted": 1.0,
    }}
    result = GenerationJsonApi().compose_render_plan({
        "compose": {"prompt": "motion_blur", "prompt_policy": policy},
        "render": {"backend": "novelai", "params": {"uc": "blur"}},
    })
    request = result["render_request"]
    assert request["negative_prompt"] == request["params"]["uc"] == ""
    assert [e["rule"] for e in request["meta"]["novelai_render_policy_trace"]] == [
        "negative_suppression@v1", "novelai_vibe@v1",
    ]


@pytest.mark.parametrize("rules", [
    [BLUR, BLUR], [{**BLUR, "id": " "}], [{**BLUR, "when_any": []}],
    [{**BLUR, "remove": []}], [{**BLUR, "remove": [" "]}], [{**BLUR, "typo": True}],
])
def test_rejects_invalid_rules_during_config_resolution(rules):
    with pytest.raises(ValueError):
        PromptPolicyProvider().resolve(_policy(*rules))
