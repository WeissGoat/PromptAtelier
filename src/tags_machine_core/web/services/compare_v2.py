"""Compare Studio v2: Artist-organized experiments, actual-diff resolution, folder import, and background batch execution."""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import random
import re
import shutil
import threading
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tags_machine_core.clients.novelai import normalize_novelai_model
from tags_machine_core.error_classification import fatal_generation_error_reason
from tags_machine_core.novelai_seeds import RANDOM_SEED_MAX, novelai_seed, params_with_seed
from tags_machine_core.style_lab.compare import image_similarity
from tags_machine_core.verification.image_params import (
    is_png,
    read_image_parameters,
    read_png_dimensions,
)
from tags_machine_core.web.routes.image_meta import extract_artist_metadata
from tags_machine_core.web.services.generate_batch import MAX_CONSECUTIVE_FAILURES, run_generate
from tags_machine_core.web.services.history_index import NodeFilterSpec
from tags_machine_core.web.services import compare_v2_rows as row_store
from tags_machine_core.web.services import compare_positions as positions
from tags_machine_core.web.services import compare_roles
from tags_machine_core.web.services.compare_tags import normalize_tag, tokenize_prompt
from tags_machine_core.web.services import compare_position_nodes as position_nodes
from tags_machine_core.web.services.job_manager import JobContext, JobManager, JobRecord
from tags_machine_core.web.services.output_paths import resolve_output_dir


COMPARE_V2_ROOT = Path("output") / "compare_v2"
INDEX_SCHEMA = "promptatelier.compare-index/v2"
EXPERIMENT_SCHEMA = "promptatelier.compare-experiment/v2"
COMPARE_BATCH_JOB = "compare-batch"
COMPARE_BATCH_SCHEMA = "tags-machine-core.web.compare-batch/v2"

_HEAVY_RAW_KEYS = (
    "reference_image_multiple",
    "reference_information_extracted_multiple",
    "extra_passthrough_testing",
    "signed_hash",
    "request_type",
    "uc",
)
_NATURAL_SPLIT_RE = re.compile(r"(\d+)")
_SAFE_DIR_RE = re.compile(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _make_id(prefix: str) -> str:
    return f"{prefix}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"


def _natural_sort_key(text: str) -> tuple[Any, ...]:
    parts = _NATURAL_SPLIT_RE.split(text.lower())
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in parts)


def _safe_slug(text: str, fallback: str = "artist") -> str:
    cleaned = _SAFE_DIR_RE.sub("_", str(text or "").strip()).strip("_")
    return cleaned[:48] or fallback


# ---------------------------------------------------------------------------
# Tag diff & actual cell diff resolution (mirrors web/src/compare/v2/diffEngine.ts)
# ---------------------------------------------------------------------------


def compute_tag_diff(base_prompt: str, variant_prompt: str) -> dict[str, list[str]]:
    base_tokens = tokenize_prompt(base_prompt)
    variant_tokens = tokenize_prompt(variant_prompt)

    base_counts: dict[str, int] = {}
    for token in base_tokens:
        norm = normalize_tag(token)
        base_counts[norm] = base_counts.get(norm, 0) + 1

    variant_counts: dict[str, int] = {}
    for token in variant_tokens:
        norm = normalize_tag(token)
        variant_counts[norm] = variant_counts.get(norm, 0) + 1

    matched_from_base: dict[str, int] = {}
    added: list[str] = []
    unchanged: list[str] = []
    for token in variant_tokens:
        norm = normalize_tag(token)
        in_base = base_counts.get(norm, 0)
        used = matched_from_base.get(norm, 0)
        if used < in_base:
            matched_from_base[norm] = used + 1
            unchanged.append(token)
        else:
            added.append(token)

    matched_from_variant: dict[str, int] = {}
    removed: list[str] = []
    for token in base_tokens:
        norm = normalize_tag(token)
        in_var = variant_counts.get(norm, 0)
        used = matched_from_variant.get(norm, 0)
        if used < in_var:
            matched_from_variant[norm] = used + 1
        else:
            removed.append(token)

    return {"added": added, "removed": removed, "unchanged": unchanged}


def _regex_flags(flags_str: str | None) -> int:
    flags = 0
    for ch in str(flags_str or "").lower():
        if ch == "i":
            flags |= re.IGNORECASE
        elif ch == "m":
            flags |= re.MULTILINE
        elif ch == "s":
            flags |= re.DOTALL
    return flags


def _apply_regex_replaces(text: str, regex_replaces: Any) -> str:
    if not isinstance(regex_replaces, list):
        return text
    working = text
    for item in regex_replaces:
        if not isinstance(item, dict):
            continue
        pattern = str(item.get("pattern") or "")
        if not pattern:
            continue
        replacement = str(item.get("replacement") if item.get("replacement") is not None else "")
        try:
            working = re.sub(pattern, replacement, working, flags=_regex_flags(item.get("flags")))
        except re.error as exc:
            raise ValueError(f"Invalid regex pattern {pattern!r}: {exc}") from exc
    return working


def apply_tag_diff(
    base_prompt: str,
    diff: dict[str, Any] | None,
) -> str:
    if not diff:
        return base_prompt
    if diff.get("positionEdits"):
        ordinary = apply_tag_diff(base_prompt, {**diff, "positionEdits": []})
        return positions.apply(ordinary, diff["positionEdits"], base=base_prompt)[0]
    working_base = _apply_regex_replaces(base_prompt, diff.get("regexReplaces"))
    added_list = [str(t).strip() for t in (diff.get("added") or []) if str(t).strip()]
    removed_list = [str(t).strip() for t in (diff.get("removed") or []) if str(t).strip()]
    replaced_list = [
        item for item in (diff.get("replaced") or [])
        if isinstance(item, dict) and str(item.get("from") or "").strip() and str(item.get("to") or "").strip()
    ]
    if not added_list and not removed_list and not replaced_list:
        return working_base

    tokens = tokenize_prompt(working_base)

    for rep in replaced_list:
        src_norm = normalize_tag(str(rep["from"]))
        dst_text = str(rep["to"]).strip()
        for idx, tok in enumerate(tokens):
            if normalize_tag(tok) == src_norm:
                tokens[idx] = dst_text
                break

    to_remove_counts: dict[str, int] = {}
    for tag in removed_list:
        norm = normalize_tag(tag)
        to_remove_counts[norm] = to_remove_counts.get(norm, 0) + 1

    kept: list[str] = []
    for token in tokens:
        norm = normalize_tag(token)
        count = to_remove_counts.get(norm, 0)
        if count > 0:
            to_remove_counts[norm] = count - 1
        else:
            kept.append(token)

    kept_counts: dict[str, int] = {}
    for token in kept:
        norm = normalize_tag(token)
        kept_counts[norm] = kept_counts.get(norm, 0) + 1

    desired_add_counts: dict[str, int] = {}
    for tag in added_list:
        norm = normalize_tag(tag)
        desired_add_counts[norm] = desired_add_counts.get(norm, 0) + 1

    added_so_far: dict[str, int] = {}
    for tag in added_list:
        norm = normalize_tag(tag)
        in_kept = kept_counts.get(norm, 0)
        so_far = added_so_far.get(norm, 0)
        max_desired = desired_add_counts.get(norm, 1)
        if in_kept + so_far < max_desired:
            kept.append(tag)
            added_so_far[norm] = so_far + 1

    return ", ".join(kept)


def _numeric_param(value: Any) -> float | None:
    """Preserve the full generation value for requests, comparisons and deduplication."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _round_num(value: Any, digits: int = 4) -> float | None:
    parsed = _numeric_param(value)
    return None if parsed is None else round(parsed, digits)


def _template_param(template: dict[str, Any], key: str) -> float | None:
    value = template.get(key)
    if value is None and isinstance(template.get("raw_parameters"), dict):
        value = template["raw_parameters"].get(key)
    return _numeric_param(value)


def _resolve_numeric_override(base_val: float | None, spec: Any) -> float | None:
    if spec is None:
        return base_val
    val = _numeric_param(spec.get("value") if isinstance(spec, dict) else spec)
    if val is None:
        return base_val
    if isinstance(spec, dict) and spec.get("mode") == "delta":
        return (base_val or 0.0) + val
    return val


def _vibe_summary_from_template(template: dict[str, Any]) -> dict[str, Any]:
    raw = template.get("raw_parameters") if isinstance(template.get("raw_parameters"), dict) else {}
    vs = template.get("vibeSummary") if isinstance(template.get("vibeSummary"), dict) else {}
    hashes = list(vs.get("hashes") or [])
    strengths = [_round_num(x, 4) for x in (vs.get("strengths") or raw.get("reference_strength_multiple") or [])]
    strengths = [x for x in strengths if x is not None]
    ie = [_round_num(x, 4) for x in (vs.get("info_extracted") or vs.get("infoExtracted") or raw.get("reference_information_extracted_multiple") or [])]
    ie = [x for x in ie if x is not None]
    count = int(vs.get("count") or len(hashes) or len(strengths) or 0)
    label = vs.get("label")
    return {
        "count": count,
        "hashes": hashes,
        "strengths": strengths,
        "infoExtracted": ie,
        "label": label,
    }


def _align_list_python(values: list[float], count: int) -> list[float]:
    if not values or count <= 0:
        return list(values)
    if len(values) == 1:
        return values * count
    if len(values) >= count:
        return values[:count]
    return values + [values[-1]] * (count - len(values))


def _format_num_list(values: list[float]) -> str:
    return ", ".join(f"{v:g}" for v in values)


def _apply_vibe_scale_delta(
    base_strengths: list[float],
    count: int,
    vo: dict[str, Any],
) -> list[float]:
    raw_s = [_round_num(x, 4) for x in (vo.get("strengths") or [])]
    raw_s = [x for x in raw_s if x is not None]
    if raw_s:
        return _align_list_python(raw_s, count)
    scale_raw = vo.get("strengthScale") if vo.get("strengthScale") is not None else vo.get("strength_scale")
    delta_raw = vo.get("strengthDelta") if vo.get("strengthDelta") is not None else vo.get("strength_delta")
    if scale_raw is not None or delta_raw is not None:
        factor = float(scale_raw) if scale_raw is not None else 1.0
        offset = float(delta_raw) if delta_raw is not None else 0.0
        base_aligned = _align_list_python(base_strengths, count) if base_strengths else ([0.6] * count)
        return [round(min(1.0, max(0.0, s * factor + offset)), 4) for s in base_aligned]
    return list(base_strengths)


def resolve_cell_effective(
    source_case: dict[str, Any],
    variant: dict[str, Any],
    cell_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute effective prompt/params/vibe and exact actual applied diff relative to source_case."""
    template = source_case.get("template") or {}
    raw_params = template.get("raw_parameters") if isinstance(template.get("raw_parameters"), dict) else {}

    base_prompt = str(template.get("prompt") or "")
    base_negative = str(template.get("negative") or "")

    changes, issues, unresolved = [], [], set()
    override = cell_override or {}

    def resolve_text(channel, original):
        diff = variant.get(channel + "Diff") or {}
        if override.get(channel) is not None:
            return str(override[channel])
        edits = diff.get("positionEdits")
        if not edits:
            return apply_tag_diff(original, diff)
        text = apply_tag_diff(original, {**diff, "positionEdits": []})
        try:
            text, ops = positions.apply(text, edits, base=base_prompt if channel == "prompt" else original, channel=channel,
                                        layout=source_case.get("positionLayout") if channel == "prompt" else {},
                                        move_layouts=source_case.get("positionMoveLayouts") if channel == "prompt" else None,
                                        pick=(override.get("positionPicks") or {}).get(channel))
        except ValueError as exc:
            unresolved.add(channel)
            issues.append(("正面" if channel == "prompt" else "负面") + " · " + str(exc))
            return original
        if text != original:
            changes.extend(ops)
        return text

    role_edit = variant.get("roleEdit") if variant.get("role") != "baseline" else None
    starting_prompt = role_prompt = base_prompt
    if role_edit is not None:
        try:
            starting_prompt, role_prompt = compare_roles.apply(base_prompt, source_case.get("roleBinding"), role_edit)
        except ValueError as exc:
            if override.get("prompt") is None:
                unresolved.add("prompt")
                issues.append("跨角色 · " + str(exc))
    effective_prompt = resolve_text("prompt", starting_prompt)
    effective_negative = resolve_text("negative", base_negative)

    p_diff = compute_tag_diff(base_prompt, effective_prompt)
    n_diff = compute_tag_diff(base_negative, effective_negative)

    for field, before, after, diff in (("prompt", base_prompt, effective_prompt, p_diff),
                                        ("negative", base_negative, effective_negative, n_diff)):
        if (before != after and not diff["added"] and not diff["removed"]
                and not any(op["channel"] == field for op in changes)):
            changes.extend(positions.order_change(before, after, field))

    # 2. Effective scalar params
    base_scale = _template_param(template, "scale")
    if base_scale is None:
        base_scale = 5.0
    base_rescale = _template_param(template, "cfg_rescale")
    base_steps = int(template.get("steps") or 28)
    base_sampler = str(template.get("sampler") or raw_params.get("sampler") or "k_euler")
    base_noise = template.get("noise_schedule") or raw_params.get("noise_schedule")
    base_model = normalize_novelai_model(template.get("model"))
    base_seed = int(template.get("seed") if template.get("seed") is not None else -1)
    base_smea = (
        bool(template["smea"])
        if template.get("smea") is not None
        else (bool(raw_params["sm"]) if raw_params.get("sm") is not None else None)
    )
    base_smea_dyn = (
        bool(template["smea_dyn"])
        if template.get("smea_dyn") is not None
        else (bool(raw_params["sm_dyn"]) if raw_params.get("sm_dyn") is not None else None)
    )
    base_skip_cfg = _template_param(template, "skip_cfg_above_sigma")

    overrides = dict(variant.get("paramOverrides") or {})
    eff_scale = _resolve_numeric_override(base_scale, overrides.get("scale"))
    if eff_scale is None:
        eff_scale = base_scale
    eff_rescale = _resolve_numeric_override(base_rescale, overrides.get("cfg_rescale"))
    eff_steps = int(overrides["steps"]) if overrides.get("steps") is not None else base_steps
    eff_sampler = str(overrides["sampler"]) if overrides.get("sampler") else base_sampler
    eff_noise = str(overrides["noise_schedule"]) if overrides.get("noise_schedule") else base_noise
    eff_model = normalize_novelai_model(overrides["model"]) if overrides.get("model") else base_model

    seed_offset = overrides.get("seedOffset") if overrides.get("seedOffset") is not None else overrides.get("seed_offset")
    if cell_override and cell_override.get("seed") is not None:
        eff_seed = int(cell_override["seed"])
    elif overrides.get("seed") is not None:
        eff_seed = int(overrides["seed"])
    elif seed_offset is not None and int(seed_offset) != 0 and base_seed >= 0:
        eff_seed = novelai_seed(base_seed + int(seed_offset))
    else:
        eff_seed = base_seed

    eff_smea = bool(overrides["smea"]) if "smea" in overrides and overrides["smea"] is not None else base_smea
    eff_smea_dyn = (
        bool(overrides["smea_dyn"])
        if "smea_dyn" in overrides and overrides["smea_dyn"] is not None
        else base_smea_dyn
    )
    if "skip_cfg_above_sigma" in overrides:
        eff_skip_cfg = (
            None
            if overrides["skip_cfg_above_sigma"] is None
            else _resolve_numeric_override(base_skip_cfg, overrides["skip_cfg_above_sigma"])
        )
    else:
        eff_skip_cfg = base_skip_cfg

    param_changes: list[dict[str, Any]] = []
    if eff_scale != base_scale:
        param_changes.append({"key": "scale", "label": "CFG", "from": base_scale, "to": eff_scale})
    if eff_rescale != base_rescale:
        param_changes.append({"key": "cfg_rescale", "label": "Rescale", "from": base_rescale, "to": eff_rescale})
    if eff_steps != base_steps:
        param_changes.append({"key": "steps", "label": "Steps", "from": base_steps, "to": eff_steps})
    if eff_sampler != base_sampler:
        param_changes.append({"key": "sampler", "label": "Sampler", "from": base_sampler, "to": eff_sampler})
    if eff_noise != base_noise:
        param_changes.append({"key": "noise_schedule", "label": "Schedule", "from": base_noise, "to": eff_noise})
    if eff_model != base_model:
        param_changes.append({"key": "model", "label": "Model", "from": base_model, "to": eff_model})
    if eff_seed != base_seed:
        param_changes.append({"key": "seed", "label": "Seed", "from": base_seed, "to": eff_seed})
    if eff_smea != base_smea:
        param_changes.append({"key": "smea", "label": "SMEA", "from": base_smea, "to": eff_smea})
    if eff_smea_dyn != base_smea_dyn:
        param_changes.append({"key": "smea_dyn", "label": "DYN", "from": base_smea_dyn, "to": eff_smea_dyn})
    if eff_skip_cfg != base_skip_cfg:
        param_changes.append({"key": "skip_cfg_above_sigma", "label": "SkipCFG", "from": base_skip_cfg, "to": eff_skip_cfg})

    # 3. Effective vibe
    base_vibe = _vibe_summary_from_template(template)
    imported_vibe = variant.get("importedVibeSignature")
    vibe_override = variant.get("vibeOverride") or {"mode": "inherit"}
    vibe_change: dict[str, Any] | None = None

    if isinstance(imported_vibe, dict):
        imp_count = int(imported_vibe.get("count") or 0)
        imp_hashes = list(imported_vibe.get("hashes") or [])
        imp_strengths = [_round_num(x, 4) for x in (imported_vibe.get("strengths") or []) if _round_num(x, 4) is not None]
        imp_ie = [_round_num(x, 4) for x in (imported_vibe.get("infoExtracted") or []) if _round_num(x, 4) is not None]
        effective_vibe = {
            "mode": "imported",
            "count": imp_count,
            "hashes": imp_hashes,
            "strengths": imp_strengths,
            "infoExtracted": imp_ie,
            "label": imported_vibe.get("label") or base_vibe.get("label"),
        }
        if (
            imp_count != base_vibe["count"]
            or imp_hashes != base_vibe["hashes"]
            or imp_strengths != base_vibe["strengths"]
            or imp_ie != base_vibe["infoExtracted"]
        ):
            from_desc = f"{base_vibe['count']}张 [{_format_num_list(base_vibe['strengths'])}]" if base_vibe["count"] else "无"
            to_desc = f"{imp_count}张 [{_format_num_list(imp_strengths)}]" if imp_count else "Off"
            if imp_hashes != base_vibe["hashes"] and imp_hashes:
                to_desc = f"{to_desc} ({'+'.join(imp_hashes)})"
            vibe_change = {
                "mode": "imported",
                "fromSummary": from_desc,
                "toSummary": to_desc,
                "label": f"Vibe {to_desc}",
            }
    else:
        v_mode = str(vibe_override.get("mode") or "inherit")
        if v_mode == "off":
            effective_vibe = {
                "mode": "off",
                "count": 0,
                "hashes": [],
                "strengths": [],
                "infoExtracted": [],
                "label": None,
            }
            if base_vibe["count"] > 0:
                from_desc = f"{base_vibe['count']}张 [{_format_num_list(base_vibe['strengths'])}]"
                vibe_change = {
                    "mode": "off",
                    "fromSummary": from_desc,
                    "toSummary": "Off",
                    "label": "Vibe: Off",
                }
        elif v_mode == "adjust_source":
            if base_vibe["count"] == 0:
                effective_vibe = {
                    "mode": "inherit",
                    "count": 0,
                    "hashes": [],
                    "strengths": [],
                    "infoExtracted": [],
                    "label": None,
                }
            else:
                raw_ie = [_round_num(x, 4) for x in (vibe_override.get("infoExtracted") or vibe_override.get("info_extracted") or [])]
                raw_ie = [x for x in raw_ie if x is not None]

                eff_s = _apply_vibe_scale_delta(base_vibe["strengths"], base_vibe["count"], vibe_override)
                eff_ie = _align_list_python(raw_ie, base_vibe["count"]) if raw_ie else list(base_vibe["infoExtracted"])
                effective_vibe = {
                    "mode": "adjust_source",
                    "count": base_vibe["count"],
                    "hashes": list(base_vibe["hashes"]),
                    "strengths": eff_s,
                    "infoExtracted": eff_ie,
                    "label": base_vibe.get("label"),
                }
                if eff_s != base_vibe["strengths"] or eff_ie != base_vibe["infoExtracted"]:
                    parts: list[str] = []
                    if eff_s != base_vibe["strengths"]:
                        parts.append(f"强度 {_format_num_list(base_vibe['strengths'])}→{_format_num_list(eff_s)}")
                    if eff_ie != base_vibe["infoExtracted"]:
                        from_ie = _format_num_list(base_vibe["infoExtracted"]) or "默认"
                        parts.append(f"提取 {from_ie}→{_format_num_list(eff_ie)}")
                    summary = " · ".join(parts)
                    vibe_change = {
                        "mode": "adjust_source",
                        "fromSummary": f"[{_format_num_list(base_vibe['strengths'])}]",
                        "toSummary": f"[{_format_num_list(eff_s)}]",
                        "label": f"Vibe {summary}",
                    }
        elif v_mode == "artist_vibe":
            artist_ref = str(vibe_override.get("artistRef") or vibe_override.get("artist_ref") or "").strip()
            raw_s = [_round_num(x, 4) for x in (vibe_override.get("strengths") or [])]
            raw_s = [x for x in raw_s if x is not None]
            raw_ie = [_round_num(x, 4) for x in (vibe_override.get("infoExtracted") or vibe_override.get("info_extracted") or [])]
            raw_ie = [x for x in raw_ie if x is not None]
            scale_raw = vibe_override.get("strengthScale") if vibe_override.get("strengthScale") is not None else vibe_override.get("strength_scale")
            delta_raw = vibe_override.get("strengthDelta") if vibe_override.get("strengthDelta") is not None else vibe_override.get("strength_delta")
            eff_count = max(1, len(raw_s), len(raw_ie))
            eff_s = raw_s
            eff_ie = raw_ie
            s_tag = ""
            if eff_s:
                s_tag = f" [{_format_num_list(eff_s)}]"
            elif scale_raw is not None:
                s_tag = f" ×{scale_raw:g}"
            elif delta_raw is not None:
                s_tag = f" {float(delta_raw):+g}"
            effective_vibe = {
                "mode": "artist_vibe",
                "count": eff_count,
                "hashes": [artist_ref] if artist_ref else [],
                "strengths": eff_s,
                "infoExtracted": eff_ie,
                "label": artist_ref or None,
                "artistRef": artist_ref,
                **({"strengthScale": float(scale_raw)} if scale_raw is not None else {}),
                **({"strengthDelta": float(delta_raw)} if delta_raw is not None else {}),
            }
            vibe_change = {
                "mode": "artist_vibe",
                "fromSummary": f"[{_format_num_list(base_vibe['strengths'])}]" if base_vibe["count"] else "无",
                "toSummary": f"{artist_ref}{s_tag}",
                "label": f"Vibe 画师: {artist_ref}{s_tag}",
            }
        elif v_mode == "image_vibe":
            raw_paths = vibe_override.get("paths") or ([vibe_override.get("path")] if vibe_override.get("path") else [])
            paths_list = [str(p).strip() for p in raw_paths if str(p).strip()]
            names = [Path(p).name for p in paths_list]
            cnt = max(1, len(paths_list))
            raw_s = [_round_num(x, 4) for x in (vibe_override.get("strengths") or [])]
            raw_s = [x for x in raw_s if x is not None]
            raw_ie = [_round_num(x, 4) for x in (vibe_override.get("infoExtracted") or vibe_override.get("info_extracted") or [])]
            raw_ie = [x for x in raw_ie if x is not None]
            eff_s = _align_list_python(raw_s or [0.6], cnt)
            eff_ie = _align_list_python(raw_ie or [1.0], cnt)
            names_desc = "+".join(names) or "image"
            effective_vibe = {
                "mode": "image_vibe",
                "count": cnt,
                "hashes": names,
                "strengths": eff_s,
                "infoExtracted": eff_ie,
                "label": names_desc,
                "paths": paths_list,
            }
            vibe_change = {
                "mode": "image_vibe",
                "fromSummary": f"[{_format_num_list(base_vibe['strengths'])}]" if base_vibe["count"] else "无",
                "toSummary": f"{names_desc} [{_format_num_list(eff_s)}]",
                "label": f"Vibe 图: {names_desc} [{_format_num_list(eff_s)}]",
            }
        else:
            effective_vibe = {
                "mode": "inherit",
                **base_vibe,
            }

    actual_diff = {
        "promptAdded": p_diff["added"],
        "promptRemoved": p_diff["removed"],
        "negativeAdded": n_diff["added"],
        "negativeRemoved": n_diff["removed"],
        "paramChanges": param_changes,
        "vibeChange": vibe_change,
    }

    if changes:
        actual_diff["positions"] = changes
    if issues:
        actual_diff["positionIssue"] = " · ".join(issues)

    diff_kinds: list[str] = []
    if "prompt" in unresolved or p_diff["added"] or p_diff["removed"] or any(op["channel"] == "prompt" for op in changes):
        diff_kinds.append("prompt")
    if "negative" in unresolved or n_diff["added"] or n_diff["removed"] or any(op["channel"] == "negative" for op in changes):
        diff_kinds.append("negative")
    if any(pc["key"] in ("scale", "cfg_rescale", "skip_cfg_above_sigma") for pc in param_changes):
        diff_kinds.append("cfg")
    if any(pc["key"] not in ("scale", "cfg_rescale", "skip_cfg_above_sigma") for pc in param_changes):
        diff_kinds.append("params")
    if vibe_change is not None:
        diff_kinds.append("vibe")

    key_parts: list[str] = []
    # Abstract only the bound transformation. Keep additional changes and
    # arbitrary per-cell overrides literal, including unrelated prompt edits.
    group_diff = p_diff
    if (role_prompt != base_prompt and (p_diff["added"] or p_diff["removed"])
            and (override.get("prompt") is None or
                 list(map(normalize_tag, tokenize_prompt(effective_prompt))) ==
                 list(map(normalize_tag, tokenize_prompt(starting_prompt))))):
        group_diff = compute_tag_diff(role_prompt, effective_prompt)
        change = compare_roles.describe(role_edit)
        actual_diff["roleChange"] = dict(change, added=group_diff["added"], removed=group_diff["removed"])
        key_parts.append(change["key"])
    if group_diff["added"]:
        key_parts.append("P+:" + "|".join(sorted(normalize_tag(t) for t in group_diff["added"])))
    if group_diff["removed"]:
        key_parts.append("P-:" + "|".join(sorted(normalize_tag(t) for t in group_diff["removed"])))
    if n_diff["added"]:
        key_parts.append("N+:" + "|".join(sorted(normalize_tag(t) for t in n_diff["added"])))
    if n_diff["removed"]:
        key_parts.append("N-:" + "|".join(sorted(normalize_tag(t) for t in n_diff["removed"])))
    for pc in sorted(param_changes, key=lambda x: x["key"]):
        key_parts.append(f"{pc['key']}={pc['to']}")
    if vibe_change is not None:
        if effective_vibe["mode"] == "off":
            key_parts.append("vibe=off")
        elif effective_vibe["mode"] == "imported":
            key_parts.append(
                "vibe=imp:"
                + "+".join(effective_vibe["hashes"])
                + "@"
                + ",".join(f"{x:g}" for x in effective_vibe["strengths"])
                + "#"
                + ",".join(f"{x:g}" for x in effective_vibe["infoExtracted"])
            )
        elif effective_vibe["mode"] == "artist_vibe":
            key_parts.append(
                f"vibe=artist:{effective_vibe.get('artistRef', '')}@"
                + ",".join(f"{x:g}" for x in effective_vibe["strengths"])
                + f"*s{effective_vibe.get('strengthScale', '')}+d{effective_vibe.get('strengthDelta', '')}#"
                + ",".join(f"{x:g}" for x in effective_vibe["infoExtracted"])
            )
        elif effective_vibe["mode"] == "image_vibe":
            key_parts.append(
                "vibe=img:"
                + "+".join(effective_vibe["hashes"])
                + "@"
                + ",".join(f"{x:g}" for x in effective_vibe["strengths"])
                + "#"
                + ",".join(f"{x:g}" for x in effective_vibe["infoExtracted"])
            )
        else:
            key_parts.append(
                "vibe=adj:"
                + ",".join(f"{x:g}" for x in effective_vibe["strengths"])
                + "#"
                + ",".join(f"{x:g}" for x in effective_vibe["infoExtracted"])
            )

    if changes:
        key_parts.append(positions.diff_key(changes))
    if issues:
        key_parts = ["PENDING:" + actual_diff["positionIssue"]]
    actual_diff_key = ";".join(key_parts) if key_parts else "baseline"
    is_noop = variant.get("role") != "baseline" and actual_diff_key == "baseline"

    norm_p = ", ".join(tokenize_prompt(effective_prompt))
    norm_n = ", ".join(tokenize_prompt(effective_negative))
    if effective_vibe["mode"] == "off":
        vibe_sig = "off"
    elif effective_vibe["mode"] == "artist_vibe":
        vibe_sig = (
            f"artist_vibe:{effective_vibe.get('artistRef', '')}@"
            f"{','.join(f'{x:g}' for x in effective_vibe['strengths'])}"
            f"*s{effective_vibe.get('strengthScale', '')}+d{effective_vibe.get('strengthDelta', '')}"
            f"#{','.join(f'{x:g}' for x in effective_vibe['infoExtracted'])}"
        )
    elif effective_vibe["mode"] == "image_vibe":
        vibe_sig = (
            f"image_vibe:{'+'.join(effective_vibe.get('paths') or effective_vibe['hashes'])}@"
            f"{','.join(f'{x:g}' for x in effective_vibe['strengths'])}"
            f"#{','.join(f'{x:g}' for x in effective_vibe['infoExtracted'])}"
        )
    else:
        vibe_sig = (
            f"{effective_vibe['mode']}:{'+'.join(effective_vibe['hashes'])}@"
            f"{','.join(f'{x:g}' for x in effective_vibe['strengths'])}"
            f"#{','.join(f'{x:g}' for x in effective_vibe['infoExtracted'])}"
        )

    effective_signature = ":::".join(
        [
            norm_p,
            norm_n,
            str(eff_seed),
            str(eff_scale),
            str(eff_rescale),
            str(eff_steps),
            str(eff_sampler),
            str(eff_noise),
            str(eff_model),
            str(eff_smea),
            str(eff_smea_dyn),
            str(eff_skip_cfg),
            vibe_sig,
        ]
    )

    return {
        "effectivePrompt": effective_prompt,
        "effectiveNegative": effective_negative,
        "effectiveParams": {
            "scale": eff_scale,
            "cfg_rescale": eff_rescale,
            "steps": eff_steps,
            "sampler": eff_sampler,
            "noise_schedule": eff_noise,
            "model": eff_model,
            "seed": eff_seed,
            **({"smea": eff_smea} if eff_smea is not None else {}),
            **({"smea_dyn": eff_smea_dyn} if eff_smea_dyn is not None else {}),
            **({"skip_cfg_above_sigma": eff_skip_cfg} if eff_skip_cfg is not None else {}),
            **({"_clear_skip_cfg": True} if "skip_cfg_above_sigma" in overrides and eff_skip_cfg is None else {}),
        },
        "effectiveVibe": effective_vibe,
        "actualDiff": actual_diff,
        "actualDiffKey": actual_diff_key,
        "diffKinds": diff_kinds,
        "isNoOp": is_noop,
        "effectiveSignature": effective_signature,
    }


