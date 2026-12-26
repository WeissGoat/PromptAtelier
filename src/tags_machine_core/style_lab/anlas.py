"""Preview NovelAI base generation costs without rendering or inspecting prompt text."""

from __future__ import annotations

import math

from tags_machine_core.services.novelai_usage import NovelAIUsageInfo

from .material_tests import item_requests


def single_image_anlas(request: dict) -> tuple[int, int]:
    """Opus and regular prices for one generate call, from legacy Metadata.calculate_cost."""
    params = request["params"]
    size = request["size"]
    pixels = max(size["width"] * size["height"], 65536)
    if 832 * 1216 < pixels <= 1024**2:
        pixels = 832 * 1216
    steps = int(params.get("steps") or 28)
    base = math.ceil(2951823174884865e-21 * pixels + 5.753298233447344e-7 * pixels * steps)
    smea = 1.4 if params.get("sm_dyn") else 1.2 if params.get("sm") else 1.0
    price = max(math.ceil(base * smea), 2)
    uncond_scale = params.get("uncond_scale")
    if uncond_scale is not None and float(uncond_scale) != 1.0:
        price = math.ceil(price * 1.3)
    return (0 if steps <= 28 and pixels <= 1024**2 else price), price


def estimate_plan(plan: dict, reusable_ids: set[str], usage: NovelAIUsageInfo) -> dict:
    known = usage.configured and not usage.error
    opus = (usage.active and usage.tier == 3) if known else None
    rows = {
        key: {"recipe_id": key, "name": recipe["name"], "min_anlas": 0, "max_anlas": 0}
        for key, recipe in plan["recipes"].items()
    }
    notes = []
    if opus is None:
        notes.append("账号档位未知，范围按有效 Opus 和非 Opus 分别估算。")
    if usage.is_relay:
        notes.append("按 NovelAI 基础点数估算，中转线路可能另行计费。")
    if plan["missing_variants"]:
        notes.append("仅统计已准备的测试项。")
    seen = set()
    for item in plan["items"]:
        key = (item["source_image_id"], item["kind"], item["request_hash"])
        if key in seen or item["id"] in reusable_ids:
            continue
        seen.add(key)
        request = item["request"]
        row = rows[item["recipe_id"]]
        for image in item_requests(item):
            discounted, regular = single_image_anlas(image)
            row["min_anlas"] += regular if opus is False else discounted
            row["max_anlas"] += discounted if opus is True else regular
        if str(request.get("model")).startswith("nai-diffusion-5"):
            notes.append("V5 仅列基础公式估值，未计入 V5 专属用量规则。")
        if any(request["params"].get(k) for k in (
            "reference_image_multiple", "reference_strength_multiple", "director_reference_images",
            "director_references",
        )):
            notes.append("基础估值未计入参考图可能产生的额外费用。")
    return {
        "tier": usage.tier_name if known else None,
        "is_opus": opus,
        "min_anlas": sum(row["min_anlas"] for row in rows.values()),
        "max_anlas": sum(row["max_anlas"] for row in rows.values()),
        "recipes": list(rows.values()),
        "notes": list(dict.fromkeys(notes)),
    }
