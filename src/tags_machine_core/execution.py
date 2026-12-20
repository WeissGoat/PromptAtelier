from __future__ import annotations

import base64
from collections.abc import Callable
from concurrent.futures import CancelledError
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import random
import struct
import sys
import tempfile
import threading
import time
from typing import Any
from uuid import uuid4
import zlib

from PIL import Image

from tags_machine_core.backends import ensure_backend_can_execute
from tags_machine_core.cancellation import cancellable_lock
from tags_machine_core.clients import (
    ComfyUIClient,
    ComfyUIGenerationResult,
    ComfyUITransport,
    ProgressCallback,
    GatewayNovelAIRawClient,
    NovelAIClient,
    NovelAIImage,
    SDClient,
    sanitize_proxy_env,
)
from tags_machine_core.config import AppConfig, ResolvedComfyUITarget
from tags_machine_core.contracts import FixedRetryPolicy, GeneratedImage, GenerationResult, RenderRequest
from tags_machine_core.error_classification import (
    extract_retry_after_seconds,
    is_rate_limit_error,
)
from tags_machine_core.logging_config import get_logger
from tags_machine_core.nodes.novelai_artist import NovelAIArtistRepository
from tags_machine_core.renderers.comfyui_workflow import normalize_binding_paths
from tags_machine_core.services.novelai_relays.registry import get_registry as get_novelai_relay_registry
from tags_machine_core.services.novelai_usage import is_relay_base_url
from tags_machine_core.verification import read_image_parameters


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
CORE_PNG_INFO_KEY = "tags_machine_core"
logger = get_logger(__name__)