def format_actual_diff_label(actual_diff: dict[str, Any], is_baseline: bool = False) -> str:
    if is_baseline:
        return "对照组 (基准)"
    if actual_diff.get("positionIssue"):
        return "待确认 · " + actual_diff["positionIssue"]
    parts = [positions.label(op) for op in actual_diff.get("positions", [])]
    if role_change := actual_diff.get("roleChange"):
        parts.insert(0, role_change["label"])
        actual_diff = dict(actual_diff, promptAdded=role_change["added"], promptRemoved=role_change["removed"])

    def other_additions(channel):
        tags = list(actual_diff.get(channel + "Added") or [])
        for op in actual_diff.get("positions", []):
            if op["channel"] == channel and op["op"] == "insert":
                for word in tokenize_prompt(", ".join(op["block"])):
                    idx = next((i for i, tag in enumerate(tags) if normalize_tag(word) == normalize_tag(tag)), None)
                    if idx is not None:
                        tags.pop(idx)
        return tags

    for t in other_additions("prompt"):
        parts.append(f"+{t}")
    for t in actual_diff.get("promptRemoved") or []:
        parts.append(f"-{t}")
    for t in other_additions("negative"):
        parts.append(f"N+{t}")
    for t in actual_diff.get("negativeRemoved") or []:
        parts.append(f"N-{t}")
    for pc in actual_diff.get("paramChanges") or []:
        before, after = pc["from"], pc["to"]
        if pc["key"] in ("scale", "cfg_rescale", "skip_cfg_above_sigma"):
            short = _round_num(before), _round_num(after)
            if short[0] != short[1]:
                before, after = short
        parts.append(f"{pc['label']}: {before}→{after}")
    vc = actual_diff.get("vibeChange")
    if isinstance(vc, dict) and vc.get("label"):
        parts.append(str(vc["label"]))
    return " · ".join(parts) if parts else "无实际变化"


def _file_sha256(path: str | Path | None) -> str | None:
    if not path:
        return None
    try:
        p = Path(path)
        if not p.is_file():
            return None
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest().lower()
    except OSError:
        return None


def _normalize_source_path(path: str | None) -> str | None:
    if not path:
        return None
    try:
        return str(Path(path).resolve()).lower()
    except OSError:
        return str(path).lower()


def _case_source_hash(case: dict[str, Any], *, populate: bool = False) -> str | None:
    tpl = case.get("template")
    if not isinstance(tpl, dict):
        return None
    src = tpl.get("sourceImage")
    if not isinstance(src, dict):
        return None
    existing = src.get("sourceHash")
    if isinstance(existing, str) and existing.strip():
        normalized = existing.strip().lower()
        if populate and normalized != existing:
            src["sourceHash"] = normalized
        return normalized
    sp = src.get("sourcePath")
    computed = _file_sha256(sp)
    if computed and populate:
        src["sourceHash"] = computed
    return computed


def _build_existing_case_dedupe_sets(cases: list[dict[str, Any]], *, cached=False) -> tuple[set[str], set[str]]:
    existing_hashes: set[str] = set()
    existing_paths_without_hash: set[str] = set()
    for c in cases:
        image = (c.get("template") or {}).get("sourceImage") or {}
        h = image.get("sourceHash") if cached else _case_source_hash(c, populate=True)
        if h:
            existing_hashes.add(h)
            continue
        sp = ((c.get("template") or {}).get("sourceImage") or {}).get("sourcePath")
        norm_sp = str(sp).lower() if cached and sp else _normalize_source_path(sp)
        if norm_sp:
            existing_paths_without_hash.add(norm_sp)
    return existing_hashes, existing_paths_without_hash


def _is_duplicate_case(
    case: dict[str, Any],
    existing_hashes: set[str],
    existing_paths_without_hash: set[str],
) -> bool:
    h = _case_source_hash(case, populate=True)
    if h:
        image = (case.get("template") or {}).get("sourceImage") or {}
        if h in existing_hashes or _normalize_source_path(image.get("sourcePath")) in existing_paths_without_hash:
            return True
        existing_hashes.add(h)
        return False
    sp = ((case.get("template") or {}).get("sourceImage") or {}).get("sourcePath")
    norm_sp = _normalize_source_path(sp)
    if norm_sp:
        if norm_sp in existing_paths_without_hash:
            return True
        existing_paths_without_hash.add(norm_sp)
        return False
    return False


