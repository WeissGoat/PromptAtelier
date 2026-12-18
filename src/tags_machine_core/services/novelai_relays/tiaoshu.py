from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..novelai_usage import NovelAIUsageInfo


def apply_usage(info: NovelAIUsageInfo, data: dict[str, Any]) -> None:
    """鼠鼠预制卡在首次出图时激活。待激活时 expiresAt 只是预计时间。"""
    if data.get("pending_activation") is True:
        info.pending_activation = True
        info.expires_at = info.subscription_expires_at = None
        days = data.get("activation_days")
        if type(days) is int and days > 0:
            info.activation_days = days

    anlas = data.get("anlas")
    if isinstance(anlas, dict) and isinstance(anlas.get("total_remaining"), (int, float)):
        info.anlas = int(anlas["total_remaining"])

    v5 = data.get("v5")
    if not isinstance(v5, dict):
        return
    if isinstance(v5.get("allowed"), bool):
        info.v5_allowed = v5["allowed"]
        if not info.v5_allowed:
            info.unlimited_v5_eligible = False
    if isinstance(v5.get("percent"), (int, float)):
        info.usage_percent = float(v5["percent"])
    if isinstance(v5.get("time_until_next_percent"), (int, float)):
        info.time_until_next_percent = float(v5["time_until_next_percent"])
