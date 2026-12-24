from __future__ import annotations

import copy
import math
import random
import re
from pathlib import Path
from typing import Any

from tags_machine_core.contracts import PromptBundle, RenderRequest, RenderSize
from tags_machine_core.logging_config import get_logger
from tags_machine_core.nodes.models import NodeDocument
from tags_machine_core.nodes.novelai_artist import NovelAIArtist
from tags_machine_core.nodes.resolved import ResolvedNodeSet
from tags_machine_core.policies.tokens import parse_prompt_token
from tags_machine_core.policies.config import PolicyTarget, PromptPolicyConfig
from tags_machine_core.policies.rendering.novelai import NovelAIRenderPolicyPipeline
from tags_machine_core.renderers.common import (
    contract_trace_meta,
    renderer_artist_payload,
    renderer_artist_prompt_parts,
)
from tags_machine_core.renderers.negative_prompt import NegativePromptFilter, positive_tag_keys
from tags_machine_core.renderers.sizes import resolve_render_size


logger = get_logger(__name__)

NovelAIArtistInput = NovelAIArtist | NodeDocument | dict[str, Any] | None

_SEED_RANDOM = random.SystemRandom()
_NOVELAI_SEED_MIN = 0
_NOVELAI_SEED_MAX = 4294967295
_NOVELAI_MAX_IMAGE_PIXELS = 1024 * 3072

LEGACY_NAI4_QUALITY_PROMPT = ",::,very aesthetic, masterpiece, no text"
LEGACY_DEFAULT_NEGATIVE_PROMPT = (
    "lowres, {bad}, error, fewer, extra, missing, worst quality, jpeg artifacts, "
    "bad quality, watermark, unfinished, displeasing, chromatic aberration, signature, "
    "extra digits, artistic error, username, scan, [abstract], lowres, {bad}, error, "
    "fewer, extra, missing, worst quality, jpeg artifacts, bad quality, watermark, "
    "unfinished, displeasing, chromatic aberration, signature, extra digits, "
    "artistic error, username, scan, [abstract], bad anatomy, body writing, bad hands, "
    "worst quality, low quality, normal quality, mutation, mutated, extra limb, "
    "poorly drawn hands, missing limb, floating limbs, disconnected limbs, malformed hands, "
    "long neck, long body, extra fingers, mosaic, bad faces, bad face, bad eyes, "
    "bad feet, extra toes,censored"
)
DEFAULT_CHARACTER_CENTERS = [{"x": 0.5, "y": 0.5}]
MALE_CHARACTER_CAPTION = "boy, "

# 角色块起始 `::character A:`（允许 `::` 后带可选空格，如 `:: characterA:`）
_CHARACTER_BLOCK_START_RE = re.compile(r"(?<![\d.])::\s*character\s*([A-Za-z0-9_]+)\s*:", re.IGNORECASE)
# 角色块闭合 `::`：后面只能跟「下一个角色块」或「串尾/串尾逗号」。
# 逗号后若是权重语法（1.2::tag::）则不算闭合，否则 `face in ass::,1.2::sweating` 会被截断。
_CHARACTER_BLOCK_CLOSE_RE = re.compile(
    r"\s*::(?=\s*(?:,\s*(?!\d+(?:\.\d+)?\s*::)|::\s*character|$))",
    re.IGNORECASE,
)
# 画风角色块起始 `:: character:girl, ...::` 或 `::character: ...::`（冒号紧跟 character 后）
_STYLE_CHARACTER_BLOCK_START_RE = re.compile(r"(?<![\d.])::\s*character\s*:", re.IGNORECASE)
_STYLE_CHARACTER_TARGET_RE = re.compile(r"^girl(?:\s*,\s*|$)", re.IGNORECASE)
_NUMERIC_WEIGHT_OPENER_AT_END_RE = re.compile(r"-?\d+(?:\.\d+)?$")


def _join_prompt_parts(*parts: str | list[str] | None) -> str:
    items: list[str] = []
    for part in parts:
        if not part:
            continue
        if isinstance(part, list):
            items.extend(str(item).strip(" ,") for item in part if str(item).strip(" ,"))
        else:
            text = str(part).strip(" ,")
            if text:
                items.append(text)
    return ", ".join(items)


def _join_legacy_prompt_parts(*parts: str | list[str] | None) -> str:
    items: list[str] = []
    for part in parts:
        if not part:
            continue
        if isinstance(part, list):
            items.extend(_legacy_prompt_tags(",".join(str(item) for item in part)))
            continue
        text = str(part).strip()
        if text in {"", ","}:
            continue
        items.extend(_legacy_prompt_tags(text.strip(",").strip()))
    return f"{','.join(items)}," if items else ""


def _legacy_prompt_tags(text: str) -> list[str]:
    return [item.strip() for item in text.split(",") if item.strip()]


def _extract_character_blocks(text: str) -> tuple[str, list[dict[str, Any]]]:
    """提取 ::character X: ... :: 语法块，并返回分离后的 base prompt 和 blocks。

    闭合定界符必须是真的 `::`（后面跟下一个角色块或串尾），否则块内容里合法的
    权重语法（`1.2::tag::`）会被误当成闭合。找不到闭合时退回旧行为：吃到下一个
    角色块或串尾。
    """
    blocks: list[dict[str, Any]] = []
    spans: list[tuple[int, int]] = []
    cursor = 0
    while True:
        start_match = _CHARACTER_BLOCK_START_RE.search(text, cursor)
        if start_match is None:
            break
        content_start = start_match.end()
        close_match = _CHARACTER_BLOCK_CLOSE_RE.search(text, content_start)
        if close_match is not None:
            content_end = close_match.start()
            span_end = close_match.end()
        else:
            next_start = _CHARACTER_BLOCK_START_RE.search(text, content_start)
            content_end = next_start.start() if next_start is not None else len(text)
            span_end = content_end
        cursor = max(span_end, content_start)

        block_id = start_match.group(1).strip()
        raw_val = text[content_start:content_end].strip()
        # 清理可能残留的末尾定界符
        content = re.sub(r"::+$", "", raw_val).strip()
        content = re.sub(r"::+$", "", content).strip().rstrip(",")
        content = re.sub(r"\s*::$", "", content).strip().rstrip(",")
        tags = [t.strip() for t in content.split(",") if t.strip()]
        gender = "female" if _is_girl_character_tags(tags) else "male"
        blocks.append({
            "id": block_id,
            "raw_content": content,
            "tags": tags,
            "gender": gender,
        })
        spans.append((start_match.start(), span_end))

    if not blocks:
        return text, []

    # 从 base_text 中移除整个 ::character 区域（角色块按约定连续排在串尾）
    first_start = spans[0][0]
    last_end = spans[-1][1]
    # 同时吃掉结尾可能存在的闭合 ::
    tail_match = re.match(r"\s*::", text[last_end:])
    if tail_match:
        last_end += tail_match.end()
    head = text[:first_start].strip().rstrip(",").strip()
    tail = text[last_end:].strip().lstrip(",").strip().rstrip(",")
    base_text = ", ".join(part for part in (head, tail) if part)

    return base_text, blocks


def _find_style_character_block_end(text: str, content_start: int) -> tuple[int, int]:
    """寻找画风角色块闭合 `::` 的位置，正确跳过内部成对数值权重 `1.2::tag::`。"""
    next_style = _STYLE_CHARACTER_BLOCK_START_RE.search(text, content_start)
    next_action = _CHARACTER_BLOCK_START_RE.search(text, content_start)
    limits = [m.start() for m in (next_style, next_action) if m is not None]
    limit = min(limits) if limits else len(text)

    depth = 0
    last_bare_close: int | None = None
    pos = content_start
    while pos < limit - 1:
        if text.startswith("::", pos):
            if _NUMERIC_WEIGHT_OPENER_AT_END_RE.search(text[:pos]):
                depth += 1
            elif depth > 0:
                depth -= 1
                last_bare_close = pos + 2
            else:
                return pos, pos + 2
            pos += 2
            continue
        pos += 1

    if last_bare_close is not None:
        return last_bare_close - 2, last_bare_close
    return limit, limit


