"""Offline comparison keys and role-weight replay for the historical gallery.

These functions never mutate a saved recipe. A Vibe match only identifies
potential peers because the order of the original references can be meaningful.
"""
from __future__ import annotations

import json
import math
from collections.abc import Sequence
from typing import Any

from tags_machine_core.web.services.compare_roles import replay_role_matrix as replay_role_matrix


def vibe_key(assets: Sequence[str], strengths: Sequence[float],
             extractions: Sequence[float] = ()) -> tuple:
    """Preserve multiplicity and the full strength and extraction of each asset."""
    if not all(assets):
        raise ValueError("Vibe 素材标识缺失")
    information = extractions or [1.0] * len(assets)
    if any(not math.isfinite(n) for n in (*strengths, *information)):
        raise ValueError("无效的 Vibe 强度或信息提取值")
    return tuple(sorted(zip(assets, strengths, information, strict=True)))


def role_group_key(artist: str, model: str, position: int,
                   matrix: Sequence[dict[str, Any]]) -> str:
    """Key a bound set of role and work slots without the example character.

    Column order, weight boundaries, the other prompt edits and parameter
    overrides are all significant. Unknown roles cannot share a catch-all key.
    """
    if not artist or not model or position < 0 or len(matrix) < 2:
        raise ValueError("画风、模型、位置或实验列不完整")
    for column in matrix:
        if (not {"role", "work", "edit", "params"} <= column.keys()
                or column["role"].count("<name>") != 1):
            raise ValueError("每列必须明确角色、作品、词差和参数")
    return json.dumps([artist, model, position, matrix], ensure_ascii=False,
                      separators=(",", ":"), sort_keys=True, allow_nan=False)
