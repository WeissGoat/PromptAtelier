import copy
import json
import tempfile
import unittest
from pathlib import Path

from tags_machine_core.composers import ScriptComposer
from tags_machine_core.nodes.models import NodeDocument
from tags_machine_core.renderers import ComfyUIRenderAdapter, NovelAIRenderAdapter, SDRenderAdapter
from tags_machine_core.services import GenerationService


def _bundle():
    return ScriptComposer().compose_full_prompt(
        prompt="akemi homura, foot focus",
        negative="extra toes",
    )


def _artist_node() -> NodeDocument:
    return NodeDocument.model_validate(
        {
            "schema": "tags-machine-core.node/v1",
            "kind": "artist",
            "id": "cross_backend_artist",
            "tags": {
                "style": ["anime style"],
                "quality": ["{best quality}"],
            },
            "negative_prompt": ["lowres"],
            "renderers": {
                "novelai": {
                    "prompt_prefix": ["style prefix"],
                    "prompt_suffix": ["style suffix"],
                    "negative_prompt": ["bad anatomy"],
                    "params": {
                        "sampler": "k_euler_ancestral",
                        "noise_schedule": "karras",
                        "steps": 30,
                        "reference_image_multiple": ["abc"],
                        "reference_strength_multiple": [0.25],
                        "director_reference_images": ["director-abc"],
                    },
                },
                "comfyui": {
                    "workflow": "portrait_workflow",
                    "workflow_ui_json": {
                        "nodes": [{"id": 1, "type": "KSampler"}],
                        "links": [],
                    },
                    "workflow_json": {
                        "3": {"class_type": "KSampler", "inputs": {"steps": 34, "cfg": 7, "scheduler": "normal"}},
                        "17": {"class_type": "KSampler", "inputs": {"steps": 50, "cfg": 7, "scheduler": "normal"}},
                        "23": {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 1024}},
                        "153": {"class_type": "CLIPTextEncode", "inputs": {"text": "old negative"}},
                        "202": {"class_type": "CR Seed", "inputs": {"seed": 1}},
                        "218": {"class_type": "ImpactWildcardProcessor", "inputs": {"wildcard_text": "old positive"}},
                    },
                    "inputs": {
                        "positive_prompt": "218.inputs.wildcard_text",
                        "negative_prompt": "153.inputs.text",
                        "width": "23.inputs.width",
                        "height": "23.inputs.height",
                        "seed": "202.inputs.seed",
                    },
                    "optional_inputs": {
                        "steps": ["3.inputs.steps", "17.inputs.steps"],
                        "cfg": ["3.inputs.cfg", "17.inputs.cfg"],
                        "scheduler": ["3.inputs.scheduler", "17.inputs.scheduler"],
                    },
                    "output_nodes": ["212"],
                },
                "sd": {
                    "checkpoint": "anime_sd.safetensors",
                    "vae": "anime.vae.pt",
                    "loras": [{"name": "feet_detail", "weight": 0.8}],
                    "params": {"steps": 24, "cfg_scale": 7.5},
                },
            },
        }
    )