def _extract_style_character_blocks(text: str) -> tuple[str, list[str]]:
    """提取画风中的 `::character: ...::` / `:: character:girl, ...::` 块。

    返回 (剥离后的普通提示词, 提取出的 girl 角色块画风词列表)。
    """
    if not text or not _STYLE_CHARACTER_BLOCK_START_RE.search(text):
        return text, []

    style_blocks: list[str] = []
    spans: list[tuple[int, int]] = []
    cursor = 0
    while True:
        start_match = _STYLE_CHARACTER_BLOCK_START_RE.search(text, cursor)
        if start_match is None:
            break
        content_start = start_match.end()
        content_end, span_end = _find_style_character_block_end(text, content_start)
        cursor = max(span_end, content_start)

        content = text[content_start:content_end].strip(" ,")
        if span_end == content_end:
            content = re.sub(r"\s*::+$", "", content).strip(" ,")
        content = _STYLE_CHARACTER_TARGET_RE.sub("", content).strip(" ,")
        if content:
            style_blocks.append(content)
        spans.append((start_match.start(), span_end))

    if not spans:
        return text, []

    pieces: list[str] = []
    prev = 0
    for span_start, span_end in spans:
        segment = text[prev:span_start].strip(" ,")
        if segment:
            pieces.append(segment)
        prev = span_end
    tail = text[prev:].strip(" ,")
    if tail:
        pieces.append(tail)
    return ", ".join(pieces), style_blocks


def _extract_style_character_blocks_from_parts(parts: list[str]) -> tuple[list[str], list[str]]:
    cleaned_parts: list[str] = []
    style_blocks: list[str] = []
    for part in parts:
        cleaned, blocks = _extract_style_character_blocks(str(part))
        if cleaned.strip(" ,"):
            cleaned_parts.append(cleaned.strip(" ,"))
        style_blocks.extend(blocks)
    return cleaned_parts, style_blocks


def _strip_weight_wrappers(tag: str) -> str:
    text = tag.strip().lower()
    text = re.sub(r"^-?\d+(?:\.\d+)?::", "", text)
    text = re.sub(r"::$", "", text)
    return re.sub(r"^[\[\]{}()]+|[\[\]{}()]+$", "", text).strip()


def _is_girl_character_tags(tags: list[str]) -> bool:
    normalized = [_strip_weight_wrappers(t) for t in tags if _strip_weight_wrappers(t)]
    is_male = any(
        t in ("boy", "man", "male", "1boy", "fat man", "faceless male", "males", "boys", "men")
        or "boy" in t.split()
        or "man" in t.split()
        for t in normalized
    )
    is_female = any(
        t in ("girl", "woman", "female", "1girl", "girls", "women")
        or "girl" in t.split()
        or "woman" in t.split()
        for t in normalized
    )
    return not (is_male and not is_female)


