import json
import struct
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tags_machine_core.clients import (
    GatewayNovelAIRawClient,
    NovelAIClient,
    PreparedComfyUIWorkflow,
)
from tags_machine_core.composers import ScriptComposer
from tags_machine_core.config import AppConfig
from tags_machine_core.contracts import GeneratedImage, RenderRequest
from tags_machine_core.execution import (
    _generate_novelai_images,
    collect_png_info,
    execute_comfyui_generation,
    execute_novelai_generation,
    execute_render_request,
    execute_sd_generation,
    reset_novelai_throttle_state,
    save_generated_images,
    split_novelai_samples,
)
from tags_machine_core.nodes import NovelAIArtistRepository
from tags_machine_core.renderers import NovelAIRenderAdapter
from tags_machine_core.verification import read_png_text_chunks


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _png_bytes_with_text(chunks: dict[str, str]) -> bytes:
    png = bytearray(b"\x89PNG\r\n\x1a\n")
    png.extend(_png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)))
    for key, value in chunks.items():
        png.extend(_png_chunk(b"tEXt", key.encode("latin-1") + b"\x00" + value.encode("utf-8")))
    png.extend(_png_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00\x00")))
    png.extend(_png_chunk(b"IEND", b""))
    return bytes(png)


def _app_config(root: Path) -> AppConfig:
    return AppConfig.model_validate(
        {
            "legacy": {
                "tags_machine_root": str(root / "legacy"),
                "design_root": str(root / "legacy" / "design"),
            },
            "runtime": {
                "output_dir": str(root / "outputs"),
            },
            "novelai": {
                "base_url": "http://novelai.local",
                "access_token": None,
                "access_token_env": "NAI_ACCESS_TOKEN",
                "timeout": 30,
                "retry": 1,
                "request_interval": 0,
            },
            "comfyui": {
                "base_url": "http://comfy.local",
                "timeout": 31,
            },
            "sd": {
                "base_url": "http://sd.local",
                "timeout": 32,
            },
        }
    )


class ExecutionTest(unittest.TestCase):
    def test_novelai_executors_build_identical_vibe_payloads(self):
        request = RenderRequest(
            backend="novelai",
            prompt="1girl",
            negative_prompt="lowres",
            model="nai-diffusion-4-5-full",
            params={
                "width": 832,
                "height": 1216,
                "reference_image_multiple": ["vibe-a", "vibe-b"],
                "reference_strength_multiple": [0.13, 0.14],
                "reference_information_extracted_multiple": [],
            },
        )

        core_payload = NovelAIClient(access_token="test").build_payload(request)
        gateway_payload = GatewayNovelAIRawClient(
            access_token="test",
            base_url="https://example.invalid",
        ).build_payload(request)

        self.assertEqual(gateway_payload, core_payload)
        self.assertEqual(
            gateway_payload["parameters"]["reference_image_multiple"],
            ["vibe-a", "vibe-b"],
        )
        self.assertEqual(
            gateway_payload["parameters"]["reference_strength_multiple"],
            [0.13, 0.14],
        )

    def test_artist_gen_json_vibe_reaches_both_executor_payloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            design_root = Path(tmp) / "design"
            artist_dir = design_root / "\u753b\u98ce" / "vibe_artist"
            artist_dir.mkdir(parents=True)
            (artist_dir / "tags.txt").write_text(
                """
style prefix,
=
gen_param, 'model': 'nai-diffusion-4-5-full', 'reference_strength_multiple': [0.13, 0.14]
gen_json, {"model":"nai-diffusion-4-5-full","reference_image_multiple":["vibe-a","vibe-b"],"reference_strength_multiple":[0.13,0.14],"reference_information_extracted_multiple":[0.8,0.7]}
""".strip(),
                encoding="utf-8",
            )
            artist = NovelAIArtistRepository(design_root).load_node("vibe_artist")
            bundle = ScriptComposer().compose_full_prompt(prompt="1girl")
            request = NovelAIRenderAdapter().build_request(bundle, seed=123, artist=artist)

            core_payload = NovelAIClient(access_token="test").build_payload(request)
            gateway_payload = GatewayNovelAIRawClient(
                access_token="test",
                base_url="https://example.invalid",
            ).build_payload(request)

            self.assertEqual(gateway_payload, core_payload)
            params = gateway_payload["parameters"]
            self.assertEqual(params["reference_image_multiple"], ["vibe-a", "vibe-b"])
            self.assertEqual(params["reference_strength_multiple"], [0.13, 0.14])
            self.assertEqual(
                params["reference_information_extracted_multiple"],
                [0.8, 0.7],
            )

    def test_save_generated_images_writes_files_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = RenderRequest(
                backend="novelai",
                prompt="akemi homura",
                seed=2468,
            )

            images = save_generated_images(
                [
                    SimpleNamespace(
                        filename="nai_result",
                        content=b"image-bytes",
                        subfolder="output",
                        image_type="final",
                        node_id="12",
                    )
                ],
                output_dir=root,
                request=request,
                default_format="webp",
            )

            self.assertEqual(len(images), 1)
            self.assertEqual(images[0].path.parent, root)
            self.assertTrue(images[0].filename.endswith("_2468_01.webp"))
            self.assertEqual(images[0].path.read_bytes(), b"image-bytes")
            self.assertEqual(images[0].meta["source_filename"], "nai_result")
            self.assertEqual(images[0].meta["index"], 1)
            self.assertEqual(images[0].meta["subfolder"], "output")
            self.assertEqual(images[0].meta["image_type"], "final")
            self.assertEqual(images[0].meta["node_id"], "12")

    def test_collect_png_info_reads_png_text_and_records_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            png_path = root / "image.png"
            bad_path = root / "image.webp"
            png_path.write_bytes(
                _png_bytes_with_text(
                    {
                        "Comment": json.dumps(
                            {
                                "prompt": "akemi homura",
                                "seed": 123,
                            }
                        ),
                        "Source": "NovelAI V4.5",
                    }
                )
            )
            bad_path.write_bytes(b"not-a-png")

            info = collect_png_info(
                [
                    GeneratedImage(path=png_path, filename="image.png"),
                    GeneratedImage(path=bad_path, filename="image.webp"),
                ]
            )

            self.assertEqual(info["images"][0]["parameters"]["prompt"], "akemi homura")
            self.assertEqual(info["images"][0]["parameters"]["seed"], 123)
            self.assertEqual(info["images"][0]["png_text"]["Source"], "NovelAI V4.5")
            self.assertIn("Not a PNG file", info["images"][1]["error"])

    def test_save_generated_images_writes_core_png_text_without_touching_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_bytes = _png_bytes_with_text(
                {
                    "Comment": json.dumps({"prompt": "akemi homura", "seed": 123}),
                    "Source": "NovelAI V4.5",
                }
            )
            request = RenderRequest(
                backend="novelai",
                prompt="akemi homura",
                model="nai-diffusion-4-5-full",
                seed=123,
                artist_payload={"path": "design/画风/20260412"},
                meta={
                    "mode": "run-prompt",
                    "composer_type": "agent",
                    "composer_version": "v1",
                    "prompt_cache_key": "sha256:abc",
                    "resolution": "portrait",
                    "split_batch": {"index": 0, "count": 3, "reason": "random_resolution"},
                    "node_refs": [
                        {"role": "character", "id": "homura", "ref": "design/角色/homura"},
                        {"role": "artist", "id": "20260412", "ref": "20260412"},
                    ],
                    "character_prompts": {"mode": "auto", "count": 1},
                },
            )

            images = save_generated_images(
                [SimpleNamespace(filename="nai.png", content=image_bytes)],
                output_dir=root,
                request=request,
                default_format="png",
            )
            chunks = read_png_text_chunks(images[0].path)
            core_info = json.loads(chunks["tags_machine_core"])

            self.assertEqual(json.loads(chunks["Comment"])["seed"], 123)
            self.assertEqual(chunks["mode"], "run-prompt")
            self.assertEqual(chunks["artist"], "20260412")
            self.assertEqual(chunks["artist_path"], "design/画风/20260412")
            self.assertEqual(chunks["character"], "design/角色/homura")
            self.assertEqual(core_info["schema"], "tags-machine-core.png-info/v1")
            self.assertEqual(core_info["nodes"][1]["role"], "artist")
            self.assertEqual(core_info["character_prompts"]["mode"], "auto")
            self.assertEqual(core_info["resolution"], "portrait")
            self.assertEqual(core_info["split_batch"]["count"], 3)

    def test_execute_novelai_generation_splits_batch_samples_before_requesting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output_dir = root / "custom_outputs"
            config = _app_config(root)
            request = RenderRequest(
                backend="novelai",
                prompt="akemi homura",
                model="nai-diffusion-4-5-full",
                seed=111,
                params={"seed": 111, "n_samples": 2},
            )

            with (
                patch.dict("os.environ", {"NAI_ACCESS_TOKEN": "token"}),
                patch("tags_machine_core.execution.NovelAIClient") as client_cls,
            ):
                client = client_cls.return_value
                client.generate_images.return_value = [
                    SimpleNamespace(filename="nai_result", content=b"image-bytes")
                ]
                client.build_payload.side_effect = lambda split_request: {
                    "input": split_request.prompt,
                    "model": split_request.model,
                    "action": "generate",
                    "parameters": dict(split_request.params),
                }

                result = execute_novelai_generation(
                    config,
                    request,
                    output_dir=output_dir,
                    image_format="png",
                )

            client_cls.assert_called_once_with(
                access_token="token",
                base_url="http://novelai.local",
                timeout=30,
                retry=1,
                retry_interval=None,
            )
            self.assertEqual(client.generate_images.call_count, 2)
            called_requests = [item.args[0] for item in client.generate_images.call_args_list]
            self.assertEqual([item.params["n_samples"] for item in called_requests], [1, 1])
            self.assertEqual([item.params["seed"] for item in called_requests], [111, 112])
            self.assertEqual(client.build_payload.call_count, 2)
            self.assertEqual(result.backend, "novelai")
            self.assertTrue(result.request_body["split_batch"])
            self.assertEqual(
                [item["parameters"]["n_samples"] for item in result.request_body["requests"]],
                [1, 1],
            )
            self.assertEqual(
                [item["parameters"]["seed"] for item in result.request_body["requests"]],
                [111, 112],
            )
            self.assertEqual(len(result.images), 2)
            self.assertEqual(result.images[0].path.parent, output_dir)
            self.assertEqual(result.images[0].path.read_bytes(), b"image-bytes")
            self.assertEqual(result.images[1].meta["split_request_index"], 1)
            self.assertIn("Not a PNG file", result.png_info["images"][0]["error"])
            self.assertEqual(result.png_info["images"][1]["split_request_index"], 1)

    def test_total_samples_above_single_request_limit_split_one_by_one(self):
        request = NovelAIRenderAdapter().build_request(
            ScriptComposer().compose_full_prompt(prompt="akemi homura, standing"),
            width=832,
            height=1216,
            params={"n_samples": 20},
        )

        split = split_novelai_samples(request)

        self.assertEqual(request.params["n_samples"], 20)
        self.assertEqual(len(split), 20)
        self.assertEqual([item.params["n_samples"] for item in split], [1] * 20)

    def test_execute_novelai_generation_prefers_config_access_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_config = _app_config(root)
            config = base_config.model_copy(
                update={
                    "novelai": base_config.novelai.model_copy(update={"access_token": "config-token"})
                }
            )
            request = RenderRequest(
                backend="novelai",
                prompt="akemi homura",
            )

            with (
                patch.dict("os.environ", {}, clear=True),
                patch("tags_machine_core.execution.NovelAIClient") as client_cls,
            ):
                client = client_cls.return_value
                client.generate_images.return_value = [
                    SimpleNamespace(filename="nai_result", content=b"image-bytes")
                ]
                client.build_payload.return_value = {"input": request.prompt, "model": request.model, "parameters": {}}

                execute_novelai_generation(
                    config,
                    request,
                    output_dir=None,
                    image_format="png",
                )

            client_cls.assert_called_once_with(
                access_token="config-token",
                base_url="http://novelai.local",
                timeout=30,
                retry=1,
                retry_interval=None,
            )

    def test_execute_novelai_generation_hydrates_reference_images_from_source_image_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_png = root / "source_template.png"
            source_png.write_bytes(
                _png_bytes_with_text(
                    {
                        "Comment": json.dumps(
                            {
                                "prompt": "source base prompt",
                                "reference_image_multiple": ["vibe_b64_1", "vibe_b64_2"],
                                "reference_strength_multiple": [0.15, 0.15],
                                "reference_information_extracted_multiple": [1.0, 1.0],
                            }
                        )
                    }
                )
            )
            config = _app_config(root).model_copy(
                update={"novelai": _app_config(root).novelai.model_copy(update={"access_token": "token"})}
            )
            request = RenderRequest(
                backend="novelai",
                prompt="variant prompt",
                params={"seed": 456},
                meta={"source_image_path": str(source_png)},
            )

            with patch("tags_machine_core.execution.NovelAIClient") as client_cls:
                client = client_cls.return_value
                client.generate_images.return_value = [
                    SimpleNamespace(filename="out.png", content=b"fake-bytes")
                ]
                client.build_payload.return_value = {"input": "variant prompt", "parameters": {}}

                execute_novelai_generation(config, request, output_dir=root / "out", image_format="png")

                called_request = client.generate_images.call_args[0][0]
                self.assertEqual(
                    called_request.params.get("reference_image_multiple"),
                    ["vibe_b64_1", "vibe_b64_2"],
                )
                self.assertEqual(
                    called_request.params.get("reference_strength_multiple"),
                    [0.15, 0.15],
                )
                self.assertEqual(
                    called_request.params.get("reference_information_extracted_multiple"),
                    [1.0, 1.0],
                )

    def test_execute_novelai_generation_can_use_gateway_raw_executor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_config = _app_config(root)
            config = base_config.model_copy(
                update={
                    "generation": base_config.generation.model_copy(
                        update={"executor": "ai_image_gateway_raw"}
                    )
                }
            )
            request = RenderRequest(
                backend="novelai",
                prompt="akemi homura",
                model="nai-diffusion-4-5-full",
                seed=333,
                params={"seed": 333, "n_samples": 1},
            )

            with (
                patch.dict("os.environ", {"NAI_ACCESS_TOKEN": "token"}),
                patch("tags_machine_core.execution.GatewayNovelAIRawClient") as client_cls,
                patch("tags_machine_core.execution.NovelAIClient") as legacy_client_cls,
            ):
                client = client_cls.return_value
                client.generate_images.return_value = [
                    SimpleNamespace(filename="gateway.png", content=_png_bytes_with_text({}))
                ]
                client.last_retry_records = [
                    {"attempt": 1, "status_code": 200, "retryable": False},
                ]
                client.build_payload.side_effect = lambda split_request: {
                    "input": split_request.prompt,
                    "model": split_request.model,
                    "action": "generate",
                    "parameters": dict(split_request.params),
                }

                result = execute_novelai_generation(
                    config,
                    request,
                    output_dir=None,
                    image_format="png",
                )

            client_cls.assert_called_once_with(
                access_token="token",
                base_url="http://novelai.local",
                timeout=30,
                retry=1,
                retry_interval=None,
            )
            legacy_client_cls.assert_not_called()
            self.assertEqual(client.generate_images.call_count, 1)
            self.assertEqual(result.request_body["parameters"]["seed"], 333)
            self.assertEqual(
                result.png_info["ai_image_gateway"][0]["retry_records"][0]["status_code"],
                200,
            )
            self.assertEqual(len(result.images), 1)

    def test_execute_novelai_generation_requires_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = _app_config(root)
            request = RenderRequest(
                backend="novelai",
                prompt="akemi homura",
            )

            with (
                patch.dict("os.environ", {}, clear=True),
                self.assertRaises(RuntimeError) as raised,
            ):
                execute_novelai_generation(
                    config,
                    request,
                    output_dir=None,
                    image_format="png",
                )

            self.assertIn("novelai.access_token", str(raised.exception))
            self.assertIn("NAI_ACCESS_TOKEN", str(raised.exception))

    def test_execute_render_request_rejects_sd_experimental_backend_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _app_config(Path(tmp))
            request = RenderRequest(
                backend="sd",
                prompt="akemi homura",
            )

            with (
                patch("tags_machine_core.execution.SDClient") as client_cls,
                self.assertRaises(ValueError) as raised,
            ):
                execute_render_request(
                    config,
                    request,
                    output_dir=None,
                    image_format="png",
                )

            self.assertIn("NovelAI, ComfyUI", str(raised.exception))
            client_cls.assert_not_called()

    def test_execute_render_request_routes_novelai_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _app_config(Path(tmp))
            request = RenderRequest(
                backend="novelai",
                prompt="akemi homura",
            )

            with patch("tags_machine_core.execution.execute_novelai_generation") as execute:
                execute.return_value = SimpleNamespace(backend="novelai")
                result = execute_render_request(
                    config,
                    request,
                    output_dir="custom_outputs",
                    image_format="webp",
                )

            self.assertEqual(result.backend, "novelai")
            execute.assert_called_once_with(
                config,
                request,
                output_dir="custom_outputs",
                image_format="webp",
                retry_sample=None,
            )

    def test_execute_comfyui_generation_can_queue_without_waiting(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _app_config(Path(tmp))
            request = RenderRequest(
                backend="comfyui",
                prompt="akemi homura",
                params={"workflow_json": {"1": {"inputs": {"text": "akemi homura"}}}},
            )
            prepared = PreparedComfyUIWorkflow(prompt={"1": {"inputs": {"text": "akemi homura"}}})

            with patch("tags_machine_core.execution.ComfyUIClient") as client_cls:
                client = client_cls.return_value
                client.prepare.return_value = prepared
                client.queue.return_value = SimpleNamespace(
                    prompt_id="abc123",
                    raw={"prompt_id": "abc123"},
                )
                client.payload.return_value = {
                    "prompt": {"1": {"inputs": {"text": "akemi homura"}}},
                    "client_id": "client-1",
                }

                result = execute_comfyui_generation(
                    config,
                    request,
                    output_dir=None,
                    image_format="png",
                    client_id="client-1",
                    no_wait=True,
                )

            client_cls.assert_called_once_with(
                base_url="http://comfy.local",
                timeout=31,
                retry=3,
                retry_interval=2.0,
                headers={},
                prune_to_output_nodes=True,
                path_style="native",
                ready_timeout=0,
            )
            client.prepare.assert_called_once()
            self.assertEqual(client.prepare.call_args.args[0].meta["comfyui_target"], "default")
            client.queue.assert_called_once_with(prepared, client_id="client-1", on_progress=None)
            client.run.assert_not_called()
            client.payload.assert_called_once_with(prepared, client_id="client-1")
            self.assertEqual(result.backend, "comfyui")
            self.assertEqual(result.images, [])
            self.assertEqual(result.request_body["client_id"], "client-1")
            self.assertEqual(result.png_info["comfyui"]["prompt_id"], "abc123")
            self.assertEqual(
                result.png_info["comfyui"]["target"],
                {"name": "default", "transport": "native", "base_url": "http://comfy.local"},
            )

    def test_execute_comfyui_generation_saves_images_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output_dir = root / "comfy_outputs"
            config = _app_config(root)
            request = RenderRequest(
                backend="comfyui",
                prompt="akemi homura",
                seed=222,
                params={"workflow_json": {"1": {"inputs": {"text": "akemi homura"}}}},
            )
            image_bytes = _png_bytes_with_text(
                {
                    "Comment": json.dumps({"prompt": "akemi homura", "seed": 222}),
                    "Source": "ComfyUI",
                }
            )
            history = {"abc123": {"outputs": {"7": {"images": []}}}}
            prepared = PreparedComfyUIWorkflow(prompt={"1": {}}, output_nodes=("7",))

            with patch("tags_machine_core.execution.ComfyUIClient") as client_cls:
                client = client_cls.return_value
                client.prepare.return_value = prepared
                client.run.return_value = SimpleNamespace(
                    prompt_id="abc123",
                    queue_raw={"prompt_id": "abc123"},
                    history=history,
                    images=[
                        SimpleNamespace(
                            filename="ComfyUI_00001_.png",
                            content=image_bytes,
                            image_type="output",
                            node_id="7",
                        )
                    ],
                )
                client.payload.return_value = {"prompt": {"1": {}}}

                result = execute_comfyui_generation(
                    config,
                    request,
                    output_dir=output_dir,
                    image_format="png",
                    client_id="client-1",
                    poll_interval=0,
                    max_wait_seconds=1,
                )

            client.run.assert_called_once_with(
                prepared,
                client_id="client-1",
                poll_interval=0,
                max_wait_seconds=1,
                on_progress=None,
            )
            self.assertEqual(
                result.png_info["comfyui"]["workflow_preparation"]["output_nodes"],
                ["7"],
            )
            self.assertEqual(result.backend, "comfyui")
            self.assertEqual(result.png_info["comfyui"]["history"], history)
            self.assertEqual(len(result.images), 1)
            self.assertEqual(result.images[0].path.parent, output_dir)
            self.assertEqual(result.images[0].meta["node_id"], "7")
            self.assertEqual(result.png_info["images"][0]["parameters"]["seed"], 222)
            self.assertEqual(result.png_info["images"][0]["png_text"]["Source"], "ComfyUI")
            self.assertIn("tags_machine_core", result.png_info["images"][0]["png_text"])
            # 测试里的 history 没有状态消息，只有总耗时。
            self.assertIn("elapsed_seconds", result.images[0].meta)
            self.assertNotIn("execution_seconds", result.images[0].meta)

    def test_execute_comfyui_generation_records_timing_from_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = RenderRequest(
                backend="comfyui",
                prompt="akemi homura",
                seed=222,
                params={"workflow_json": {"1": {"inputs": {"text": "akemi homura"}}}},
            )
            history = {
                "abc123": {
                    "outputs": {"7": {"images": []}},
                    "status": {
                        "status_str": "success",
                        "messages": [
                            ["execution_start", {"prompt_id": "abc123", "timestamp": 1_000_000}],
                            ["execution_cached", {"prompt_id": "abc123", "timestamp": 1_000_010}],
                            ["execution_success", {"prompt_id": "abc123", "timestamp": 1_078_440}],
                        ],
                    },
                }
            }

            with patch("tags_machine_core.execution.ComfyUIClient") as client_cls:
                client = client_cls.return_value
                client.prepare.return_value = PreparedComfyUIWorkflow(prompt={"1": {}}, output_nodes=("7",))
                client.run.return_value = SimpleNamespace(
                    prompt_id="abc123",
                    queue_raw={"prompt_id": "abc123"},
                    history=history,
                    images=[SimpleNamespace(filename="ComfyUI_00001_.png", content=_png_bytes_with_text({}))],
                )
                client.payload.return_value = {"prompt": {"1": {}}}

                result = execute_comfyui_generation(
                    _app_config(root),
                    request,
                    output_dir=root / "out",
                    image_format="png",
                    poll_interval=0,
                    max_wait_seconds=1,
                )

            meta = result.images[0].meta
            self.assertEqual(meta["execution_seconds"], 78.4)
            self.assertGreaterEqual(meta["elapsed_seconds"], 0)
            core_info = json.loads(read_png_text_chunks(result.images[0].path)["tags_machine_core"])
            self.assertEqual(core_info["timing"], {k: meta[k] for k in ("elapsed_seconds", "execution_seconds")})
            # 耗时不进 render 段，不会出现在参数 Diff 里。
            self.assertNotIn("execution_seconds", core_info["render"])

    def test_execute_sd_generation_saves_images_and_request_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output_dir = root / "sd_outputs"
            config = _app_config(root)
            request = RenderRequest(
                backend="sd",
                prompt="akemi homura",
                seed=321,
                params={"steps": 24},
            )

            with patch("tags_machine_core.execution.SDClient") as client_cls:
                client = client_cls.return_value
                client.generate_images.return_value = [
                    SimpleNamespace(filename="sd_result.png", content=b"png-bytes")
                ]
                client.build_payload.return_value = {"prompt": "akemi homura", "seed": 321}

                result = execute_sd_generation(
                    config,
                    request,
                    output_dir=output_dir,
                    image_format="png",
                )

            client_cls.assert_called_once_with(base_url="http://sd.local", timeout=32)
            client.generate_images.assert_called_once_with(request)
            client.build_payload.assert_called_once_with(request)
            self.assertEqual(result.backend, "sd")
            self.assertEqual(result.request_body["seed"], 321)
            self.assertEqual(result.images[0].path.parent, output_dir)
            self.assertEqual(result.images[0].path.read_bytes(), b"png-bytes")
            self.assertIn("Not a PNG file", result.png_info["images"][0]["error"])


class NovelAIThrottleTest(unittest.TestCase):
    def setUp(self):
        import tags_machine_core.execution as ex

        self._tmp_shared_dir = tempfile.TemporaryDirectory()
        self._orig_shared_dir = ex._NOVELAI_SHARED_STATE_DIR
        ex._NOVELAI_SHARED_STATE_DIR = Path(self._tmp_shared_dir.name)
        reset_novelai_throttle_state()

    def tearDown(self):
        import tags_machine_core.execution as ex

        reset_novelai_throttle_state()
        ex._NOVELAI_SHARED_STATE_DIR = self._orig_shared_dir
        self._tmp_shared_dir.cleanup()

    def test_failed_first_request_still_enforces_cooldown_on_next_request(self):
        request = RenderRequest(backend="novelai", prompt="1girl")
        client = SimpleNamespace(
            generate_images=unittest.mock.MagicMock(
                side_effect=[
                    RuntimeError("[novelai] HTTP 402: Payment Required"),
                    [SimpleNamespace(filename="out.png", content=b"png")],
                ]
            )
        )
        clock = [100.0]
        sleeps: list[float] = []

        def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            clock[0] += seconds

        with (
            patch("tags_machine_core.execution.time.monotonic", side_effect=lambda: clock[0]),
            patch("tags_machine_core.execution.time.sleep", side_effect=fake_sleep),
            patch("tags_machine_core.execution.random.uniform", return_value=2.0),
        ):
            with self.assertRaisesRegex(RuntimeError, "HTTP 402"):
                _generate_novelai_images(client, request, request_interval=0.0)
            _generate_novelai_images(client, request, request_interval=0.0)

        self.assertEqual(sleeps, [6.0])

    def test_failed_request_after_success_updates_completion_timestamp(self):
        request = RenderRequest(backend="novelai", prompt="1girl")
        client = SimpleNamespace(
            generate_images=unittest.mock.MagicMock(
                side_effect=[
                    [SimpleNamespace(filename="1.png", content=b"png")],
                    RuntimeError("[novelai] HTTP 402: Payment Required"),
                    [SimpleNamespace(filename="3.png", content=b"png")],
                ]
            )
        )
        clock = [100.0]
        sleeps: list[float] = []

        def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            clock[0] += seconds

        with (
            patch("tags_machine_core.execution.time.monotonic", side_effect=lambda: clock[0]),
            patch("tags_machine_core.execution.time.sleep", side_effect=fake_sleep),
            patch("tags_machine_core.execution.random.uniform", return_value=1.5),
        ):
            _generate_novelai_images(client, request, request_interval=0.0)
            clock[0] += 10.0
            with self.assertRaisesRegex(RuntimeError, "HTTP 402"):
                _generate_novelai_images(client, request, request_interval=0.0)
            _generate_novelai_images(client, request, request_interval=0.0)

        self.assertEqual(sleeps, [5.5])

    def test_rate_limit_429_enforces_escalating_cooldown_and_resets_on_success(self):
        request = RenderRequest(backend="novelai", prompt="1girl")

        class FakeRateLimitError(RuntimeError):
            def __init__(self, msg: str, retry_after: float | None = None):
                super().__init__(msg)
                self.status_code = 429
                self.retry_after = retry_after

        client = SimpleNamespace(
            generate_images=unittest.mock.MagicMock(
                side_effect=[
                    FakeRateLimitError("Rate limited"),
                    FakeRateLimitError("Rate limited", retry_after=50.0),
                    [SimpleNamespace(filename="ok.png", content=b"png")],
                    [SimpleNamespace(filename="ok2.png", content=b"png")],
                ]
            )
        )
        clock = [100.0]
        sleeps: list[float] = []

        def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            clock[0] += seconds

        with (
            patch("tags_machine_core.execution.time.monotonic", side_effect=lambda: clock[0]),
            patch("tags_machine_core.execution.time.sleep", side_effect=fake_sleep),
            patch("tags_machine_core.execution.random.uniform", return_value=2.0),
        ):
            with self.assertRaises(FakeRateLimitError):
                _generate_novelai_images(client, request, request_interval=0.0)
            with self.assertRaises(FakeRateLimitError):
                _generate_novelai_images(client, request, request_interval=0.0)
            _generate_novelai_images(client, request, request_interval=0.0)
            _generate_novelai_images(client, request, request_interval=0.0)

        # 第 1 次 429 后冷却 20+2=22s；第 2 次 429 尊重 retry_after=50 + 2 = 52s；
        # 第 3 次成功后重置 429 计数，第 4 次恢复常规 4+2=6s。
        self.assertEqual(sleeps, [22.0, 52.0, 6.0])

    def test_concurrent_threads_are_serialized_with_cooldown(self):
        request = RenderRequest(backend="novelai", prompt="1girl")
        real_sleep = time.sleep
        clock = [100.0]
        clock_guard = threading.Lock()
        sleeps: list[float] = []
        in_flight = 0
        max_in_flight = 0
        entered = threading.Event()

        def fake_generate(_req):
            nonlocal in_flight, max_in_flight
            with clock_guard:
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
            entered.set()
            real_sleep(0.03)
            with clock_guard:
                in_flight -= 1
                clock[0] += 0.5
            return [SimpleNamespace(filename="ok.png", content=b"png")]

        def fake_monotonic() -> float:
            with clock_guard:
                return clock[0]

        def fake_sleep(seconds: float) -> None:
            with clock_guard:
                sleeps.append(seconds)
                clock[0] += seconds

        client = SimpleNamespace(generate_images=fake_generate)

        with (
            patch("tags_machine_core.execution.time.monotonic", side_effect=fake_monotonic),
            patch("tags_machine_core.execution.time.sleep", side_effect=fake_sleep),
            patch("tags_machine_core.execution.random.uniform", return_value=1.5),
        ):
            t1 = threading.Thread(target=_generate_novelai_images, args=(client, request), kwargs={"request_interval": 0.0})
            t2 = threading.Thread(target=_generate_novelai_images, args=(client, request), kwargs={"request_interval": 0.0})
            t1.start()
            entered.wait(timeout=2)
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)

        self.assertEqual(max_in_flight, 1)
        self.assertEqual(sleeps, [5.5])

    def test_cross_process_same_token_serializes_with_shared_cooldown(self):
        import subprocess
        import sys

        state_dir = Path(self._tmp_shared_dir.name)
        events_file = state_dir / "events.jsonl"
        worker_code = "\n".join([
            "import json, sys, time",
            "from pathlib import Path",
            "from types import SimpleNamespace",
            "import tags_machine_core.execution as ex",
            "from tags_machine_core.contracts import RenderRequest",
            "ex._NOVELAI_SHARED_STATE_DIR = Path(sys.argv[1])",
            "ex.NOVELAI_MIN_REQUEST_INTERVAL = 0.4",
            "ex.NOVELAI_JITTER_RANGE = (0.1, 0.1)",
            "tag, token, out_path = sys.argv[2], sys.argv[3], sys.argv[4]",
            "def fake_gen(_req):",
            "    st = time.time()",
            "    time.sleep(0.25)",
            "    ed = time.time()",
            "    with open(out_path, 'a', encoding='utf-8') as f:",
            "        f.write(json.dumps({'tag': tag, 'start': st, 'end': ed}) + '\\n')",
            "    return [SimpleNamespace(filename='o.png', content=b'p')]",
            "client = SimpleNamespace(access_token=token, generate_images=fake_gen)",
            "ex._generate_novelai_images(client, RenderRequest(backend='novelai', prompt='1girl'), request_interval=0.0)",
        ])

        p1 = subprocess.Popen([sys.executable, "-c", worker_code, str(state_dir), "p1", "same-tok", str(events_file)])
        p2 = subprocess.Popen([sys.executable, "-c", worker_code, str(state_dir), "p2", "same-tok", str(events_file)])
        self.assertEqual(p1.wait(timeout=15), 0)
        self.assertEqual(p2.wait(timeout=15), 0)

        rows = [json.loads(line) for line in events_file.read_text().splitlines() if line.strip()]
        rows.sort(key=lambda r: r["start"])
        self.assertEqual(len(rows), 2)
        gap = rows[1]["start"] - rows[0]["end"]
        self.assertGreaterEqual(gap, 0.45, f"Expected cross-process cooldown >= 0.45s, got {gap:.3f}s")

    def test_cross_process_different_tokens_run_in_parallel_without_blocking(self):
        import subprocess
        import sys

        state_dir = Path(self._tmp_shared_dir.name)
        events_file = state_dir / "events_diff.jsonl"
        worker_code = "\n".join([
            "import json, sys, time",
            "from pathlib import Path",
            "from types import SimpleNamespace",
            "import tags_machine_core.execution as ex",
            "from tags_machine_core.contracts import RenderRequest",
            "ex._NOVELAI_SHARED_STATE_DIR = Path(sys.argv[1])",
            "ex.NOVELAI_MIN_REQUEST_INTERVAL = 3.0",
            "ex.NOVELAI_JITTER_RANGE = (0.0, 0.0)",
            "tag, token, out_path = sys.argv[2], sys.argv[3], sys.argv[4]",
            "def fake_gen(_req):",
            "    st = time.time()",
            "    time.sleep(1.2)",
            "    ed = time.time()",
            "    with open(out_path, 'a', encoding='utf-8') as f:",
            "        f.write(json.dumps({'tag': tag, 'start': st, 'end': ed}) + '\\n')",
            "    return [SimpleNamespace(filename='o.png', content=b'p')]",
            "client = SimpleNamespace(access_token=token, generate_images=fake_gen)",
            "ex._generate_novelai_images(client, RenderRequest(backend='novelai', prompt='1girl'), request_interval=0.0)",
        ])

        p1 = subprocess.Popen([sys.executable, "-c", worker_code, str(state_dir), "p1", "tok-alpha", str(events_file)])
        p2 = subprocess.Popen([sys.executable, "-c", worker_code, str(state_dir), "p2", "tok-beta", str(events_file)])
        self.assertEqual(p1.wait(timeout=15), 0)
        self.assertEqual(p2.wait(timeout=15), 0)

        rows = [json.loads(line) for line in events_file.read_text().splitlines() if line.strip()]
        rows.sort(key=lambda r: r["start"])
        self.assertEqual(len(rows), 2)
        self.assertLess(rows[1]["start"], rows[0]["end"])

    def test_cross_process_429_cooldown_is_shared_with_next_process(self):
        import subprocess
        import sys

        state_dir = Path(self._tmp_shared_dir.name)
        events_file = state_dir / "events_429.jsonl"
        worker_429 = "\n".join([
            "import json, sys, time",
            "from pathlib import Path",
            "from types import SimpleNamespace",
            "import tags_machine_core.execution as ex",
            "from tags_machine_core.contracts import RenderRequest",
            "ex._NOVELAI_SHARED_STATE_DIR = Path(sys.argv[1])",
            "ex.NOVELAI_429_COOLDOWN_STEPS = (0.8,)",
            "ex.NOVELAI_JITTER_RANGE = (0.0, 0.0)",
            "class Fake429(RuntimeError):",
            "    status_code = 429",
            "def fail_gen(_req):",
            "    ed = time.time()",
            "    with open(sys.argv[2], 'a', encoding='utf-8') as f:",
            "        f.write(json.dumps({'tag': 'p1', 'end': ed}) + '\\n')",
            "    raise Fake429('Rate limited')",
            "client = SimpleNamespace(access_token='shared-tok', generate_images=fail_gen)",
            "try:",
            "    ex._generate_novelai_images(client, RenderRequest(backend='novelai', prompt='1girl'), request_interval=0.0)",
            "except Fake429:",
            "    pass",
        ])
        worker_ok = "\n".join([
            "import json, sys, time",
            "from pathlib import Path",
            "from types import SimpleNamespace",
            "import tags_machine_core.execution as ex",
            "from tags_machine_core.contracts import RenderRequest",
            "ex._NOVELAI_SHARED_STATE_DIR = Path(sys.argv[1])",
            "ex.NOVELAI_MIN_REQUEST_INTERVAL = 0.1",
            "ex.NOVELAI_JITTER_RANGE = (0.0, 0.0)",
            "def ok_gen(_req):",
            "    st = time.time()",
            "    with open(sys.argv[2], 'a', encoding='utf-8') as f:",
            "        f.write(json.dumps({'tag': 'p2', 'start': st}) + '\\n')",
            "    return [SimpleNamespace(filename='o.png', content=b'p')]",
            "client = SimpleNamespace(access_token='shared-tok', generate_images=ok_gen)",
            "ex._generate_novelai_images(client, RenderRequest(backend='novelai', prompt='1girl'), request_interval=0.0)",
        ])

        p1 = subprocess.run([sys.executable, "-c", worker_429, str(state_dir), str(events_file)], timeout=15)
        self.assertEqual(p1.returncode, 0)
        p2 = subprocess.run([sys.executable, "-c", worker_ok, str(state_dir), str(events_file)], timeout=15)
        self.assertEqual(p2.returncode, 0)

        rows = [json.loads(line) for line in events_file.read_text().splitlines() if line.strip()]
        self.assertEqual(len(rows), 2)
        gap = rows[1]["start"] - rows[0]["end"]
        self.assertGreaterEqual(gap, 0.75, f"Expected shared 429 cooldown >= 0.75s, got {gap:.3f}s")

    def test_relay_endpoint_uses_fast_pacing_and_shorter_429_cooldown(self):
        request = RenderRequest(backend="novelai", prompt="1girl")

        class Fake429(RuntimeError):
            status_code = 429

        client = SimpleNamespace(
            base_url="https://relay.tenshimomone.com",
            access_token="skr_test_fast_pacing",
            generate_images=unittest.mock.MagicMock(
                side_effect=[
                    [SimpleNamespace(filename="1.png", content=b"png")],
                    Fake429("Rate limited"),
                    [SimpleNamespace(filename="2.png", content=b"png")],
                ]
            ),
        )
        clock = [100.0]
        sleeps: list[float] = []

        def fake_sleep(seconds: float) -> None:
            sleeps.append(round(seconds, 4))
            clock[0] += seconds

        with (
            patch("tags_machine_core.execution.time.monotonic", side_effect=lambda: clock[0]),
            patch("tags_machine_core.execution.time.sleep", side_effect=fake_sleep),
            patch("tags_machine_core.execution.random.uniform", return_value=1.0),
        ):
            # 即使配置文件仍写 request_interval=3.0，中转平衡档自动按 2.5 + 1.0 = 3.5s 走
            _generate_novelai_images(client, request, request_interval=3.0)
            with self.assertRaises(Fake429):
                _generate_novelai_images(client, request, request_interval=3.0)
            # 429 冷却按中转首档 5.0 + 1.0 = 6.0s
            _generate_novelai_images(client, request, request_interval=3.0)

        self.assertEqual(sleeps, [3.5, 6.0])

    def test_relay_fast_pacing_can_be_disabled_back_to_official_profile(self):
        request = RenderRequest(backend="novelai", prompt="1girl")
        client = SimpleNamespace(
            base_url="https://relay.tenshimomone.com",
            access_token="skr_test_disabled",
            generate_images=unittest.mock.MagicMock(
                side_effect=[
                    [SimpleNamespace(filename="1.png", content=b"png")],
                    [SimpleNamespace(filename="2.png", content=b"png")],
                ]
            ),
        )
        clock = [100.0]
        sleeps: list[float] = []

        def fake_sleep(seconds: float) -> None:
            sleeps.append(round(seconds, 4))
            clock[0] += seconds

        with (
            patch("tags_machine_core.execution.ENABLE_RELAY_FAST_PACING", False),
            patch("tags_machine_core.execution.time.monotonic", side_effect=lambda: clock[0]),
            patch("tags_machine_core.execution.time.sleep", side_effect=fake_sleep),
            patch("tags_machine_core.execution.random.uniform", return_value=2.0),
        ):
            _generate_novelai_images(client, request, request_interval=3.0)
            _generate_novelai_images(client, request, request_interval=3.0)

        self.assertEqual(sleeps, [6.0])

    def test_custom_request_jitter_and_nonblocking_interleave_across_processes(self):
        import subprocess
        import sys

        state_dir = Path(self._tmp_shared_dir.name)
        events_file = state_dir / "events_interleave.jsonl"

        batch_code = "\n".join([
            "import json, sys, time",
            "from pathlib import Path",
            "from types import SimpleNamespace",
            "import tags_machine_core.execution as ex",
            "from tags_machine_core.contracts import RenderRequest",
            "ex._NOVELAI_SHARED_STATE_DIR = Path(sys.argv[1])",
            "def fake_gen(_req):",
            "    st = time.time(); time.sleep(0.12); ed = time.time()",
            "    with open(sys.argv[2], 'a', encoding='utf-8') as f:",
            "        f.write(json.dumps({'tag': 'batch', 'start': st, 'end': ed}) + '\\n')",
            "    return [SimpleNamespace(filename='o.png', content=b'p')]",
            "client = SimpleNamespace(base_url='https://relay.tenshimomone.com', access_token='same-tok', generate_images=fake_gen)",
            "ex._generate_novelai_images(client, RenderRequest(backend='novelai', prompt='1girl'), request_interval=4.5, request_jitter=0.0)",
            "ex._generate_novelai_images(client, RenderRequest(backend='novelai', prompt='1girl'), request_interval=4.5, request_jitter=0.0)",
        ])

        fast_code = "\n".join([
            "import json, sys, time",
            "from pathlib import Path",
            "from types import SimpleNamespace",
            "import tags_machine_core.execution as ex",
            "from tags_machine_core.contracts import RenderRequest",
            "ex._NOVELAI_SHARED_STATE_DIR = Path(sys.argv[1])",
            "ex.NOVELAI_RELAY_MIN_REQUEST_INTERVAL = 0.2",
            "ex.NOVELAI_RELAY_JITTER_RANGE = (0.0, 0.0)",
            "def fake_gen(_req):",
            "    st = time.time(); time.sleep(0.10); ed = time.time()",
            "    with open(sys.argv[2], 'a', encoding='utf-8') as f:",
            "        f.write(json.dumps({'tag': 'fast', 'start': st, 'end': ed}) + '\\n')",
            "    return [SimpleNamespace(filename='o.png', content=b'p')]",
            "client = SimpleNamespace(base_url='https://relay.tenshimomone.com', access_token='same-tok', generate_images=fake_gen)",
            "ex._generate_novelai_images(client, RenderRequest(backend='novelai', prompt='1girl'), request_interval=0.2, request_jitter=0.0)",
        ])

        p_batch = subprocess.Popen([sys.executable, "-c", batch_code, str(state_dir), str(events_file)])
        time.sleep(0.4)
        p_fast = subprocess.Popen([sys.executable, "-c", fast_code, str(state_dir), str(events_file)])
        self.assertEqual(p_fast.wait(timeout=15), 0)
        self.assertEqual(p_batch.wait(timeout=15), 0)

        rows = [json.loads(line) for line in events_file.read_text().splitlines() if line.strip()]
        rows.sort(key=lambda r: r["start"])
        self.assertEqual([r["tag"] for r in rows], ["batch", "fast", "batch"])
        # fast 只等 ~0.2s 就插在两张 batch 中间完成，不被 batch 的 4.5s 阻塞
        self.assertLess(rows[1]["end"] - rows[0]["end"], 1.5)
        # batch 第 2 张从 fast 完成后依然补足了自己的 4.5s 间隔
        self.assertGreaterEqual(rows[2]["start"] - rows[1]["end"], 4.35)

    def test_relay_rpm_window_throttles_only_configured_relay_and_not_others(self):
        request = RenderRequest(backend="novelai", prompt="1girl")

        # 1. 鼠鼠中转(nai.tiaoshu.de) 配置了 rpm_limit=2, rpm_window_seconds=61.0：
        #    第 1、2 张按普通中转短冷却发，第 3 张必须等到距第 1 张发起满 61s
        mono_clock = [1000.0]
        wall_clock = [1797600000.0]
        sleeps: list[float] = []
        starts: list[float] = []

        class FakeTiaoshuClient:
            base_url = "https://nai.tiaoshu.de"
            access_token = "nai-test-rpm"

            def generate_images(self, _req):
                starts.append(wall_clock[0])
                mono_clock[0] += 10.0
                wall_clock[0] += 10.0
                return [SimpleNamespace(filename="out.png", content=b"png")]

        def fake_sleep(seconds: float) -> None:
            sleeps.append(round(seconds, 2))
            mono_clock[0] += seconds
            wall_clock[0] += seconds

        with (
            patch("tags_machine_core.execution.time.monotonic", side_effect=lambda: mono_clock[0]),
            patch("tags_machine_core.execution.time.time", side_effect=lambda: wall_clock[0]),
            patch("tags_machine_core.execution.time.sleep", side_effect=fake_sleep),
            patch("tags_machine_core.execution.random.uniform", return_value=1.0),
        ):
            for _ in range(3):
                _generate_novelai_images(FakeTiaoshuClient(), request, request_interval=3.0)

        # 图1 start=+0 end=+10; 图2 等 3.5s -> start=+13.5 end=+23.5;
        # 图3 需等到图1 start(+0) + 61s = +61s -> 从 +23.5 睡 37.5s
        self.assertEqual(sleeps, [3.5, 37.5])
        self.assertAlmostEqual(starts[2] - starts[0], 61.0, places=2)

        # 2. 未配置 rpm_limit 的星绘中转完全不受滑窗影响（第 3 张依然只等 3.5s）
        reset_novelai_throttle_state()
        sleeps_other: list[float] = []

        class FakeTenshiClient:
            base_url = "https://relay.tenshimomone.com"
            access_token = "skr_test_other"

            def generate_images(self, _req):
                mono_clock[0] += 10.0
                wall_clock[0] += 10.0
                return [SimpleNamespace(filename="out.png", content=b"png")]

        def fake_sleep_other(seconds: float) -> None:
            sleeps_other.append(round(seconds, 2))
            mono_clock[0] += seconds
            wall_clock[0] += seconds

        with (
            patch("tags_machine_core.execution.time.monotonic", side_effect=lambda: mono_clock[0]),
            patch("tags_machine_core.execution.time.time", side_effect=lambda: wall_clock[0]),
            patch("tags_machine_core.execution.time.sleep", side_effect=fake_sleep_other),
            patch("tags_machine_core.execution.random.uniform", return_value=1.0),
        ):
            for _ in range(3):
                _generate_novelai_images(FakeTenshiClient(), request, request_interval=3.0)

        self.assertEqual(sleeps_other, [3.5, 3.5])

        # 3. 关闭开关 ENABLE_RELAY_RPM_WINDOW=False 时，鼠鼠也立即退回普通冷却
        reset_novelai_throttle_state()
        sleeps_off: list[float] = []

        def fake_sleep_off(seconds: float) -> None:
            sleeps_off.append(round(seconds, 2))
            mono_clock[0] += seconds
            wall_clock[0] += seconds

        with (
            patch("tags_machine_core.execution.ENABLE_RELAY_RPM_WINDOW", False),
            patch("tags_machine_core.execution.time.monotonic", side_effect=lambda: mono_clock[0]),
            patch("tags_machine_core.execution.time.time", side_effect=lambda: wall_clock[0]),
            patch("tags_machine_core.execution.time.sleep", side_effect=fake_sleep_off),
            patch("tags_machine_core.execution.random.uniform", return_value=1.0),
        ):
            for _ in range(3):
                _generate_novelai_images(FakeTiaoshuClient(), request, request_interval=3.0)

        self.assertEqual(sleeps_off, [3.5, 3.5])


if __name__ == "__main__":
    unittest.main()