class MultiBackendRendererTest(unittest.TestCase):
    def test_negative_suppression_before_sd_and_comfyui_binding(self):
        bundle = ScriptComposer().compose_full_prompt(
            prompt="(motion blur:1.2)", negative="1.2::motion_blur, blur, keep::"
        )
        policy = {"rules": {"negative_suppression": {"enabled": True, "options": {
            "rules": [{"id": "action", "when_any": ["motion_blur"], "remove": ["blur"]}]
        }}}}
        service = GenerationService()
        for backend, expected in (("sd", "1.2::keep::"), ("comfyui", "(keep:1.2)")):
            with self.subTest(backend=backend):
                request = service.build_render_request(
                    bundle, backend=backend, artist=_artist_node(), prompt_policy=policy
                )
                self.assertEqual(request.negative_prompt, "1.2::keep::")
                self.assertEqual(request.params["negative_prompt"], expected)
                self.assertEqual(request.meta[f"{backend}_render_policy_trace"][0]["rule_id"], "action")
                if backend == "comfyui":
                    self.assertEqual(request.params["node_overrides"]["153.inputs.text"], expected)

    def test_negative_filter_runs_before_workflow_binding_and_weight_conversion(self):
        bundle = ScriptComposer().compose_full_prompt(
            prompt="Blue hair", negative="1.2::blue_hair, blur::"
        )
        sd = SDRenderAdapter().build_request(bundle)
        self.assertEqual(sd.negative_prompt, "1.2::blur::")
        self.assertEqual(sd.params["negative_prompt"], sd.negative_prompt)
        for fmt, expected in (("comfyui", "(blur:1.2)"), ("novelai", "1.2::blur::")):
            with self.subTest(fmt=fmt):
                request = ComfyUIRenderAdapter().build_request(
                    bundle, artist=_artist_node(), params={"prompt_format": fmt}
                )
                self.assertEqual(request.negative_prompt, "1.2::blur::")
                self.assertEqual(request.params["negative_prompt"], expected)
                self.assertEqual(request.params["node_overrides"]["153.inputs.text"], expected)
        self.assertEqual(bundle.prompt.negative, "1.2::blue_hair, blur::")

    def test_novelai_adapter_accepts_structured_artist_node(self):
        request = NovelAIRenderAdapter().build_request(
            _bundle(),
            seed=321,
            artist=_artist_node(),
        )

        self.assertEqual(request.backend, "novelai")
        self.assertEqual(request.params["steps"], 30)
        self.assertEqual(request.params["reference_image_multiple"], ["abc"])
        self.assertEqual(request.params["reference_strength_multiple"], [0.25])
        self.assertEqual(request.params["director_reference_images"], ["director-abc"])
        self.assertIn("style prefix", request.prompt)
        self.assertIn("akemi homura, foot focus", request.prompt)
        self.assertIn("anime style", request.prompt)
        self.assertIn("{best quality}", request.prompt)
        self.assertIn("style suffix", request.prompt)
        self.assertIn("extra toes", request.negative_prompt)
        self.assertIn("lowres", request.negative_prompt)
        self.assertIn("bad anatomy", request.negative_prompt)

    def test_comfyui_adapter_builds_dry_run_render_request(self):
        request = ComfyUIRenderAdapter().build_request(
            _bundle(),
            seed=123,
            width=832,
            height=1216,
            artist=_artist_node(),
            params={"scheduler": "karras"},
        )

        self.assertEqual(request.backend, "comfyui")
        self.assertIsNone(request.model)
        self.assertEqual(request.seed, 123)
        self.assertEqual(request.params["workflow"], "portrait_workflow")
        self.assertEqual(request.params["workflow_hash"][:7], "sha256:")
        self.assertEqual(request.params["extra_pnginfo"]["workflow"]["nodes"][0]["type"], "KSampler")
        self.assertEqual(request.params["scheduler"], "karras")
        self.assertEqual(request.params["positive_prompt"], "akemi homura, foot focus")
        self.assertEqual(request.params["negative_prompt"], "extra toes")
        self.assertEqual(request.params["output_nodes"], ["212"])
        self.assertEqual(request.params["node_overrides"]["218.inputs.wildcard_text"], request.prompt)
        self.assertEqual(request.params["node_overrides"]["153.inputs.text"], request.negative_prompt)
        self.assertEqual(request.params["node_overrides"]["23.inputs.width"], 832)
        self.assertEqual(request.params["node_overrides"]["23.inputs.height"], 1216)
        self.assertEqual(request.params["node_overrides"]["202.inputs.seed"], 123)
        self.assertEqual(request.params["node_overrides"]["3.inputs.scheduler"], "karras")
        self.assertEqual(request.params["node_overrides"]["17.inputs.scheduler"], "karras")
        self.assertEqual(request.meta["backend"], "comfyui")

    def test_comfyui_adapter_uses_inline_workflow_json(self):
        artist = _artist_node().model_copy(deep=True)
        workflow = copy.deepcopy(artist.renderers["comfyui"]["workflow_json"])
        workflow["1"] = {"class_type": "CLIPTextEncode", "inputs": {"text": "before"}}
        artist.renderers["comfyui"]["workflow"] = "inline_workflow"
        artist.renderers["comfyui"]["workflow_json"] = workflow

        request = ComfyUIRenderAdapter().build_request(_bundle(), artist=artist)
        workflow["1"]["inputs"]["text"] = "after"

        self.assertEqual(request.params["workflow"], "inline_workflow")
        self.assertEqual(request.params["workflow_json"]["1"]["inputs"]["text"], "before")

    def test_comfyui_adapter_loads_workflow_json_relative_to_style_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            artist_dir = Path(tmp) / "artist"
            workflow_dir = artist_dir / "workflows"
            workflow_dir.mkdir(parents=True)
            workflow_path = workflow_dir / "portrait.json"
            artist = _artist_node().model_copy(update={"path": artist_dir}, deep=True)
            workflow = copy.deepcopy(artist.renderers["comfyui"]["workflow_json"])
            workflow["12"] = {"class_type": "KSampler", "inputs": {"cfg": 6.5}}
            workflow_path.write_text(json.dumps(workflow), encoding="utf-8")
            artist.renderers["comfyui"]["workflow"] = "portrait_workflow"
            artist.renderers["comfyui"].pop("workflow_json", None)
            artist.renderers["comfyui"]["workflow_path"] = "workflows/portrait.json"

            request = ComfyUIRenderAdapter().build_request(_bundle(), artist=artist)

            self.assertEqual(request.params["workflow"], "portrait_workflow")
            self.assertEqual(request.params["workflow_json"]["12"]["inputs"]["cfg"], 6.5)

    def test_comfyui_adapter_resolves_node_override_templates(self):
        artist = _artist_node().model_copy(deep=True)
        artist.renderers["comfyui"]["workflow_json"].update(
            {
                "2": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}},
                "4": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512}},
                "5": {"class_type": "KSampler", "inputs": {"seed": 0, "steps": 20, "cfg": 7}},
                "7": {"class_type": "SaveImage", "inputs": {"filename_prefix": "ComfyUI"}},
            }
        )
        artist.renderers["comfyui"]["workflow_json"]["3"]["inputs"]["text"] = ""
        artist.renderers["comfyui"]["node_overrides"] = {
            "2.inputs.text": "{positive_prompt}",
            "3.inputs.text": "{negative_prompt}",
            "4.inputs.width": "{width}",
            "4.inputs.height": "{height}",
            "5.inputs.seed": "{seed}",
            "5.inputs.steps": "{steps}",
            "5.inputs.cfg": "{cfg}",
            "7.inputs.filename_prefix": "tmc_{seed}_{width}x{height}",
        }

        request = ComfyUIRenderAdapter().build_request(
            _bundle(),
            seed=123,
            width=832,
            height=1216,
            artist=artist,
            params={"steps": 32, "cfg": 6.5},
        )

        overrides = request.params["node_overrides"]
        self.assertEqual(overrides["2.inputs.text"], "akemi homura, foot focus")
        self.assertEqual(overrides["3.inputs.text"], "extra toes")
        self.assertEqual(overrides["4.inputs.width"], 832)
        self.assertEqual(overrides["4.inputs.height"], 1216)
        self.assertEqual(overrides["5.inputs.seed"], 123)
        self.assertEqual(overrides["5.inputs.steps"], 32)
        self.assertEqual(overrides["5.inputs.cfg"], 6.5)
        self.assertEqual(overrides["7.inputs.filename_prefix"], "tmc_123_832x1216")

    def test_sd_adapter_builds_dry_run_render_request(self):
        request = SDRenderAdapter().build_request(
            _bundle(),
            seed=456,
            width=768,
            height=1024,
            artist=_artist_node(),
            params={"sampler": "DPM++ 2M", "clip_skip": 2},
        )

        self.assertEqual(request.backend, "sd")
        self.assertEqual(request.model, "anime_sd.safetensors")
        self.assertEqual(request.seed, 456)
        self.assertEqual(request.params["checkpoint"], "anime_sd.safetensors")
        self.assertEqual(request.params["steps"], 24)
        self.assertEqual(request.params["cfg_scale"], 7.5)
        self.assertEqual(request.params["sampler"], "DPM++ 2M")
        self.assertEqual(request.params["clip_skip"], 2)
        self.assertEqual(request.params["vae"], "anime.vae.pt")
        self.assertEqual(request.params["loras"], [{"name": "feet_detail", "weight": 0.8}])
        self.assertEqual(request.meta["backend"], "sd")

    def test_generation_service_dispatches_backend_adapters(self):
        service = GenerationService()
        comfy = service.build_render_request(
            _bundle(),
            backend="comfyui",
            seed=1,
            artist=_artist_node(),
        )
        sd = service.build_render_request(
            _bundle(),
            backend="sd",
            seed=2,
            artist=_artist_node(),
        )

        self.assertEqual(comfy.backend, "comfyui")
        self.assertEqual(sd.backend, "sd")

    def test_generation_service_dispatches_structured_artist_to_novelai(self):
        request = GenerationService().build_render_request(
            _bundle(),
            backend="novelai",
            seed=3,
            artist=_artist_node(),
        )

        self.assertEqual(request.backend, "novelai")
        self.assertIn("style prefix", request.prompt)
        self.assertIn("anime style", request.prompt)

    def test_generation_service_uses_backend_support_policy_for_unknown_backend(self):
        with self.assertRaises(ValueError) as raised:
            GenerationService().build_render_request(
                _bundle(),
                backend="unknown",
                seed=3,
                artist=_artist_node(),
            )

        self.assertIn("Unsupported backend: unknown", str(raised.exception))
        self.assertIn("expected one of: novelai, comfyui, sd", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