def sanitize_template_for_storage(template: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(template, dict):
        return {}
    cleaned = dict(template)
    raw = cleaned.get("raw_parameters")
    if isinstance(raw, dict):
        rp = dict(raw)
        for key in _HEAVY_RAW_KEYS:
            rp.pop(key, None)
        cleaned["raw_parameters"] = rp
    src = cleaned.get("sourceImage")
    if isinstance(src, dict):
        src_copy = dict(src)
        preview = src_copy.get("previewUrl")
        if isinstance(preview, str) and preview.startswith("data:"):
            src_copy.pop("previewUrl", None)
        sh = src_copy.get("sourceHash")
        if isinstance(sh, str) and sh.strip():
            src_copy["sourceHash"] = sh.strip().lower()
        elif src_copy.get("sourcePath"):
            computed = _file_sha256(src_copy["sourcePath"])
            if computed:
                src_copy["sourceHash"] = computed
        cleaned["sourceImage"] = src_copy
    return cleaned


def _template_from_image(path: Path, *, metadata: dict | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read PNG metadata and build a standardized SourceCase template + extra artist info."""
    try:
        dims = read_png_dimensions(path)
    except Exception:
        dims = {"width": 1024, "height": 1024}

    png_text: dict[str, Any] = {}
    params: dict[str, Any] = {}
    try:
        meta = metadata if metadata is not None else read_image_parameters(path)
        png_text = meta.get("png_text") or {}
        raw_params = meta.get("parameters") or {}
        if isinstance(raw_params, dict):
            params = dict(raw_params)
    except Exception:
        pass

    prompt = params.get("prompt") or ""
    if not prompt and isinstance(params.get("v4_prompt"), dict):
        cap = params["v4_prompt"].get("caption")
        if isinstance(cap, dict):
            prompt = cap.get("base_caption") or ""

    negative = params.get("negative_prompt") or params.get("uc") or ""
    if not negative and isinstance(params.get("v4_negative_prompt"), dict):
        cap = params["v4_negative_prompt"].get("caption")
        if isinstance(cap, dict):
            negative = cap.get("base_caption") or ""

    raw_model = params.get("model") or png_text.get("Source")
    model = normalize_novelai_model(str(raw_model)) if raw_model else "nai-diffusion-4-5-full"
    extra = extract_artist_metadata(params, png_text)

    template = sanitize_template_for_storage(
        {
            "prompt": str(prompt or ""),
            "negative": str(negative or ""),
            "seed": int(params["seed"]) if params.get("seed") is not None else -1,
            "width": int(dims.get("width") or 1024),
            "height": int(dims.get("height") or 1024),
            "steps": int(params.get("steps") or 28),
            "scale": float(params.get("scale")) if params.get("scale") is not None else 5.0,
            "cfg_rescale": float(params["cfg_rescale"]) if params.get("cfg_rescale") is not None else None,
            "skip_cfg_above_sigma": _numeric_param(params.get("skip_cfg_above_sigma")),
            "sampler": str(params.get("sampler") or "k_euler"),
            "noise_schedule": str(params["noise_schedule"]) if params.get("noise_schedule") else None,
            "model": model,
            "vibeSummary": {
                "count": extra["vibe_summary"]["count"],
                "hashes": extra["vibe_summary"]["hashes"],
                "strengths": extra["vibe_summary"]["strengths"],
                "infoExtracted": extra["vibe_summary"]["info_extracted"],
                "label": extra["vibe_summary"]["label"],
            },
            "raw_parameters": params,
            **({"nodeRefs": refs} if (refs := position_nodes.references(png_text)) else {}),
            "sourceImage": {
                "filename": path.name,
                "sourcePath": str(path.resolve()),
                "sourceHash": _file_sha256(path),
            },
        }
    )
    return template, extra


def _list_pngs_in_dir(directory: Path) -> list[Path]:
    files = [
        p
        for p in directory.iterdir()
        if p.is_file()
        and p.suffix.lower() == ".png"
        and not p.name.startswith("zz_")
        and not p.name.startswith(".")
    ]
    files.sort(key=lambda p: _natural_sort_key(p.name))
    return files


def _resolve_case_dirs(root: Path) -> tuple[str, list[Path]]:
    direct_pngs = _list_pngs_in_dir(root)
    if direct_pngs:
        return "single_folder", [root]
    subdirs = [
        p
        for p in root.iterdir()
        if p.is_dir() and not p.name.startswith(".") and any(
            c.is_file() and c.suffix.lower() == ".png" and not c.name.startswith("zz_")
            for c in p.iterdir()
        )
    ]
    subdirs.sort(key=lambda p: _natural_sort_key(p.name))
    return "multi_folder", subdirs


def _folder_variant_key(base_tpl: dict[str, Any], img_tpl: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Build a canonical key and metadata describing how an imported PNG differs from the case baseline."""
    p_diff = compute_tag_diff(base_tpl.get("prompt", ""), img_tpl.get("prompt", ""))
    n_diff = compute_tag_diff(base_tpl.get("negative", ""), img_tpl.get("negative", ""))

    base_vibe = _vibe_summary_from_template(base_tpl)
    img_vibe = _vibe_summary_from_template(img_tpl)

    vibe_sig = {
        "count": img_vibe["count"],
        "hashes": img_vibe["hashes"],
        "strengths": img_vibe["strengths"],
        "infoExtracted": img_vibe["infoExtracted"],
        "label": img_vibe.get("label"),
    }

    param_overrides: dict[str, Any] = {}
    for field in ("scale", "cfg_rescale", "skip_cfg_above_sigma"):
        value = _template_param(img_tpl, field)
        if value != _template_param(base_tpl, field):
            param_overrides[field] = value if field == "skip_cfg_above_sigma" else {"mode": "set", "value": value}
    if img_tpl.get("steps") != base_tpl.get("steps"):
        param_overrides["steps"] = img_tpl.get("steps")
    if img_tpl.get("sampler") != base_tpl.get("sampler"):
        param_overrides["sampler"] = img_tpl.get("sampler")
    if img_tpl.get("noise_schedule") != base_tpl.get("noise_schedule"):
        param_overrides["noise_schedule"] = img_tpl.get("noise_schedule")
    if img_tpl.get("seed") != base_tpl.get("seed"):
        param_overrides["seed"] = img_tpl.get("seed")

    prompt_diff = None
    if p_diff["added"] or p_diff["removed"]:
        prompt_diff = {"added": p_diff["added"], "removed": p_diff["removed"]}
    negative_diff = None
    if n_diff["added"] or n_diff["removed"]:
        negative_diff = {"added": n_diff["added"], "removed": n_diff["removed"]}

    key = json.dumps(
        {
            "p": prompt_diff,
            "n": negative_diff,
            "po": param_overrides,
            "v": {
                "c": vibe_sig["count"],
                "h": vibe_sig["hashes"],
                "s": vibe_sig["strengths"],
                "ie": vibe_sig["infoExtracted"],
            },
        },
        sort_keys=True,
        ensure_ascii=False,
    )

    label_parts: list[str] = []
    if img_vibe["count"] != base_vibe["count"] or img_vibe["hashes"] != base_vibe["hashes"] or img_vibe["strengths"] != base_vibe["strengths"] or img_vibe["infoExtracted"] != base_vibe["infoExtracted"] or img_vibe["count"] > 0:
        if img_vibe["count"] == 0:
            label_parts.append("Vibe: Off")
        else:
            s_text = _format_num_list(img_vibe["strengths"])
            label_parts.append(f"Vibe×{img_vibe['count']} [{s_text}]")
    for field, label in (("scale", "CFG"), ("cfg_rescale", "Rescale"), ("skip_cfg_above_sigma", "SkipCFG")):
        if field in param_overrides:
            value = _template_param(img_tpl, field)
            label_parts.append(f"{label} {value if value is not None else 'Off'}")
    if prompt_diff:
        label_parts.append(f"Prompt +{len(prompt_diff['added'])}/-{len(prompt_diff['removed'])}")

    return key, {
        "name": " · ".join(label_parts) if label_parts else "基准图",
        "promptDiff": prompt_diff,
        "negativeDiff": negative_diff,
        "paramOverrides": param_overrides or None,
        "importedVibeSignature": vibe_sig,
    }


def _normalize_diff_dict(diff: Any) -> dict[str, Any] | None:
    if not isinstance(diff, dict):
        return None
    added = [str(t).strip() for t in (diff.get("added") or []) if str(t).strip()]
    removed = [str(t).strip() for t in (diff.get("removed") or []) if str(t).strip()]
    replaced = [
        {"from": str(r["from"]).strip(), "to": str(r["to"]).strip()}
        for r in (diff.get("replaced") or [])
        if isinstance(r, dict) and str(r.get("from") or "").strip() and str(r.get("to") or "").strip()
    ]
    regex_replaces = [
        {
            "pattern": str(r["pattern"]),
            "replacement": str(r.get("replacement") if r.get("replacement") is not None else ""),
            **({"flags": str(r["flags"])} if r.get("flags") else {}),
        }
        for r in (diff.get("regexReplaces") or [])
        if isinstance(r, dict) and str(r.get("pattern") or "")
    ]
    position_edits = diff.get("positionEdits")
    if not (added or removed or replaced or regex_replaces or position_edits):
        return None
    out: dict[str, Any] = {"added": added, "removed": removed}
    if replaced:
        out["replaced"] = replaced
    if regex_replaces:
        out["regexReplaces"] = regex_replaces
    if position_edits:
        out["positionEdits"] = position_edits
    return out


def _variant_spec_key(spec: dict[str, Any]) -> str:
    """Canonical key for deduplicating and reusing VariantSpec columns."""
    prompt_diff = _normalize_diff_dict(spec.get("promptDiff"))
    negative_diff = _normalize_diff_dict(spec.get("negativeDiff"))
    po = spec.get("paramOverrides") or {}
    vibe_sig = spec.get("importedVibeSignature") or {}
    vibe_ov = spec.get("vibeOverride")
    payload: dict[str, Any] = {
        "p": prompt_diff,
        "n": negative_diff,
        "po": po,
        "v": {
            "c": int(vibe_sig.get("count") or 0),
            "h": list(vibe_sig.get("hashes") or []),
            "s": list(vibe_sig.get("strengths") or []),
            "ie": list(vibe_sig.get("infoExtracted") or []),
        },
    }
    if spec.get("roleEdit"):
        payload["roleEdit"] = spec["roleEdit"]
    if isinstance(vibe_ov, dict) and vibe_ov.get("mode") and vibe_ov.get("mode") != "inherit":
        payload["vo"] = vibe_ov
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def _merge_override_dict(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = json.loads(json.dumps(base)) if base else {}
    for key in ("promptDiff", "negativeDiff"):
        if key in patch and isinstance(patch[key], dict):
            prev = merged.setdefault(key, {})
            cur = patch[key]
            if cur.get("added"):
                prev["added"] = list(prev.get("added") or []) + list(cur["added"])
            if cur.get("removed"):
                prev["removed"] = list(prev.get("removed") or []) + list(cur["removed"])
            if cur.get("replaced"):
                prev["replaced"] = list(prev.get("replaced") or []) + list(cur["replaced"])
            if cur.get("positionEdits"):
                prev["positionEdits"] = list(prev.get("positionEdits") or []) + list(cur["positionEdits"])
            if cur.get("regexReplaces"):
                prev["regexReplaces"] = list(prev.get("regexReplaces") or []) + list(cur["regexReplaces"])
    if "paramOverrides" in patch and isinstance(patch["paramOverrides"], dict):
        po = merged.setdefault("paramOverrides", {})
        po.update(patch["paramOverrides"])
    if "vibeOverride" in patch and isinstance(patch["vibeOverride"], dict):
        merged["vibeOverride"] = json.loads(json.dumps(patch["vibeOverride"]))
    if "name" in patch and patch["name"]:
        merged["name"] = str(patch["name"])
    return merged


def _axis_step_to_patch(axis: str, value: Any, label: str | None = None) -> tuple[str, dict[str, Any]]:
    norm_axis = str(axis).strip().lower()
    if norm_axis in ("scale", "cfg"):
        val = float(value)
        return label or f"CFG {val:g}", {"paramOverrides": {"scale": {"mode": "set", "value": val}}}
    if norm_axis == "cfg_rescale":
        val = float(value)
        return label or f"Rescale {val:g}", {"paramOverrides": {"cfg_rescale": {"mode": "set", "value": val}}}
    if norm_axis == "steps":
        val = int(value)
        return label or f"Steps {val}", {"paramOverrides": {"steps": val}}
    if norm_axis == "sampler":
        val = str(value)
        return label or val, {"paramOverrides": {"sampler": val}}
    if norm_axis == "noise_schedule":
        val = str(value)
        return label or f"Schedule {val}", {"paramOverrides": {"noise_schedule": val}}
    if norm_axis == "model":
        val = str(value)
        return label or val, {"paramOverrides": {"model": val}}
    if norm_axis == "smea":
        val = bool(value)
        return label or f"SMEA {'On' if val else 'Off'}", {"paramOverrides": {"smea": val}}
    if norm_axis == "smea_dyn":
        val = bool(value)
        return label or f"DYN {'On' if val else 'Off'}", {"paramOverrides": {"smea_dyn": val}}
    if norm_axis == "skip_cfg_above_sigma":
        if value is None or str(value).lower() == "none":
            return label or "SkipCFG Off", {"paramOverrides": {"skip_cfg_above_sigma": None}}
        val = float(value)
        return label or f"SkipCFG {val:g}", {"paramOverrides": {"skip_cfg_above_sigma": val}}
    if norm_axis in ("seed_offset", "seedoffset"):
        val = int(value)
        return label or (f"Seed {val:+d}" if val != 0 else "Seed 原值"), {"paramOverrides": {"seedOffset": val}}
    if norm_axis == "vibe_off":
        return label or "Vibe: Off", {"vibeOverride": {"mode": "off"}}
    if norm_axis == "vibe_strength":
        if value is None or str(value).strip().lower() in ("off", "none"):
            return label or "Vibe: Off", {"vibeOverride": {"mode": "off"}}
        vals = [float(x) for x in (value if isinstance(value, list) else [value])]
        return label or f"Vibe [{_format_num_list(vals)}]", {"vibeOverride": {"mode": "adjust_source", "strengths": vals}}
    if norm_axis == "vibe_scale":
        if value is None or str(value).strip().lower() in ("off", "none"):
            return label or "Vibe: Off", {"vibeOverride": {"mode": "off"}}
        factor = float(value)
        if factor == 1.0:
            return label or "Vibe 原强度", {"vibeOverride": {"mode": "inherit"}}
        return label or f"Vibe ×{factor:g}", {"vibeOverride": {"mode": "adjust_source", "strengthScale": factor}}
    if norm_axis == "vibe_delta":
        if value is None or str(value).strip().lower() in ("off", "none"):
            return label or "Vibe: Off", {"vibeOverride": {"mode": "off"}}
        delta = float(value)
        if delta == 0.0:
            return label or "Vibe 原强度", {"vibeOverride": {"mode": "inherit"}}
        return label or f"Vibe {delta:+g}", {"vibeOverride": {"mode": "adjust_source", "strengthDelta": delta}}
    if norm_axis in ("vibe_info", "vibe_ie"):
        vals = [float(x) for x in (value if isinstance(value, list) else [value])]
        return label or f"Vibe 提取 [{_format_num_list(vals)}]", {"vibeOverride": {"mode": "adjust_source", "infoExtracted": vals}}
    if norm_axis == "artist_vibe":
        if isinstance(value, dict):
            ref = str(value.get("artistRef") or value.get("artist_ref") or "").strip()
            vo = {"mode": "artist_vibe", "artistRef": ref, **{k: v for k, v in value.items() if k not in ("mode", "artist_ref")}}
            return label or f"Vibe 画师: {ref}", {"vibeOverride": vo}
        ref = str(value).strip()
        return label or f"Vibe 画师: {ref}", {"vibeOverride": {"mode": "artist_vibe", "artistRef": ref}}
    if norm_axis == "image_vibe":
        if isinstance(value, dict):
            paths = list(value.get("paths") or ([value["path"]] if value.get("path") else []))
            vo = {"mode": "image_vibe", "paths": paths, **{k: v for k, v in value.items() if k not in ("mode", "path")}}
            return label or f"Vibe 图: {'+'.join(Path(p).name for p in paths)}", {"vibeOverride": vo}
        paths = [str(x) for x in (value if isinstance(value, list) else [value])]
        return label or f"Vibe 图: {'+'.join(Path(p).name for p in paths)}", {"vibeOverride": {"mode": "image_vibe", "paths": paths}}
    raise ValueError(f"Unsupported sweep/matrix axis: {axis}")


def build_variant_specs(builder: dict[str, Any], *, start_order: int = 1) -> list[dict[str, Any]]:
    """Expand a single/sweep/matrix/ablate/seed_fanout builder spec into normalized VariantSpec dicts."""
    if not isinstance(builder, dict):
        raise ValueError("Variant builder entry must be an object")
    b_type = str(builder.get("type") or "single").strip().lower()
    base = builder.get("base") if isinstance(builder.get("base"), dict) else {}
    specs: list[dict[str, Any]] = []

    def _make_variant(name: str, body: dict[str, Any], role: str = "variant") -> dict[str, Any]:
        merged = _merge_override_dict(base, body)
        p_diff = _normalize_diff_dict(merged.get("promptDiff"))
        n_diff = _normalize_diff_dict(merged.get("negativeDiff"))
        po = merged.get("paramOverrides") if isinstance(merged.get("paramOverrides"), dict) else None
        vo = merged.get("vibeOverride") if isinstance(merged.get("vibeOverride"), dict) else None
        spec: dict[str, Any] = {
            "id": str(body.get("id") or _make_id("var")),
            "name": name,
            "role": role,
            "order": start_order + len(specs),
            "visible": bool(body.get("visible", True)),
        }
        if p_diff:
            spec["promptDiff"] = p_diff
        if n_diff:
            spec["negativeDiff"] = n_diff
        if po:
            spec["paramOverrides"] = po
        if vo:
            spec["vibeOverride"] = vo
        return spec

    if b_type == "single":
        role = "baseline" if builder.get("role") == "baseline" else "variant"
        name = str(builder.get("name") or f"变体 {start_order}")
        specs.append(_make_variant(name, builder, role=role))
        return specs

    if b_type == "sweep":
        axis = str(builder.get("axis") or "")
        values = builder.get("values") or []
        labels = builder.get("labels") or []
        prefix = str(builder.get("namePrefix") or "").strip()
        if not axis or not isinstance(values, list) or not values:
            raise ValueError("sweep builder requires non-empty axis and values")
        for idx, val in enumerate(values):
            lbl = str(labels[idx]) if idx < len(labels) and labels[idx] is not None else None
            step_name, patch = _axis_step_to_patch(axis, val, lbl)
            full_name = f"{prefix} · {step_name}" if prefix else step_name
            specs.append(_make_variant(full_name, patch))
        return specs

    if b_type == "matrix":
        axes = builder.get("axes") or []
        joiner = str(builder.get("nameJoiner") if builder.get("nameJoiner") is not None else " × ")
        prefix = str(builder.get("namePrefix") or "").strip()
        if not isinstance(axes, list) or len(axes) < 2:
            raise ValueError("matrix builder requires at least 2 axes")
        axis_options: list[list[tuple[str, dict[str, Any]]]] = []
        total_combos = 1
        for ax in axes:
            if not isinstance(ax, dict):
                raise ValueError("matrix axis must be an object")
            ax_name = str(ax.get("axis") or "")
            vals = ax.get("values") or []
            lbls = ax.get("labels") or []
            if not ax_name or not isinstance(vals, list) or not vals:
                raise ValueError("Each matrix axis requires non-empty axis and values")
            total_combos *= len(vals)
            if total_combos > 64:
                raise ValueError(f"Matrix combinations ({total_combos}) exceed safety limit of 64 variants")
            axis_options.append(
                [
                    _axis_step_to_patch(ax_name, v, str(lbls[i]) if i < len(lbls) and lbls[i] is not None else None)
                    for i, v in enumerate(vals)
                ]
            )
        for combo in itertools.product(*axis_options):
            combined_patch: dict[str, Any] = {}
            names: list[str] = []
            for step_name, step_patch in combo:
                names.append(step_name)
                combined_patch = _merge_override_dict(combined_patch, step_patch)
            full_name = joiner.join(names)
            if prefix:
                full_name = f"{prefix} · {full_name}"
            specs.append(_make_variant(full_name, combined_patch))
        return specs

    if b_type == "ablate":
        tags = [str(t).strip() for t in (builder.get("tags") or []) if str(t).strip()]
        if not tags:
            raise ValueError("ablate builder requires non-empty tags")
        mode = str(builder.get("mode") or "leave_one_out").strip().lower()
        target = str(builder.get("target") or "prompt").strip().lower()
        diff_key = "negativeDiff" if target == "negative" else "promptDiff"
        tag_prefix = "N" if target == "negative" else ""

        if mode == "leave_one_out":
            for tag in tags:
                specs.append(_make_variant(f"去 {tag_prefix}{tag}", {diff_key: {"removed": [tag]}}))
        elif mode == "cumulative":
            for idx in range(len(tags)):
                subset = tags[: idx + 1]
                label = f"累加去 {tag_prefix}×{len(subset)}: {', '.join(subset[:2])}" + ("…" if len(subset) > 2 else "")
                specs.append(_make_variant(label, {diff_key: {"removed": subset}}))
        elif mode == "add_each":
            for tag in tags:
                specs.append(_make_variant(f"加 {tag_prefix}+{tag}", {diff_key: {"added": [tag]}}))
        else:
            raise ValueError(f"Unsupported ablate mode: {mode}")
        return specs

    if b_type in ("seed_fanout", "seed"):
        offsets = builder.get("offsets")
        if offsets is None:
            cnt = int(builder.get("count") or 3)
            offsets = list(range(1, cnt + 1))
        for off in offsets:
            step_name, patch = _axis_step_to_patch("seed_offset", int(off))
            specs.append(_make_variant(step_name, patch))
        return specs

    raise ValueError(f"Unsupported variant builder type: {b_type}")


def _safe_image_similarity(left_path: str | Path | None, right_path: str | Path | None) -> dict[str, Any] | None:
    if not left_path or not right_path:
        return None
    try:
        lp = Path(str(left_path)).resolve()
        rp = Path(str(right_path)).resolve()
    except OSError:
        return None
    if not lp.is_file() or not rp.is_file():
        return None
    if str(lp).lower() == str(rp).lower():
        return {"similarity": 1.0, "dhashDistance": 0}
    try:
        res = image_similarity(lp, rp)
        return {
            "similarity": res.get("similarity"),
            "dhashDistance": res.get("dhash_distance"),
        }
    except Exception as exc:  # noqa: BLE001
        return {"similarity": None, "dhashDistance": None, "error": str(exc)}


def _compute_cell_similarity_unlocked(
    exp: dict[str, Any],
    case_id: str,
    variant_id: str,
    *,
    force: bool = False,
) -> bool:
    cases = exp.get("cases") or []
    variants = exp.get("variants") or []
    case = next((c for c in cases if c.get("id") == case_id), None)
    variant = next((v for v in variants if v.get("id") == variant_id), None)
    if case is None or variant is None:
        return False
    row = (exp.get("cells") or {}).get(case_id) or {}
    cell = row.get(variant_id)
    if not isinstance(cell, dict) or cell.get("status") != "succeeded":
        return False
    result_path = (cell.get("resultImage") or {}).get("path")
    if not result_path:
        return False

    existing = dict(cell.get("similarity") or {}) if isinstance(cell.get("similarity"), dict) else {}
    changed = False

    source_path = ((case.get("template") or {}).get("sourceImage") or {}).get("sourcePath")
    if source_path and (force or "vsSource" not in existing):
        vs_src = _safe_image_similarity(source_path, result_path)
        if vs_src is not None:
            existing["vsSource"] = vs_src
            changed = True

    baseline_var = next((v for v in variants if v.get("role") == "baseline"), variants[0] if variants else None)
    if baseline_var and baseline_var.get("id") != variant_id:
        base_cell = row.get(baseline_var["id"])
        base_path = (
            (base_cell.get("resultImage") or {}).get("path")
            if isinstance(base_cell, dict) and base_cell.get("status") == "succeeded"
            else None
        )
        if base_path and (force or "vsBaseline" not in existing):
            vs_base = _safe_image_similarity(base_path, result_path)
            if vs_base is not None:
                existing["vsBaseline"] = vs_base
                changed = True

    if changed:
        cell["similarity"] = existing
    return changed


def _experiment_needs_similarity_backfill(exp: dict[str, Any]) -> bool:
    cases = exp.get("cases") or []
    variants = exp.get("variants") or []
    if not cases or not variants:
        return False
    cells = exp.get("cells") or {}
    baseline_var = next((v for v in variants if v.get("role") == "baseline"), variants[0])
    base_var_id = baseline_var.get("id")
    for case in cases:
        case_id = case.get("id")
        if not case_id:
            continue
        row = cells.get(case_id) or {}
        source_path = ((case.get("template") or {}).get("sourceImage") or {}).get("sourcePath")
        has_source = bool(source_path and Path(str(source_path)).is_file())
        base_cell = row.get(base_var_id) if base_var_id else None
        base_path = (
            (base_cell.get("resultImage") or {}).get("path")
            if isinstance(base_cell, dict) and base_cell.get("status") == "succeeded"
            else None
        )
        has_base = bool(base_path and Path(str(base_path)).is_file())
        for var in variants:
            var_id = var.get("id")
            if not var_id:
                continue
            cell = row.get(var_id)
            if not isinstance(cell, dict) or cell.get("status") != "succeeded":
                continue
            result_path = (cell.get("resultImage") or {}).get("path")
            if not result_path or not Path(str(result_path)).is_file():
                continue
            sim = cell.get("similarity") if isinstance(cell.get("similarity"), dict) else {}
            if has_source and "vsSource" not in sim:
                return True
            if base_var_id and var_id != base_var_id and has_base and "vsBaseline" not in sim:
                return True
    return False


def _summarize_similarity(sim_entries: list[dict[str, Any]]) -> dict[str, Any]:
    vs_base_vals: list[float] = []
    vs_src_vals: list[float] = []
    dhash_base_vals: list[int] = []
    dhash_src_vals: list[int] = []
    for sim in sim_entries:
        if not isinstance(sim, dict):
            continue
        vb = sim.get("vsBaseline")
        if isinstance(vb, dict):
            if isinstance(vb.get("similarity"), (int, float)):
                vs_base_vals.append(float(vb["similarity"]))
            if isinstance(vb.get("dhashDistance"), (int, float)):
                dhash_base_vals.append(int(vb["dhashDistance"]))
        vs = sim.get("vsSource")
        if isinstance(vs, dict):
            if isinstance(vs.get("similarity"), (int, float)):
                vs_src_vals.append(float(vs["similarity"]))
            if isinstance(vs.get("dhashDistance"), (int, float)):
                dhash_src_vals.append(int(vs["dhashDistance"]))
    return {
        "avgSimVsBaseline": round(sum(vs_base_vals) / len(vs_base_vals), 4) if vs_base_vals else None,
        "avgSimVsSource": round(sum(vs_src_vals) / len(vs_src_vals), 4) if vs_src_vals else None,
        "avgDhashVsBaseline": round(sum(dhash_base_vals) / len(dhash_base_vals), 2) if dhash_base_vals else None,
        "avgDhashVsSource": round(sum(dhash_src_vals) / len(dhash_src_vals), 2) if dhash_src_vals else None,
    }


def _recompute_experiment_diffs(experiment: dict[str, Any]) -> dict[str, Any]:
    """Ensure all cells in experiment have fresh actualDiff, actualDiffKey, diffKinds, isNoOp."""
    cases = {c["id"]: c for c in experiment.get("cases") or []}
    variants = {v["id"]: v for v in experiment.get("variants") or []}
    cells = experiment.setdefault("cells", {})
    for case_id, case in cases.items():
        row = cells.setdefault(case_id, {})
        for var_id, variant in variants.items():
            cell = row.get(var_id)
            if not isinstance(cell, dict):
                cell = {"status": "idle"}
                row[var_id] = cell
            resolved = resolve_cell_effective(case, variant, cell.get("cellOverride"))
            cell["actualDiff"] = resolved["actualDiff"]
            cell["actualDiffKey"] = resolved["actualDiffKey"]
            cell["diffKinds"] = resolved["diffKinds"]
            cell["isNoOp"] = resolved["isNoOp"]
    return experiment


def _experiment_tags(experiment: dict[str, Any]) -> list[str]:
    """Summarize actual variant differences, using recipes for experiments without cases."""
    kinds: set[str] = set()
    cases = experiment.get("cases") or []
    cells = experiment.get("cells") or {}
    for variant in experiment.get("variants") or []:
        if variant.get("role") == "baseline":
            continue
        if not cases:
            if variant.get("roleEdit") or _normalize_diff_dict(variant.get("promptDiff")) or _normalize_diff_dict(variant.get("negativeDiff")):
                kinds.add("prompt")
            if variant.get("paramOverrides"):
                kinds.add("params")
            if (variant.get("vibeOverride") or {}).get("mode", "inherit") != "inherit" or variant.get("importedVibeSignature"):
                kinds.add("vibe")
        for case in cases:
            cell = (cells.get(case["id"]) or {}).get(variant["id"]) or {}
            diff_kinds = cell.get("diffKinds")
            if diff_kinds is None:
                diff_kinds = resolve_cell_effective(case, variant, cell.get("cellOverride"))["diffKinds"]
            kinds.update(diff_kinds)
    return _tags_for_kinds(kinds)


def _tags_for_kinds(kinds):
    tags = []
    if kinds & {"prompt", "negative"}:
        tags.append("prompt")
    if kinds & {"cfg", "params"}:
        tags.append("params")
    if "vibe" in kinds:
        tags.append("vibe")
    return tags


def _build_experiment_summary(experiment: dict[str, Any], *, counts=None) -> dict[str, Any]:
    cases = experiment.get("cases") or []
    variants = experiment.get("variants") or []
    cells = experiment.get("cells") or {}
    runnable, succeeded = counts or (0, 0)
    for case in (() if counts is not None else cases):
        row = cells.get(case["id"]) or {}
        seen_sigs: set[str] = set()
        for var in variants:
            resolved = resolve_cell_effective(case, var, (row.get(var["id"]) or {}).get("cellOverride"))
            is_dup = resolved["effectiveSignature"] in seen_sigs
            if not is_dup and not resolved["actualDiff"].get("positionIssue"):
                seen_sigs.add(resolved["effectiveSignature"])
            if not resolved["isNoOp"] and not resolved["actualDiff"].get("positionIssue") and not is_dup:
                runnable += 1
            cell = row.get(var["id"]) or {}
            if cell.get("status") == "succeeded" and cell.get("resultImage"):
                succeeded += 1
    brief = experiment.get("brief") if isinstance(experiment.get("brief"), dict) else {}
    return {
        "id": experiment["id"],
        "artistId": experiment["artistId"],
        "name": experiment["name"],
        "description": experiment.get("description") or "",
        "briefGoal": str(brief.get("goal") or ""),
        "experimentTags": _experiment_tags(experiment),
        **({"historyRuns": dict(Counter(c["historyRun"] for c in cases if c.get("historyRun")))}
           if experiment.get("historyDirection") else {}),
        "caseCount": len(cases),
        "variantCount": len(variants),
        "runnableCount": runnable,
        "succeededCount": succeeded,
        "activeJobId": experiment.get("activeJobId"),
        "createdAt": experiment.get("createdAt") or _now_iso(),
        "updatedAt": experiment.get("updatedAt") or _now_iso(),
    }


def recover_interrupted_compare_batch(job: JobRecord) -> None:
    """Backend restarted mid-batch: reset running items to queued for /resume."""
    result = job.result
    if not isinstance(result, dict) or not isinstance(result.get("items"), list):
        return
    for item in result["items"]:
        if isinstance(item, dict) and item.get("status") == "running":
            item["status"] = "queued"
    result["counts"] = _count_batch_items(result["items"])


def _count_batch_items(items: list[dict[str, Any]]) -> dict[str, int]:
    counts = {status: 0 for status in ("queued", "running", "succeeded", "failed", "cancelled")}
    for item in items:
        st = str(item.get("status") or "queued")
        counts[st] = counts.get(st, 0) + 1
    return counts


_QUOTED_PATH_TOKEN_RE = re.compile(r'"([^"]+)"|(?:^|\s)\'([^\']+)\'(?=\s|$)')
_UNQUOTED_PATH_SPLIT_RE = re.compile(
    r"\s+(?=(?:[A-Za-z]:[\\/]|\\\\))|(?<=\.png)\s+|(?<=\.jpg)\s+|(?<=\.webp)\s+|(?<=\.jpeg)\s+",
    re.IGNORECASE,
)


def _split_unquoted_paths(segment: str) -> list[str]:
    cleaned = segment.strip()
    if not cleaned:
        return []
    out: list[str] = []
    for part in _UNQUOTED_PATH_SPLIT_RE.split(cleaned):
        val = part.strip().strip('"').strip("'").strip()
        if val:
            out.append(val)
    return out


def _split_pasted_paths(raw_items: Any) -> list[str]:
    if isinstance(raw_items, str):
        raw_list = [raw_items]
    elif isinstance(raw_items, list):
        raw_list = [str(x) for x in raw_items if x is not None]
    else:
        return []
    out: list[str] = []
    for raw in raw_list:
        for raw_line in raw.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            cursor = 0
            for m in _QUOTED_PATH_TOKEN_RE.finditer(line):
                if m.start() > cursor:
                    out.extend(_split_unquoted_paths(line[cursor:m.start()]))
                quoted = (m.group(1) if m.group(1) is not None else m.group(2) or "").strip()
                if quoted:
                    out.append(quoted)
                cursor = m.end()
            if cursor < len(line):
                out.extend(_split_unquoted_paths(line[cursor:]))
    return out


class CompareV2Store:
    def __init__(
        self,
        root: str | Path = COMPARE_V2_ROOT,
        *,
        legacy_path: str | Path = Path("output") / ".compare_workspace_autosave.json",
        design_root: str | Path | None = None,
        legacy_design_root: str | Path | None = None,
    ):
        self.root = Path(root)
        self.experiments_dir = self.root / "experiments"
        self.index_path = self.root / "index.json"
        self.legacy_path = Path(legacy_path)
        self.design_root = design_root
        self.legacy_design_root = legacy_design_root
        self.position_image_resolver = None
        self._lock = threading.RLock()
        self._backfill_lock = threading.Lock()
        self._backfill_active: set[str] = set()

    def start_background_similarity_backfill(self, exp_ids: list[str] | None = None) -> None:
        """Compute missing cell similarity scores in a daemon thread without blocking callers."""
        if exp_ids is None:
            if not self.index_path.is_file():
                return
            with self._lock:
                index = self._load_index_unlocked()
                candidates = [
                    str(e["id"]) for e in (index.get("experiments") or [])
                    if e.get("id") and e.get("storage") != "sqlite"
                    and not row_store.large_counts(e.get("caseCount", 0), e.get("variantCount", 0))
                ]
        else:
            candidates = [str(eid) for eid in exp_ids if eid]
        if not candidates:
            return
        with self._backfill_lock:
            to_run: list[str] = []
            for eid in candidates:
                if self._rows(eid) is not None:
                    continue  # Large experiments use explicit similarity jobs.
                if eid not in self._backfill_active:
                    self._backfill_active.add(eid)
                    to_run.append(eid)
        if not to_run:
            return

        def _run() -> None:
            for eid in to_run:
                try:
                    self.compute_experiment_similarity(eid, force=False)
                except Exception:  # noqa: BLE001
                    pass
                finally:
                    with self._backfill_lock:
                        self._backfill_active.discard(eid)

        threading.Thread(target=_run, daemon=True, name="compare-v2-similarity-backfill").start()

    # ------------------------------------------------------------------
    # Low-level JSON I/O
    # ------------------------------------------------------------------

    def _write_json(self, path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)

    def _default_index(self) -> dict[str, Any]:
        return {
            "schema": INDEX_SCHEMA,
            "artists": [],
            "experiments": [],
            "external_roots": [],
            "legacy_migrated": False,
            "legacy_backup_path": None,
        }

    def _load_index_unlocked(self) -> dict[str, Any]:
        if not self.index_path.is_file():
            return self._default_index()
        data = json.loads(self.index_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return self._default_index()
        data.setdefault("schema", INDEX_SCHEMA)
        data.setdefault("artists", [])
        data.setdefault("experiments", [])
        data.setdefault("external_roots", [])
        data.setdefault("legacy_migrated", False)
        return data

    def _save_index_unlocked(self, index: dict[str, Any]) -> None:
        if index.get("reviewedExperimentIds"):
            existing = {exp["id"] for exp in index["experiments"]}
            index["reviewedExperimentIds"] = sorted(existing.intersection(index["reviewedExperimentIds"]))
        self._write_json(self.index_path, index)

    def _experiment_path(self, exp_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_\-]+", exp_id):
            raise ValueError(f"Invalid experiment id: {exp_id}")
        db = self.experiments_dir / f"{exp_id}.sqlite3"
        return db if db.is_file() else self.experiments_dir / f"{exp_id}.json"

    def _rows(self, exp_id: str):
        path = self._experiment_path(exp_id)
        return row_store.RowFile(path) if path.suffix == ".sqlite3" else None

    def _index_summary(self, summary):
        index = self._load_index_unlocked()
        exps = index["experiments"]
        for n, item in enumerate(exps):
            if item["id"] == summary["id"]:
                exps[n] = summary
                break
        else:
            exps.append(summary)
        self._save_index_unlocked(index)

    def _load_experiment_unlocked(self, exp_id: str) -> dict[str, Any]:
        path = self._experiment_path(exp_id)
        if not path.is_file():
            raise FileNotFoundError(f"Experiment not found: {exp_id}")
        if path.suffix == ".sqlite3":
            return row_store.RowFile(path).read()
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Invalid experiment JSON: {exp_id}")
        return data

    def _save_experiment_unlocked(self, experiment: dict[str, Any], *, update_index: bool = True) -> dict[str, Any]:
        summary = self._store_and_summarize(experiment, need_summary=update_index)
        if update_index:
            self._index_summary(summary)
        return experiment

    def _prepare_positions(self, experiment, cases, variants=None):
        variants = variants if variants is not None else experiment.get("variants", [])
        keys = position_nodes.required(variants)
        role_edits = [v["roleEdit"] for v in variants if v.get("roleEdit") is not None and v.get("role") != "baseline"]
        for edit in role_edits:
            compare_roles.validate(edit)
        if not (keys or role_edits) or not cases:
            return
        artists = self._load_index_unlocked().get("artists", [])
        artist = next((a for a in artists if a["id"] == experiment["artistId"]), {})
        resolver = position_nodes.Resolver(self.design_root, artist, self.legacy_design_root,
                                           self.position_image_resolver)
        moves = {tuple(e["block"]) for v in variants for e in (v.get("promptDiff") or {}).get("positionEdits") or []
                 if isinstance(e, dict) and e.get("op") == "move" and isinstance(e.get("block"), list)
                 and e["block"] and all(isinstance(w, str) for w in e["block"])}
        for case in cases:
            if role_edits:
                compare_roles.prepare(case, resolver)
            if keys:
                resolver.prepare(case, keys, moves)

    def position_layout(self, exp_id, case_id, section):
        """Look up only the selected row and node when choosing an internal gap."""
        if section not in {"artist.1", "artist.2", "artist.3", "character.name", "character.traits",
                           "character.outfit", "action.main", "background"}:
            raise ValueError("未知提示词段落")
        with self._lock:
            rows = self._rows(exp_id)
            exp = rows.read(ids=[case_id]) if rows else self._load_experiment_unlocked(exp_id)
            case = next((c for c in exp["cases"] if c["id"] == case_id), None)
            if case is None:
                raise ValueError("未找到底图")
            layout = case.get("positionLayout") or {}
            if section not in layout:
                artists = self._load_index_unlocked().get("artists", [])
                artist = next((a for a in artists if a["id"] == exp["artistId"]), {})
                resolver = position_nodes.Resolver(self.design_root, artist, self.legacy_design_root,
                                                   self.position_image_resolver)
                resolver.prepare(case, {section})
                layout = case["positionLayout"]
            return {"span": layout.get(section)}

    def preview_positions(self, exp_id, variant, case_id=None):
        """Preview a draft column against all persisted rows without saving or planning any jobs."""
        if not isinstance(variant, dict) or not variant.get("id"):
            raise ValueError("缺少变体配方")
        counts = dict(total=0, ready=0, pending=0, duplicate=0, noop=0, done=0)
        issues, sample = [], None
        existing_count = 0
        with self._lock:
            rows = self._rows(exp_id)
            offset = 0
            while True:
                exp = rows.read(offset=offset, limit=100) if rows else self._load_experiment_unlocked(exp_id)
                variants = [variant if v["id"] == variant["id"] else v for v in exp["variants"]]
                if variant not in variants:
                    variants.append(variant)
                self._prepare_positions(exp, exp["cases"], variants)
                for case in exp["cases"]:
                    cid = case["id"]
                    cells = exp.get("cells", {}).get(cid, {})
                    seen = set()
                    for v in variants:
                        cell = cells.get(v["id"]) or {}
                        res = resolve_cell_effective(case, v, cell.get("cellOverride"))
                        reason = res["actualDiff"].get("positionIssue")
                        sig = res["effectiveSignature"]
                        if v["id"] == variant["id"]:
                            break
                        if not reason:
                            seen.add(sig)
                    status = ("pending" if reason else "noop" if res["isNoOp"] else
                              "duplicate" if sig in seen else "done" if cell.get("status") == "succeeded"
                              and (cell.get("resultImage") or {}).get("path") else "ready")
                    counts["total"] += 1
                    counts[status] += 1
                    if any(op["op"] == "insert" and positions.matches(
                            positions.tokenize(case["template"].get(op["channel"]) or "", protect_choices=True).texts(),
                            op["block"]) for op in res["actualDiff"].get("positions", [])):
                        existing_count += 1
                    if reason and len(issues) < 12:
                        issues.append(dict(id=cid, name=case.get("name"), reason=reason))
                    if sample is None or cid == case_id:
                        sample = dict(id=cid, status=status, roleBinding=case.get("roleBinding"), layout=case.get("positionLayout", {}),
                                      diff=res["actualDiff"], prompt=res["effectivePrompt"],
                                      negative=res["effectiveNegative"])
                offset += len(exp["cases"])
                if not rows or offset >= exp["page"]["total"] or not exp["cases"]:
                    break
        return dict(counts=counts, issues=issues, sample=sample, existingCount=existing_count,
                    rolePreview=bool(variant.get("roleEdit")))

    def _store_and_summarize(self, experiment, *, need_summary=True, preserve_time=False):
        self._prepare_positions(experiment, experiment.get("cases", []))
        experiment["schema"] = EXPERIMENT_SCHEMA
        if not preserve_time or not experiment.get("updatedAt"):
            experiment["updatedAt"] = _now_iso()
        path = self._experiment_path(experiment["id"])
        if path.suffix == ".sqlite3" or row_store.large(experiment) or experiment.get("storage") == "sqlite":
            summary = row_store.RowFile(path.with_suffix(".sqlite3")).replace(experiment)
            if path.suffix == ".json" and path.is_file():
                path.replace(path.with_suffix(".json.bak"))
        else:
            _recompute_experiment_diffs(experiment)
            self._write_json(path, experiment)
            summary = _build_experiment_summary(experiment) if need_summary else None
        return summary

    # ------------------------------------------------------------------
    # Index, Artists, Experiments
    # ------------------------------------------------------------------

    def list_external_roots(self) -> list[str]:
        with self._lock:
            index = self._load_index_unlocked()
            return [str(p) for p in index.get("external_roots") or [] if p]

    def get_index(self) -> dict[str, Any]:
        with self._lock:
            index = self._load_index_unlocked()
            # Backfill only the index so older experiments keep their timestamps and order.
            changed = False
            for summary in index["experiments"]:
                if "experimentTags" in summary:
                    continue
                try:
                    experiment = self._load_experiment_unlocked(summary["id"])
                    summary["experimentTags"] = _experiment_tags(experiment)
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                changed = True
            if changed:
                self._save_index_unlocked(index)
            return {
                **index,
                "legacy_available": self.legacy_path.is_file(),
            }

    def _find_or_create_artist_unlocked(
        self,
        index: dict[str, Any],
        name: str,
        *,
        node_ref: str | None = None,
        cover_path: str | None = None,
    ) -> dict[str, Any]:
        cleaned = name.strip() or "未分类"
        for artist in index["artists"]:
            if artist.get("name", "").strip().lower() == cleaned.lower():
                if node_ref and not artist.get("nodeRef"):
                    artist["nodeRef"] = node_ref
                if cover_path and not artist.get("coverPath"):
                    artist["coverPath"] = cover_path
                return artist
        artist = {
            "id": _make_id("artist"),
            "name": cleaned,
            "nodeRef": node_ref,
            "coverPath": cover_path,
            "pinned": False,
            "createdAt": _now_iso(),
        }
        index["artists"].append(artist)
        return artist

    def create_artist(
        self,
        name: str,
        *,
        node_ref: str | None = None,
        cover_path: str | None = None,
    ) -> dict[str, Any]:
        cleaned = (name or "").strip()
        if not cleaned:
            raise ValueError("Artist name must not be empty")
        with self._lock:
            index = self._load_index_unlocked()
            artist = self._find_or_create_artist_unlocked(
                index,
                cleaned,
                node_ref=node_ref,
                cover_path=cover_path,
            )
            self._save_index_unlocked(index)
            return artist

    def update_artist(self, artist_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            index = self._load_index_unlocked()
            for artist in index["artists"]:
                if artist["id"] == artist_id:
                    for key in ("name", "nodeRef", "coverPath", "pinned"):
                        if key in patch:
                            artist[key] = patch[key]
                    self._save_index_unlocked(index)
                    return artist
            raise KeyError(artist_id)

    def delete_artist(self, artist_id: str) -> None:
        with self._lock:
            index = self._load_index_unlocked()
            before = len(index["artists"])
            index["artists"] = [a for a in index["artists"] if a["id"] != artist_id]
            if len(index["artists"]) == before:
                raise KeyError(artist_id)
            removed_exps = [e["id"] for e in index["experiments"] if e.get("artistId") == artist_id]
            index["experiments"] = [e for e in index["experiments"] if e.get("artistId") != artist_id]
            self._save_index_unlocked(index)
            for exp_id in removed_exps:
                path = self._experiment_path(exp_id)
                if path.is_file():
                    path.unlink()

    def create_experiment(
        self,
        artist_id: str,
        name: str,
        *,
        description: str = "",
        variants: list[dict[str, Any]] | None = None,
        cases: list[dict[str, Any]] | None = None,
        cells: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            index = self._load_index_unlocked()
            if not any(a["id"] == artist_id for a in index["artists"]):
                raise KeyError(f"Artist not found: {artist_id}")
            exp_id = _make_id("exp")
            default_variants = variants if variants is not None else [
                {
                    "id": _make_id("var"),
                    "name": "对照组 (基准)",
                    "role": "baseline",
                    "order": 0,
                    "visible": True,
                }
            ]
            experiment = {
                "schema": EXPERIMENT_SCHEMA,
                "id": exp_id,
                "artistId": artist_id,
                "name": (name or "").strip() or "新对比实验",
                "description": description,
                "cases": [
                    {
                        **c,
                        "template": sanitize_template_for_storage(c.get("template") or {}),
                    }
                    for c in (cases or [])
                ],
                "variants": default_variants,
                "cells": cells or {},
                "activeJobId": None,
                "createdAt": _now_iso(),
                "updatedAt": _now_iso(),
            }
            return self._save_experiment_unlocked(experiment)

    def get_experiment(self, exp_id: str, *, offset=0, limit=None, query="", stats=False) -> dict[str, Any]:
        with self._lock:
            rows = self._rows(exp_id)
            if not rows:
                exp = self._load_experiment_unlocked(exp_id)
                if limit and row_store.large(exp):
                    self._index_summary(self._store_and_summarize(exp, preserve_time=True))
                    rows = self._rows(exp_id)
            if rows:
                page = rows.read(offset=offset, limit=limit, query=query)
                if stats and limit:
                    page["page"]["columns"] = rows.column_stats()
                return page
            cases_updated = False
            for case in exp.get("cases") or []:
                src = (case.get("template") or {}).get("sourceImage")
                if isinstance(src, dict) and not src.get("sourceHash") and src.get("sourcePath"):
                    if _case_source_hash(case, populate=True):
                        cases_updated = True
            if cases_updated:
                self._save_experiment_unlocked(exp, update_index=False)
        if _experiment_needs_similarity_backfill(exp):
            self.start_background_similarity_backfill([exp_id])
        return exp

    def _save_page_unlocked(self, rows, payload):
        page = payload["page"]
        with rows.connection() as db:
            header, _ = rows.meta(db)
        if not isinstance(page, dict) or payload.get("layoutRevision") != header.get("layoutRevision"):
            raise ValueError("实验结构已变化，请刷新后再保存")
        if (type(page.get("offset")) is not int or page["offset"] < 0
                or type(page.get("limit")) is not int or not 1 <= page["limit"] <= row_store.MAX_PAGE
                or not isinstance(page.get("query", ""), str)):
            raise ValueError("分页参数无效")
        previous = rows.read(offset=page["offset"], limit=page["limit"], query=page.get("query", ""))
        if page.get("ids") != previous["page"]["ids"]:
            raise ValueError("当前页已变化，请刷新后再保存")
        ids = set(page["ids"])
        removed = set(payload.get("removedCaseIds", []))
        if not removed <= ids:
            raise ValueError("只能删除当前页的样本")
        patches = {k: payload[k] for k in ("name", "description", "brief") if k in payload}
        variants = payload.get("variants", header["variants"])
        additions = [case for case in payload.get("cases", []) if case["id"] not in ids]

        def specs(seq):
            return [{k: v for k, v in x.items() if k not in ("visible", "name")} for x in seq]

        # Only explicit binding edits can update existing paged rows. Never
        # write stale cells or templates back from a page snapshot.
        prior = {c["id"]: c.get("roleBinding") for c in previous["cases"]}
        rebind = {}
        for case in payload.get("cases", []):
            cid = case["id"]
            if (cid in prior and cid not in removed and "roleBinding" in case
                    and case["roleBinding"] != prior[cid]):
                rebind[cid] = case["roleBinding"]

        if specs(variants) == specs(header["variants"]):
            if variants != header["variants"]:
                patches.update(variants=variants, layoutRevision=uuid.uuid4().hex)
            self._prepare_positions(header, additions)
            changed = [dict(c, roleBinding=rebind[c["id"]]) for c in previous["cases"] if c["id"] in rebind]
            self._prepare_positions(header, changed)
            self._index_summary(rows.update_header(patches, removed=removed, additions=additions, rebound=changed))
        else:
            # New recipes affect every case. Use the latest cells, including off-page feedback.
            exp = rows.read()
            exp.update(patches, variants=variants)
            exp["cases"] = [c for c in exp["cases"] if c["id"] not in removed]
            for case in exp["cases"]:
                if case["id"] in rebind:
                    case["roleBinding"] = rebind[case["id"]]
            existing = {c["id"] for c in exp["cases"]}
            if additions:
                paths = {str((c["template"].get("sourceImage") or {}).get("sourcePath") or "").lower()
                         for c in exp["cases"]}
                hashes = {(c["template"].get("sourceImage") or {}).get("sourceHash") for c in exp["cases"]}
                for case in additions:
                    image = case["template"].get("sourceImage") or {}
                    path = str(image.get("sourcePath") or "").lower()
                    digest = image.get("sourceHash")
                    if case["id"] in existing or (path and path in paths) or (digest and digest in hashes):
                        continue
                    exp["cases"].append(dict(case, template=sanitize_template_for_storage(case["template"])))
                    paths.add(path)
                    hashes.add(digest)
                    existing.add(case["id"])
            self._save_experiment_unlocked(exp)
        result = rows.read(offset=page["offset"], limit=page["limit"], query=page.get("query", ""))
        result["page"]["columns"] = rows.column_stats()
        return result

    def save_experiment(self, exp_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            rows = self._rows(exp_id)
            if "page" in payload:
                if not rows:
                    raise ValueError("实验未启用分页")
                return self._save_page_unlocked(rows, payload)
            if rows and ("cells" in payload or "cases" in payload):
                with rows.connection() as db:
                    header, summary = rows.meta(db)
                if (payload.get("layoutRevision") != header.get("layoutRevision")
                        or len(payload.get("cases", [])) < summary["caseCount"]):
                    raise ValueError("不完整或已过期的实验，不能覆盖全部样本")
            existing = self._load_experiment_unlocked(exp_id)
            updated = {
                **existing,
                **payload,
                "id": exp_id,
                "artistId": payload.get("artistId") or existing["artistId"],
                "cases": [
                    {
                        **c,
                        "template": sanitize_template_for_storage(c.get("template") or {}),
                    }
                    for c in (payload.get("cases") if payload.get("cases") is not None else existing.get("cases") or [])
                ],
                "variants": payload.get("variants") if payload.get("variants") is not None else existing.get("variants") or [],
                "cells": payload.get("cells") if payload.get("cells") is not None else existing.get("cells") or {},
            }
            return self._save_experiment_unlocked(updated)

    def set_experiment_reviewed(self, exp_id: str, reviewed: bool) -> None:
        # Keep review state outside the experiment so autosaves cannot reset it or change its order.
        with self._lock:
            index = self._load_index_unlocked()
            if not any(exp["id"] == exp_id for exp in index["experiments"]):
                raise KeyError(exp_id)
            ids = set(index.get("reviewedExperimentIds", []))
            if reviewed == (exp_id in ids):
                return
            if reviewed:
                ids.add(exp_id)
            else:
                ids.discard(exp_id)
            index["reviewedExperimentIds"] = sorted(ids)
            self._save_index_unlocked(index)

    def delete_experiment(self, exp_id: str) -> None:
        with self._lock:
            index = self._load_index_unlocked()
            before = len(index["experiments"])
            index["experiments"] = [e for e in index["experiments"] if e["id"] != exp_id]
            if len(index["experiments"]) == before:
                raise KeyError(exp_id)
            self._save_index_unlocked(index)
            path = self._experiment_path(exp_id)
            if path.is_file():
                path.unlink()

    def patch_cell(
        self,
        exp_id: str,
        case_id: str,
        variant_id: str,
        patch: dict[str, Any],
    ) -> dict[str, Any]:
        with self._lock:
            rows = self._rows(exp_id)
            if rows:
                updates = {k: v for k, v in patch.items()
                           if k in ("rating", "note", "cellOverride", "status", "error", "resultImage")}
                cell, summary = rows.patch(case_id, variant_id, updates)
                self._index_summary(summary)
                return cell
            experiment = self._load_experiment_unlocked(exp_id)
            cells = experiment.setdefault("cells", {})
            row = cells.setdefault(case_id, {})
            cell = row.setdefault(variant_id, {"status": "idle"})
            for key in ("rating", "note", "cellOverride", "status", "error", "resultImage"):
                if key in patch:
                    if patch[key] is None and key in ("rating", "note", "cellOverride", "error"):
                        cell.pop(key, None)
                    else:
                        cell[key] = patch[key]
            self._save_experiment_unlocked(experiment)
            return experiment["cells"][case_id][variant_id]

    # ------------------------------------------------------------------
    # Legacy Backup & Migration
    # ------------------------------------------------------------------

    def migrate_legacy_autosave(self) -> dict[str, Any]:
        if not self.legacy_path.is_file():
            raise FileNotFoundError(f"Legacy autosave not found: {self.legacy_path}")

        with self._lock:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_path = self.legacy_path.parent / f".compare_workspace_autosave.backup_{ts}.json"
            shutil.copy2(self.legacy_path, backup_path)

            legacy = json.loads(self.legacy_path.read_text(encoding="utf-8"))
            rounds = legacy.get("rounds") or []
            if not isinstance(rounds, list):
                rounds = []

            index = self._load_index_unlocked()

            # Group rounds by detected artist
            by_artist: dict[str, list[dict[str, Any]]] = {}
            round_meta_cache: dict[int, dict[str, Any]] = {}

            for idx, rnd in enumerate(rounds):
                tpl = rnd.get("template") or {}
                src = tpl.get("sourceImage") or {}
                src_path_str = src.get("sourcePath")
                artist_name = "未分类"
                character = None
                action = None
                vibe_summary = _vibe_summary_from_template(tpl)

                if src_path_str and Path(src_path_str).is_file():
                    try:
                        img_meta = read_image_parameters(Path(src_path_str))
                        extra = extract_artist_metadata(img_meta.get("parameters") or {}, img_meta.get("png_text") or {})
                        if extra.get("artist"):
                            artist_name = str(extra["artist"])
                        character = extra.get("character")
                        action = extra.get("action")
                        if extra["vibe_summary"]["count"] > 0:
                            vibe_summary = {
                                "count": extra["vibe_summary"]["count"],
                                "hashes": extra["vibe_summary"]["hashes"],
                                "strengths": extra["vibe_summary"]["strengths"],
                                "infoExtracted": extra["vibe_summary"]["info_extracted"],
                                "label": extra["vibe_summary"]["label"],
                            }
                    except Exception:
                        pass

                round_meta_cache[idx] = {
                    "artist": artist_name,
                    "character": character,
                    "action": action,
                    "vibeSummary": vibe_summary,
                }
                by_artist.setdefault(artist_name, []).append({"round_index": idx, "round": rnd})

            artists_created = 0
            experiments_created = 0
            cases_migrated = 0
            images_preserved = 0

            for artist_name, entries in by_artist.items():
                existing_ids = {a["id"] for a in index["artists"]}
                first_cover = None
                for entry in entries:
                    sp = ((entry["round"].get("template") or {}).get("sourceImage") or {}).get("sourcePath")
                    if sp and Path(sp).is_file():
                        first_cover = sp
                        break
                artist = self._find_or_create_artist_unlocked(index, artist_name, cover_path=first_cover)
                if artist["id"] not in existing_ids:
                    artists_created += 1

                # Collect unique VariantSpec columns across this artist's rounds.
                # Key by canonical configured diff; if a single round contains multiple variants with the same diff,
                # append an occurrence index (#2, #3...) so no generated image is overwritten.
                variants: list[dict[str, Any]] = []
                variant_by_key: dict[tuple[str, int], dict[str, Any]] = {}

                def get_or_add_variant(v_obj: dict[str, Any], occ: int, round_base_prompt: str) -> dict[str, Any]:
                    raw_diff = v_obj.get("inheritedDiff")
                    if not isinstance(raw_diff, dict) or (not raw_diff.get("added") and not raw_diff.get("removed")):
                        raw_diff = v_obj.get("diff")
                    if not isinstance(raw_diff, dict):
                        raw_diff = compute_tag_diff(round_base_prompt, str(v_obj.get("prompt") or ""))
                    added = [str(t).strip() for t in (raw_diff.get("added") or []) if str(t).strip()]
                    removed = [str(t).strip() for t in (raw_diff.get("removed") or []) if str(t).strip()]
                    seed_ov = v_obj.get("seedOverride")
                    is_base = len(added) == 0 and len(removed) == 0 and seed_ov is None and occ == 0
                    sig = json.dumps(
                        {
                            "a": sorted(normalize_tag(t) for t in added),
                            "r": sorted(normalize_tag(t) for t in removed),
                            "s": seed_ov,
                        },
                        sort_keys=True,
                    )
                    key = (sig, occ)
                    if key in variant_by_key:
                        return variant_by_key[key]

                    if is_base:
                        v_name = "对照组 (基准)"
                    else:
                        v_name = str(v_obj.get("name") or f"变体 {len(variants) + 1}")
                        if occ > 0:
                            v_name = f"{v_name} #{occ + 1}"
                    spec: dict[str, Any] = {
                        "id": _make_id("var"),
                        "name": v_name,
                        "role": "baseline" if is_base else "variant",
                        "order": len(variants),
                        "visible": True,
                    }
                    if added or removed:
                        spec["promptDiff"] = {"added": added, "removed": removed}
                    if seed_ov is not None:
                        spec["paramOverrides"] = {"seed": int(seed_ov)}
                    variant_by_key[key] = spec
                    variants.append(spec)
                    return spec

                cases: list[dict[str, Any]] = []
                cells: dict[str, dict[str, Any]] = {}

                for entry in entries:
                    r_idx = entry["round_index"]
                    rnd = entry["round"]
                    meta = round_meta_cache[r_idx]
                    tpl = dict(rnd.get("template") or {})
                    tpl["vibeSummary"] = meta["vibeSummary"]
                    raw_p = tpl.get("raw_parameters") if isinstance(tpl.get("raw_parameters"), dict) else {}
                    if tpl.get("cfg_rescale") is None and raw_p.get("cfg_rescale") is not None:
                        tpl["cfg_rescale"] = raw_p.get("cfg_rescale")
                    if tpl.get("noise_schedule") is None and raw_p.get("noise_schedule") is not None:
                        tpl["noise_schedule"] = raw_p.get("noise_schedule")

                    src_info = tpl.get("sourceImage") or {}
                    case_name = src_info.get("filename") or rnd.get("name") or f"底图 {r_idx + 1}"
                    case_id = _make_id("case")
                    cases.append(
                        {
                            "id": case_id,
                            "name": str(case_name),
                            "artist": meta["artist"],
                            "character": meta["character"],
                            "action": meta["action"],
                            "template": sanitize_template_for_storage(tpl),
                        }
                    )
                    cases_migrated += 1

                    row: dict[str, Any] = {}
                    occ_counter: dict[str, int] = {}
                    round_base_prompt = str(rnd.get("basePrompt") or tpl.get("prompt") or "")
                    for v_obj in rnd.get("variants") or []:
                        raw_diff = v_obj.get("inheritedDiff")
                        if not isinstance(raw_diff, dict) or (not raw_diff.get("added") and not raw_diff.get("removed")):
                            raw_diff = v_obj.get("diff") or {}
                        sig = json.dumps(
                            {
                                "a": sorted(normalize_tag(str(t)) for t in (raw_diff.get("added") or []) if str(t).strip()),
                                "r": sorted(normalize_tag(str(t)) for t in (raw_diff.get("removed") or []) if str(t).strip()),
                                "s": v_obj.get("seedOverride"),
                            },
                            sort_keys=True,
                        )
                        occ = occ_counter.get(sig, 0)
                        occ_counter[sig] = occ + 1
                        spec = get_or_add_variant(v_obj, occ, round_base_prompt)

                        res_img = v_obj.get("resultImage")
                        status = v_obj.get("status") or "idle"
                        if status in ("running", "queued"):
                            status = "idle"
                        cell: dict[str, Any] = {
                            "status": status,
                        }
                        if isinstance(res_img, dict) and res_img.get("path"):
                            cell["resultImage"] = {
                                "path": res_img["path"],
                                "seed": res_img.get("seed"),
                                **({"durationMs": res_img["durationMs"]} if res_img.get("durationMs") is not None else {}),
                            }
                            images_preserved += 1
                        if v_obj.get("error"):
                            cell["error"] = str(v_obj["error"])
                        row[spec["id"]] = cell
                    cells[case_id] = row

                # Sort baseline first, then order by occurrence
                variants.sort(key=lambda v: (0 if v.get("role") == "baseline" else 1, v.get("order", 0)))
                for i, v in enumerate(variants):
                    v["order"] = i

                exp_id = _make_id("exp")
                experiment = {
                    "schema": EXPERIMENT_SCHEMA,
                    "id": exp_id,
                    "artistId": artist["id"],
                    "name": f"旧存档迁移 ({len(cases)} 图)",
                    "description": f"从 {self.legacy_path.name} 迁移；备份于 {backup_path.name}",
                    "cases": cases,
                    "variants": variants,
                    "cells": cells,
                    "activeJobId": None,
                    "createdAt": _now_iso(),
                    "updatedAt": _now_iso(),
                }
                index["experiments"].append(self._store_and_summarize(experiment))
                experiments_created += 1

            index["legacy_migrated"] = True
            index["legacy_backup_path"] = str(backup_path)
            self._save_index_unlocked(index)

            return {
                "backup_path": str(backup_path),
                "artists_created": artists_created,
                "experiments_created": experiments_created,
                "cases_migrated": cases_migrated,
                "images_preserved": images_preserved,
            }

    # ------------------------------------------------------------------
    # External Script Vibe-Compare Folder Scanner & Importer
    # ------------------------------------------------------------------

    def scan_external_folder(
        self,
        folder_path: str | Path,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        root = Path(str(folder_path).strip().strip('"'))
        if not root.exists() or not root.is_dir():
            raise FileNotFoundError(f"Folder not found: {folder_path}")

        mode, all_case_dirs = _resolve_case_dirs(root)
        total_case_dirs = len(all_case_dirs)
        start = max(0, offset)
        end = total_case_dirs if limit <= 0 else min(total_case_dirs, start + limit)
        selected_dirs = all_case_dirs[start:end]

        artist_counts: dict[str, int] = {}
        variant_sig_info: dict[str, dict[str, Any]] = {}
        sample_cases: list[dict[str, Any]] = []
        total_images_scanned = 0

        for cdir in selected_dirs:
            pngs = _list_pngs_in_dir(cdir)
            if not pngs:
                continue
            total_images_scanned += len(pngs)
            base_tpl, base_extra = _template_from_image(pngs[0])
            artist_name = base_extra.get("artist") or "未分类"
            artist_counts[artist_name] = artist_counts.get(artist_name, 0) + 1

            case_variants_preview: list[str] = []
            for p_idx, png_path in enumerate(pngs):
                tpl, _ = (base_tpl, base_extra) if p_idx == 0 else _template_from_image(png_path)
                vkey, vmeta = _folder_variant_key(base_tpl, tpl)
                entry = variant_sig_info.get(vkey)
                if entry is None:
                    variant_sig_info[vkey] = {
                        "key": vkey,
                        "name": vmeta["name"],
                        "count": 1,
                        "isBaseline": p_idx == 0,
                    }
                else:
                    entry["count"] += 1
                    if p_idx == 0:
                        entry["isBaseline"] = True
                case_variants_preview.append(vmeta["name"])

            if len(sample_cases) < 8:
                sample_cases.append(
                    {
                        "name": cdir.name,
                        "path": str(cdir),
                        "artist": artist_name,
                        "character": base_extra.get("character"),
                        "imageCount": len(pngs),
                        "seed": base_tpl.get("seed"),
                        "variants": case_variants_preview,
                    }
                )

        artists = [
            {"name": name, "caseCount": count}
            for name, count in sorted(artist_counts.items(), key=lambda item: -item[1])
        ]
        variant_signatures = sorted(
            variant_sig_info.values(),
            key=lambda item: (0 if item["isBaseline"] else 1, -item["count"], item["name"]),
        )

        return {
            "path": str(root.resolve()),
            "mode": mode,
            "total_case_dirs": total_case_dirs,
            "scanned_count": len(selected_dirs),
            "offset": start,
            "limit": limit,
            "total_images_scanned": total_images_scanned,
            "artists": artists,
            "variant_signatures": variant_signatures,
            "sample_cases": sample_cases,
        }

    def import_external_folder(
        self,
        folder_path: str | Path,
        *,
        artist_mode: str = "auto_split",
        artist_name: str | None = None,
        experiment_name: str | None = None,
        limit: int = 200,
        offset: int = 0,
        include_artists: list[str] | None = None,
        target_experiment_id: str | None = None,
        result_index: Any = None,
    ) -> dict[str, Any]:
        root = Path(str(folder_path).strip().strip('"')).resolve()
        if not root.exists() or not root.is_dir():
            raise FileNotFoundError(f"Folder not found: {folder_path}")

        if result_index is not None:
            result_index.add_root(root)

        mode, all_case_dirs = _resolve_case_dirs(root)
        start = max(0, offset)
        end = len(all_case_dirs) if limit <= 0 else min(len(all_case_dirs), start + limit)
        selected_dirs = all_case_dirs[start:end]
        allowed_artists = {a.strip().lower() for a in include_artists if a.strip()} if include_artists else None

        collected_entries: list[dict[str, Any]] = []
        grouped_dirs: dict[str, list[dict[str, Any]]] = {}
        for cdir in selected_dirs:
            pngs = _list_pngs_in_dir(cdir)
            if not pngs:
                continue
            base_tpl, base_extra = _template_from_image(pngs[0])
            detected_artist = base_extra.get("artist") or "未分类"
            if allowed_artists is not None and detected_artist.lower() not in allowed_artists:
                continue
            entry = {
                "dir": cdir,
                "pngs": pngs,
                "base_tpl": base_tpl,
                "base_extra": base_extra,
                "detected_artist": detected_artist,
            }
            collected_entries.append(entry)
            target_artist = (artist_name or "").strip() if artist_mode == "single_artist" else detected_artist
            if not target_artist:
                target_artist = detected_artist
            grouped_dirs.setdefault(target_artist, []).append(entry)

        with self._lock:
            index = self._load_index_unlocked()
            root_str = str(root)
            if root_str not in index["external_roots"]:
                index["external_roots"].append(root_str)

            if target_experiment_id:
                experiment = self._load_experiment_unlocked(target_experiment_id)
                existing_cases: list[dict[str, Any]] = list(experiment.get("cases") or [])
                original_ids = {case["id"] for case in existing_cases}
                existing_variants: list[dict[str, Any]] = list(experiment.get("variants") or [])
                existing_cells: dict[str, dict[str, Any]] = dict(experiment.get("cells") or {})

                existing_hashes, existing_paths_without_hash = _build_existing_case_dedupe_sets(
                    existing_cases, cached=experiment.get("storage") == "sqlite")

                variant_by_key: dict[tuple[str, int], dict[str, Any]] = {}
                occ_seen: dict[str, int] = {}
                for v in existing_variants:
                    v_key = _variant_spec_key(v)
                    occ = occ_seen.get(v_key, 0)
                    occ_seen[v_key] = occ + 1
                    variant_by_key[(v_key, occ)] = v

                has_baseline = any(v.get("role") == "baseline" for v in existing_variants)
                appended_cases = 0
                skipped_duplicates = 0
                new_variants = 0

                for entry in collected_entries:
                    cdir = entry["dir"]
                    pngs = entry["pngs"]
                    base_tpl = entry["base_tpl"]
                    base_extra = entry["base_extra"]

                    if _is_duplicate_case({"template": base_tpl}, existing_hashes, existing_paths_without_hash):
                        skipped_duplicates += 1
                        continue

                    case_id = _make_id("case")
                    existing_cases.append(
                        {
                            "id": case_id,
                            "name": cdir.name if mode == "multi_folder" else pngs[0].stem,
                            "artist": base_extra.get("artist") or "未分类",
                            "character": base_extra.get("character"),
                            "action": base_extra.get("action"),
                            "template": base_tpl,
                        }
                    )
                    appended_cases += 1

                    row: dict[str, Any] = {}
                    occ_counter: dict[str, int] = {}
                    for p_idx, png_path in enumerate(pngs):
                        tpl = base_tpl if p_idx == 0 else _template_from_image(png_path)[0]
                        vkey, vmeta = _folder_variant_key(base_tpl, tpl)
                        occ = occ_counter.get(vkey, 0)
                        occ_counter[vkey] = occ + 1
                        lookup = (vkey, occ)

                        spec = variant_by_key.get(lookup)
                        if spec is None:
                            is_base = p_idx == 0 and occ == 0 and not has_baseline
                            if is_base:
                                has_baseline = True
                            v_name = vmeta["name"]
                            if occ > 0:
                                v_name = f"{v_name} #{occ + 1}"
                            spec = {
                                "id": _make_id("var"),
                                "name": v_name,
                                "role": "baseline" if is_base else "variant",
                                "order": len(existing_variants),
                                "visible": True,
                                **({"promptDiff": vmeta["promptDiff"]} if vmeta.get("promptDiff") else {}),
                                **({"negativeDiff": vmeta["negativeDiff"]} if vmeta.get("negativeDiff") else {}),
                                **({"paramOverrides": vmeta["paramOverrides"]} if vmeta.get("paramOverrides") else {}),
                                "importedVibeSignature": vmeta["importedVibeSignature"],
                            }
                            variant_by_key[lookup] = spec
                            existing_variants.append(spec)
                            new_variants += 1

                        row[spec["id"]] = {
                            "status": "succeeded",
                            "resultImage": {
                                "path": str(png_path.resolve()),
                                "seed": tpl.get("seed"),
                            },
                        }
                    existing_cells[case_id] = row

                for i, v in enumerate(existing_variants):
                    v["order"] = i

                experiment["cases"] = existing_cases
                experiment["variants"] = existing_variants
                experiment["cells"] = existing_cells
                for sc_id, sc_row in existing_cells.items():
                    if experiment.get("storage") == "sqlite" and sc_id in original_ids:
                        continue
                    if isinstance(sc_row, dict):
                        for v_id in list(sc_row.keys()):
                            _compute_cell_similarity_unlocked(experiment, sc_id, v_id, force=False)
                self._save_index_unlocked(index)
                summary = self._store_and_summarize(experiment)
                self._index_summary(summary)
                return {
                    "external_root": root_str,
                    "target_experiment_id": target_experiment_id,
                    "appended_cases": appended_cases,
                    "skipped_duplicates": skipped_duplicates,
                    "new_variants": new_variants,
                    "artists_created": [],
                    "experiments": [summary],
                }

            created_experiments: list[dict[str, Any]] = []
            created_artists: list[dict[str, Any]] = []

            for a_name, items in grouped_dirs.items():
                existing_ids = {a["id"] for a in index["artists"]}
                cover = str(items[0]["pngs"][0].resolve())
                artist = self._find_or_create_artist_unlocked(index, a_name, cover_path=cover)
                if artist["id"] not in existing_ids:
                    created_artists.append(artist)

                variants: list[dict[str, Any]] = []
                variant_by_key: dict[tuple[str, int], dict[str, Any]] = {}
                cases: list[dict[str, Any]] = []
                cells: dict[str, dict[str, Any]] = {}
                seen_hashes: set[str] = set()
                seen_paths_without_hash: set[str] = set()

                for entry in items:
                    cdir: Path = entry["dir"]
                    pngs: list[Path] = entry["pngs"]
                    base_tpl: dict[str, Any] = entry["base_tpl"]
                    base_extra: dict[str, Any] = entry["base_extra"]

                    if _is_duplicate_case({"template": base_tpl}, seen_hashes, seen_paths_without_hash):
                        continue

                    case_id = _make_id("case")
                    case_obj = {
                        "id": case_id,
                        "name": cdir.name if mode == "multi_folder" else pngs[0].stem,
                        "artist": base_extra.get("artist") or a_name,
                        "character": base_extra.get("character"),
                        "action": base_extra.get("action"),
                        "template": base_tpl,
                    }
                    cases.append(case_obj)

                    row: dict[str, Any] = {}
                    occ_counter: dict[str, int] = {}
                    for p_idx, png_path in enumerate(pngs):
                        tpl = base_tpl if p_idx == 0 else _template_from_image(png_path)[0]
                        vkey, vmeta = _folder_variant_key(base_tpl, tpl)
                        occ = occ_counter.get(vkey, 0)
                        occ_counter[vkey] = occ + 1
                        lookup = (vkey, occ)

                        spec = variant_by_key.get(lookup)
                        if spec is None:
                            is_base = p_idx == 0 and occ == 0
                            v_name = vmeta["name"]
                            if occ > 0:
                                v_name = f"{v_name} #{occ + 1}"
                            spec = {
                                "id": _make_id("var"),
                                "name": v_name,
                                "role": "baseline" if is_base else "variant",
                                "order": len(variants),
                                "visible": True,
                                **({"promptDiff": vmeta["promptDiff"]} if vmeta.get("promptDiff") else {}),
                                **({"negativeDiff": vmeta["negativeDiff"]} if vmeta.get("negativeDiff") else {}),
                                **({"paramOverrides": vmeta["paramOverrides"]} if vmeta.get("paramOverrides") else {}),
                                "importedVibeSignature": vmeta["importedVibeSignature"],
                            }
                            variant_by_key[lookup] = spec
                            variants.append(spec)

                        row[spec["id"]] = {
                            "status": "succeeded",
                            "resultImage": {
                                "path": str(png_path.resolve()),
                                "seed": tpl.get("seed"),
                            },
                        }
                    cells[case_id] = row

                variants.sort(key=lambda v: (0 if v.get("role") == "baseline" else 1, v.get("order", 0)))
                for i, v in enumerate(variants):
                    v["order"] = i

                exp_id = _make_id("exp")
                exp_title = (experiment_name or "").strip() or f"{root.name} ({len(cases)} 图)"
                experiment = {
                    "schema": EXPERIMENT_SCHEMA,
                    "id": exp_id,
                    "artistId": artist["id"],
                    "name": exp_title,
                    "description": f"从本地目录导入: {root}",
                    "cases": cases,
                    "variants": variants,
                    "cells": cells,
                    "activeJobId": None,
                    "createdAt": _now_iso(),
                    "updatedAt": _now_iso(),
                }
                for sc_id, sc_row in cells.items():
                    if isinstance(sc_row, dict):
                        for v_id in list(sc_row.keys()):
                            _compute_cell_similarity_unlocked(experiment, sc_id, v_id, force=False)
                summary = self._store_and_summarize(experiment)
                index["experiments"].append(summary)
                created_experiments.append(summary)

            self._save_index_unlocked(index)
            return {
                "external_root": root_str,
                "artists_created": created_artists,
                "experiments": created_experiments,
            }

    # ------------------------------------------------------------------
    # Cross-experiment Artist Diff Aggregation
    # ------------------------------------------------------------------

    def get_artist_diff_groups(
        self,
        artist_id: str,
        *,
        experiment_id: str | None = None,
        group_by: str = "actual_diff",
        paging: dict | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            index = self._load_index_unlocked()
            if not any(a["id"] == artist_id for a in index["artists"]):
                raise KeyError(f"Artist not found: {artist_id}")
            if experiment_id:
                exp_ids = [experiment_id]
            else:
                exp_ids = [e["id"] for e in index["experiments"] if e.get("artistId") == artist_id]
            if paging is not None:
                return dict(row_store.grouped_page(self, artist_id, exp_ids, group_by, **paging),
                            experimentId=experiment_id)
            experiments = [self._load_experiment_unlocked(eid) for eid in exp_ids if self._experiment_path(eid).is_file()]

        return {"artistId": artist_id, "experimentId": experiment_id, "groupBy": group_by,
                "groups": self._diff_groups(experiments, group_by)}

    @staticmethod
    def _diff_groups(experiments, group_by, wanted=None):
        groups_map: dict[str, dict[str, Any]] = {}
        for exp in experiments:
            variants = exp.get("variants") or []
            baseline_var = next((v for v in variants if v.get("role") == "baseline"), variants[0] if variants else None)
            cells = exp.get("cells") or {}
            for case in exp.get("cases") or []:
                case_id = case["id"]
                row = cells.get(case_id) or {}
                baseline_cell = row.get(baseline_var["id"]) if baseline_var else None
                baseline_path = (
                    (baseline_cell.get("resultImage") or {}).get("path")
                    if isinstance(baseline_cell, dict)
                    else None
                ) or ((case.get("template") or {}).get("sourceImage") or {}).get("sourcePath")
                source_path = ((case.get("template") or {}).get("sourceImage") or {}).get("sourcePath")

                for var in variants:
                    if wanted is not None and (case_id, var["id"]) not in wanted:
                        continue
                    cell = row.get(var["id"]) or {"status": "idle"}
                    resolved = resolve_cell_effective(case, var, cell.get("cellOverride"))
                    is_baseline = var.get("role") == "baseline" and resolved["actualDiffKey"] == "baseline"
                    is_noop = bool(resolved["isNoOp"])
                    if group_by == "variant":
                        gkey = f"{exp['id']}::{var['id']}"
                        glabel = f"{exp['name']} · {var['name']}"
                    elif is_baseline:
                        gkey = "__baseline__"
                        glabel = format_actual_diff_label(resolved["actualDiff"], is_baseline=True)
                    elif is_noop:
                        gkey = "__noop__"
                        glabel = "无实际变化 (跳过)"
                    else:
                        gkey = resolved["actualDiffKey"]
                        glabel = format_actual_diff_label(resolved["actualDiff"], is_baseline=False)

                    grp = groups_map.get(gkey)
                    if grp is None:
                        grp = {
                            "key": gkey,
                            "label": glabel,
                            "isBaseline": is_baseline,
                            "diffKinds": resolved["diffKinds"],
                            "actualDiff": resolved["actualDiff"],
                            "totalCount": 0,
                            "succeededCount": 0,
                            "ratings": {"star": 0, "pass": 0, "fail": 0},
                            "items": [],
                        }
                        groups_map[gkey] = grp

                    rating = cell.get("rating")
                    if rating in ("star", "pass", "fail"):
                        grp["ratings"][rating] += 1
                    grp["totalCount"] += 1
                    result_path = (cell.get("resultImage") or {}).get("path")
                    if cell.get("status") == "succeeded" and result_path:
                        grp["succeededCount"] += 1

                    grp["items"].append(
                        {
                            "experimentId": exp["id"],
                            "experimentName": exp["name"],
                            "caseId": case_id,
                            "caseName": case.get("name") or case_id,
                            "variantId": var["id"],
                            "variantName": var.get("name") or var["id"],
                            "sourcePath": source_path,
                            "baselinePath": baseline_path,
                            "resultPath": result_path,
                            "status": cell.get("status") or "idle",
                            "rating": rating,
                            "note": cell.get("note"),
                            "isNoOp": resolved["isNoOp"],
                            "actualDiff": resolved["actualDiff"],
                            "actualDiffKey": resolved["actualDiffKey"],
                            "diffKinds": resolved["diffKinds"],
                            "effectiveParams": resolved["effectiveParams"],
                            "effectiveVibe": resolved["effectiveVibe"],
                            "effectivePrompt": resolved["effectivePrompt"],
                            **({"sourcePrompt": case["template"].get("prompt"),
                                "sourceNegative": case["template"].get("negative"),
                                "effectiveNegative": resolved["effectiveNegative"]}
                               if resolved["actualDiff"].get("positions") else {}),
                            **({"similarity": cell["similarity"]} if isinstance(cell.get("similarity"), dict) else {}),
                        }
                    )

        groups = sorted(
            groups_map.values(),
            key=lambda g: (0 if g["isBaseline"] else 1, -g["totalCount"], g["label"]),
        )
        for grp in groups:
            sim_summary = _summarize_similarity([it.get("similarity") for it in grp["items"] if it.get("similarity")])
            grp["avgSimVsBaseline"] = sim_summary["avgSimVsBaseline"]
            grp["avgSimVsSource"] = sim_summary["avgSimVsSource"]
        return groups

    # ------------------------------------------------------------------
    # Agent-First Workflows: Inspect, Multi-Source Import, Builders, Plan, Preview, Readback
    # ------------------------------------------------------------------

    def update_experiment_brief(self, exp_id: str, brief_patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            exp = self._load_experiment_unlocked(exp_id)
            brief = dict(exp.get("brief") or {}) if isinstance(exp.get("brief"), dict) else {}
            for key in ("goal", "hypothesis", "planSummary", "conclusion", "updatedBy"):
                if key in brief_patch:
                    val = brief_patch[key]
                    if val is None or str(val).strip() == "":
                        brief.pop(key, None)
                    else:
                        brief[key] = str(val).strip()
            if "tags" in brief_patch:
                raw_tags = brief_patch["tags"]
                if raw_tags is None:
                    brief.pop("tags", None)
                elif isinstance(raw_tags, list):
                    cleaned_tags = [str(t).strip() for t in raw_tags if str(t).strip()]
                    if cleaned_tags:
                        brief["tags"] = cleaned_tags
                    else:
                        brief.pop("tags", None)
            brief["updatedAt"] = _now_iso()
            exp["brief"] = brief
            self._save_experiment_unlocked(exp)
            return dict(brief)

    def inspect_local_image(self, path: str | Path, *, result_index: Any = None) -> dict[str, Any]:
        target = Path(str(path).strip().strip('"')).resolve()
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(f"Image file not found: {path}")
        if not is_png(target):
            raise ValueError(f"Only PNG files with metadata are supported: {path}")
        if result_index is not None:
            result_index.add_root(target.parent)
        tpl, extra = _template_from_image(target)
        return {
            "path": str(target),
            "filename": target.name,
            "artist": extra.get("artist"),
            "character": extra.get("character"),
            "action": extra.get("action"),
            "dimensions": {"width": tpl.get("width"), "height": tpl.get("height")},
            "prompt": tpl.get("prompt") or "",
            "negative": tpl.get("negative") or "",
            "promptTags": tokenize_prompt(tpl.get("prompt") or ""),
            "negativeTags": tokenize_prompt(tpl.get("negative") or ""),
            "seed": tpl.get("seed"),
            "scale": tpl.get("scale"),
            "cfg_rescale": tpl.get("cfg_rescale"),
            "skip_cfg_above_sigma": tpl.get("skip_cfg_above_sigma"),
            "steps": tpl.get("steps"),
            "sampler": tpl.get("sampler"),
            "noise_schedule": tpl.get("noise_schedule"),
            "model": tpl.get("model"),
            "vibeSummary": tpl.get("vibeSummary"),
        }

    def _collect_pngs_recursive(self, root: Path, *, recursive: bool = True) -> list[Path]:
        if not recursive:
            return _list_pngs_in_dir(root)
        collected: list[Path] = []

        def _walk(cur: Path) -> None:
            try:
                entries = list(cur.iterdir())
            except OSError:
                return
            entries.sort(key=lambda p: _natural_sort_key(p.name))
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                if entry.is_dir():
                    _walk(entry)
                elif entry.is_file() and entry.suffix.lower() == ".png" and not entry.name.startswith("zz_"):
                    collected.append(entry)

        _walk(root)
        return collected

    def import_cases(
        self,
        exp_id: str,
        *,
        source: str,
        options: dict[str, Any] | None = None,
        result_index: Any = None,
        output_history: Any = None,
    ) -> dict[str, Any]:
        opts = dict(options or {})
        src_kind = str(source or "").strip().lower()
        dedupe = bool(opts.get("dedupe", True))
        dry_run = bool(opts.get("dryRun", False))
        if src_kind not in ("paths", "folder", "history", "experiment"):
            raise ValueError(f"Unsupported case import source: {source}")

        with self._lock:
            self._load_experiment_unlocked(exp_id)

        candidate_cases: list[dict[str, Any]] = []
        mismatched_cases: list[dict[str, Any]] = []
        roots_to_register: list[Path] = []
        skipped_artist_mismatch = 0
        total_scanned = 0
        errors: list[dict[str, str]] = []

        def _make_case_from_path(p: Path, *, name_override: str | None = None, origin: dict[str, Any] | None = None) -> dict[str, Any]:
            resolved_p = p.resolve()
            roots_to_register.append(resolved_p.parent)
            tpl, extra = _template_from_image(resolved_p)
            case_obj: dict[str, Any] = {
                "id": _make_id("case"),
                "name": name_override or resolved_p.stem,
                "artist": extra.get("artist"),
                "character": extra.get("character"),
                "action": extra.get("action"),
                "template": tpl,
            }
            if origin is not None:
                case_obj["origin"] = origin
            return case_obj

        if src_kind == "paths":
            raw_paths = _split_pasted_paths(opts.get("paths") or [])
            recursive = bool(opts.get("recursive", True))
            skip_invalid = bool(opts.get("skipInvalid", False))
            limit = int(opts.get("limit") or 0)
            strict_artist = bool(opts.get("strictArtistMatch", False))
            raw_af = opts.get("artistFilter")
            artist_filters: list[str] = []
            if isinstance(raw_af, str) and raw_af.strip():
                artist_filters = [raw_af.strip().lower()]
            elif isinstance(raw_af, list):
                artist_filters = [str(x).strip().lower() for x in raw_af if str(x).strip()]

            resolved_files: list[Path] = []
            for cleaned in raw_paths:
                p = Path(cleaned)
                if p.is_dir():
                    resolved_dir = p.resolve()
                    roots_to_register.append(resolved_dir)
                    dir_pngs = self._collect_pngs_recursive(resolved_dir, recursive=recursive)
                    if not dir_pngs and skip_invalid:
                        errors.append({"path": cleaned, "error": "目录中未找到 PNG 图片"})
                    resolved_files.extend(dir_pngs)
                elif p.is_file():
                    if not is_png(p):
                        if skip_invalid:
                            errors.append({"path": cleaned, "error": "仅支持 PNG 图片"})
                            continue
                        raise ValueError(f"Case image must be a PNG: {cleaned}")
                    resolved_files.append(p)
                else:
                    if skip_invalid:
                        errors.append({"path": cleaned, "error": "路径不存在或无法访问"})
                        continue
                    raise FileNotFoundError(f"Case image not found: {cleaned}")

            total_scanned = len(resolved_files)
            for fp in resolved_files:
                try:
                    case_obj = _make_case_from_path(fp)
                except Exception as exc:  # noqa: BLE001
                    if skip_invalid:
                        errors.append({"path": str(fp), "error": str(exc)})
                        continue
                    raise
                if artist_filters:
                    art = str(case_obj.get("artist") or "").strip().lower()
                    matched = (
                        art in artist_filters
                        if strict_artist
                        else bool(art) and any(af == art or af in art for af in artist_filters)
                    )
                    if not matched:
                        skipped_artist_mismatch += 1
                        if dry_run:
                            mismatched_cases.append(case_obj)
                        continue
                candidate_cases.append(case_obj)
                if limit > 0 and len(candidate_cases) >= limit:
                    break

        elif src_kind == "folder":
            raw_folder = str(opts.get("path") or "").strip().strip('"')
            if not raw_folder:
                raise ValueError("folder import requires 'path'")
            root = Path(raw_folder).resolve()
            if not root.exists() or not root.is_dir():
                raise FileNotFoundError(f"Folder not found: {raw_folder}")
            roots_to_register.append(root)
            recursive = bool(opts.get("recursive", True))
            limit = int(opts.get("limit") if opts.get("limit") is not None else 20)
            offset = max(0, int(opts.get("offset") or 0))
            sample_mode = str(opts.get("sample") or "first").strip().lower()
            seed_val = opts.get("seed")
            raw_af = opts.get("artistFilter")
            artist_filters: list[str] = []
            if isinstance(raw_af, str) and raw_af.strip():
                artist_filters = [raw_af.strip().lower()]
            elif isinstance(raw_af, list):
                artist_filters = [str(x).strip().lower() for x in raw_af if str(x).strip()]

            all_pngs = self._collect_pngs_recursive(root, recursive=recursive)
            if artist_filters:
                filtered_pngs: list[Path] = []
                for p in all_pngs:
                    _, extra = _template_from_image(p)
                    art = str(extra.get("artist") or "").strip().lower()
                    if art and any(af == art or af in art for af in artist_filters):
                        filtered_pngs.append(p)
                pool = filtered_pngs[offset:]
            else:
                pool = all_pngs[offset:]

            if limit > 0 and len(pool) > limit:
                if sample_mode == "evenly":
                    step = len(pool) / float(limit)
                    picked_idx = [min(len(pool) - 1, int(i * step)) for i in range(limit)]
                    # ensure distinct sorted indices
                    seen_idx: set[int] = set()
                    unique_pool: list[Path] = []
                    for idx_i in picked_idx:
                        if idx_i not in seen_idx:
                            seen_idx.add(idx_i)
                            unique_pool.append(pool[idx_i])
                    pool = unique_pool
                elif sample_mode == "random":
                    rng = random.Random(int(seed_val) if seed_val is not None else None)
                    chosen = set(rng.sample(range(len(pool)), limit))
                    pool = [item for i, item in enumerate(pool) if i in chosen]
                else:
                    pool = pool[:limit]
            elif limit > 0:
                pool = pool[:limit]

            for p in pool:
                candidate_cases.append(_make_case_from_path(p))

        elif src_kind == "history":
            if output_history is None:
                raise RuntimeError("OutputHistory service is unavailable")
            limit = int(opts.get("limit") if opts.get("limit") is not None else 12)
            offset = max(0, int(opts.get("offset") or 0))
            run_id = str(opts.get("runId") or "").strip()
            artist_q = str(opts.get("artist") or "").strip()
            text_q = str(opts.get("q") or "").strip()

            found_paths: list[Path] = []
            if run_id:
                res = output_history.run_images(run_id, offset=offset, limit=limit)
                for item in res.get("images") or []:
                    p = Path(item["path"])
                    if p.is_file() and is_png(p):
                        found_paths.append(p)
            else:
                filters = [NodeFilterSpec(role="artist", name=artist_q)] if artist_q else None
                res = output_history.search_images(
                    node_filters=filters,
                    q=text_q,
                    offset=offset,
                    limit=limit,
                )
                for item in res.get("images") or []:
                    p = Path(item["path"])
                    if p.is_file() and is_png(p):
                        found_paths.append(p)
                if not found_paths and artist_q:
                    # Fallback to recent runs metadata scan when SQLite index lacks legacy artist tag
                    target_lower = artist_q.lower()
                    for run_entry in output_history.list_runs()[:12]:
                        r_imgs = output_history.run_images(run_entry["id"], offset=0, limit=80)
                        for item in r_imgs.get("images") or []:
                            p = Path(item["path"])
                            if not (p.is_file() and is_png(p)):
                                continue
                            _, extra = _template_from_image(p)
                            art = str(extra.get("artist") or "").strip().lower()
                            if art and (target_lower == art or target_lower in art):
                                found_paths.append(p)
                                if len(found_paths) >= limit:
                                    break
                        if len(found_paths) >= limit:
                            break
            for p in found_paths:
                candidate_cases.append(_make_case_from_path(p))

        elif src_kind == "experiment":
            src_exp_id = str(opts.get("sourceExperimentId") or "").strip()
            if not src_exp_id:
                raise ValueError("experiment import requires 'sourceExperimentId'")
            with self._lock:
                src_exp = self._load_experiment_unlocked(src_exp_id)
            raw_ratings = opts.get("ratings")
            rating_set: set[str] | None = None
            if raw_ratings:
                if isinstance(raw_ratings, str):
                    raw_ratings = [raw_ratings]
                norm_map = {"good": "pass"}
                rating_set = {norm_map.get(str(r).strip().lower(), str(r).strip().lower()) for r in raw_ratings if str(r).strip()}
            variant_filter = {str(v) for v in (opts.get("variantIds") or []) if v} or None
            case_filter = {str(c) for c in (opts.get("caseIds") or []) if c} or None
            use_result = bool(opts.get("useResultImage", False))
            limit_val = int(opts["limit"]) if opts.get("limit") is not None else None

            src_variants = {v["id"]: v for v in src_exp.get("variants") or []}
            src_cells = src_exp.get("cells") or {}

            for sc in src_exp.get("cases") or []:
                cid = sc["id"]
                if case_filter is not None and cid not in case_filter:
                    continue
                row = src_cells.get(cid) or {}
                if use_result:
                    for var in src_exp.get("variants") or []:
                        vid = var["id"]
                        if variant_filter is not None and vid not in variant_filter:
                            continue
                        cell = row.get(vid) or {}
                        if rating_set is not None and str(cell.get("rating") or "").lower() not in rating_set:
                            continue
                        res_path = (cell.get("resultImage") or {}).get("path")
                        if cell.get("status") != "succeeded" or not res_path:
                            continue
                        p_obj = Path(res_path)
                        if not p_obj.is_file() or not is_png(p_obj):
                            continue
                        v_name = src_variants.get(vid, {}).get("name") or vid
                        candidate_cases.append(
                            _make_case_from_path(
                                p_obj,
                                name_override=f"{sc.get('name') or cid} ({v_name})",
                                origin={
                                    "experimentId": src_exp_id,
                                    "caseId": cid,
                                    "variantId": vid,
                                    "rating": cell.get("rating"),
                                    "sourceType": "result_image",
                                },
                            )
                        )
                        if limit_val and len(candidate_cases) >= limit_val:
                            break
                else:
                    matched = False
                    if rating_set is None and variant_filter is None:
                        matched = True
                    else:
                        for vid, cell in row.items():
                            if variant_filter is not None and vid not in variant_filter:
                                continue
                            if rating_set is not None and str((cell or {}).get("rating") or "").lower() not in rating_set:
                                continue
                            matched = True
                            break
                    if matched:
                        sp = ((sc.get("template") or {}).get("sourceImage") or {}).get("sourcePath")
                        if sp and Path(sp).is_file():
                            roots_to_register.append(Path(sp).resolve().parent)
                        cloned_tpl = sanitize_template_for_storage(json.loads(json.dumps(sc.get("template") or {})))
                        candidate_cases.append(
                            {
                                "id": _make_id("case"),
                                "name": str(sc.get("name") or cid),
                                "artist": sc.get("artist"),
                                "character": sc.get("character"),
                                **({"roleBinding": sc["roleBinding"]} if sc.get("roleBinding") else {}),
                                **({"nodeRefs": sc["nodeRefs"]} if sc.get("nodeRefs") else {}),
                                "action": sc.get("action"),
                                "template": cloned_tpl,
                                "origin": {
                                    "experimentId": src_exp_id,
                                    "caseId": cid,
                                    "sourceType": "source_case",
                                },
                            }
                        )
                if limit_val and len(candidate_cases) >= limit_val:
                    break

        if dry_run:
            with self._lock:
                latest_exp = self._load_experiment_unlocked(exp_id)
                cases_list = list(latest_exp.get("cases") or [])

            existing_hashes, existing_paths_without_hash = (
                _build_existing_case_dedupe_sets(cases_list, cached=latest_exp.get("storage") == "sqlite")
                if dedupe else (set(), set())
            )

            preview_limit = 200
            variants = latest_exp.get("variants", [])
            self._prepare_positions(latest_exp, candidate_cases[:preview_limit], variants)
            preview_items: list[dict[str, Any]] = []
            artist_counts: dict[str, int] = {}
            ready_count = 0
            skipped_dups = 0
            total_preview_candidates = 0

            def _preview_entry(c: dict[str, Any], status: str) -> dict[str, Any]:
                tpl = c.get("template") or {}
                src_img = tpl.get("sourceImage") or {}
                return {
                    "name": c.get("name"),
                    "filename": src_img.get("filename") or c.get("name"),
                    "path": src_img.get("sourcePath"),
                    "artist": c.get("artist"),
                    "seed": tpl.get("seed"),
                    "scale": tpl.get("scale"),
                    "vibeCount": ((tpl.get("vibeSummary") or {}).get("count") or 0),
                    "sourceHash": src_img.get("sourceHash"),
                    "status": status,
                    "positionIssues": [
                        f"{v.get('name') or v['id']} · {reason}" for v in variants
                        if status == "ready" and (v.get("roleEdit") or any(
                            (v.get(k) or {}).get("positionEdits") for k in ("promptDiff", "negativeDiff")))
                        and (reason := resolve_cell_effective(c, v)["actualDiff"].get("positionIssue"))
                    ],
                }

            for cand in candidate_cases:
                art_label = str(cand.get("artist") or "").strip() or "未识别"
                artist_counts[art_label] = artist_counts.get(art_label, 0) + 1
                is_dup = dedupe and _is_duplicate_case(cand, existing_hashes, existing_paths_without_hash)
                if is_dup:
                    skipped_dups += 1
                    item_status = "duplicate"
                else:
                    ready_count += 1
                    item_status = "ready"
                total_preview_candidates += 1
                if len(preview_items) < preview_limit:
                    preview_items.append(_preview_entry(cand, item_status))

            for mm in mismatched_cases:
                art_label = str(mm.get("artist") or "").strip() or "未识别"
                artist_counts[art_label] = artist_counts.get(art_label, 0) + 1
                total_preview_candidates += 1
                if len(preview_items) < preview_limit:
                    preview_items.append(_preview_entry(mm, "artist_mismatch"))

            return {
                "experimentId": exp_id,
                "source": src_kind,
                "dryRun": True,
                "totalScanned": total_scanned or (len(candidate_cases) + len(mismatched_cases)),
                "importedCount": ready_count,
                "skippedDuplicates": skipped_dups,
                "skippedArtistMismatch": skipped_artist_mismatch,
                "artists": [
                    {"name": k, "count": v}
                    for k, v in sorted(artist_counts.items(), key=lambda kv: (-kv[1], kv[0]))
                ],
                "errors": errors,
                "previewItems": preview_items,
                "hasMorePreview": total_preview_candidates > preview_limit,
                "totalCases": len(cases_list),
            }

        unique_roots: list[str] = []
        seen_roots: set[str] = set()
        for r in roots_to_register:
            try:
                rs = str(r.resolve())
            except OSError:
                rs = str(r)
            if rs not in seen_roots:
                seen_roots.add(rs)
                unique_roots.append(rs)
                if result_index is not None:
                    result_index.add_root(rs)

        imported: list[dict[str, Any]] = []
        skipped_dups = 0
        with self._lock:
            index = self._load_index_unlocked()
            for rs in unique_roots:
                if rs not in index["external_roots"]:
                    index["external_roots"].append(rs)
            self._save_index_unlocked(index)

            latest_exp = self._load_experiment_unlocked(exp_id)
            cases_list = list(latest_exp.get("cases") or [])
            existing_hashes, existing_paths_without_hash = (
                _build_existing_case_dedupe_sets(cases_list, cached=latest_exp.get("storage") == "sqlite")
                if dedupe else (set(), set())
            )

            for cand in candidate_cases:
                if dedupe and _is_duplicate_case(cand, existing_hashes, existing_paths_without_hash):
                    skipped_dups += 1
                    continue
                cases_list.append(cand)
                imported.append(cand)

            latest_exp["cases"] = cases_list
            self._save_experiment_unlocked(latest_exp)

        return {
            "experimentId": exp_id,
            "source": src_kind,
            "dryRun": False,
            "importedCount": len(imported),
            "skippedDuplicates": skipped_dups,
            "skippedArtistMismatch": skipped_artist_mismatch,
            "errors": errors,
            "totalCases": len(cases_list),
            "importedCases": [
                {
                    "id": c["id"],
                    "name": c.get("name"),
                    "artist": c.get("artist"),
                    "seed": (c.get("template") or {}).get("seed"),
                    "sourcePath": ((c.get("template") or {}).get("sourceImage") or {}).get("sourcePath"),
                }
                for c in imported
            ],
        }

    def build_variants(
        self,
        exp_id: str,
        *,
        builders: list[dict[str, Any]],
        replace_non_baseline: bool = False,
        dedupe: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(builders, list) or not builders:
            raise ValueError("builders must be a non-empty list")

        with self._lock:
            exp = self._load_experiment_unlocked(exp_id)
            variants = list(exp.get("variants") or [])
            cells = dict(exp.get("cells") or {})

            if replace_non_baseline:
                baselines = [v for v in variants if v.get("role") == "baseline"]
                if not baselines and variants:
                    baselines = [variants[0]]
                kept_ids = {v["id"] for v in baselines}
                variants = baselines
                for cid, row in list(cells.items()):
                    if isinstance(row, dict):
                        cells[cid] = {vid: c for vid, c in row.items() if vid in kept_ids}

            existing_keys = {_variant_spec_key(v) for v in variants}
            added: list[dict[str, Any]] = []
            skipped_dups = 0

            for builder in builders:
                generated = build_variant_specs(builder, start_order=len(variants))
                for spec in generated:
                    vkey = _variant_spec_key(spec)
                    if dedupe and spec.get("role") != "baseline" and vkey in existing_keys:
                        skipped_dups += 1
                        continue
                    existing_keys.add(vkey)
                    variants.append(spec)
                    added.append(spec)

            for i, v in enumerate(variants):
                v["order"] = i

            exp["variants"] = variants
            exp["cells"] = cells
            self._save_experiment_unlocked(exp)

        return {
            "experimentId": exp_id,
            "addedCount": len(added),
            "skippedDuplicates": skipped_dups,
            "totalVariants": len(variants),
            "addedVariants": [
                {"id": v["id"], "name": v["name"], "role": v.get("role")}
                for v in added
            ],
        }

    def apply_plan(
        self,
        plan: dict[str, Any],
        *,
        result_index: Any = None,
        output_history: Any = None,
    ) -> dict[str, Any]:
        if not isinstance(plan, dict):
            raise ValueError("Plan payload must be a JSON object")

        exp_cfg = plan.get("experiment") if isinstance(plan.get("experiment"), dict) else {}
        artist_cfg = plan.get("artist") if isinstance(plan.get("artist"), dict) else plan.get("artist")
        case_sources = plan.get("caseSources") or plan.get("cases") or []
        variant_builders = plan.get("variants") or []
        brief_patch = plan.get("brief") if isinstance(plan.get("brief"), dict) else None

        # Resolve artist name from explicit config or infer from first case path if omitted
        target_artist_id: str | None = str(plan.get("artistId") or exp_cfg.get("artistId") or "").strip() or None
        target_artist_name: str | None = None
        if isinstance(artist_cfg, dict):
            target_artist_id = target_artist_id or (str(artist_cfg.get("id") or "").strip() or None)
            target_artist_name = str(artist_cfg.get("name") or "").strip() or None
        elif isinstance(artist_cfg, str) and artist_cfg.strip():
            target_artist_name = artist_cfg.strip()

        with self._lock:
            index = self._load_index_unlocked()
            if target_artist_id:
                artist = next((a for a in index["artists"] if a["id"] == target_artist_id), None)
                if artist is None:
                    raise KeyError(f"Artist not found: {target_artist_id}")
            else:
                artist = self._find_or_create_artist_unlocked(
                    index,
                    target_artist_name or "未分类",
                    node_ref=artist_cfg.get("nodeRef") if isinstance(artist_cfg, dict) else None,
                )
                self._save_index_unlocked(index)

        exp_id = str(exp_cfg.get("id") or plan.get("experimentId") or "").strip() or None
        exp_name = str(exp_cfg.get("name") or plan.get("name") or "Agent 对比实验").strip()
        upsert_by_name = bool(exp_cfg.get("upsertByName", True))

        if exp_id:
            exp = self.get_experiment(exp_id)
        else:
            with self._lock:
                index = self._load_index_unlocked()
                matched_exp = (
                    next(
                        (
                            e
                            for e in index["experiments"]
                            if e.get("artistId") == artist["id"] and e.get("name") == exp_name
                        ),
                        None,
                    )
                    if upsert_by_name
                    else None
                )
            if matched_exp is not None:
                exp = self.get_experiment(matched_exp["id"])
                exp_id = exp["id"]
            else:
                initial_variants: list[dict[str, Any]] | None = None
                if exp_cfg.get("includeBaseline") is False:
                    initial_variants = []
                exp = self.create_experiment(
                    artist["id"],
                    exp_name,
                    description=str(exp_cfg.get("description") or ""),
                    variants=initial_variants,
                )
                exp_id = exp["id"]

        if brief_patch:
            self.update_experiment_brief(exp_id, brief_patch)

        cases_imported: list[dict[str, Any]] = []
        if isinstance(case_sources, list):
            for src_entry in case_sources:
                if not isinstance(src_entry, dict):
                    continue
                src_type = str(src_entry.get("source") or ("paths" if "paths" in src_entry else "folder"))
                options = {k: v for k, v in src_entry.items() if k != "source"}
                cases_imported.append(
                    self.import_cases(
                        exp_id,
                        source=src_type,
                        options=options,
                        result_index=result_index,
                        output_history=output_history,
                    )
                )

        variants_added: dict[str, Any] = {"addedCount": 0, "skippedDuplicates": 0, "addedVariants": []}
        if isinstance(variant_builders, list) and variant_builders:
            variants_added = self.build_variants(
                exp_id,
                builders=variant_builders,
                replace_non_baseline=bool(exp_cfg.get("replaceNonBaselineVariants", False)),
                dedupe=bool(exp_cfg.get("dedupeVariants", True)),
            )

        preview = self.preview_experiment_run(exp_id)
        final_exp = self.get_experiment(exp_id)
        return {
            "artist": artist,
            "experiment": _build_experiment_summary(final_exp),
            "casesImported": cases_imported,
            "variantsAdded": variants_added,
            "preview": preview,
            "webQuery": f"artist={final_exp['artistId']}&exp={exp_id}&view=diff-group",
        }

    def get_experiment_summary(self, exp_id: str, *, job_manager: JobManager | None = None) -> dict[str, Any]:
        with self._lock:
            rows = self._rows(exp_id)
            if rows:
                with rows.connection() as db:
                    exp, summary = rows.meta(db)
                    records = ((vid, cell, cell) for vid, cell in rows.summary_records(db))
                    return self._summarize_experiment(exp, summary, records, job_manager)
            exp = self._load_experiment_unlocked(exp_id)
        records = (
            (var["id"], cell, resolve_cell_effective(case, var, cell.get("cellOverride")))
            for case in exp.get("cases", []) for var in exp.get("variants", [])
            for cell in [(exp.get("cells") or {}).get(case["id"], {}).get(var["id"]) or {}]
        )
        return self._summarize_experiment(exp, _build_experiment_summary(exp), records, job_manager)

    def _summarize_experiment(self, exp, summary, records, job_manager):
        exp_id = exp["id"]
        with self._lock:
            index = self._load_index_unlocked()
            artist = next((a for a in index["artists"] if a["id"] == exp["artistId"]), None)

        variants = exp.get("variants") or []
        by_id = {v["id"]: v for v in variants}
        status_counts = {"idle": 0, "queued": 0, "running": 0, "succeeded": 0, "failed": 0}
        rating_counts = {"star": 0, "pass": 0, "fail": 0, "unrated": 0}
        variant_stats: dict[str, dict[str, Any]] = {
            v["id"]: {
                "id": v["id"],
                "name": v.get("name") or v["id"],
                "role": v.get("role") or "variant",
                "total": 0,
                "succeeded": 0,
                "failed": 0,
                "idle": 0,
                "noop": 0,
                "ratings": {"star": 0, "pass": 0, "fail": 0},
            }
            for v in variants
        }

        diff_rollup: dict[str, dict[str, Any]] = {}

        diff_sims: dict[str, list[dict[str, Any]]] = {}
        variant_sims: dict[str, list[dict[str, Any]]] = {v["id"]: [] for v in variants}

        for vid, cell, resolved in records:
            var = by_id[vid]
            st = str(cell.get("status") or "idle")
            status_counts[st] = status_counts.get(st, 0) + 1

            vs = variant_stats[vid]
            vs["total"] += 1
            if resolved["isNoOp"]:
                vs["noop"] += 1
            if st == "succeeded":
                vs["succeeded"] += 1
            elif st == "failed":
                vs["failed"] += 1
            else:
                vs["idle"] += 1
            if isinstance(cell.get("similarity"), dict):
                variant_sims[vid].append(cell["similarity"])

            rating = cell.get("rating")
            if rating in ("star", "pass", "fail"):
                rating_counts[rating] += 1
                vs["ratings"][rating] += 1
            else:
                rating_counts["unrated"] += 1

            is_base = var.get("role") == "baseline" and resolved["actualDiffKey"] == "baseline"
            gkey = "__baseline__" if is_base else ("__noop__" if resolved["isNoOp"] else resolved["actualDiffKey"])
            glabel = (
                format_actual_diff_label(resolved["actualDiff"], is_baseline=True)
                if is_base
                else ("无实际变化 (跳过)" if resolved["isNoOp"] else format_actual_diff_label(resolved["actualDiff"], False))
            )
            d_grp = diff_rollup.get(gkey)
            if d_grp is None:
                d_grp = {
                    "key": gkey,
                    "label": glabel,
                    "isBaseline": is_base,
                    "totalCount": 0,
                    "succeededCount": 0,
                    "ratings": {"star": 0, "pass": 0, "fail": 0},
                }
                diff_rollup[gkey] = d_grp
                diff_sims[gkey] = []
            if isinstance(cell.get("similarity"), dict):
                diff_sims[gkey].append(cell["similarity"])
            d_grp["totalCount"] += 1
            if st == "succeeded" and (cell.get("resultImage") or {}).get("path"):
                d_grp["succeededCount"] += 1
            if rating in ("star", "pass", "fail"):
                d_grp["ratings"][rating] += 1

        for vid, vs in variant_stats.items():
            rated = vs["ratings"]["star"] + vs["ratings"]["pass"] + vs["ratings"]["fail"]
            vs["positiveRate"] = round((vs["ratings"]["star"] + vs["ratings"]["pass"]) / rated, 3) if rated else None
            vs["starRate"] = round(vs["ratings"]["star"] / rated, 3) if rated else None
            vs.update(_summarize_similarity(variant_sims[vid]))

        for gkey, d_grp in diff_rollup.items():
            grp_sim = _summarize_similarity(diff_sims.get(gkey) or [])
            d_grp["avgSimVsBaseline"] = grp_sim["avgSimVsBaseline"]
            d_grp["avgSimVsSource"] = grp_sim["avgSimVsSource"]

        active_job_info = None
        active_job_id = exp.get("activeJobId")
        if active_job_id and job_manager is not None:
            try:
                job = job_manager.get(active_job_id)
                res = job.result if isinstance(job.result, dict) else {}
                active_job_info = {
                    "id": job.id,
                    "status": job.status,
                    "total": res.get("total"),
                    "counts": res.get("counts"),
                    "aborted_reason": res.get("aborted_reason"),
                }
            except KeyError:
                active_job_info = None

        return {
            **summary,
            "artistName": artist["name"] if artist else None,
            "brief": exp.get("brief") or None,
            "statusCounts": status_counts,
            "ratingCounts": rating_counts,
            "variants": list(variant_stats.values()),
            "diffGroups": sorted(
                diff_rollup.values(),
                key=lambda g: (0 if g["isBaseline"] else 1, -g["totalCount"], g["label"]),
            ),
            "activeJob": active_job_info,
            "webQuery": f"artist={exp['artistId']}&exp={exp_id}&view=diff-group",
        }

    def list_experiment_cases(
        self,
        exp_id: str,
        *,
        offset: int = 0,
        limit: int = 20,
        compact: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            rows = self._rows(exp_id)
            exp = (rows.read(offset=offset, limit=limit, compact_list=True)
                   if rows and limit > 0 else self._load_experiment_unlocked(exp_id))
        cases = exp.get("cases") or []
        variants = exp.get("variants") or []
        cells = exp.get("cells") or {}

        start = max(0, int(offset))
        end = len(cases) if limit <= 0 else min(len(cases), start + int(limit))
        page = cases if "page" in exp else cases[start:end]

        items: list[dict[str, Any]] = []
        for case in page:
            tpl = case.get("template") or {}
            prompt_text = str(tpl.get("prompt") or "")
            neg_text = str(tpl.get("negative") or "")
            row = cells.get(case["id"]) or {}
            cell_states = {
                v["id"]: {
                    "variantName": v.get("name"),
                    "status": (row.get(v["id"]) or {}).get("status") or "idle",
                    "rating": (row.get(v["id"]) or {}).get("rating"),
                    **({"note": (row.get(v["id"]) or {}).get("note")} if (row.get(v["id"]) or {}).get("note") else {}),
                    **({"similarity": (row.get(v["id"]) or {}).get("similarity")} if isinstance((row.get(v["id"]) or {}).get("similarity"), dict) else {}),
                    "isNoOp": (row.get(v["id"]) or {}).get("isNoOp"),
                }
                for v in variants
            }
            items.append(
                {
                    "id": case["id"],
                    "name": case.get("name"),
                    "artist": case.get("artist"),
                    "character": case.get("character"),
                    "action": case.get("action"),
                    "sourcePath": ((tpl.get("sourceImage") or {}).get("sourcePath")),
                    "seed": tpl.get("seed"),
                    "scale": tpl.get("scale"),
                    "cfg_rescale": tpl.get("cfg_rescale"),
                    "steps": tpl.get("steps"),
                    "sampler": tpl.get("sampler"),
                    "noise_schedule": tpl.get("noise_schedule"),
                    "model": tpl.get("model"),
                    "vibeSummary": tpl.get("vibeSummary"),
                    "origin": case.get("origin"),
                    "prompt": prompt_text[:300] + ("…" if compact and len(prompt_text) > 300 else "") if compact else prompt_text,
                    "negative": neg_text[:180] + ("…" if compact and len(neg_text) > 180 else "") if compact else neg_text,
                    "promptTagCount": len(tokenize_prompt(prompt_text)),
                    "cells": cell_states,
                }
            )

        return {
            "experimentId": exp_id,
            "total": exp.get("page", {}).get("total", len(cases)),
            "offset": start,
            "limit": limit,
            "compact": compact,
            "cases": items,
        }

    def get_experiment_feedback(
        self,
        exp_id: str,
        *,
        ratings: list[str] | None = None,
        include_unrated_with_notes: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            exp = self._load_experiment_unlocked(exp_id)
        norm_map = {"good": "pass"}
        allowed_ratings: set[str] | None = None
        if ratings:
            allowed_ratings = {norm_map.get(str(r).strip().lower(), str(r).strip().lower()) for r in ratings if str(r).strip()}

        cases = exp.get("cases") or []
        variants = exp.get("variants") or []
        cells = exp.get("cells") or {}

        items: list[dict[str, Any]] = []
        by_variant: dict[str, dict[str, Any]] = {}
        by_diff: dict[str, dict[str, Any]] = {}

        for case in cases:
            cid = case["id"]
            row = cells.get(cid) or {}
            source_path = ((case.get("template") or {}).get("sourceImage") or {}).get("sourcePath")
            for var in variants:
                vid = var["id"]
                cell = row.get(vid) or {}
                rating = cell.get("rating")
                note = str(cell.get("note") or "").strip() or None
                has_rating = rating in ("star", "pass", "fail")
                if allowed_ratings is not None:
                    if not (has_rating and rating in allowed_ratings):
                        continue
                elif not has_rating and not (include_unrated_with_notes and note):
                    continue

                resolved = resolve_cell_effective(case, var, cell.get("cellOverride"))
                diff_key = resolved["actualDiffKey"]
                diff_label = format_actual_diff_label(
                    resolved["actualDiff"],
                    is_baseline=var.get("role") == "baseline" and diff_key == "baseline",
                )
                result_path = (cell.get("resultImage") or {}).get("path")
                entry = {
                    "caseId": cid,
                    "caseName": case.get("name") or cid,
                    "variantId": vid,
                    "variantName": var.get("name") or vid,
                    "rating": rating,
                    "note": note,
                    "actualDiffKey": diff_key,
                    "actualDiffLabel": diff_label,
                    "resultPath": result_path,
                    "sourcePath": source_path,
                }
                items.append(entry)

                vs = by_variant.setdefault(
                    vid,
                    {
                        "variantId": vid,
                        "variantName": var.get("name") or vid,
                        "star": 0,
                        "pass": 0,
                        "fail": 0,
                        "notes": [],
                    },
                )
                if has_rating:
                    vs[rating] += 1
                if note:
                    vs["notes"].append({"caseId": cid, "caseName": case.get("name") or cid, "note": note, "rating": rating})

                ds = by_diff.setdefault(
                    diff_key,
                    {
                        "actualDiffKey": diff_key,
                        "actualDiffLabel": diff_label,
                        "star": 0,
                        "pass": 0,
                        "fail": 0,
                        "notesCount": 0,
                    },
                )
                if has_rating:
                    ds[rating] += 1
                if note:
                    ds["notesCount"] += 1

        return {
            "experimentId": exp_id,
            "experimentName": exp.get("name"),
            "totalFeedbackItems": len(items),
            "byVariant": list(by_variant.values()),
            "byActualDiff": list(by_diff.values()),
            "items": items,
        }

    # ------------------------------------------------------------------
    # Background Batch Execution & Dry-Run Preview
    # ------------------------------------------------------------------

    def _build_render_prepared(
        self,
        *,
        exp: dict[str, Any],
        case: dict[str, Any],
        variant: dict[str, Any],
        cell: dict[str, Any],
        output_dir: str,
    ) -> dict[str, Any]:
        resolved = resolve_cell_effective(case, variant, cell.get("cellOverride"))
        if reason := resolved["actualDiff"].get("positionIssue"):
            raise ValueError(("角色待确认 · " if reason.startswith("跨角色") else "位置待确认 · ") + reason)
        tpl = case.get("template") or {}
        raw_params = dict(tpl.get("raw_parameters") or {}) if isinstance(tpl.get("raw_parameters"), dict) else {}
        for k in ("prompt", "negative_prompt", "uc", "request_type", "signed_hash", "extra_passthrough_testing"):
            raw_params.pop(k, None)

        eff_p = resolved["effectiveParams"]
        seed = int(eff_p["seed"])
        if seed < 0:
            seed = random.randint(0, RANDOM_SEED_MAX)

        eff_negative = resolved["effectiveNegative"]
        if isinstance(raw_params.get("v4_negative_prompt"), dict):
            v4np = dict(raw_params["v4_negative_prompt"])
            cap = dict(v4np.get("caption") or {})
            cap["base_caption"] = eff_negative
            v4np["caption"] = cap
            raw_params["v4_negative_prompt"] = v4np

        source_path = ((tpl.get("sourceImage") or {}).get("sourcePath"))
        vibe_override = variant.get("vibeOverride") or {"mode": "inherit"}
        vibe_payload: dict[str, Any] | None = None
        if isinstance(vibe_override, dict):
            v_mode = str(vibe_override.get("mode") or "inherit")
            if v_mode == "off":
                vibe_payload = {"mode": "off"}
            elif v_mode == "adjust_source":
                vibe_payload = {
                    "mode": "adjust_source",
                    **({"strengths": vibe_override.get("strengths")} if vibe_override.get("strengths") is not None else {}),
                    **({"strength_scale": vibe_override.get("strengthScale") if vibe_override.get("strengthScale") is not None else vibe_override.get("strength_scale")} if (vibe_override.get("strengthScale") is not None or vibe_override.get("strength_scale") is not None) else {}),
                    **({"strength_delta": vibe_override.get("strengthDelta") if vibe_override.get("strengthDelta") is not None else vibe_override.get("strength_delta")} if (vibe_override.get("strengthDelta") is not None or vibe_override.get("strength_delta") is not None) else {}),
                    **(
                        {"info_extracted": vibe_override.get("infoExtracted") or vibe_override.get("info_extracted")}
                        if (vibe_override.get("infoExtracted") is not None or vibe_override.get("info_extracted") is not None)
                        else {}
                    ),
                }
            elif v_mode == "artist_vibe":
                vibe_payload = {
                    "mode": "artist_vibe",
                    "artist_ref": vibe_override.get("artistRef") or vibe_override.get("artist_ref"),
                    **({"strengths": vibe_override.get("strengths")} if vibe_override.get("strengths") is not None else {}),
                    **({"strength_scale": vibe_override.get("strengthScale") if vibe_override.get("strengthScale") is not None else vibe_override.get("strength_scale")} if (vibe_override.get("strengthScale") is not None or vibe_override.get("strength_scale") is not None) else {}),
                    **({"strength_delta": vibe_override.get("strengthDelta") if vibe_override.get("strengthDelta") is not None else vibe_override.get("strength_delta")} if (vibe_override.get("strengthDelta") is not None or vibe_override.get("strength_delta") is not None) else {}),
                    **(
                        {"info_extracted": vibe_override.get("infoExtracted") or vibe_override.get("info_extracted")}
                        if (vibe_override.get("infoExtracted") is not None or vibe_override.get("info_extracted") is not None)
                        else {}
                    ),
                }
            elif v_mode == "image_vibe":
                vibe_payload = {
                    "mode": "image_vibe",
                    "paths": vibe_override.get("paths") or ([vibe_override["path"]] if vibe_override.get("path") else []),
                    **({"strengths": vibe_override.get("strengths")} if vibe_override.get("strengths") is not None else {}),
                    **(
                        {"info_extracted": vibe_override.get("infoExtracted") or vibe_override.get("info_extracted")}
                        if (vibe_override.get("infoExtracted") is not None or vibe_override.get("info_extracted") is not None)
                        else {}
                    ),
                }

        params: dict[str, Any] = {
            **params_with_seed(raw_params, seed),
            "width": int(tpl.get("width") or 1024),
            "height": int(tpl.get("height") or 1024),
            "steps": int(eff_p["steps"]),
            "scale": float(eff_p["scale"]),
            "sampler": eff_p["sampler"],
            "uc": eff_negative,
            "negative_prompt": eff_negative,
        }
        if eff_p.get("cfg_rescale") is not None:
            params["cfg_rescale"] = float(eff_p["cfg_rescale"])
        if eff_p.get("noise_schedule"):
            params["noise_schedule"] = str(eff_p["noise_schedule"])
        if eff_p.get("smea") is not None:
            params["sm"] = bool(eff_p["smea"])
        if eff_p.get("smea_dyn") is not None:
            params["sm_dyn"] = bool(eff_p["smea_dyn"])
        if eff_p.get("_clear_skip_cfg"):
            params.pop("skip_cfg_above_sigma", None)
        elif eff_p.get("skip_cfg_above_sigma") is not None:
            params["skip_cfg_above_sigma"] = float(eff_p["skip_cfg_above_sigma"])
        if source_path:
            params["source_image_path"] = source_path
        if vibe_payload is not None:
            params["vibe_override"] = vibe_payload

        return {
            "output_dir": output_dir,
            "render_request": {
                "backend": "novelai",
                "prompt": resolved["effectivePrompt"],
                "negative_prompt": eff_negative,
                "model": eff_p["model"],
                "seed": seed,
                "size": {
                    "width": int(tpl.get("width") or 1024),
                    "height": int(tpl.get("height") or 1024),
                },
                "params": params,
                "meta": {
                    "source": "compare_v2",
                    "experiment_id": exp["id"],
                    "case_id": case["id"],
                    "variant_id": variant["id"],
                    "variant_name": variant.get("name"),
                    **({"source_image_path": source_path} if source_path else {}),
                    **({"vibe_override": vibe_payload} if vibe_payload is not None else {}),
                },
            },
        }

    def _plan_run_cells(
        self,
        exp: dict[str, Any],
        *,
        case_ids: list[str] | None = None,
        variant_ids: list[str] | None = None,
        cell_keys: list[dict[str, str]] | None = None,
        skip_completed: bool = True,
        only_failed: bool = False,
        preview_rows: row_store.RowFile | None = None,
        sample_limit: int | None = None,
    ) -> dict[str, Any]:
        requested_pairs = (
            {(str(item["caseId"]), str(item["variantId"])) for item in cell_keys if item.get("caseId") and item.get("variantId")}
            if cell_keys
            else None
        )
        case_filter = {str(c) for c in case_ids if c} if case_ids else None
        variant_filter = {str(v) for v in variant_ids if v} if variant_ids else None

        cases = exp.get("cases") or []
        variants = exp.get("variants") or []
        cells = exp.get("cells") or {}

        runnable: list[dict[str, Any]] = []
        counts = {
            "totalCells": 0,
            "runnableCount": 0,
            "alreadyDoneCount": 0,
            "noopCount": 0,
            "positionPendingCount": 0,
            "duplicateEffectiveCount": 0,
            "filteredOutCount": 0,
            "failedCount": 0,
        }
        by_variant: dict[str, dict[str, Any]] = {
            v["id"]: {"variantId": v["id"], "variantName": v.get("name"), "runnable": 0, "skippedNoOp": 0, "skippedDup": 0, "alreadyDone": 0}
            for v in variants
        }

        def resolve_records():
            for case in cases:
                cid = case["id"]
                row = cells.get(cid) or {}
                seen_sigs: set[str] = set()
                for variant in variants:
                    vid = variant["id"]
                    cell = row.get(vid) or {"status": "idle"}
                    resolved = resolve_cell_effective(case, variant, cell.get("cellOverride"))
                    is_dup = resolved["effectiveSignature"] in seen_sigs
                    if not is_dup and not resolved["actualDiff"].get("positionIssue"):
                        seen_sigs.add(resolved["effectiveSignature"])

                    done = cell.get("status") == "succeeded" and bool((cell.get("resultImage") or {}).get("path"))
                    entry = dict(case=case, variant=variant, cell=cell, resolved=resolved)
                    blocked = bool(resolved["actualDiff"].get("positionIssue"))
                    yield cid, vid, resolved["isNoOp"], is_dup, done, cell.get("status") == "failed", entry, blocked

        samples = []
        records = preview_rows.plan_records() if preview_rows else resolve_records()
        for cid, vid, noop, is_dup, is_done, failed, entry, blocked in records:
            counts["totalCells"] += 1
            if blocked:
                counts["positionPendingCount"] += 1
                continue
            if noop:
                counts["noopCount"] += 1
                by_variant[vid]["skippedNoOp"] += 1
                continue
            if is_dup:
                counts["duplicateEffectiveCount"] += 1
                by_variant[vid]["skippedDup"] += 1
                continue

            pair = (cid, vid)
            if requested_pairs is not None and pair not in requested_pairs:
                counts["filteredOutCount"] += 1
                continue
            if case_filter is not None and cid not in case_filter:
                counts["filteredOutCount"] += 1
                continue
            if variant_filter is not None and vid not in variant_filter:
                counts["filteredOutCount"] += 1
                continue

            if failed:
                counts["failedCount"] += 1
            if only_failed and not failed:
                counts["filteredOutCount"] += 1
                continue
            if skip_completed and is_done and not only_failed:
                counts["alreadyDoneCount"] += 1
                by_variant[vid]["alreadyDone"] += 1
                continue

            counts["runnableCount"] += 1
            by_variant[vid]["runnable"] += 1
            if sample_limit is not None and counts["runnableCount"] > sample_limit:
                continue
            if preview_rows:
                samples.append((cid, vid))
            else:
                runnable.append(entry)

        if samples:
            subset = preview_rows.read(ids={cid for cid, _ in samples})
            sources = {c["id"]: c for c in subset["cases"]}
            specs = {v["id"]: v for v in variants}
            for cid, vid in samples:
                cell = subset["cells"][cid][vid]
                resolved = resolve_cell_effective(sources[cid], specs[vid], cell.get("cellOverride"))
                runnable.append(dict(case=sources[cid], variant=specs[vid], cell=cell, resolved=resolved))

        return {
            **counts,
            "byVariant": list(by_variant.values()),
            "runnable": runnable,
        }

    def preview_experiment_run(
        self,
        exp_id: str,
        *,
        case_ids: list[str] | None = None,
        variant_ids: list[str] | None = None,
        cell_keys: list[dict[str, str]] | None = None,
        skip_completed: bool = True,
        only_failed: bool = False,
        sample_limit: int = 6,
        full_samples: bool = False,
    ) -> dict[str, Any]:
        limit = max(0, int(sample_limit))
        with self._lock:
            rows = self._rows(exp_id)
            if rows:
                with rows.connection() as db:
                    exp, summary = rows.meta(db)
                count = summary["caseCount"]
            else:
                exp = self._load_experiment_unlocked(exp_id)
                count = len(exp.get("cases") or [])
            planned = self._plan_run_cells(
                exp, case_ids=case_ids, variant_ids=variant_ids, cell_keys=cell_keys,
                skip_completed=skip_completed, only_failed=only_failed,
                preview_rows=rows, sample_limit=limit,
            )
        samples: list[dict[str, Any]] = []
        for entry in planned["runnable"][:limit]:
            res = entry["resolved"]
            eff_p = res["effectivePrompt"]
            samples.append(
                {
                    "caseId": entry["case"]["id"],
                    "caseName": entry["case"].get("name"),
                    "variantId": entry["variant"]["id"],
                    "variantName": entry["variant"].get("name"),
                    "actualDiffLabel": format_actual_diff_label(res["actualDiff"], is_baseline=False),
                    "effectiveParams": res["effectiveParams"],
                    "effectiveVibe": res["effectiveVibe"],
                    "effectivePrompt": eff_p if full_samples else (eff_p[:260] + ("…" if len(eff_p) > 260 else "")),
                }
            )
        return {
            "experimentId": exp_id,
            "experimentName": exp.get("name"),
            "caseCount": count,
            "variantCount": len(exp.get("variants") or []),
            "totalCells": planned["totalCells"],
            "runnableCount": planned["runnableCount"],
            "alreadyDoneCount": planned["alreadyDoneCount"],
            "noopCount": planned["noopCount"],
            "positionPendingCount": planned["positionPendingCount"],
            "duplicateEffectiveCount": planned["duplicateEffectiveCount"],
            "filteredOutCount": planned["filteredOutCount"],
            "failedCount": planned["failedCount"],
            "byVariant": planned["byVariant"],
            "samples": samples,
        }

    def _change_job_rows(self, exp_id, ids, change):
        rows = self._rows(exp_id)
        if rows:
            self._index_summary(rows.update_rows(ids, change))
        else:
            exp = self._load_experiment_unlocked(exp_id)
            for cid in dict.fromkeys(ids):
                change(exp, cid)
            self._save_experiment_unlocked(exp)

    def _active_job(self, exp_id, value, *, expected=None):
        rows = self._rows(exp_id)
        if rows:
            with rows.connection() as db:
                exp, _ = rows.meta(db)
            if expected is None or exp.get("activeJobId") == expected:
                self._index_summary(rows.update_header(dict(activeJobId=value)))
        else:
            exp = self._load_experiment_unlocked(exp_id)
            if expected is None or exp.get("activeJobId") == expected:
                exp["activeJobId"] = value
                self._save_experiment_unlocked(exp)

    def _load_run_selection(self, exp_id, case_ids, cell_keys, skip_completed):
        rows = self._rows(exp_id)
        if not rows:
            return self._load_experiment_unlocked(exp_id)
        ids = case_ids or ([k["caseId"] for k in cell_keys if k.get("caseId")] if cell_keys else None)
        return rows.read(ids=ids, pending=skip_completed and not ids)

    def start_experiment_run(
        self,
        exp_id: str,
        *,
        manager: JobManager,
        api: Any,
        output_root: str | Path,
        case_ids: list[str] | None = None,
        variant_ids: list[str] | None = None,
        cell_keys: list[dict[str, str]] | None = None,
        skip_completed: bool = True,
        only_failed: bool = False,
        frame_interval: float = 0.0,
        frame_interval_jitter: float = 0.0,
    ) -> dict[str, Any]:
        with self._lock:
            exp = self._load_run_selection(exp_id, case_ids, cell_keys, skip_completed)
            index = self._load_index_unlocked()
            artist = next((a for a in index["artists"] if a["id"] == exp["artistId"]), None)
            artist_slug = _safe_slug(artist["name"] if artist else exp["artistId"])

        planned = self._plan_run_cells(
            exp,
            case_ids=case_ids,
            variant_ids=variant_ids,
            cell_keys=cell_keys,
            skip_completed=skip_completed,
            only_failed=only_failed,
        )

        raw_out_dir = resolve_output_dir(output_root, f"compares_v2/{artist_slug}/{exp_id}")
        items: list[dict[str, Any]] = []
        for entry in planned["runnable"]:
            case = entry["case"]
            variant = entry["variant"]
            cell = entry["cell"]
            prepared = self._build_render_prepared(
                exp=exp,
                case=case,
                variant=variant,
                cell=cell,
                output_dir=raw_out_dir or f"compares_v2/{artist_slug}/{exp_id}",
            )
            items.append(
                {
                    "index": len(items),
                    "caseId": case["id"],
                    "caseName": case.get("name") or case["id"],
                    "variantId": variant["id"],
                    "variantName": variant.get("name") or variant["id"],
                    "status": "queued",
                    "prepared": prepared,
                }
            )

        if not items:
            raise ValueError("没有需要运行的待生成单元格（可能已全部完成或被自动跳过重复/无差异项）")

        queued = {}
        for item in items:
            queued.setdefault(item["caseId"], []).append(item["variantId"])

        def mark_queued(exp, cid):
            row = exp.setdefault("cells", {}).setdefault(cid, {})
            for vid in queued[cid]:
                cell = row.setdefault(vid, {})
                cell["status"] = "queued"
                cell.pop("error", None)

        with self._lock:
            self._change_job_rows(exp_id, queued, mark_queued)

        batch_request = {
            "experimentId": exp_id,
            "experimentName": exp.get("name") or exp_id,
            "frameInterval": max(0.0, float(frame_interval or 0.0)),
            "frameIntervalJitter": max(0.0, float(frame_interval_jitter or 0.0)),
            "items": items,
        }

        def worker(ctx: JobContext) -> dict[str, Any]:
            return self._execute_batch_job(api, batch_request, ctx)

        job = manager.submit(COMPARE_BATCH_JOB, worker, request=batch_request)
        with self._lock:
            self._active_job(exp_id, job.id)
        return job.to_dict()

    def resume_experiment_run(
        self,
        job_id: str,
        *,
        manager: JobManager,
        api: Any,
    ) -> dict[str, Any]:
        job = manager.get(job_id)
        batch_request = manager.request_of(job_id)
        if job.name != COMPARE_BATCH_JOB or not isinstance(batch_request, dict):
            raise ValueError("该任务不是 Compare v2 批量任务或缺少请求快照")
        previous = job.result if isinstance(job.result, dict) else None
        exp_id = str(batch_request.get("experimentId") or "")
        if exp_id:
            with self._lock:
                if self._experiment_path(exp_id).is_file():
                    self._active_job(exp_id, job_id)

        def worker(ctx: JobContext) -> dict[str, Any]:
            return self._execute_batch_job(api, batch_request, ctx, previous=previous)

        return manager.resume(job_id, worker).to_dict()

    def _execute_batch_job(
        self,
        api: Any,
        batch_request: dict[str, Any],
        ctx: JobContext,
        previous: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        exp_id = str(batch_request["experimentId"])
        raw_items = batch_request.get("items") or []
        frame_interval = max(0.0, float(batch_request.get("frameInterval") or 0.0))
        frame_interval_jitter = max(0.0, float(batch_request.get("frameIntervalJitter") or 0.0))
        done = {
            item.get("index"): item
            for item in (previous or {}).get("items") or []
            if isinstance(item, dict) and item.get("status") == "succeeded"
        }
        items = [
            dict(done[idx])
            if idx in done
            else {
                "index": idx,
                "caseId": entry["caseId"],
                "caseName": entry.get("caseName"),
                "variantId": entry["variantId"],
                "variantName": entry.get("variantName"),
                "status": "queued",
                "error": None,
                "resultImage": None,
            }
            for idx, entry in enumerate(raw_items)
        ]

        aborted_reason: str | None = None
        consecutive_failures = 0

        def snapshot() -> dict[str, Any]:
            data: dict[str, Any] = {
                "schema": COMPARE_BATCH_SCHEMA,
                "experimentId": exp_id,
                "experimentName": batch_request.get("experimentName"),
                "total": len(items),
                "counts": _count_batch_items(items),
                "items": [dict(it) for it in items],
            }
            if aborted_reason is not None:
                data["aborted_reason"] = aborted_reason
            return data

        ctx.set_result(snapshot())

        try:
            ran_any = False
            for idx, entry in enumerate(raw_items):
                item = items[idx]
                if item["status"] == "succeeded":
                    continue
                if ctx.cancel_requested:
                    for rest in items[idx:]:
                        if rest["status"] != "succeeded":
                            rest["status"] = "cancelled"
                    self._mark_remaining_cells_idle(exp_id, items[idx:])
                    break

                if ran_any and frame_interval > 0:
                    delay = frame_interval + random.uniform(0.0, frame_interval_jitter)
                    deadline = time.monotonic() + delay
                    while time.monotonic() < deadline:
                        if ctx.cancel_requested:
                            break
                        time.sleep(min(0.2, max(0.01, deadline - time.monotonic())))
                    if ctx.cancel_requested:
                        for rest in items[idx:]:
                            if rest["status"] != "succeeded":
                                rest["status"] = "cancelled"
                        self._mark_remaining_cells_idle(exp_id, items[idx:])
                        break

                item["status"] = "running"
                ctx.set_result(snapshot())
                self._update_cell_status(exp_id, entry["caseId"], entry["variantId"], status="running")

                def emit(event_type: str, payload: dict[str, Any], index: int = idx) -> None:
                    ctx.emit(event_type, {**payload, "item_index": index})

                started = time.time()
                ran_any = True
                try:
                    result = run_generate(api, entry["prepared"], emit)
                    images = result.get("images") or []
                    first_img = images[0] if images else None
                    if not isinstance(first_img, dict) or not first_img.get("path"):
                        raise RuntimeError("Generation succeeded without returning image path")
                    duration_ms = int((time.time() - started) * 1000)
                    seed_val = (first_img.get("meta") or {}).get("seed") or entry["prepared"]["render_request"]["seed"]
                    result_image = {
                        "path": str(first_img["path"]),
                        "seed": int(seed_val),
                        "durationMs": duration_ms,
                    }
                    item.update(status="succeeded", resultImage=result_image, error=None)
                    consecutive_failures = 0
                    self._update_cell_status(
                        exp_id,
                        entry["caseId"],
                        entry["variantId"],
                        status="succeeded",
                        result_image=result_image,
                        error=None,
                    )
                except Exception as exc:  # noqa: BLE001
                    err_msg = str(exc) or type(exc).__name__
                    item.update(status="failed", error=err_msg)
                    consecutive_failures += 1
                    self._update_cell_status(
                        exp_id,
                        entry["caseId"],
                        entry["variantId"],
                        status="failed",
                        error=err_msg,
                    )
                    fatal_reason = fatal_generation_error_reason(exc)
                    if fatal_reason:
                        aborted_reason = f"触发熔断（致命错误）：{fatal_reason}"
                    elif consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                        aborted_reason = f"触发熔断：连续 {consecutive_failures} 项失败（最近错误：{err_msg}）"

                if aborted_reason is not None:
                    for rest in items[idx + 1 :]:
                        if rest["status"] != "succeeded":
                            rest["status"] = "cancelled"
                    self._mark_remaining_cells_idle(exp_id, items[idx + 1 :])
                    ctx.set_result(snapshot())
                    break
                ctx.set_result(snapshot())
        finally:
            with self._lock:
                if self._experiment_path(exp_id).is_file():
                    self._active_job(exp_id, None, expected=ctx.job_id)

        final = snapshot()
        if aborted_reason is not None and not final["counts"]["succeeded"]:
            raise RuntimeError(aborted_reason)
        return final

    def compute_experiment_similarity(self, exp_id: str, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            exp = self._load_experiment_unlocked(exp_id)
            cases = exp.get("cases") or []
            variants = exp.get("variants") or []
            cells = exp.get("cells") or {}

            updated_cells = 0
            total_succeeded = 0
            variant_sims: dict[str, list[dict[str, Any]]] = {v["id"]: [] for v in variants}

            for case in cases:
                cid = case["id"]
                row = cells.get(cid) or {}
                for var in variants:
                    vid = var["id"]
                    cell = row.get(vid)
                    if isinstance(cell, dict) and cell.get("status") == "succeeded" and (cell.get("resultImage") or {}).get("path"):
                        total_succeeded += 1
                        if _compute_cell_similarity_unlocked(exp, cid, vid, force=force):
                            updated_cells += 1
                        if isinstance(cell.get("similarity"), dict):
                            variant_sims[vid].append(cell["similarity"])

            if updated_cells > 0:
                self._save_experiment_unlocked(exp)

            by_variant: list[dict[str, Any]] = []
            for var in variants:
                vid = var["id"]
                sims = variant_sims[vid]
                by_variant.append(
                    {
                        "variantId": vid,
                        "variantName": var.get("name") or vid,
                        "role": var.get("role") or "variant",
                        "count": len(sims),
                        **_summarize_similarity(sims),
                    }
                )

            return {
                "experimentId": exp_id,
                "updatedCells": updated_cells,
                "totalSucceededCells": total_succeeded,
                "byVariant": by_variant,
            }

    def _update_cell_status(
        self,
        exp_id: str,
        case_id: str,
        variant_id: str,
        *,
        status: str,
        result_image: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        def change(exp, cid):
            row = exp.setdefault("cells", {}).setdefault(cid, {})
            cell = row.setdefault(variant_id, {"status": status})
            cell["status"] = status
            if result_image is not None:
                cell["resultImage"] = result_image
            if error is not None:
                cell["error"] = error
            else:
                cell.pop("error", None)
            if status == "succeeded" and (cell.get("resultImage") or {}).get("path"):
                _compute_cell_similarity_unlocked(exp, case_id, variant_id, force=True)
                variants = exp.get("variants") or []
                baseline_var = next((v for v in variants if v.get("role") == "baseline"), variants[0] if variants else None)
                if baseline_var and baseline_var.get("id") == variant_id:
                    for other_vid in list(row.keys()):
                        if other_vid != variant_id:
                            _compute_cell_similarity_unlocked(exp, case_id, other_vid, force=True)
        with self._lock:
            if self._experiment_path(exp_id).is_file():
                self._change_job_rows(exp_id, [case_id], change)

    def _mark_remaining_cells_idle(self, exp_id: str, remaining_items: list[dict[str, Any]]) -> None:
        targets = {}
        for item in remaining_items:
            targets.setdefault(item["caseId"], []).append(item["variantId"])

        def reset(exp, cid):
            row = exp.get("cells", {}).get(cid, {})
            for vid in targets[cid]:
                cell = row.get(vid)
                if cell and cell.get("status") in ("queued", "running"):
                    cell["status"] = "idle"

        with self._lock:
            if self._experiment_path(exp_id).is_file():
                self._change_job_rows(exp_id, targets, reset)