def save_generated_images(
    images,
    *,
    output_dir: Path,
    request: RenderRequest,
    default_format: str,
    timing: dict[str, float] | None = None,
) -> list[GeneratedImage]:
    """timing 是这次请求的耗时（秒），写进每张图的 meta 和 PNG 元数据。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    batch_id = uuid4().hex[:8]
    png_text = build_core_png_text(request, timing=timing)
    generated_images: list[GeneratedImage] = []
    for index, image in enumerate(images, start=1):
        suffix = Path(image.filename).suffix or f".{default_format}"
        filename = f"{batch_id}_{request.seed or 0}_{index:02d}{suffix}"
        path = output_dir / filename
        path.write_bytes(image.content)
        if path.suffix.lower() == ".png":
            write_png_text_chunks(path, png_text)
        meta: dict[str, Any] = {"source_filename": image.filename, "index": index, **(timing or {})}
        for attr in ("subfolder", "image_type", "node_id"):
            value = getattr(image, attr, None)
            if value:
                meta[attr] = value
        generated_images.append(
            GeneratedImage(
                path=path,
                filename=filename,
                meta=meta,
            )
        )
        logger.info("saved generated image path=%s", path)
    return generated_images


def build_core_png_text(
    request: RenderRequest,
    *,
    timing: dict[str, float] | None = None,
) -> dict[str, str]:
    core_info = {
        "schema": "tags-machine-core.png-info/v1",
        "mode": request.meta.get("mode"),
        "backend": request.backend,
        "model": request.model,
        "composer_type": request.meta.get("composer_type"),
        "composer_version": request.meta.get("composer_version"),
        "prompt_cache_key": request.meta.get("prompt_cache_key"),
        "resolution": request.meta.get("resolution"),
        "split_batch": request.meta.get("split_batch"),
        "nodes": request.meta.get("node_refs") or [],
        "source_nodes": request.meta.get("source_nodes") or [],
        "character_prompts": request.meta.get("character_prompts"),
        "novelai_render_policy": _safe_novelai_render_policy_meta(
            request.meta.get("novelai_render_policy")
        ),
        "random_nodes": request.meta.get("random_nodes") or [],
        "contract": request.meta.get("contract"),
        "render": _comfyui_render_info(request) if request.backend == "comfyui" else None,
        # 不放进 render 段：耗时每次都不同，不该算进参数 Diff。
        "timing": timing or None,
    }
    result = {
        CORE_PNG_INFO_KEY: json.dumps(_drop_none(core_info), ensure_ascii=False),
    }
    result.update(_legacy_png_text(request))
    return result


def write_png_text_chunks(path: Path, text_chunks: dict[str, str]) -> None:
    if not text_chunks:
        return
    data = path.read_bytes()
    if not data.startswith(PNG_SIGNATURE):
        return
    insert_at = _png_iend_offset(data)
    if insert_at is None:
        return
    encoded = b"".join(
        _png_text_chunk(key, value)
        for key, value in text_chunks.items()
        if key and value is not None
    )
    if not encoded:
        return
    path.write_bytes(data[:insert_at] + encoded + data[insert_at:])


def collect_png_info(images: list[GeneratedImage]) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    for image in images:
        record: dict[str, Any] = {
            "filename": image.filename,
            "path": str(image.path),
        }
        try:
            record.update(read_image_parameters(image.path))
        except Exception as exc:
            # 图片可能不是 PNG，或者后端没有写入文本参数；记录错误便于验收回放。
            record["error"] = str(exc)
        records.append(record)
    return {"images": records}


def _legacy_png_text(request: RenderRequest) -> dict[str, str]:
    result: dict[str, str] = {}
    mode = request.meta.get("mode")
    if isinstance(mode, str) and mode:
        result["mode"] = mode

    artist_ref = _first_node_ref(request, "artist")
    if artist_ref:
        result["artist"] = artist_ref

    artist_path = request.artist_payload.get("path")
    if isinstance(artist_path, str) and artist_path:
        result["artist_path"] = artist_path

    for role in ("character", "action", "background"):
        refs = _node_refs(request, role)
        if refs:
            result[role] = json.dumps(refs, ensure_ascii=False) if len(refs) > 1 else refs[0]
    return result


def _node_refs(request: RenderRequest, role: str) -> list[str]:
    refs = request.meta.get("node_refs")
    if not isinstance(refs, list):
        return []
    result: list[str] = []
    for item in refs:
        if not isinstance(item, dict) or item.get("role") != role:
            continue
        value = item.get("ref") or item.get("id")
        if value:
            result.append(str(value))
    return result


def _first_node_ref(request: RenderRequest, role: str) -> str | None:
    refs = _node_refs(request, role)
    return refs[0] if refs else None


def _comfyui_render_info(request: RenderRequest) -> dict[str, Any]:
    """ComfyUI 出的图没有 NovelAI 那样的参数块，这里记下提示词、种子、尺寸和 workflow。"""
    params = request.params
    info: dict[str, Any] = {
        "prompt": request.prompt,
        "negative_prompt": request.negative_prompt,
        "comfyui_prompt": params.get("positive_prompt"),
        "comfyui_negative_prompt": params.get("negative_prompt"),
        "prompt_format": params.get("prompt_format"),
        "seed": request.seed,
        "width": request.size.width,
        "height": request.size.height,
        "size_preset": request.meta.get("size_preset"),
        "workflow": params.get("workflow"),
        "workflow_hash": params.get("workflow_hash"),
        "target": request.meta.get("comfyui_target"),
    }
    for key in ("steps", "cfg", "sampler", "scheduler"):
        if key in params:
            info[key] = params[key]
    return {key: value for key, value in info.items() if value not in (None, "")}


def _drop_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _drop_none(item)
            for key, item in value.items()
            if item is not None and item != [] and item != {}
        }
    if isinstance(value, list):
        return [_drop_none(item) for item in value]
    return value


def _safe_novelai_render_policy_meta(value: Any) -> dict[str, Any] | None:
    """只把 renderer policy 摘要写入 PNG，避免泄露实际 reference base64。"""
    if not isinstance(value, dict):
        return None
    allowed = {
        "enabled",
        "rules",
        "source_type",
        "source_ref",
        "image_count",
        "source_sha256",
        "source_sizes",
        "strength",
        "information_extracted",
        "replaced_fields",
        "signature",
    }
    return {key: value[key] for key in allowed if key in value}


def _png_iend_offset(data: bytes) -> int | None:
    offset = len(PNG_SIGNATURE)
    while offset + 12 <= len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        chunk_type = data[offset + 4 : offset + 8]
        next_offset = offset + 12 + length
        if chunk_type == b"IEND":
            return offset
        offset = next_offset
    return None


def _png_text_chunk(key: str, value: str) -> bytes:
    raw = key.encode("latin-1") + b"\x00" + str(value).encode("utf-8")
    return _png_chunk(b"tEXt", raw)


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    checksum = zlib.crc32(chunk_type)
    checksum = zlib.crc32(data, checksum) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", checksum)


def _align_vibe_float_list(raw: Any, count: int) -> list[float] | None:
    if raw is None:
        return None
    values_in = raw if isinstance(raw, list) else [raw]
    parsed: list[float] = []
    for item in values_in:
        try:
            parsed.append(float(item))
        except (TypeError, ValueError):
            continue
    if not parsed or count <= 0:
        return None
    if len(parsed) == 1:
        return parsed * count
    if len(parsed) >= count:
        return parsed[:count]
    return parsed + [parsed[-1]] * (count - len(parsed))


def _compute_relative_vibe_strengths(
    base_strengths: list[float],
    count: int,
    vibe_override: dict[str, Any],
) -> list[float] | None:
    explicit = _align_vibe_float_list(vibe_override.get("strengths"), count)
    if explicit is not None:
        return explicit
    raw_scale = vibe_override.get("strengthScale")
    if raw_scale is None:
        raw_scale = vibe_override.get("strength_scale")
    raw_delta = vibe_override.get("strengthDelta")
    if raw_delta is None:
        raw_delta = vibe_override.get("strength_delta")
    if raw_scale is None and raw_delta is None:
        return None
    scale = float(raw_scale) if raw_scale is not None else 1.0
    delta = float(raw_delta) if raw_delta is not None else 0.0
    aligned_base = _align_vibe_float_list(base_strengths, count) or ([0.6] * count)
    return [round(min(1.0, max(0.0, s * scale + delta)), 4) for s in aligned_base]


def _clear_vibe_params(params: dict[str, Any]) -> bool:
    changed = False
    for key in (
        "reference_image_multiple",
        "reference_strength_multiple",
        "reference_information_extracted_multiple",
    ):
        if key in params:
            params.pop(key, None)
            changed = True
    return changed


def _hydrate_reference_images(
    request: RenderRequest,
    *,
    design_root: Path | None = None,
    source_reader: Callable[[Path], dict[str, Any]] | None = None,
) -> RenderRequest:
    params = dict(request.params)
    vibe_override = params.pop("vibe_override", None) or request.meta.get("vibe_override")
    disable_source_vibe = bool(params.pop("disable_source_vibe", False))
    override_mode = (
        str(vibe_override.get("mode") or "inherit").strip().lower()
        if isinstance(vibe_override, dict)
        else ("off" if disable_source_vibe else "inherit")
    )
    if disable_source_vibe:
        override_mode = "off"

    updated = (
        override_mode != "inherit"
        or "vibe_override" in request.params
        or "disable_source_vibe" in request.params
    )
    if override_mode in ("off", "artist_vibe", "image_vibe"):
        if _clear_vibe_params(params):
            updated = True

    has_ref_images = bool(params.get("reference_image_multiple"))
    has_director_images = bool(params.get("director_reference_images"))

    need_ref_hydrate = override_mode in ("inherit", "adjust_source") and not has_ref_images
    need_director_hydrate = not has_director_images and bool(params.get("director_references"))

    source_path_val = (
        request.meta.get("source_image_path")
        or params.get("source_image_path")
        or request.meta.get("template_image_path")
        or params.get("template_image_path")
        or request.meta.get("source_path")
        or params.get("source_path")
    )

    if (need_ref_hydrate or need_director_hydrate) and source_path_val:
        source_path = Path(source_path_val)
        if not source_path.is_absolute():
            source_path = (Path.cwd() / source_path).resolve()
        if source_reader is None and not source_path.is_file():
            logger.warning("source_image_path specified but file does not exist: %s", source_path)
        else:
            try:
                source_meta = (source_reader or read_image_parameters)(source_path)
                source_params = source_meta.get("parameters") or {}
            except Exception as exc:
                logger.warning("Failed to read image parameters from %s: %s", source_path, exc)
                source_params = {}

            if need_ref_hydrate and source_params.get("reference_image_multiple"):
                params["reference_image_multiple"] = list(source_params["reference_image_multiple"])
                if not params.get("reference_strength_multiple") and source_params.get("reference_strength_multiple"):
                    params["reference_strength_multiple"] = list(source_params["reference_strength_multiple"])
                if not params.get("reference_information_extracted_multiple") and source_params.get("reference_information_extracted_multiple"):
                    params["reference_information_extracted_multiple"] = list(source_params["reference_information_extracted_multiple"])
                updated = True
                logger.info(
                    "Hydrated %d reference_image_multiple from source image: %s",
                    len(params["reference_image_multiple"]),
                    source_path,
                )

            if not has_director_images and source_params.get("director_reference_images"):
                params["director_reference_images"] = list(source_params["director_reference_images"])
                for key in [
                    "director_references",
                    "director_reference_strengths",
                    "director_reference_descriptions",
                    "director_reference_information_extracted",
                    "director_reference_secondary_strengths",
                ]:
                    if key not in params and key in source_params:
                        params[key] = source_params[key]
                updated = True
                logger.info(
                    "Hydrated director_reference_images from source image: %s",
                    source_path,
                )

    if override_mode == "adjust_source" and isinstance(vibe_override, dict):
        ref_images = params.get("reference_image_multiple") or []
        ref_count = len(ref_images) if isinstance(ref_images, list) else 0
        if ref_count > 0:
            base_strengths = [
                float(x) for x in (params.get("reference_strength_multiple") or []) if x is not None
            ]
            aligned_strengths = _compute_relative_vibe_strengths(base_strengths, ref_count, vibe_override)
            if aligned_strengths is not None:
                params["reference_strength_multiple"] = aligned_strengths
                updated = True
            raw_ie = vibe_override.get("info_extracted")
            if raw_ie is None:
                raw_ie = vibe_override.get("infoExtracted")
            aligned_ie = _align_vibe_float_list(raw_ie, ref_count)
            if aligned_ie is not None:
                params["reference_information_extracted_multiple"] = aligned_ie
                updated = True

    elif override_mode == "artist_vibe" and isinstance(vibe_override, dict):
        artist_ref = str(vibe_override.get("artist_ref") or vibe_override.get("artistRef") or "").strip()
        if not artist_ref:
            raise ValueError("vibe_override mode 'artist_vibe' requires artistRef")
        raw_design_root = (
            design_root
            or vibe_override.get("design_root")
            or request.meta.get("design_root")
            or Path("design")
        )
        repo = NovelAIArtistRepository(Path(raw_design_root))
        clean_ref = artist_ref
        if not (repo.artist_root / clean_ref).exists() and clean_ref.startswith(("画风/", "画风\\")):
            clean_ref = clean_ref[3:]
        node = repo.load_node(clean_ref)
        artist_payload = node.renderers.get("novelai", {})
        artist_params = artist_payload.get("params", {}) if isinstance(artist_payload, dict) else {}
        images = [str(item) for item in (artist_params.get("reference_image_multiple") or []) if item]
        if not images:
            raise ValueError(f"artist_vibe source has no reference_image_multiple: {artist_ref}")
        ref_count = len(images)
        base_strengths = [
            float(x) for x in (artist_params.get("reference_strength_multiple") or []) if x is not None
        ]
        base_ie = [
            float(x) for x in (artist_params.get("reference_information_extracted_multiple") or []) if x is not None
        ]
        eff_strengths = (
            _compute_relative_vibe_strengths(base_strengths, ref_count, vibe_override)
            or _align_vibe_float_list(base_strengths, ref_count)
            or ([0.6] * ref_count)
        )
        raw_ie = vibe_override.get("info_extracted")
        if raw_ie is None:
            raw_ie = vibe_override.get("infoExtracted")
        eff_ie = (
            _align_vibe_float_list(raw_ie, ref_count)
            or _align_vibe_float_list(base_ie, ref_count)
            or ([1.0] * ref_count)
        )
        params["reference_image_multiple"] = images
        params["reference_strength_multiple"] = eff_strengths
        params["reference_information_extracted_multiple"] = eff_ie
        updated = True

    elif override_mode == "image_vibe" and isinstance(vibe_override, dict):
        raw_paths = vibe_override.get("paths")
        if not raw_paths and vibe_override.get("path"):
            raw_paths = [vibe_override.get("path")]
        paths_list = [str(p).strip() for p in (raw_paths or []) if str(p).strip()]
        if not paths_list:
            raise ValueError("vibe_override mode 'image_vibe' requires paths")
        encoded_images: list[str] = []
        for p_str in paths_list:
            p_obj = Path(p_str)
            if not p_obj.is_absolute():
                p_obj = (Path.cwd() / p_obj).resolve()
            if not p_obj.is_file():
                raise FileNotFoundError(f"image_vibe file not found: {p_obj}")
            raw_bytes = p_obj.read_bytes()
            if not raw_bytes:
                raise ValueError(f"image_vibe file is empty: {p_obj}")
            encoded_images.append(base64.b64encode(raw_bytes).decode("ascii"))
        ref_count = len(encoded_images)
        eff_strengths = _align_vibe_float_list(vibe_override.get("strengths"), ref_count) or ([0.6] * ref_count)
        raw_ie = vibe_override.get("info_extracted")
        if raw_ie is None:
            raw_ie = vibe_override.get("infoExtracted")
        eff_ie = _align_vibe_float_list(raw_ie, ref_count) or ([1.0] * ref_count)
        params["reference_image_multiple"] = encoded_images
        params["reference_strength_multiple"] = eff_strengths
        params["reference_information_extracted_multiple"] = eff_ie
        updated = True

    if updated:
        return request.model_copy(update={"params": params})
    return request


def execute_novelai_generation(
    config: AppConfig,
    request: RenderRequest,
    *,
    output_dir: str | Path | None,
    image_format: str,
    retry_sample: Callable[[Exception], bool] | None = None,
    retry_policy: FixedRetryPolicy | None = None,
    cancel_event: threading.Event | None = None,
    on_progress: ProgressCallback | None = None,
) -> GenerationResult:
    sanitize_proxy_env()
    access_token = config.novelai.access_token or os.environ.get(config.novelai.access_token_env)
    if not access_token:
        raise RuntimeError(
            "Missing NovelAI token: set novelai.access_token in config or "
            f"environment variable {config.novelai.access_token_env}. "
            "For local runs, copy configs/local.example.yaml to configs/local.yaml "
            "and set novelai.access_token there, or set the environment variable."
        )
    client = _novelai_executor_client(config, access_token, single_attempt=retry_policy is not None)
    output_path = Path(output_dir or config.runtime.output_dir)
    request = _hydrate_reference_images(
        request,
        design_root=getattr(getattr(config, "legacy", None), "design_root", None),
    )
    if retry_policy is not None:
        # Raw API callers may omit the seed. Resolve it once before splitting or retrying.
        seed = request.params.get("seed")
        if seed is None:
            seed = request.seed
        if seed is None or int(seed) < 0:
            seed = random.randrange(2**32 - _request_n_samples(request) + 1)
        request = request.model_copy(update={"seed": int(seed), "params": {**request.params, "seed": int(seed)}})
    requests = split_novelai_samples(request)

    def generate_sample(sample: RenderRequest, index: int):
        if retry_policy is not None:
            # Invalid local payloads fail before starting the network retry loop.
            client.build_payload(sample)
        attempt = 1
        while True:
            try:
                return _generate_novelai_images(
                    client,
                    sample,
                    request_interval=config.novelai.request_interval,
                    request_jitter=config.novelai.request_jitter,
                    fixed_retry=attempt > 1,
                    validate_images=retry_policy is not None,
                    cancel_event=cancel_event,
                )
            except CancelledError:
                raise
            except Exception as exc:
                if retry_policy is None:
                    # Legacy batch runner owns retries only for split requests.
                    if len(requests) == 1 or retry_sample is None or not retry_sample(exc):
                        raise
                    continue
                if retry_policy.max_attempts is not None and attempt >= retry_policy.max_attempts:
                    raise
                delay = retry_policy.interval_seconds
                deadline = time.monotonic() + delay
                if on_progress:
                    on_progress("retry_wait", {
                        "phase": "retry_wait", "attempt": attempt, "sample_index": index,
                        "last_error": str(exc), "next_retry_at": time.time() + delay,
                    })
            _wait_novelai_delay(max(0.0, deadline - time.monotonic()), cancel_event)
            attempt += 1
            if on_progress:
                on_progress("retry_attempt", {"phase": "retry_attempt", "attempt": attempt, "sample_index": index})

    logger.info(
        "execute_novelai_generation start model=%s split_requests=%s output_dir=%s",
        request.model,
        len(requests),
        output_path,
    )
    images: list[GeneratedImage] = []
    png_records: list[dict[str, Any]] = []
    request_bodies: list[dict[str, Any]] = []
    gateway_records: list[dict[str, Any]] = []
    for index, split_request in enumerate(requests):
        raw_images, timing = generate_sample(split_request, index)
        try:
            generated = save_generated_images(
                raw_images, output_dir=output_path, request=split_request,
                default_format=image_format, timing=timing,
            )
        except OSError as exc:
            if retry_policy is None:
                raise
            try:
                recovery = Path(tempfile.mkdtemp(prefix="novelai-recovery-"))
                for number, image in enumerate(raw_images, start=1):
                    suffix = Path(image.filename).suffix or ".img"
                    (recovery / f"image-{number}{suffix}").write_bytes(image.content)
            except OSError as recovery_error:
                raise OSError(f"{exc}；临时目录保存原图也失败：{recovery_error}") from exc
            raise OSError(f"{exc}；原图已保存在 {recovery}") from exc
        png_info = collect_png_info(generated)
        if len(requests) == 1:
            _attach_gateway_retry_records(png_info, client)
            return GenerationResult(
                backend="novelai", images=generated, request_body=client.build_payload(split_request),
                png_info=png_info, cache_hit=False,
            )
        images.extend(
            image.model_copy(
                update={
                    "meta": {
                        **image.meta,
                        "split_request_index": index,
                    }
                }
            )
            for image in generated
        )
        request_bodies.append(client.build_payload(split_request))
        _attach_gateway_retry_records(png_info, client, split_request_index=index)
        for record in png_info.get("images", []):
            if isinstance(record, dict):
                record["split_request_index"] = index
                png_records.append(record)
        gateway_records.extend(png_info.get("ai_image_gateway", []))

    return GenerationResult(
        backend="novelai",
        images=images,
        request_body={
            "split_batch": True,
            "reason": "force_n_samples_1",
            "requests": request_bodies,
        },
        png_info={
            key: value
            for key, value in {
                "images": png_records,
                "ai_image_gateway": gateway_records,
            }.items()
            if value
        },
        cache_hit=False,
    )


def _novelai_executor_client(config: AppConfig, access_token: str, *, single_attempt: bool = False):
    executor = str(config.generation.executor or "core_novelai_client")
    kwargs = {
        "access_token": access_token,
        "base_url": config.novelai.base_url,
        "timeout": config.novelai.timeout,
        "retry": 1 if single_attempt else config.novelai.retry,
        "retry_interval": config.novelai.retry_interval,
    }
    if executor == "core_novelai_client":
        return NovelAIClient(**kwargs)
    if executor == "ai_image_gateway_raw":
        return GatewayNovelAIRawClient(**kwargs)
    raise ValueError(
        "Unsupported generation.executor for NovelAI: "
        f"{executor!r}. Expected 'core_novelai_client' or 'ai_image_gateway_raw'."
    )


def _attach_gateway_retry_records(
    png_info: dict[str, Any],
    client: Any,
    *,
    split_request_index: int | None = None,
) -> None:
    retry_records = getattr(client, "last_retry_records", None)
    if not retry_records:
        return
    record: dict[str, Any] = {"retry_records": retry_records}
    if split_request_index is not None:
        record["split_request_index"] = split_request_index
    png_info.setdefault("ai_image_gateway", []).append(record)


def execute_mock_generation(
    request: RenderRequest,
    *,
    output_dir: str | Path | None,
    image_format: str,
) -> GenerationResult:
    output_path = Path(output_dir or ".")
    default_format = image_format or "png"
    requests = split_novelai_samples(request) if request.backend == "novelai" else [request]
    if len(requests) == 1:
        effective_request = requests[0]
        request_body = _mock_request_body(effective_request)
        images = save_generated_images(
            [
                NovelAIImage(
                    filename=f"mock.{default_format}",
                    content=_mock_png_bytes(effective_request),
                )
            ],
            output_dir=output_path,
            request=effective_request,
            default_format=default_format,
        )
        _write_mock_png_parameters(images, request_body)
        png_info = collect_png_info(images)
        png_info["mock"] = {
            "enabled": True,
            "reason": "batch execution_mode=mock",
        }
        return GenerationResult(
            backend=request.backend,
            images=images,
            request_body=request_body,
            png_info=png_info,
            cache_hit=False,
        )

    images: list[GeneratedImage] = []
    png_records: list[dict[str, Any]] = []
    request_bodies: list[dict[str, Any]] = []
    gateway_records: list[dict[str, Any]] = []
    for index, split_request in enumerate(requests):
        request_body = _mock_request_body(split_request)
        generated = save_generated_images(
            [
                NovelAIImage(
                    filename=f"mock.{default_format}",
                    content=_mock_png_bytes(split_request),
                )
            ],
            output_dir=output_path,
            request=split_request,
            default_format=default_format,
        )
        _write_mock_png_parameters(generated, request_body)
        images.extend(
            image.model_copy(
                update={
                    "meta": {
                        **image.meta,
                        "split_request_index": index,
                    }
                }
            )
            for image in generated
        )
        request_bodies.append(request_body)
        png_info = collect_png_info(generated)
        for record in png_info.get("images", []):
            if isinstance(record, dict):
                record["split_request_index"] = index
                png_records.append(record)

    return GenerationResult(
        backend=request.backend,
        images=images,
        request_body={
            "split_batch": True,
            "reason": "force_n_samples_1",
            "requests": request_bodies,
        },
        png_info={
            "images": png_records,
            "mock": {
                "enabled": True,
                "reason": "batch execution_mode=mock",
                "split_batch": True,
            },
        },
        cache_hit=False,
    )


def _mock_request_body(request: RenderRequest) -> dict[str, Any]:
    if request.backend == "novelai":
        return NovelAIClient(access_token="mock").build_payload(request)
    return {
        "backend": request.backend,
        "model": request.model,
        "prompt": request.prompt,
        "negative_prompt": request.negative_prompt,
        "seed": request.seed,
        "size": request.size.model_dump(mode="json"),
        "params": request.params,
    }


def _write_mock_png_parameters(images: list[GeneratedImage], request_body: dict[str, Any]) -> None:
    parameters = _mock_png_parameters(request_body)
    text = json.dumps(parameters, ensure_ascii=False)
    for image in images:
        write_png_text_chunks(Path(image.path), {"Comment": text})


def _mock_png_parameters(request_body: dict[str, Any]) -> dict[str, Any]:
    parameters = dict(request_body.get("parameters") or {})
    if request_body.get("input"):
        parameters.setdefault("prompt", request_body["input"])
    if request_body.get("model"):
        parameters.setdefault("model", request_body["model"])
    if request_body.get("action"):
        parameters.setdefault("action", request_body["action"])
    negative = parameters.get("negative_prompt")
    if negative is not None:
        parameters.setdefault("uc", negative)
    return parameters


def _mock_png_bytes(request: RenderRequest) -> bytes:
    width = max(32, min(256, int(request.size.width or 1024) // 8))
    height = max(32, min(256, int(request.size.height or 1024) // 8))
    image = Image.new("RGB", (width, height), color=(36, 40, 48))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


# 显式开关：开启后所有进程（定时跑图/视觉重构/待办处理/手动生图）按 NovelAI 账号指纹共用跨进程排队锁与冷却计时；
# 设为 False 可立即切回原纯进程内内存锁，不影响 ComfyUI 与 SD 后端。
ENABLE_CROSS_PROCESS_NOVELAI_LOCK = True

# 显式开关：访问第三方中转站（非 novelai.net）时自动启用较短冷却档；设为 False 可退回官网保守冷却档。
ENABLE_RELAY_FAST_PACING = True

# 显式开关：按 configs/novelai_relays.yaml 中各线路可选的 rpm_limit 启用跨进程滑动窗口限速；
# 仅作用于声明了 rpm_limit 的中转线路，未声明的线路与官网直连完全跳过；设 False 可全局停用。
ENABLE_RELAY_RPM_WINDOW = True

NOVELAI_MIN_REQUEST_INTERVAL = 4.0
NOVELAI_JITTER_RANGE = (1.0, 3.5)
NOVELAI_429_COOLDOWN_STEPS = (20.0, 40.0, 60.0)
NOVELAI_429_COOLDOWN_MAX = 120.0

NOVELAI_RELAY_MIN_REQUEST_INTERVAL = 2.5
NOVELAI_RELAY_JITTER_RANGE = (0.5, 2.0)
NOVELAI_RELAY_429_COOLDOWN_STEPS = (5.0, 10.0, 20.0)
NOVELAI_RELAY_429_COOLDOWN_MAX = 60.0


def _novelai_pacing_profile(is_relay: bool) -> tuple[float, tuple[float, float], tuple[float, ...], float]:
    if is_relay and ENABLE_RELAY_FAST_PACING:
        return (
            NOVELAI_RELAY_MIN_REQUEST_INTERVAL,
            NOVELAI_RELAY_JITTER_RANGE,
            NOVELAI_RELAY_429_COOLDOWN_STEPS,
            NOVELAI_RELAY_429_COOLDOWN_MAX,
        )
    return (
        NOVELAI_MIN_REQUEST_INTERVAL,
        NOVELAI_JITTER_RANGE,
        NOVELAI_429_COOLDOWN_STEPS,
        NOVELAI_429_COOLDOWN_MAX,
    )
_PROCESS_INSTANCE_ID = uuid4().hex
_NOVELAI_SHARED_STATE_DIR: Path | None = None
_novelai_request_lock = threading.Lock()
_last_novelai_request_completed_at = 0.0
_novelai_cooldown_until = 0.0
_consecutive_novelai_429 = 0
_novelai_slot_request_starts_wall: dict[str, list[float]] = {}


def _resolve_relay_rpm_limit(base_url: Any) -> tuple[int, float] | None:
    """按实际请求域名从 novelai_relays.yaml 查询该线路的滑窗限速配置；未配置则返回 None。"""
    if not ENABLE_RELAY_RPM_WINDOW or not isinstance(base_url, str) or not base_url.strip():
        return None
    try:
        relay = get_novelai_relay_registry().for_url(base_url)
    except Exception:
        return None
    if relay is None or relay.rpm_limit is None:
        return None
    return int(relay.rpm_limit), float(relay.rpm_window_seconds)


def _merge_recent_request_starts(
    slot_key: str,
    shared_state: dict[str, Any] | None,
    *,
    now_wall: float,
    window_seconds: float,
) -> list[float]:
    raw_values: list[float] = []
    for ts in _novelai_slot_request_starts_wall.get(slot_key, ()):
        if isinstance(ts, (int, float)):
            raw_values.append(float(ts))
    shared_list = (shared_state or {}).get("recent_request_starts_wall")
    if isinstance(shared_list, list):
        for ts in shared_list:
            if isinstance(ts, (int, float)):
                raw_values.append(float(ts))

    cutoff = now_wall - window_seconds
    valid = sorted(ts for ts in raw_values if cutoff < ts <= now_wall + 5.0)
    # 合并同一请求在进程内与共享文件里的重复时间戳（误差 < 0.01s 视为同一条）
    merged: list[float] = []
    for ts in valid:
        if not merged or abs(ts - merged[-1]) > 0.01:
            merged.append(ts)
    return merged


def _resolve_novelai_shared_state_dir() -> Path:
    if _NOVELAI_SHARED_STATE_DIR is not None:
        state_dir = Path(_NOVELAI_SHARED_STATE_DIR)
        state_dir.mkdir(parents=True, exist_ok=True)
        return state_dir
    project_runtime = Path(__file__).resolve().parents[3] / ".batch_runtime"
    if project_runtime.parent.is_dir():
        project_runtime.mkdir(parents=True, exist_ok=True)
        return project_runtime
    fallback = Path(tempfile.gettempdir()) / "tags_machine_novelai_slots"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _novelai_token_slot_key(client: Any) -> str:
    token = getattr(client, "access_token", None)
    base_url = getattr(client, "base_url", None)
    norm_base = str(base_url).strip().rstrip("/").lower() if isinstance(base_url, str) and base_url.strip() else ""
    if isinstance(token, str) and token.strip():
        raw = f"{norm_base}|{token.strip()}" if norm_base else token.strip()
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return "default"


def _novelai_slot_paths(slot_key: str) -> tuple[Path, Path]:
    state_dir = _resolve_novelai_shared_state_dir()
    return (
        state_dir / f"novelai_slot_{slot_key}.lock",
        state_dir / f"novelai_slot_{slot_key}.json",
    )


@contextmanager
def _cross_process_novelai_slot_lock(slot_key: str):
    if not ENABLE_CROSS_PROCESS_NOVELAI_LOCK or sys.platform == "win32":
        yield None
        return
    import fcntl

    lock_path, state_path = _novelai_slot_paths(slot_key)
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        yield state_path
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def _read_shared_novelai_state(state_path: Path | None) -> dict[str, Any]:
    if state_path is None or not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_shared_novelai_state(state_path: Path | None, payload: dict[str, Any]) -> None:
    if state_path is None:
        return
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{state_path.name}.", dir=str(state_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.replace(tmp_name, state_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except Exception as exc:
        logger.warning("Failed to persist shared NovelAI slot state %s: %s", state_path, exc)


def reset_novelai_throttle_state() -> None:
    """重置进程内 NovelAI 节流状态（主要用于单元测试隔离）。"""
    global _last_novelai_request_completed_at, _novelai_cooldown_until, _consecutive_novelai_429
    with _novelai_request_lock:
        _last_novelai_request_completed_at = 0.0
        _novelai_cooldown_until = 0.0
        _consecutive_novelai_429 = 0
        _novelai_slot_request_starts_wall.clear()
        if _NOVELAI_SHARED_STATE_DIR is not None:
            for p in Path(_NOVELAI_SHARED_STATE_DIR).glob("novelai_slot_*.json"):
                try:
                    p.unlink()
                except OSError:
                    pass


def _generate_novelai_images(
    client: NovelAIClient,
    request: RenderRequest,
    *,
    request_interval: float,
    request_jitter: float | None = None,
    fixed_retry: bool = False,
    validate_images: bool = False,
    cancel_event: threading.Event | None = None,
):
    """返回图片和耗时；耗时从发出请求算起，严格在单张完成后执行人类反应级别的安全防风控冷却。"""
    global _last_novelai_request_completed_at, _novelai_cooldown_until, _consecutive_novelai_429
    slot_key = _novelai_token_slot_key(client)
    base_url = getattr(client, "base_url", None)
    is_relay = is_relay_base_url(base_url)
    rpm_limit_spec = _resolve_relay_rpm_limit(base_url)
    _, jitter_range, cooldown_steps, cooldown_max = _novelai_pacing_profile(is_relay)
    with _wait_for_novelai_request_slot(
        request_interval,
        fixed_retry,
        cancel_event,
        slot_key=slot_key,
        is_relay=is_relay,
        request_jitter=request_jitter,
        rpm_limit_spec=rpm_limit_spec,
    ) as slot_ctx:
        state_path, shared = (
            slot_ctx if isinstance(slot_ctx, tuple) and len(slot_ctx) == 2 else (None, {})
        )
        started_at = time.monotonic()
        started_wall = time.time()
        raised_exc: Exception | None = None
        try:
            images = client.generate_images(request)
            if validate_images:
                if not images:
                    raise ValueError("NovelAI returned no images")
                for image in images:
                    with Image.open(io.BytesIO(image.content)) as decoded:
                        decoded.load()
        except Exception as exc:
            raised_exc = exc
            raise
        finally:
            # 无论成功还是报错，都必须记录请求结束时间，避免异常分支跳过冷却造成 0 秒连击。
            completed_at = time.monotonic()
            completed_wall = time.time()
            _last_novelai_request_completed_at = completed_at

            window_sec = rpm_limit_spec[1] if rpm_limit_spec else 65.0
            recent_starts = _merge_recent_request_starts(
                slot_key, shared, now_wall=completed_wall, window_seconds=window_sec + 10.0,
            )
            # 仅把未被 429 秒拒的请求发起时刻计入滑窗，防止 429 探测污染真实配额窗口
            if raised_exc is None or not is_rate_limit_error(raised_exc):
                recent_starts.append(started_wall)
            max_keep = max((rpm_limit_spec[0] * 2) if rpm_limit_spec else 8, 16)
            recent_starts = recent_starts[-max_keep:]
            _novelai_slot_request_starts_wall[slot_key] = list(recent_starts)

            from_other_process = bool(
                shared and shared.get("writer_instance") != _PROCESS_INSTANCE_ID
            )
            shared_consec_429 = int(shared.get("consecutive_429") or 0) if from_other_process else 0
            shared_cooldown_wall = float(shared.get("cooldown_until_wall") or 0.0) if from_other_process else 0.0
            if shared_cooldown_wall > completed_wall + NOVELAI_429_COOLDOWN_MAX + 30.0:
                shared_cooldown_wall = 0.0

            effective_consec_429 = max(_consecutive_novelai_429, shared_consec_429)
            next_cooldown_wall = shared_cooldown_wall

            if raised_exc is None:
                _consecutive_novelai_429 = 0
                # A fixed retry may succeed inside a cooldown still owed by ordinary jobs.
                if _novelai_cooldown_until <= completed_at:
                    _novelai_cooldown_until = 0.0
                if next_cooldown_wall <= completed_wall:
                    next_cooldown_wall = 0.0
            elif is_rate_limit_error(raised_exc):
                _consecutive_novelai_429 = effective_consec_429 + 1
                base_penalty = cooldown_steps[
                    min(_consecutive_novelai_429 - 1, len(cooldown_steps) - 1)
                ]
                hint = extract_retry_after_seconds(raised_exc)
                penalty = min(
                    cooldown_max,
                    max(base_penalty, hint or 0.0) + random.uniform(*jitter_range),
                )
                _novelai_cooldown_until = max(_novelai_cooldown_until, completed_at + penalty)
                next_cooldown_wall = max(shared_cooldown_wall, completed_wall + penalty)
                logger.warning(
                    "NovelAI 429 cooldown applied consecutive=%s penalty=%.2fs (relay=%s)",
                    _consecutive_novelai_429,
                    penalty,
                    is_relay,
                )

            _write_shared_novelai_state(
                state_path,
                {
                    "writer_instance": _PROCESS_INSTANCE_ID,
                    "writer_pid": os.getpid(),
                    "last_completed_at_wall": completed_wall,
                    "cooldown_until_wall": next_cooldown_wall,
                    "consecutive_429": _consecutive_novelai_429,
                    "recent_request_starts_wall": recent_starts,
                },
            )
        return images, {"elapsed_seconds": _seconds_since(started_at)}


def _seconds_since(started_at: float) -> float:
    return round(time.monotonic() - started_at, 1)


def comfyui_execution_seconds(history: dict[str, Any], prompt_id: str | None) -> float | None:
    """ComfyUI 服务端从开始执行到执行完的秒数，不含排队和冷启动；取自 history 里的状态消息。"""
    entry = history.get(prompt_id) if prompt_id else None
    status = entry.get("status") if isinstance(entry, dict) else None
    messages = status.get("messages") if isinstance(status, dict) else None
    if not isinstance(messages, list):
        return None
    stamps: dict[str, float] = {}
    for message in messages:
        if isinstance(message, list) and len(message) == 2 and isinstance(message[1], dict):
            timestamp = message[1].get("timestamp")
            if isinstance(timestamp, (int, float)):
                stamps[str(message[0])] = float(timestamp)
    started = stamps.get("execution_start")
    finished = stamps.get("execution_success")
    if started is None or finished is None or finished < started:
        return None
    return round((finished - started) / 1000, 1)


def _comfyui_timing(started_at: float, generated: ComfyUIGenerationResult) -> dict[str, float]:
    """elapsed_seconds 是提交到拿回图片的总时间；execution_seconds 只算 ComfyUI 实际执行。"""
    timing = {"elapsed_seconds": _seconds_since(started_at)}
    execution = comfyui_execution_seconds(generated.history, generated.prompt_id)
    if execution is not None:
        timing["execution_seconds"] = execution
    return timing


def _wait_novelai_delay(seconds: float, cancel_event: threading.Event | None) -> None:
    # Event.wait and OS sleep both bound their maximum timeout.
    while seconds > 0:
        step = min(seconds, 86400.0)
        if cancel_event is None:
            time.sleep(step)
        elif cancel_event.wait(step):
            raise CancelledError()
        seconds -= step


def _compute_novelai_slot_delay(
    request_interval: float,
    shared_state: dict[str, Any] | None,
    *,
    slot_key: str = "default",
    is_relay: bool = False,
    request_jitter: float | None = None,
    rpm_limit_spec: tuple[int, float] | None = None,
) -> tuple[float, tuple[Any, ...], bool]:
    from_other_process = bool(
        shared_state and shared_state.get("writer_instance") != _PROCESS_INSTANCE_ID
    )
    shared_last_wall = float((shared_state or {}).get("last_completed_at_wall") or 0.0) if from_other_process else 0.0
    shared_cooldown_wall = float((shared_state or {}).get("cooldown_until_wall") or 0.0) if from_other_process else 0.0

    min_interval, jitter_range, _, cooldown_max = _novelai_pacing_profile(is_relay)
    need_interval_jitter = _last_novelai_request_completed_at > 0.0 or shared_last_wall > 0.0
    if not need_interval_jitter:
        jitter = 0.0
    elif request_jitter is not None:
        jitter = random.uniform(0.0, max(0.0, float(request_jitter)))
    else:
        jitter = random.uniform(*jitter_range)
    cfg_interval = float(request_interval or 0.0)
    if is_relay and ENABLE_RELAY_FAST_PACING and cfg_interval <= NOVELAI_MIN_REQUEST_INTERVAL:
        base_interval = min_interval
    else:
        base_interval = max(min_interval, cfg_interval)

    in_proc_wait = 0.0
    if _last_novelai_request_completed_at > 0.0 or _novelai_cooldown_until > 0.0:
        in_proc_ready = (
            _last_novelai_request_completed_at + base_interval + jitter
            if _last_novelai_request_completed_at > 0.0
            else 0.0
        )
        in_proc_ready = max(in_proc_ready, _novelai_cooldown_until)
        if in_proc_ready > 0.0:
            in_proc_wait = max(0.0, in_proc_ready - time.monotonic())

    now_wall = time.time()
    shared_wait = 0.0
    if shared_last_wall > 0.0 or shared_cooldown_wall > 0.0:
        if shared_last_wall > now_wall + 5.0:
            shared_last_wall = now_wall
        if shared_cooldown_wall > now_wall + cooldown_max + 30.0:
            shared_cooldown_wall = 0.0
        shared_ready = (
            shared_last_wall + base_interval + jitter
            if shared_last_wall > 0.0
            else 0.0
        )
        shared_ready = max(shared_ready, shared_cooldown_wall)
        if shared_ready > 0.0:
            shared_wait = max(0.0, shared_ready - now_wall)

    rpm_wait = 0.0
    rpm_blocking_ts = 0.0
    if rpm_limit_spec is not None:
        rpm_limit, rpm_window = rpm_limit_spec
        active_starts = _merge_recent_request_starts(
            slot_key, shared_state, now_wall=now_wall, window_seconds=rpm_window,
        )
        if len(active_starts) >= rpm_limit:
            rpm_blocking_ts = active_starts[-rpm_limit]
            rpm_wait = max(0.0, (rpm_blocking_ts + rpm_window) - now_wall)

    delay = max(in_proc_wait, shared_wait, rpm_wait)
    strict_wait = rpm_wait > 0.0
    marker = (
        _last_novelai_request_completed_at,
        shared_last_wall,
        _novelai_cooldown_until,
        shared_cooldown_wall,
        rpm_blocking_ts,
    )
    return delay, marker, strict_wait


@contextmanager
def _wait_for_novelai_request_slot(
    request_interval: float,
    fixed_retry: bool,
    cancel_event: threading.Event | None,
    *,
    slot_key: str = "default",
    is_relay: bool = False,
    request_jitter: float | None = None,
    rpm_limit_spec: tuple[int, float] | None = None,
):
    """Hold the shared lock only during dispatch. Recheck pacing if a peer sent while we waited."""
    prev_marker = None
    while True:
        with cancellable_lock(_novelai_request_lock, cancel_event), _cross_process_novelai_slot_lock(slot_key) as state_path:
            shared = _read_shared_novelai_state(state_path)
            if fixed_retry:
                yield state_path, shared
                return
            delay, marker, strict_wait = _compute_novelai_slot_delay(
                request_interval,
                shared,
                slot_key=slot_key,
                is_relay=is_relay,
                request_jitter=request_jitter,
                rpm_limit_spec=rpm_limit_spec,
            )
            if delay <= 0 or (not strict_wait and marker == prev_marker):
                yield state_path, shared
                return
            prev_marker = marker
        logger.info(
            "NovelAI safe throttle: cooling down for %.2fs after previous generation completed...",
            delay,
        )
        _wait_novelai_delay(delay, cancel_event)


def split_novelai_samples(request: RenderRequest) -> list[RenderRequest]:
    """把 NovelAI 批量请求拆成多次单图请求，避免向 API 发送 n_samples > 1。"""
    count = _request_n_samples(request)
    if count <= 1:
        return [request]

    logger.info("split NovelAI n_samples into single requests count=%s", count)
    return [_single_novelai_sample_request(request, index, count) for index in range(count)]


def _request_n_samples(request: RenderRequest) -> int:
    value = request.params.get("n_samples", 1)
    try:
        count = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"NovelAI parameter n_samples must be an integer, got {value!r}") from None
    if count < 1:
        raise ValueError(f"NovelAI parameter n_samples must be at least 1, got {value!r}")
    return count


def _single_novelai_sample_request(
    request: RenderRequest,
    index: int,
    count: int,
) -> RenderRequest:
    params = dict(request.params)
    seed = _offset_novelai_seed(params.get("seed", request.seed), index)
    params["n_samples"] = 1
    if seed is not None:
        params["seed"] = seed

    meta = dict(request.meta)
    meta["split_batch"] = {
        "index": index,
        "count": count,
        "reason": "force_n_samples_1",
    }
    return request.model_copy(
        deep=True,
        update={
            "seed": seed if seed is not None else request.seed,
            "params": params,
            "meta": meta,
        },
    )


def _offset_novelai_seed(seed: Any, index: int) -> int | None:
    if seed is None:
        return None
    try:
        value = int(seed)
    except (TypeError, ValueError):
        raise ValueError(f"NovelAI parameter seed must be an integer, got {seed!r}") from None
    value += index
    if value > 4294967295:
        raise ValueError(f"NovelAI parameter seed must be between 0 and 4294967295, got {value!r}")
    return value


def execute_render_request(
    config: AppConfig,
    request: RenderRequest,
    *,
    output_dir: str | Path | None,
    image_format: str,
    allow_experimental_backend: bool = False,
    client_id: str | None = None,
    comfyui_no_wait: bool = False,
    comfyui_poll_interval: float | None = None,
    comfyui_max_wait_seconds: float | None = None,
    comfyui_target: str | None = None,
    on_progress: ProgressCallback | None = None,
    retry_sample: Callable[[Exception], bool] | None = None,
    retry_policy: FixedRetryPolicy | None = None,
    cancel_event: threading.Event | None = None,
) -> GenerationResult:
    if retry_policy is not None:
        retry_policy.check_backend(request.backend)
    ensure_backend_can_execute(
        request.backend,
        allow_experimental_backend=allow_experimental_backend,
        entrypoint="execute-render-request",
        experimental_flag="--allow-experimental-backend",
    )
    logger.info("execute_render_request backend=%s model=%s", request.backend, request.model)

    if request.backend == "novelai":
        retry_options = (
            {"retry_policy": retry_policy, "cancel_event": cancel_event, "on_progress": on_progress}
            if retry_policy is not None else {}
        )
        return execute_novelai_generation(
            config,
            request,
            output_dir=output_dir,
            image_format=image_format,
            retry_sample=retry_sample,
            **retry_options,
        )
    if request.backend == "comfyui":
        return execute_comfyui_generation(
            config,
            request,
            output_dir=output_dir,
            image_format=image_format,
            client_id=client_id,
            no_wait=comfyui_no_wait,
            poll_interval=comfyui_poll_interval,
            max_wait_seconds=comfyui_max_wait_seconds,
            target=comfyui_target,
            on_progress=on_progress,
        )
    if request.backend == "sd":
        return execute_sd_generation(
            config,
            request,
            output_dir=output_dir,
            image_format=image_format,
        )
    raise ValueError(f"Unsupported backend: {request.backend}")


def build_comfyui_transport(target: ResolvedComfyUITarget) -> ComfyUITransport:
    if target.transport == "native":
        return ComfyUIClient(
            base_url=target.base_url,
            timeout=target.timeout,
            retry=target.retry,
            retry_interval=target.retry_interval,
            headers=comfyui_auth_headers(target),
            prune_to_output_nodes=target.prune_to_output_nodes,
            path_style=target.path_style,
            ready_timeout=target.cold_start_wait_seconds,
        )
    raise ValueError(f"Unsupported ComfyUI transport: {target.transport!r}")


def comfyui_auth_headers(target: ResolvedComfyUITarget) -> dict[str, str]:
    auth = target.auth
    headers = dict(auth.headers)
    for header, env_name in auth.header_envs.items():
        value = os.environ.get(env_name)
        if not value:
            raise RuntimeError(
                f"Missing ComfyUI header {header} for target {target.name!r}: "
                f"set environment variable {env_name}"
            )
        headers[header] = value
    if auth.type == "bearer":
        token = auth.token or (os.environ.get(auth.token_env) if auth.token_env else None)
        if not token:
            source = (
                f"environment variable {auth.token_env}" if auth.token_env else "comfyui auth.token"
            )
            raise RuntimeError(
                f"Missing ComfyUI bearer token for target {target.name!r}: set {source}"
            )
        headers["Authorization"] = f"Bearer {token}"
    return headers


def comfyui_target_meta(target: ResolvedComfyUITarget) -> dict[str, Any]:
    return {"name": target.name, "transport": target.transport, "base_url": target.base_url}


def execute_comfyui_generation(
    config: AppConfig,
    request: RenderRequest,
    *,
    output_dir: str | Path | None,
    image_format: str,
    client_id: str | None = None,
    no_wait: bool = False,
    poll_interval: float | None = None,
    max_wait_seconds: float | None = None,
    target: str | None = None,
    on_progress: ProgressCallback | None = None,
) -> GenerationResult:
    resolved = config.comfyui.resolve_target(target)
    if no_wait and not resolved.allow_no_wait:
        raise ValueError(
            f"ComfyUI target {resolved.name!r} sets allow_no_wait: false; an unpolled prompt "
            "can be lost when the serverless instance scales down, so run without "
            "--comfyui-no-wait"
        )
    transport = build_comfyui_transport(resolved)
    output_path = Path(output_dir or config.runtime.output_dir)
    # 运行位置写进每张图的请求，PNG 元数据和归档里能看到在哪出的图。
    requests = [
        item.model_copy(update={"meta": {**item.meta, "comfyui_target": resolved.name}})
        for item in split_comfyui_samples(request)
    ]
    effective_poll_interval = resolved.poll_interval if poll_interval is None else poll_interval
    effective_max_wait = (
        resolved.max_wait_seconds if max_wait_seconds is None else max_wait_seconds
    )
    target_meta = comfyui_target_meta(resolved)
    logger.info(
        "execute_comfyui_generation start target=%s transport=%s workflow=%s "
        "split_requests=%s output_dir=%s",
        resolved.name,
        resolved.transport,
        request.params.get("workflow"),
        len(requests),
        output_path,
    )
    if len(requests) > 1:
        return _execute_split_comfyui_generation(
            transport=transport,
            requests=requests,
            output_dir=output_path,
            image_format=image_format,
            client_id=client_id,
            no_wait=no_wait,
            poll_interval=effective_poll_interval,
            max_wait_seconds=effective_max_wait,
            target_meta=target_meta,
            on_progress=on_progress,
        )

    effective_request = requests[0]
    prepared = transport.prepare(effective_request)
    if no_wait:
        queued = transport.queue(prepared, client_id=client_id, on_progress=on_progress)
        images: list[GeneratedImage] = []
        comfyui_meta = {"prompt_id": queued.prompt_id, "queue_raw": queued.raw}
    else:
        started_at = time.monotonic()
        generated = transport.run(
            prepared,
            client_id=client_id,
            poll_interval=effective_poll_interval,
            max_wait_seconds=effective_max_wait,
            on_progress=on_progress,
        )
        images = save_generated_images(
            generated.images,
            output_dir=output_path,
            request=effective_request,
            default_format=image_format,
            timing=_comfyui_timing(started_at, generated),
        )
        comfyui_meta = {
            "prompt_id": generated.prompt_id,
            "queue_raw": generated.queue_raw,
            "history": generated.history,
        }
    comfyui_meta["target"] = target_meta
    comfyui_meta["workflow_preparation"] = prepared.summary()
    png_info = collect_png_info(images)
    png_info["comfyui"] = comfyui_meta
    return GenerationResult(
        backend="comfyui",
        images=images,
        request_body=transport.payload(prepared, client_id=client_id),
        png_info=png_info,
        cache_hit=False,
    )


def _execute_split_comfyui_generation(
    *,
    transport: ComfyUITransport,
    requests: list[RenderRequest],
    output_dir: Path,
    image_format: str,
    client_id: str | None,
    no_wait: bool,
    poll_interval: float,
    max_wait_seconds: float | None,
    target_meta: dict[str, Any],
    on_progress: ProgressCallback | None = None,
) -> GenerationResult:
    images: list[GeneratedImage] = []
    png_records: list[dict[str, Any]] = []
    request_bodies: list[dict[str, Any]] = []
    prompt_records: list[dict[str, Any]] = []
    preparation_summary: dict[str, Any] | None = None

    for index, split_request in enumerate(requests):
        sample_progress = _sample_progress(on_progress, index, len(requests))
        prepared = transport.prepare(split_request)
        if preparation_summary is None:
            preparation_summary = prepared.summary()
        if no_wait:
            queued = transport.queue(prepared, client_id=client_id, on_progress=sample_progress)
            request_bodies.append(transport.payload(prepared, client_id=client_id))
            prompt_records.append({"split_request_index": index, "prompt_id": queued.prompt_id})
            continue

        started_at = time.monotonic()
        generated = transport.run(
            prepared,
            client_id=client_id,
            poll_interval=poll_interval,
            max_wait_seconds=max_wait_seconds,
            on_progress=sample_progress,
        )
        generated_images = save_generated_images(
            generated.images,
            output_dir=output_dir,
            request=split_request,
            default_format=image_format,
            timing=_comfyui_timing(started_at, generated),
        )
        images.extend(
            image.model_copy(
                update={
                    "meta": {
                        **image.meta,
                        "split_request_index": index,
                        "prompt_id": generated.prompt_id,
                    }
                }
            )
            for image in generated_images
        )
        request_bodies.append(transport.payload(prepared, client_id=client_id))
        prompt_records.append(
            {
                "split_request_index": index,
                "prompt_id": generated.prompt_id,
                "queue_raw": generated.queue_raw,
                "history": generated.history,
            }
        )
        png_info = collect_png_info(generated_images)
        for record in png_info.get("images", []):
            if isinstance(record, dict):
                record["split_request_index"] = index
                record["prompt_id"] = generated.prompt_id
                png_records.append(record)

    return GenerationResult(
        backend="comfyui",
        images=images,
        request_body={
            "split_batch": True,
            "reason": "force_n_samples_1",
            "requests": request_bodies,
        },
        png_info={
            "images": png_records,
            "comfyui": {
                "split_batch": True,
                "target": target_meta,
                "workflow_preparation": preparation_summary,
                "requests": prompt_records,
            },
        },
        cache_hit=False,
    )


def _sample_progress(
    on_progress: ProgressCallback | None,
    index: int,
    count: int,
) -> ProgressCallback | None:
    if on_progress is None:
        return None

    def report(event: str, payload: dict[str, Any]) -> None:
        on_progress(event, {**payload, "sample_index": index, "sample_count": count})

    return report


def split_comfyui_samples(request: RenderRequest) -> list[RenderRequest]:
    count = _request_n_samples_for_backend(request, backend="ComfyUI")
    if count <= 1:
        return [request]

    logger.info("split ComfyUI n_samples into single requests count=%s", count)
    return [_single_comfyui_sample_request(request, index, count) for index in range(count)]


def _single_comfyui_sample_request(
    request: RenderRequest,
    index: int,
    count: int,
) -> RenderRequest:
    params = dict(request.params)
    seed = _offset_comfyui_seed(params.get("seed", request.seed), index)
    params["n_samples"] = 1
    if seed is not None:
        params["seed"] = seed
        params["node_overrides"] = _comfyui_seed_overrides(params, seed)

    meta = dict(request.meta)
    meta["split_batch"] = {
        "index": index,
        "count": count,
        "reason": "force_n_samples_1",
    }
    return request.model_copy(
        deep=True,
        update={
            "seed": seed if seed is not None else request.seed,
            "params": params,
            "meta": meta,
        },
    )


def _request_n_samples_for_backend(request: RenderRequest, *, backend: str) -> int:
    value = request.params.get("n_samples", 1)
    try:
        count = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{backend} parameter n_samples must be an integer, got {value!r}") from None
    if count < 1:
        raise ValueError(f"{backend} parameter n_samples must be at least 1, got {value!r}")
    return count


def _offset_comfyui_seed(seed: Any, index: int) -> int | None:
    if seed is None:
        return None
    try:
        value = int(seed)
    except (TypeError, ValueError):
        raise ValueError(f"ComfyUI parameter seed must be an integer, got {seed!r}") from None
    if value < 0:
        return value
    return value + index


def _comfyui_seed_overrides(params: dict[str, Any], seed: int) -> dict[str, Any]:
    overrides = dict(params.get("node_overrides") or {})
    comfyui_inputs = params.get("comfyui_inputs")
    if not isinstance(comfyui_inputs, dict):
        return overrides
    inputs = comfyui_inputs.get("inputs")
    if not isinstance(inputs, dict) or "seed" not in inputs:
        return overrides
    for path in normalize_binding_paths(inputs["seed"], source="comfyui_inputs.inputs.seed"):
        overrides[path] = seed
    return overrides


def execute_sd_generation(
    config: AppConfig,
    request: RenderRequest,
    *,
    output_dir: str | Path | None,
    image_format: str,
) -> GenerationResult:
    client = SDClient(
        base_url=config.sd.base_url,
        timeout=config.sd.timeout,
    )
    started_at = time.monotonic()
    raw_images = client.generate_images(request)
    images = save_generated_images(
        raw_images,
        output_dir=Path(output_dir or config.runtime.output_dir),
        request=request,
        default_format=image_format,
        timing={"elapsed_seconds": _seconds_since(started_at)},
    )
    return GenerationResult(
        backend="sd",
        images=images,
        request_body=client.build_payload(request),
        png_info=collect_png_info(images),
        cache_hit=False,
    )