def _is_girl_character_caption(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped:
        return False
    tags = [t.strip() for t in stripped.split(",") if t.strip()]
    return _is_girl_character_tags(tags)


def _append_style_to_caption(caption_text: str, style_tags: list[str], *, legacy_artist: bool) -> str:
    compact_legacy = legacy_artist and (", " not in caption_text) and ("," in caption_text)
    if compact_legacy:
        return _join_legacy_prompt_parts(caption_text, style_tags).rstrip(",")
    return _join_prompt_parts(caption_text, *style_tags)


def _merge_style_tags_into_base(positive: str, style_tags: list[str], *, legacy_artist: bool) -> str:
    if not style_tags:
        return positive
    base_region, character_region = _split_character_region(positive)
    quality_tail = ""
    if legacy_artist:
        quality_match = re.search(r",+::,\s*very aesthetic\b", base_region)
        if quality_match:
            quality_tail = "," + base_region[quality_match.start() :].lstrip(",")
            base_region = base_region[: quality_match.start()].rstrip(" ,")
    if legacy_artist:
        merged_base = _join_legacy_prompt_parts(base_region, style_tags)
        if quality_tail:
            merged_base = f"{merged_base.rstrip(',')}{quality_tail}"
    else:
        merged_base = _join_prompt_parts(base_region, *style_tags)
    if character_region:
        return _join_prompt_parts(merged_base, character_region)
    return merged_base


def _split_character_region(text: str) -> tuple[str, str]:
    """把含 `::character X: ... ::` 的 prompt 切成 (base 区, 分角色区)。

    NAI 会把最后一个角色块闭合 `::` 之后的文本并入该角色框，所以画风后缀与质量词
    必须落在 base 区，不能追加在整串末尾。
    """
    match = _CHARACTER_BLOCK_START_RE.search(text or "")
    if match is None:
        return text, ""
    return text[:match.start()].rstrip(" ,"), text[match.start():].strip()


def _compose_positive_with_character_blocks(
    *,
    prefix: str | list[str] | None,
    positive: str | None,
    suffix: str | list[str] | None,
    quality: str = "",
    legacy: bool,
) -> str:
    """按「prefix + base + suffix + quality + 分角色区」拼装正向 prompt。

    只要 prompt 里出现 `::character X: ... ::`，画风后缀与质量词就必须插到首个
    角色块之前：NAI 把最后一个角色块闭合 `::` 之后的内容归进该角色框，直接追加
    在串尾会让质量词变成最后一个角色的 caption（实测 Character 3 尾部出现
    `::,very aesthetic,masterpiece,no text`）。
    """
    joiner = _join_legacy_prompt_parts if legacy else _join_prompt_parts
    text = str(positive or "")
    base_region, character_region = _split_character_region(text)
    if not character_region:
        return joiner(prefix, text, suffix, quality)
    return joiner(prefix, base_region, suffix, quality, character_region)


def _dedupe_prompt_tags(values: Any) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    if not isinstance(values, list):
        return result
    for item in values:
        tag = str(item).strip()
        if not tag or tag in seen:
            continue
        seen.add(tag)
        result.append(tag)
    return result


def _rejoin_prompt_tags(tags: list[str], *, legacy_artist: bool) -> str:
    if legacy_artist:
        return _join_legacy_prompt_parts(tags)
    return _join_prompt_parts(tags)


class NovelAIRenderAdapter:
    """把 PromptBundle 转成现代 NovelAI 请求参数，但不负责联网。"""

    backend = "novelai"

    def __init__(
        self,
        render_policy_pipeline: NovelAIRenderPolicyPipeline | None = None,
    ) -> None:
        self.render_policy_pipeline = render_policy_pipeline or NovelAIRenderPolicyPipeline()

    def build_request(
        self,
        bundle: PromptBundle,
        seed: int | None = None,
        width: int = 1024,
        height: int = 1024,
        model: str = "nai-diffusion-4-5-full",
        action: str = "generate",
        params: dict[str, Any] | None = None,
        artist: NovelAIArtistInput = None,
        resolved_nodes: ResolvedNodeSet | None = None,
        prompt_policy: PromptPolicyConfig | None = None,
        design_root: str | None = None,
        policy_relative_to: str | None = None,
        policy_target: PolicyTarget = "script",
    ) -> RenderRequest:
        artist = self._resolve_artist(artist, resolved_nodes)
        artist_payload = self._artist_payload(artist)
        artist_params = self._artist_params(artist, artist_payload)
        # params.size（random / portrait / landscape / square / custom）按画风的预设定宽高，见 renderers/sizes.py。
        width, height, size_preset, render_params = resolve_render_size(
            artist_payload,
            {**artist_params, **(params or {})},
            width=width,
            height=height,
            rng=_SEED_RANDOM,
        )
        model = self._resolve_model(
            default_model=model,
            artist_payload=artist_payload,
            artist_params=artist_params,
            params=render_params,
        )
        render_params.pop("model", None)
        negative_filter = NegativePromptFilter(
            prompt_policy, policy_target, str(artist_payload.get("artist_ref") or "")
        )
        final_params = self._build_parameters(
            bundle=bundle,
            negative_filter=negative_filter,
            artist=artist,
            artist_payload=artist_payload,
            seed=seed,
            width=width,
            height=height,
            params=render_params,
            model=model,
            resolved_nodes=resolved_nodes,
        )
        logger.info(
            "NovelAIRenderAdapter built parameters model=%s size=%sx%s composer=%s legacy_artist=%s",
            model,
            width,
            height,
            bundle.meta.composer_type,
            isinstance(artist, NovelAIArtist) or bool(artist_payload.get("legacy_compat")),
        )
        prompt = final_params["prompt"]
        negative_prompt = final_params["negative_prompt"]
        character_prompt_meta = final_params.pop("_character_prompt_meta", None)
        if isinstance(character_prompt_meta, dict) and not character_prompt_meta:
            character_prompt_meta = None

        meta = {
            "action": action,
            "composer_type": bundle.meta.composer_type,
            "composer_version": bundle.meta.composer_version,
            "character_scope": bundle.meta.composition.character_scope,
            "prompt_cache_key": bundle.cache.cache_key,
        }
        if negative_filter.trace:
            meta["novelai_render_policy_trace"] = negative_filter.trace
        trace_meta = self._node_trace_meta(bundle, resolved_nodes)
        if trace_meta:
            meta.update(trace_meta)
        meta.update(contract_trace_meta(bundle))
        if size_preset is not None:
            meta["size_preset"] = size_preset
        if character_prompt_meta:
            meta["character_prompts"] = character_prompt_meta
            logger.info(
                "NovelAIRenderAdapter character prompts enabled meta=%s",
                character_prompt_meta,
            )
        else:
            logger.trace("NovelAIRenderAdapter character prompts not applied")

        request = RenderRequest(
            backend=self.backend,
            prompt=prompt,
            negative_prompt=negative_prompt,
            model=model,
            seed=seed,
            size=RenderSize(width=width, height=height),
            params=final_params,
            artist_payload=artist_payload,
            meta=meta,
        )
        if prompt_policy is None:
            return request
        return self.render_policy_pipeline.apply(
            request,
            bundle=bundle,
            resolved_nodes=resolved_nodes,
            policy=prompt_policy,
            target=policy_target,
            design_root=Path(design_root).resolve() if design_root else None,
            policy_relative_to=(
                Path(policy_relative_to).resolve() if policy_relative_to else None
            ),
        )

    def _build_parameters(
        self,
        bundle: PromptBundle,
        negative_filter: NegativePromptFilter,
        artist: NovelAIArtistInput,
        artist_payload: dict[str, Any],
        seed: int | None,
        width: int,
        height: int,
        params: dict[str, Any],
        model: str | None = None,
        resolved_nodes: ResolvedNodeSet | None = None,
    ) -> dict[str, Any]:
        artist_prompt = self._artist_prompt_parts(artist, artist_payload)
        prompt_mode = str(params.get("prompt_mode", "compose"))
        legacy_artist = isinstance(artist, NovelAIArtist) or bool(artist_payload.get("legacy_compat"))
        style_char_tags: list[str] = []
        if prompt_mode == "legacy-final":
            # 旧 run_action 对比时，PNG 里已经有最终 prompt；这里不能再叠加画风和质量词。
            positive = bundle.prompt.positive.strip()
            negative = (
                bundle.prompt.negative.strip()
                if bundle.prompt.negative
                else self._legacy_negative_prompt(
                    bundle=bundle,
                    artist_prompt=artist_prompt,
                )
            )
        else:
            cleaned_prefix, prefix_style_chars = _extract_style_character_blocks_from_parts(
                artist_prompt["prompt_prefix"]
            )
            cleaned_suffix, suffix_style_chars = _extract_style_character_blocks_from_parts(
                artist_prompt["prompt_suffix"]
            )
            cleaned_bundle_positive, bundle_style_chars = _extract_style_character_blocks(
                bundle.prompt.positive
            )
            flags = set(artist_payload.get("flags") or [])
            quality = ""
            if legacy_artist and not flags.intersection({"not_quailty_prompts", "not_quality_prompts"}):
                quality = LEGACY_NAI4_QUALITY_PROMPT

            # 先按来源过滤，再合并画风与正文。角色块里的画风词和用户词也要分开。
            # 只对条件匹配拆出角色正文，避免块首、块尾的标签带上 :: 定界符。
            body, blocks = _extract_character_blocks(cleaned_bundle_positive)
            user_prompts = [body, *bundle_style_chars, *(block["raw_content"] for block in blocks)]
            character_config = params.get("character_prompts")
            if isinstance(character_config, dict) and character_config.get("mode") == "explicit":
                user_prompts.extend(
                    str(item.get("positive") or "")
                    for item in character_config.get("captions") or [] if isinstance(item, dict)
                )
            parts = negative_filter.artist_positive(
                user_prompts,
                artist_prefix=cleaned_prefix,
                artist_suffix=cleaned_suffix,
                artist_quality=[quality],
                artist_character=[*prefix_style_chars, *suffix_style_chars],
            )
            style_char_tags = [tag for tag in parts["artist_character"] if tag] + bundle_style_chars
            positive = _compose_positive_with_character_blocks(
                prefix=parts["artist_prefix"],
                positive=cleaned_bundle_positive,
                suffix=parts["artist_suffix"],
                quality=parts["artist_quality"][0],
                legacy=legacy_artist,
            )
            if legacy_artist:
                negative = self._legacy_negative_prompt(
                    bundle=bundle,
                    artist_prompt=artist_prompt,
                )
            else:
                negative = _join_prompt_parts(
                    bundle.prompt.negative,
                    artist_prompt["negative_prompt"],
                    artist_prompt["after_negative_prompt"],
                )

        # 兼容仅提供 uc 的调用方。提前取回退值，避免过滤至空后客户端再次取旧值。
        negative = negative or str(params.get("uc") or "")
        if legacy_artist:
            positive = self._legacy_runtime_clean_positive(
                positive,
                artist_payload=artist_payload,
            )
            negative = self._legacy_runtime_clean_negative(negative)

        (
            positive,
            negative,
            char_captions,
            negative_char_captions,
            character_prompt_meta,
        ) = self._apply_character_prompts(
            bundle=bundle,
            positive=positive,
            negative=negative,
            model=model,
            params=params,
            resolved_nodes=resolved_nodes,
            legacy_artist=legacy_artist,
            style_char_tags=style_char_tags,
            artist_payload=artist_payload,
        )

        # 画风和角色已合并，在生成 uc、V4 caption、characterPrompts 等副本前统一处理。
        if prompt_mode != "legacy-final" and (negative or negative_char_captions or negative_filter.rules):
            base_keys = positive_tag_keys(positive)
            all_keys = base_keys.copy()
            pairs = zip(char_captions, negative_char_captions, strict=True)
            for index, (caption, uc) in enumerate(pairs):
                character_keys = positive_tag_keys(caption["char_caption"])
                all_keys.update(character_keys)
                # 其他角色的特征可能正是当前角色要排除的内容。
                uc["char_caption"] = negative_filter.apply(
                    uc["char_caption"], base_keys | character_keys, character_index=index
                )
            negative = negative_filter.apply(negative, all_keys)

        width = _validate_int_parameter("width", width, minimum=64, maximum=49152)
        height = _validate_int_parameter("height", height, minimum=64, maximum=49152)
        # 容量为 0 表示该分辨率本身超出 NovelAI 支持范围，即使只出一张也不可用。
        if _max_samples_per_request(width, height) < 1:
            raise ValueError(
                f"NovelAI image size {width}x{height} exceeds "
                f"{_NOVELAI_MAX_IMAGE_PIXELS} pixels"
            )
        sampler = params.get("sampler", "k_dpmpp_2s_ancestral" if legacy_artist else "k_euler")
        scheduler = params.get("noise_schedule", params.get("scheduler", "native"))
        is_nai5 = str(model or "").startswith("nai-diffusion-5")
        if is_nai5:
            # V5 强制 karras 调度器，与参考项目 Auto-NovelAI-Refactor 对齐。
            scheduler = "karras"
        if sampler == "ddim":
            sampler = "ddim_v3"
        resolved_seed = _resolve_seed(seed, params.get("seed"))
        extra_noise_seed = _resolve_extra_noise_seed(params.get("extra_noise_seed"), resolved_seed)
        scale = _validate_number_parameter(
            "scale",
            params.get("scale", 6.0 if legacy_artist else 5.0),
            minimum=0,
            maximum=10,
        )
        steps = _validate_int_parameter("steps", params.get("steps", 28), minimum=1, maximum=50)
        # 这里的 n_samples 是本次 RenderRequest 的总张数；execution 会在实际请求前
        # 拆成多次 n_samples=1 的 NovelAI 调用，因此不能套用单次 API 的上限。
        n_samples = _validate_int_parameter(
            "n_samples",
            params.get("n_samples", 1),
            minimum=1,
        )
        cfg_rescale = _validate_number_parameter(
            "cfg_rescale",
            params.get("cfg_rescale", 0.0),
            minimum=0,
            maximum=1,
        )
        uncond_scale = _validate_number_parameter(
            "uncond_scale",
            params.get("uncond_scale", 0.0),
            minimum=0,
            maximum=1.5,
        )
        controlnet_strength = _validate_number_parameter(
            "controlnet_strength",
            params.get("controlnet_strength", 1.0),
            minimum=0.1,
            maximum=2,
        )

        # 这些默认值参考 ComfyUI_NAIDGenerator 的 V4/V4.5 请求结构。
        final_params: dict[str, Any] = {
            # 官网前端对所有模型都发 4
            "params_version": 4,
            "width": width,
            "height": height,
            "scale": scale,
            "sampler": sampler,
            "steps": steps,
            "seed": resolved_seed,
            "n_samples": n_samples,
            "ucPreset": 3,
            "qualityToggle": False,
            "sm": params.get("sm", True if legacy_artist else False) and sampler != "ddim_v3",
            "sm_dyn": params.get("sm_dyn", False) and sampler != "ddim_v3",
            "dynamic_thresholding": params.get("dynamic_thresholding", False),
            "controlnet_strength": controlnet_strength,
            "legacy": params.get("legacy", False),
            "add_original_image": params.get("add_original_image", True if legacy_artist else False),
            "cfg_rescale": cfg_rescale,
            "noise_schedule": scheduler,
            "legacy_v3_extend": params.get("legacy_v3_extend", False),
            "uncond_scale": uncond_scale,
            "negative_prompt": negative,
            "uc": negative,
            "prompt": positive,
            "reference_image_multiple": params.get("reference_image_multiple", []),
            "reference_information_extracted_multiple": params.get(
                "reference_information_extracted_multiple", []
            ),
            "reference_strength_multiple": params.get("reference_strength_multiple", []),
            "director_reference_images": params.get("director_reference_images", []),
            "extra_noise_seed": extra_noise_seed,
            "v4_prompt": {
                # 显式角色提示词带着原图的位置时按位置摆放（V4.5 也支持）。
                "use_coords": bool((character_prompt_meta or {}).get("use_coords")),
                "use_order": params.get("use_order", True if legacy_artist else False),
                "caption": {"base_caption": positive, "char_captions": char_captions},
            },
            "v4_negative_prompt": {
                "use_coords": False,
                "use_order": False,
                "caption": {
                    "base_caption": negative,
                    "char_captions": negative_char_captions,
                },
            },
        }
        if is_nai5:
            # V5 使用字符串 preset ID，替代旧的 ucPreset(int) / qualityToggle(bool)。
            # 默认 none，与 4.5 的 ucPreset=3 / qualityToggle=False 一致：负面词和质量标签由本项目自己拼好，
            # 不让服务端再额外注入 heavy / standard。
            final_params.pop("ucPreset", None)
            final_params.pop("qualityToggle", None)
            final_params["ucPresetId"] = params.get("ucPresetId", "none")
            final_params["qualityPresetId"] = params.get("qualityPresetId", "none")
            final_params["straight_alpha"] = params.get("straight_alpha", True)
            final_params["normalize_reference_strength_multiple"] = params.get(
                "normalize_reference_strength_multiple", True
            )
            final_params["inpaintImg2ImgStrength"] = params.get("inpaintImg2ImgStrength", 1.0)
            final_params["legacy_uc"] = params.get("legacy_uc", False)
            # V5 支持自由坐标（use_coords），可从 params 传入启用。
            use_coords = params.get("use_coords", False) or final_params["v4_prompt"]["use_coords"]
            final_params["v4_prompt"]["use_coords"] = use_coords
            final_params["use_coords"] = use_coords

        if char_captions:
            final_params["characterPrompts"] = _character_prompts_parameter(
                char_captions,
                negative_char_captions,
            )
        if character_prompt_meta is not None:
            final_params["_character_prompt_meta"] = character_prompt_meta
        final_params.update(self._preserve_supported_extras(params))
        for key in ("prefer_brownian", "deliberate_euler_ancestral_bug"):
            if key in params:
                final_params[key] = params[key]

        if sampler == "k_euler_ancestral" and scheduler != "native":
            final_params["deliberate_euler_ancestral_bug"] = False
            final_params["prefer_brownian"] = True

        return final_params

    def _apply_character_prompts(
        self,
        *,
        bundle: PromptBundle,
        positive: str,
        negative: str,
        model: str | None,
        params: dict[str, Any],
        resolved_nodes: ResolvedNodeSet | None,
        legacy_artist: bool,
        style_char_tags: list[str] | None = None,
        artist_payload: dict[str, Any] | None = None,
    ) -> tuple[
        str,
        str,
        list[dict[str, Any]],
        list[dict[str, Any]],
        dict[str, Any] | None,
    ]:
        (
            positive,
            negative,
            char_captions,
            negative_char_captions,
            meta,
        ) = self._resolve_character_prompts(
            bundle=bundle,
            positive=positive,
            negative=negative,
            model=model,
            params=params,
            resolved_nodes=resolved_nodes,
            legacy_artist=legacy_artist,
        )
        if style_char_tags:
            applied_to_girl = False
            for caption in char_captions:
                caption_text = str(caption.get("char_caption") or "")
                if _is_girl_character_caption(caption_text):
                    caption["char_caption"] = _append_style_to_caption(
                        caption_text, style_char_tags, legacy_artist=legacy_artist
                    )
                    applied_to_girl = True
            if not applied_to_girl:
                positive = _merge_style_tags_into_base(
                    positive, style_char_tags, legacy_artist=legacy_artist
                )
                if legacy_artist:
                    positive = self._legacy_runtime_clean_positive(
                        positive,
                        artist_payload=artist_payload or {},
                    )
        return positive, negative, char_captions, negative_char_captions, meta

    def _resolve_character_prompts(
        self,
        *,
        bundle: PromptBundle,
        positive: str,
        negative: str,
        model: str | None,
        params: dict[str, Any],
        resolved_nodes: ResolvedNodeSet | None,
        legacy_artist: bool,
    ) -> tuple[
        str,
        str,
        list[dict[str, Any]],
        list[dict[str, Any]],
        dict[str, Any] | None,
    ]:
        config = params.get("character_prompts")
        if not isinstance(config, dict) or config.get("mode") not in {"auto", "explicit"}:
            return positive, negative, [], [], None
        if not self._supports_character_prompts(model):
            if config["mode"] == "explicit" and config.get("unsupported") == "merge":
                # 契约的分角色提示词：模型不支持时并进主提示词，不丢内容。
                positive, negative = _merge_explicit_captions(config, positive=positive, negative=negative)
                return positive, negative, [], [], {"mode": "explicit", "status": "merged_unsupported_model"}
            return (
                positive,
                negative,
                [],
                [],
                {"mode": config["mode"], "status": "unsupported_model"},
            )
        if config["mode"] == "explicit":
            return self._explicit_character_prompts(config, positive=positive, negative=negative, model=model)
        materials = self._character_prompt_materials(bundle, resolved_nodes)
        if not materials:
            return (
                positive,
                negative,
                [],
                [],
                {"mode": "auto", "status": "no_characters"},
            )

        cleaned_positive, prompt_character_blocks = _extract_character_blocks(positive)
        base_tags = _legacy_prompt_tags(cleaned_positive)
        negative_tags = _legacy_prompt_tags(negative)
        char_captions: list[dict[str, Any]] = []
        negative_char_captions: list[dict[str, Any]] = []
        removed_positive_tags: list[str] = []
        removed_negative_tags: list[str] = []
        matched_positive_tag_set: set[str] = set()
        matched_negative_tag_set: set[str] = set()
        default_caption_prefix = str(config.get("default_caption_prefix", "girl")).strip()
        model_max_characters = 32 if str(model or "").startswith("nai-diffusion-5") else 6
        max_characters = _bounded_int(
            config.get("max_characters"), default=model_max_characters, minimum=1, maximum=model_max_characters
        )
        male_caption_added = False

        if prompt_character_blocks:
            # 模式 A：检测到提示词中包含分角色块（::character A: ... ::）
            # 分离男角色块与女角色块
            male_blocks = [b for b in prompt_character_blocks if b["gender"] == "male"]
            female_blocks = [b for b in prompt_character_blocks if b["gender"] != "male"]

            char_idx = 0
            # 1. 对女角色块：依次挂载对应的 --character 节点特征
            for f_block in female_blocks:
                if len(char_captions) >= max_characters:
                    break
                block_content = f_block["raw_content"]
                matched_neg: list[str] = []

                if char_idx < len(materials):
                    material = materials[char_idx]
                    char_idx += 1
                    cand_pos = _dedupe_prompt_tags(material.get("positive_tags", []))
                    cand_neg = _dedupe_prompt_tags(material.get("negative_tags", []))

                    # 角色特征优先取角色节点的正向标签，若 base tags 中包含则进行迁移并从 base 中移除
                    matched_pos: list[str] = []
                    for tag in cand_pos:
                        mt = _find_prompt_tag(tag, base_tags)
                        if mt is not None:
                            matched_pos.append(mt)
                            removed_positive_tags.append(mt)
                            matched_positive_tag_set.add(mt)
                        elif tag not in f_block["tags"]:
                            matched_pos.append(tag)

                    for tag in cand_neg:
                        mt = _find_prompt_tag(tag, negative_tags)
                        if mt is not None:
                            matched_neg.append(mt)
                            removed_negative_tags.append(mt)
                            matched_negative_tag_set.add(mt)

                    # 角色特征与分块动作合成
                    merged_parts = [block_content]
                    if matched_pos:
                        merged_parts.extend(matched_pos)
                    char_caption_str = _join_prompt_parts(merged_parts)
                else:
                    # 超出角色数量保底：保持原女角色块动作作为通用角色，不追加专属角色词
                    char_caption_str = block_content

                char_captions.append({
                    "char_caption": char_caption_str,
                    "centers": copy.deepcopy(DEFAULT_CHARACTER_CENTERS),
                })
                negative_char_captions.append({
                    "char_caption": _join_prompt_parts(matched_neg) if matched_neg else "",
                    "centers": copy.deepcopy(DEFAULT_CHARACTER_CENTERS),
                })

            # 2. 对男角色块：每个男角色块独立成为一个 char_caption（不追加女角色词）
            for m_block in male_blocks:
                if len(char_captions) >= max_characters:
                    break
                char_captions.append({
                    "char_caption": m_block["raw_content"],
                    "centers": copy.deepcopy(DEFAULT_CHARACTER_CENTERS),
                })
                negative_char_captions.append({
                    "char_caption": "",
                    "centers": copy.deepcopy(DEFAULT_CHARACTER_CENTERS),
                })
                male_caption_added = True

        else:
            # 模式 B：常规扁平提示词处理逻辑
            for material in materials[:max_characters]:
                candidate_positive_tags = _dedupe_prompt_tags(material.get("positive_tags", []))
                candidate_negative_tags = _dedupe_prompt_tags(material.get("negative_tags", []))
                matched_positive_tags: list[str] = []
                matched_negative_tags: list[str] = []
                for tag in candidate_positive_tags:
                    matched_tag = _find_prompt_tag(tag, base_tags)
                    if matched_tag is not None:
                        matched_positive_tags.append(matched_tag)
                        removed_positive_tags.append(matched_tag)
                        matched_positive_tag_set.add(matched_tag)
                for tag in candidate_negative_tags:
                    matched_tag = _find_prompt_tag(tag, negative_tags)
                    if matched_tag is not None:
                        matched_negative_tags.append(matched_tag)
                        removed_negative_tags.append(matched_tag)
                        matched_negative_tag_set.add(matched_tag)

                if matched_positive_tags:
                    caption_parts = (
                        [default_caption_prefix, *matched_positive_tags]
                        if default_caption_prefix
                        else matched_positive_tags
                    )
                    char_captions.append(
                        {
                            "char_caption": _join_prompt_parts(caption_parts),
                            "centers": copy.deepcopy(DEFAULT_CHARACTER_CENTERS),
                        }
                    )
                    negative_char_captions.append(
                        {
                            "char_caption": (
                                _join_prompt_parts(matched_negative_tags)
                                if matched_negative_tags
                                else ""
                            ),
                            "centers": copy.deepcopy(DEFAULT_CHARACTER_CENTERS),
                        }
                    )

            detected_male_count = _extract_male_character_count(base_tags)
            if (
                char_captions
                and _enabled_config(config.get("add_male_caption"), default=True)
                and detected_male_count > 0
                and not _contains_male_character(
                    [caption.get("char_caption") for caption in char_captions]
                )
            ):
                num_to_add = min(detected_male_count, max(0, max_characters - len(char_captions)))
                for _ in range(num_to_add):
                    char_captions.append(
                        {
                            "char_caption": MALE_CHARACTER_CAPTION,
                            "centers": copy.deepcopy(DEFAULT_CHARACTER_CENTERS),
                        }
                    )
                if num_to_add > 0:
                    male_caption_added = True

        negative_char_captions = _pad_negative_character_captions(
            negative_char_captions,
            target_count=len(char_captions),
        )
        base_tags = [tag for tag in base_tags if tag not in matched_positive_tag_set]
        negative_tags = [tag for tag in negative_tags if tag not in matched_negative_tag_set]

        return (
            _rejoin_prompt_tags(base_tags, legacy_artist=legacy_artist),
            _rejoin_prompt_tags(negative_tags, legacy_artist=legacy_artist),
            char_captions,
            negative_char_captions,
            {
                "mode": "auto",
                "count": len(char_captions),
                "removed_positive_tags": removed_positive_tags,
                "removed_negative_tags": removed_negative_tags,
                "male_caption_added": male_caption_added,
            },
        )

    def _explicit_character_prompts(
        self,
        config: dict[str, Any],
        *,
        positive: str,
        negative: str,
        model: str | None,
    ) -> tuple[str, str, list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        """直接使用调用方给的角色提示词（Style Lab 配方），base 提示词不动。

        config["captions"] 是 [{"positive": ..., "negative": ..., "center": {"x", "y"}?}]；和 auto 模式一样，
        add_male_caption 开着时按 base 里的 1boy 等计数补男角色提示词。
        center 只在 config["use_coords"]（或 params["use_coords"]）开着时模型才会用。
        """
        model_max_characters = 32 if str(model or "").startswith("nai-diffusion-5") else 6
        captions = [
            item
            for item in config.get("captions") or []
            if isinstance(item, dict) and str(item.get("positive") or "").strip()
        ][:model_max_characters]
        char_captions = [
            {"char_caption": str(item["positive"]).strip(), "centers": _caption_centers(item.get("center"))}
            for item in captions
        ]
        negative_char_captions = [
            {"char_caption": str(item.get("negative") or "").strip(), "centers": _caption_centers(item.get("center"))}
            for item in captions
        ]
        male_caption_added = False
        male_count = _extract_male_character_count(_legacy_prompt_tags(positive))
        if (
            char_captions
            and _enabled_config(config.get("add_male_caption"), default=True)
            and male_count > 0
            and not _contains_male_character([caption["char_caption"] for caption in char_captions])
        ):
            for _ in range(min(male_count, model_max_characters - len(char_captions))):
                char_captions.append(
                    {"char_caption": MALE_CHARACTER_CAPTION, "centers": copy.deepcopy(DEFAULT_CHARACTER_CENTERS)}
                )
                negative_char_captions.append({"char_caption": "", "centers": copy.deepcopy(DEFAULT_CHARACTER_CENTERS)})
                male_caption_added = True
        meta: dict[str, Any] = {"mode": "explicit", "count": len(char_captions), "male_caption_added": male_caption_added}
        if config.get("use_coords"):
            meta["use_coords"] = True
        return positive, negative, char_captions, negative_char_captions, meta

    def _supports_character_prompts(self, model: str | None) -> bool:
        prefix = str(model or "")
        return prefix.startswith("nai-diffusion-4") or prefix.startswith("nai-diffusion-5")

    def _character_prompt_materials(
        self,
        bundle: PromptBundle,
        resolved_nodes: ResolvedNodeSet | None,
    ) -> list[dict[str, Any]]:
        materials = bundle.meta.extra.get("character_materials")
        if isinstance(materials, list) and materials:
            return [item for item in materials if isinstance(item, dict)]
        if resolved_nodes:
            return [
                _raw_character_material(
                    node=item.node,
                    ref=item.ref,
                    index=item.index,
                )
                for item in resolved_nodes.characters()
            ]
        return []

    def _node_trace_meta(
        self,
        bundle: PromptBundle,
        resolved_nodes: ResolvedNodeSet | None,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {}
        if bundle.meta.nodes:
            result["node_refs"] = [
                node.model_dump(mode="json", exclude_none=True)
                for node in bundle.meta.nodes
            ]
            result["source_nodes"] = [node.ref for node in bundle.meta.nodes]
        elif resolved_nodes:
            prompt_nodes = list(resolved_nodes)
            if prompt_nodes:
                result["node_refs"] = [item.as_ref() for item in prompt_nodes]
                result["source_nodes"] = [item.node.source_ref() for item in prompt_nodes]

        character_materials = bundle.meta.extra.get("character_materials")
        if isinstance(character_materials, list) and character_materials:
            result["character_materials"] = character_materials
        elif resolved_nodes:
            materials = self._character_prompt_materials(bundle, resolved_nodes)
            if materials:
                result["character_materials"] = materials
        return result

    def _legacy_negative_prompt(
        self,
        *,
        bundle: PromptBundle,
        artist_prompt: dict[str, list[str]],
    ) -> str:
        if not artist_prompt["negative_prompt"]:
            extra = _join_legacy_prompt_parts(
                artist_prompt["after_negative_prompt"],
                bundle.prompt.negative,
            ).strip(",")
            if extra:
                return f"{LEGACY_DEFAULT_NEGATIVE_PROMPT},{extra},"
            return f"{LEGACY_DEFAULT_NEGATIVE_PROMPT},"
        base_negative = artist_prompt["negative_prompt"]
        return _join_legacy_prompt_parts(
            base_negative,
            artist_prompt["after_negative_prompt"],
            bundle.prompt.negative,
        )

    def _legacy_runtime_clean_positive(
        self,
        text: str,
        *,
        artist_payload: dict[str, Any],
    ) -> str:
        # 旧 tags_machine 在 NAi.generate_image 发请求前还会清理 prompt；
        # 这里仅在 legacy 兼容路径复刻，避免污染新架构默认行为。
        text = text.replace("\xa0", " ").replace("@ @", "@_@")
        if self._legacy_should_clean_movie_style_artists(artist_payload):
            text = self._legacy_clean_movie_style_artists(text)
        text = self._legacy_loop_replace(text, "bruises", "scratches")
        for _ in range(5):
            text = self._legacy_loop_replace(text, ",,", ",")
            text = self._legacy_loop_replace(text, "  ", " ")
            text = self._legacy_loop_replace(text, ",}", "}")
            text = self._legacy_loop_replace(text, "{,", "{")
            text = self._legacy_loop_replace(text, "[,", "[")
            text = self._legacy_loop_replace(text, ",]", "]")
            text = self._legacy_loop_replace(text, "{}")
            text = self._legacy_loop_replace(text, "[]")
        text = self._legacy_loop_replace(text, "toe ring", "toes")
        text = self._legacy_loop_replace(text, "puffy nipples", "nipples")
        return self._legacy_loop_replace(text, "randoseru")

    def _legacy_should_clean_movie_style_artists(self, artist_payload: dict[str, Any]) -> bool:
        artist_ref = str(artist_payload.get("artist_ref") or "")
        artist_path = str(artist_payload.get("path") or "")
        marker = "\u52a8\u753b_\u7535\u5f71\u611f"
        return marker in artist_ref or marker in artist_path

    def _legacy_clean_movie_style_artists(self, text: str) -> str:
        clear_tokens = [
            "Jonpei",
            "huwari_(dnwls3010)",
            "piromizu",
            "yuzutei",
            "asahina_hikage",
            "atahuta",
            "elleciel.eud",
            "thanabis",
            "fumihiko (fu_mihi_ko)",
            "shisantian",
            "artist:mignon",
            "jp06",
            "Ixy",
            "shiro9jira",
            "barbarian_tk",
            "rokita",
            "hyocorou",
            "artist:deadflow",
            "onono_imoko",
            "yukiu_con",
            "maturiuta sorata",
            "asou(asabu202)",
            "ame (uten cancel)",
            "asou_(asabu202)",
            "nakkar",
            "rryiup",
            "cha_goma",
            "hiro (dismaless)",
            "armpit stubble",
        ]
        clear_words = (
            "oshinoko,isshi_pyuma,dsmile,raika9,papi (papiron100),"
            "mattaku mousuke,dikko,tianliang_duohe_fangdongye,curss,"
            "mamerakkkkko,misaka12003,lasto,fuya (tempupupu),yuran,"
            "akeyama kitsune,almic,artist:hiten,artist:ao+beni,"
            "artist:marumoru,hews,hiro_(dismaless),Kyokucho,hitomaru,"
            "onono_imoko,piromizu,torino_aqua,kanzaki_hiro,asahina_hikage,"
            "oniilus,superpig,kantoku,ipuu_(el-ane_koubou),fundoshi,"
            "xinzoruo,ishikei,artist:ningen_mame,artist:sho_(sho_lwlw),"
            "artist:mignon,artist:kedama milk,artist:ask_(askzy),"
            "artist:wanke,fujiyama,whoosaku,sameda_koban,konpeto,"
            "terasu_mc,hotate-chan,b-ginga,akai sashimi,akamoku,"
            "miyase mahiro,[shnva],simao (x x36131422),senro,kuzuvine,"
            "kuroduki (pieat),jima,hiten_(hitenkei),ask_(askzy),"
            "hanabi_(ocha),AS109,hitenkei,maccha (mochancc),gishu,"
            "kedama milk,akino komichi,morikura_en"
        )
        clear_tokens.extend(
            token.strip() for token in clear_words.split(",") if token.strip()
        )
        text = self._legacy_remove_prompt_tags(text, clear_tokens)
        text = text.replace("oiled", "oiled skin")
        text = text.replace("oil,", "oiled skin")
        text = text.replace("fat,", ",")
        text = text.replace("ugly,", ",")
        text = text.replace("old,", ",")
        text = text.replace("skin skin", "skin")
        text = text.replace("oiled skin", ",")
        text = self._legacy_loop_replace(text, "{{{{", "{", "{{")
        return self._legacy_loop_replace(text, "}}}}", "}", "}}")

    def _legacy_remove_prompt_tags(self, text: str, clear_tokens: list[str]) -> str:
        normalized_clear_tokens = {
            self._legacy_normalize_prompt_tag(token)
            for token in clear_tokens
            if self._legacy_normalize_prompt_tag(token)
        }
        kept_tags: list[str] = []
        for tag in text.split(","):
            if not tag.strip():
                kept_tags.append(tag)
                continue
            normalized_tag = self._legacy_normalize_prompt_tag(tag)
            if any(token in normalized_tag for token in normalized_clear_tokens):
                continue
            kept_tags.append(tag)
        return ",".join(kept_tags)

    def _legacy_normalize_prompt_tag(self, tag: str) -> str:
        text = tag.strip().lower()
        text = text.replace("artist:", "")
        text = text.replace("artist：", "")
        text = text.replace("_", " ")
        text = re.sub(r"[\[\]{}()]+", "", text)
        return re.sub(r"\s+", " ", text).strip()

    def _legacy_runtime_clean_negative(self, text: str) -> str:
        # 旧入口对 UC 至少会清掉空权重括号；这会影响 NovelAI 实际出图。
        text = text.replace("\xa0", " ")
        for _ in range(5):
            text = text.replace("  ", " ")
            text = text.replace("{}", "")
            text = text.replace("[]", "")
        return text

    def _legacy_loop_replace(
        self,
        text: str,
        needle: str,
        replacement: str = "",
        replace_content: str | None = None,
    ) -> str:
        source = replace_content or needle
        while needle in text:
            updated = text.replace(source, replacement)
            if updated == text:
                break
            text = updated
        return text

    def _resolve_artist(
        self,
        artist: NovelAIArtistInput,
        resolved_nodes: ResolvedNodeSet | None,
    ) -> NovelAIArtistInput:
        if artist is not None:
            return artist
        if not resolved_nodes:
            return None
        first_artist = resolved_nodes.first("artist")
        return first_artist.node if first_artist else None

    def _artist_payload(self, artist: NovelAIArtistInput) -> dict[str, Any]:
        if artist is None:
            return {}
        if isinstance(artist, NovelAIArtist):
            return artist.artist_payload()
        return renderer_artist_payload(artist, self.backend)

    def _artist_params(
        self,
        artist: NovelAIArtistInput,
        artist_payload: dict[str, Any],
    ) -> dict[str, Any]:
        if isinstance(artist, NovelAIArtist):
            return copy.deepcopy(artist.params)
        return copy.deepcopy(artist_payload.get("params", {}) or {})

    def _resolve_model(
        self,
        *,
        default_model: str | None,
        artist_payload: dict[str, Any],
        artist_params: dict[str, Any],
        params: dict[str, Any],
    ) -> str | None:
        explicit_model = (
            _optional_text(params.get("model"))
            or _optional_text(artist_payload.get("model"))
            or _optional_text(artist_params.get("model"))
        )
        if explicit_model:
            return explicit_model
        if params.get("_legacy_run_prompt_compat"):
            return "nai-diffusion-3"
        if self._is_legacy_nai3_artist(
            artist_payload=artist_payload,
            artist_params=artist_params,
        ):
            return "nai-diffusion-3"
        return default_model

    def _is_legacy_nai3_artist(
        self,
        *,
        artist_payload: dict[str, Any],
        artist_params: dict[str, Any],
    ) -> bool:
        # 旧 tags.txt 没有 gen_json 时通常是 NAI3 画风，不能强行套 NAI4.5 请求。
        if not artist_payload.get("legacy_compat"):
            return False
        return not artist_params

    def _artist_prompt_parts(
        self,
        artist: NovelAIArtistInput,
        artist_payload: dict[str, Any],
    ) -> dict[str, list[str]]:
        if artist is None:
            return {
                "prompt_prefix": [],
                "prompt_suffix": [],
                "negative_prompt": [],
                "after_negative_prompt": [],
            }
        if isinstance(artist, NovelAIArtist):
            return {
                "prompt_prefix": artist.prompt_prefix,
                "prompt_suffix": artist.prompt_suffix,
                "negative_prompt": [artist.negative_prompt] if artist.negative_prompt else [],
                "after_negative_prompt": (
                    [artist.after_negative_prompt] if artist.after_negative_prompt else []
                ),
            }
        return renderer_artist_prompt_parts(artist, self.backend)

    def _preserve_supported_extras(self, params: dict[str, Any]) -> dict[str, Any]:
        # 这里只保留 adapter 没有显式标准化处理的扩展字段。
        reserved = {
            "params_version",
            "width",
            "height",
            "scale",
            "sampler",
            "steps",
            "seed",
            "n_samples",
            "ucPreset",
            "ucPresetId",
            "qualityToggle",
            "qualityPresetId",
            "sm",
            "sm_dyn",
            "dynamic_thresholding",
            "controlnet_strength",
            "legacy",
            "add_original_image",
            "cfg_rescale",
            "noise_schedule",
            "legacy_v3_extend",
            "uncond_scale",
            "negative_prompt",
            "uc",
            "prompt",
            "reference_image_multiple",
            "reference_information_extracted_multiple",
            "reference_strength_multiple",
            "normalize_reference_strength_multiple",
            "director_reference_images",
            "extra_noise_seed",
            "straight_alpha",
            "inpaintImg2ImgStrength",
            "legacy_uc",
            "use_coords",
            "v4_prompt",
            "v4_negative_prompt",
            "characterPrompts",
            "deliberate_euler_ancestral_bug",
            "prefer_brownian",
            "prompt_mode",
            "character_prompts",
            "_legacy_run_prompt_compat",
        }
        return {key: value for key, value in params.items() if key not in reserved}


def _bounded_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _enabled_config(value: Any, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() not in {"0", "false", "no", "off", "disabled"}


def _tag_male_character_count(value: str) -> int:
    text = _normalize_character_prompt_tag(value)
    if not text:
        return 0

    # 1. 匹配无具体数字的复数 -> 不补充（计 0）
    if (
        text in {"boys", "men", "males", "multiple boys", "multiple men", "multiple males"}
        or re.fullmatch(r"(?:multiple|multi|several|group of)\s+(?:boys?|men|males)", text)
        or re.fullmatch(r"\d+\+\s*(?:boys?|men|males)", text)
    ):
        return 0

    # 2. 匹配具体数字：1boy, 2boys, 3boys, 1 boy, 2 boys, 2men, 1boy1girl 等
    match = re.search(r"\b(\d+)\s*(?:boys?|men|males)(?=\b|\d|$)", text)
    if match:
        try:
            return int(match.group(1))
        except (ValueError, TypeError):
            return 0

    # 3. 如果包含复数词 (boys, men, males)，没有具体数字的 -> 0
    if re.search(r"\b(boys|men|males)\b", text):
        return 0

    # 4. 单数男性词：boy, man, male, faceless male, etc. -> 1
    if re.search(r"\b(boy|male|man)\b", text):
        return 1

    return 0


def _extract_male_character_count(values: list[Any] | tuple[Any, ...]) -> int:
    counts: list[int] = []
    for value in values:
        if value is None:
            continue
        count = _tag_male_character_count(str(value))
        if count > 0:
            counts.append(count)
    return max(counts, default=0)


def _contains_male_character(values: list[Any] | tuple[Any, ...]) -> bool:
    return any(_is_male_character_tag(str(value)) for value in values if value is not None)


def _is_male_character_tag(value: str) -> bool:
    text = _normalize_character_prompt_tag(value)
    if not text:
        return False
    if re.fullmatch(r"\d+\s*boys?", text):
        return True
    if re.search(r"\b(boy|boys|male|males|man|men)\b", text):
        return True
    return False


def _normalize_character_prompt_tag(value: str) -> str:
    text = value.strip().lower()
    text = re.sub(r"^[\[\]{}()]+|[\[\]{}()]+$", "", text)
    text = text.replace("_", " ").replace("-", " ")
    return re.sub(r"\s+", " ", text).strip(" ,")


def _find_prompt_tag(candidate: str, prompt_tags: list[str]) -> str | None:
    candidate_key = parse_prompt_token(str(candidate).strip()).canonical
    if not candidate_key:
        return None
    for prompt_tag in prompt_tags:
        if parse_prompt_token(str(prompt_tag).strip()).canonical == candidate_key:
            return prompt_tag
    return None


def _pad_negative_character_captions(
    captions: list[dict[str, Any]],
    *,
    target_count: int,
) -> list[dict[str, Any]]:
    result = list(captions)
    while len(result) < target_count:
        result.append(
            {
                "char_caption": "",
                "centers": copy.deepcopy(DEFAULT_CHARACTER_CENTERS),
            }
        )
    return result


def _merge_explicit_captions(config: dict[str, Any], *, positive: str, negative: str) -> tuple[str, str]:
    """explicit 角色提示词并进 base 提示词（模型不支持分角色时用）。"""
    captions = [item for item in config.get("captions") or [] if isinstance(item, dict)]
    merged_positive = _join_prompt_parts(positive, [str(item.get("positive") or "") for item in captions])
    merged_negative = _join_prompt_parts(negative, [str(item.get("negative") or "") for item in captions])
    return merged_positive, merged_negative


def _caption_centers(center: Any) -> list[dict[str, float]]:
    if isinstance(center, dict) and all(isinstance(center.get(key), (int, float)) for key in ("x", "y")):
        return [{"x": float(center["x"]), "y": float(center["y"])}]
    return copy.deepcopy(DEFAULT_CHARACTER_CENTERS)


def _character_prompts_parameter(
    char_captions: list[dict[str, Any]],
    negative_char_captions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for index, caption in enumerate(char_captions):
        negative_caption = (
            negative_char_captions[index] if index < len(negative_char_captions) else {}
        )
        centers = caption.get("centers")
        center = centers[0] if isinstance(centers, list) and centers else {"x": 0.5, "y": 0.5}
        items.append(
            {
                "prompt": str(caption.get("char_caption") or ""),
                "uc": str(negative_caption.get("char_caption") or ""),
                "center": copy.deepcopy(center),
                "enabled": True,
            }
        )
    return items


def _optional_text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _resolve_seed(explicit_seed: int | None, params_seed: Any) -> int:
    resolved_explicit = (
        _validate_seed("seed", explicit_seed) if explicit_seed is not None else None
    )
    resolved_params = _validate_seed("seed", params_seed) if params_seed is not None else None
    if resolved_explicit is not None:
        return resolved_explicit
    if resolved_params is not None:
        return resolved_params
    return _SEED_RANDOM.randint(_NOVELAI_SEED_MIN, _NOVELAI_SEED_MAX)


def _resolve_extra_noise_seed(value: Any, resolved_seed: int) -> int:
    if value is None:
        return resolved_seed
    return _validate_seed("extra_noise_seed", value)


def _validate_seed(name: str, value: Any) -> int:
    return _validate_int_parameter(
        name,
        value,
        minimum=_NOVELAI_SEED_MIN,
        maximum=_NOVELAI_SEED_MAX,
    )


def _validate_int_parameter(
    name: str,
    value: Any,
    *,
    minimum: int,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool):
        raise ValueError(_parameter_error(name, value, minimum, maximum))
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(_parameter_error(name, value, minimum, maximum))
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValueError(_parameter_error(name, value, minimum, maximum)) from None
    if parsed < minimum or (maximum is not None and parsed > maximum):
        raise ValueError(_parameter_error(name, value, minimum, maximum))
    return parsed


def _validate_number_parameter(
    name: str,
    value: Any,
    *,
    minimum: float,
    maximum: float,
) -> float:
    if isinstance(value, bool):
        raise ValueError(_range_error(name, value, minimum, maximum))
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        raise ValueError(_range_error(name, value, minimum, maximum)) from None
    if not math.isfinite(parsed):
        raise ValueError(_range_error(name, value, minimum, maximum))
    if parsed < minimum or parsed > maximum:
        raise ValueError(_range_error(name, value, minimum, maximum))
    return parsed


def _range_error(name: str, value: Any, minimum: int | float, maximum: int | float) -> str:
    return f"NovelAI parameter {name} must be between {minimum} and {maximum}, got {value!r}"


def _parameter_error(
    name: str,
    value: Any,
    minimum: int | float,
    maximum: int | float | None,
) -> str:
    if maximum is None:
        return f"NovelAI parameter {name} must be at least {minimum}, got {value!r}"
    return _range_error(name, value, minimum, maximum)


def _max_samples_per_request(width: int, height: int) -> int:
    """NovelAI 单次 HTTP 请求在当前面积下允许的张数；0 表示该分辨率本身不可用。"""
    pixels = width * height
    if pixels <= 512 * 704:
        return 8
    if pixels <= 640 * 640:
        return 6
    if pixels <= _NOVELAI_MAX_IMAGE_PIXELS:
        return 4
    return 0


def _raw_character_material(
    *,
    node: NodeDocument,
    ref: str,
    index: int,
) -> dict[str, Any]:
    return {
        "ref": ref,
        "id": node.id,
        "index": index,
        "used_sections": list(node.tags.keys()),
        "suppressed_sections": [],
        "positive_tags": node.all_tags(),
        "negative_tags": list(node.negative_prompt) + node.negative_texts(None),
    }
