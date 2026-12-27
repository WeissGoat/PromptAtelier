"""CLI 分段读取：`--frames f01-f30`、`--members 1-20` 这类范围写法。"""

from __future__ import annotations

import re
from typing import Any

# 数字前缀完整保留，f461 是独立编号，f46c1b 和 f46_1 才归入 f46。
FRAME_SUFFIX_PATTERN = r"(?:[a-zA-Z][a-zA-Z0-9]*|_[0-9]+)?"
_NUMBERED_FRAME = re.compile(r"(f[0-9]+)" + FRAME_SUFFIX_PATTERN)


def frame_base(frame_id: str) -> str:
    match = _NUMBERED_FRAME.fullmatch(frame_id)
    if not match:
        raise ValueError(f"需要编号帧，如 f21、f21a、f21c1b、f21_1：{frame_id}")
    return match[1]


def select_frames(
    frames: list[dict[str, Any]], spec: str | None, *, section: str | None = None,
) -> list[dict[str, Any]]:
    """阶段按原帧编号归属，包含末帧的扩展帧。可进一步指定本轮要处理的子集。"""
    targets = _select_by_position(frames, spec)
    if section is None:
        return targets
    match = re.fullmatch(r"(f[0-9]+)(?:-(f[0-9]+))?", section)
    if not match:
        raise ValueError("--section 需要原始帧范围，如 f01-f10 或 f21")
    first, last = match[1], match[2] or match[1]
    # 端点按整份契约的编号判断，即使原帧已被拆分，或 --frames 只选了段内子集。
    bases = {
        frame["id"]: numbered[1]
        for frame in frames
        if (numbered := _NUMBERED_FRAME.fullmatch(frame["id"]))
    }
    for anchor in (first, last):
        if anchor not in bases.values():
            raise ValueError(f"没有阶段端点 {anchor}")
    low, high = int(first[1:]), int(last[1:])
    if low > high:
        raise ValueError("--section 起始帧不能晚于结束帧")
    selected = []
    for frame in targets:
        fid = frame["id"]
        base = bases.get(fid)
        if base and low <= int(base[1:]) <= high:
            selected.append(frame)
        elif spec:
            raise ValueError(f"帧 {fid} 不属于阶段 {section}")
    if not selected:
        raise ValueError(f"阶段 {section} 没有选中任何帧")
    return selected


def _parts(spec: str) -> list[str]:
    return [part.strip() for part in spec.replace("，", ",").split(",") if part.strip()]


def select_indexes(spec: str | None, total: int) -> set[int]:
    """`1-20,25,30-` → 序号集合（从 1 开始，含两端）；`30-` 表示到最后一个。"""
    if not spec:
        return set(range(1, total + 1))
    result: set[int] = set()
    for part in _parts(spec):
        start, dash, end = part.partition("-")
        try:
            low = int(start) if start else 1
            high = (int(end) if end else total) if dash else low
        except ValueError as exc:
            raise ValueError(f"范围写法不对：{part}（例：1-20、3,5,8-10）") from exc
        if low > high:
            low, high = high, low
        result.update(range(max(low, 1), min(high, total) + 1))
    return result


def _select_by_position(frames: list[dict[str, Any]], spec: str | None) -> list[dict[str, Any]]:
    """按帧 id 选帧：`f01-f30` 取两帧之间（按契约里的顺序，含插入的 f02b）；也可以逗号列出。"""
    if not spec:
        return frames
    position = {frame["id"]: index for index, frame in enumerate(frames)}
    wanted: set[int] = set()
    for part in _parts(spec):
        start, dash, end = part.partition("-")
        if not dash:
            if start not in position:
                raise ValueError(f"没有帧 {start}")
            wanted.add(position[start])
            continue
        low = position.get(start, 0) if start else 0
        high = position.get(end, len(frames) - 1) if end else len(frames) - 1
        for name in (start, end):
            if name and name not in position:
                raise ValueError(f"没有帧 {name}")
        if low > high:
            low, high = high, low
        wanted.update(range(low, high + 1))
    return [frame for index, frame in enumerate(frames) if index in wanted]


def select_frames_with_context(
    frames: list[dict[str, Any]],
    spec: str | None,
    context: int = 1,
    *, section: str | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """按帧 id 选帧并自动附带前后各 context 帧衔接上下文，均按契约原顺序返回。"""
    if not spec and section is None:
        all_frames = list(frames)
        return all_frames, [frame["id"] for frame in all_frames], []
    selected = select_frames(frames, spec, section=section)
    target_set = {frame["id"] for frame in selected}
    target_ids = [frame["id"] for frame in frames if frame["id"] in target_set]
    if context <= 0:
        return selected, target_ids, []
    included_indexes: set[int] = set()
    total = len(frames)
    for index, frame in enumerate(frames):
        if frame["id"] in target_set:
            low = max(0, index - context)
            high = min(total - 1, index + context)
            included_indexes.update(range(low, high + 1))
    included_frames = [frame for index, frame in enumerate(frames) if index in included_indexes]
    context_ids = [frame["id"] for frame in included_frames if frame["id"] not in target_set]
    return included_frames, target_ids, context_ids
