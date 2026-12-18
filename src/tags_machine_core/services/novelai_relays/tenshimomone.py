from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..novelai_usage import NovelAIUsageInfo


def apply_usage(info: NovelAIUsageInfo, data: dict[str, Any]) -> None:
    """星绘按张数给出 V5 体力，优先保留精确值（包括 0）。"""
    relay = data.get("relay")
    stamina = relay.get("stamina") if isinstance(relay, dict) else None
    if not isinstance(stamina, dict):
        return
    available = stamina.get("availableImagesExact")
    if available is None:
        available = stamina.get("availableImages")
    if isinstance(available, (int, float)):
        info.stamina_available = float(available)
    if isinstance(stamina.get("capacityImages"), (int, float)):
        info.stamina_capacity = int(stamina["capacityImages"])
    if isinstance(stamina.get("dailyImages"), (int, float)):
        info.stamina_daily = int(stamina["dailyImages"])
