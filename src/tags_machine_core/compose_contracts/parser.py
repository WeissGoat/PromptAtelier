"""契约 Markdown 的解析与按帧写回。

格式（§4）：YAML front matter + 每帧一个 `## <帧id> <标题>` 小节；标题下的 `key: value`
行是帧元数据；```positive / ```negative（多角色时 ```positive c2）代码块是提示词；
其余文字都算该帧备注。写回时只替换目标代码块或 front matter 中的个别字段，其余原样保留。
"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml

from .models import (
    FRAME_META_KEYS,
    ContractRequest,
    ParsedContract,
    ParsedFrame,
    PromptBlock,
)
from .selection import frame_base

FRAME_HEADER_RE = re.compile(r"^##(?!#)\s+(\S+)(?:\s+(.*?))?\s*$")
FRAME_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")
FENCE_RE = re.compile(r"^(?P<indent> {0,3})(?P<fence>`{3,}|~{3,})\s*(?P<info>.*?)\s*$")
META_LINE_RE = re.compile(r"^(?P<key>[A-Za-z_]+)\s*:\s*(?P<value>.*?)\s*$")
PROMPT_INFO_RE = re.compile(r"^(?P<kind>positive|negative)(?:\s+(?P<character>[A-Za-z0-9_\-]+))?$", re.IGNORECASE)


class ContractParseError(ValueError):
    pass


def split_front_matter(text: str) -> tuple[dict[str, Any], list[str], int]:
    """返回 (front matter 数据, 全文行列表, 正文起始行号)。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ContractParseError("契约文件必须以 YAML front matter（--- 行）开头")
    for index in range(1, len(lines)):
        if lines[index].strip() in {"---", "..."}:
            raw = "\n".join(lines[1:index])
            try:
                data = yaml.safe_load(raw) or {}
            except yaml.YAMLError as exc:
                raise ContractParseError(f"front matter 不是合法 YAML：{exc}") from exc
            if not isinstance(data, dict):
                raise ContractParseError("front matter 必须是 YAML 映射")
            return data, lines, index + 1
    raise ContractParseError("front matter 没有结束的 --- 行")


def parse_contract(text: str) -> ParsedContract:
    data, lines, body_start = split_front_matter(text)
    data = dict(data)
    for key in ("title", "author", "requirements"):
        if data.get(key) is None:
            data[key] = ""
        elif not isinstance(data[key], str):
            data[key] = str(data[key])
    data["requirements"] = str(data.get("requirements") or "").strip()
    if data.get("created_at") is not None and not isinstance(data["created_at"], str):
        data["created_at"] = str(data["created_at"])
    request = ContractRequest.model_validate(data)
    frames, preamble, errors = _parse_frames(lines, body_start)
    return ParsedContract(
        request=request,
        frames=frames,
        preamble=preamble,
        front_matter_end_line=body_start,
        parse_errors=errors,
    )


def _parse_frames(lines: list[str], start: int) -> tuple[list[ParsedFrame], str, list[str]]:
    header_rows: list[int] = []
    fence: tuple[str, int] | None = None
    for index in range(start, len(lines)):
        match = FENCE_RE.match(lines[index])
        if fence is not None:
            if match and match.group("fence")[0] == fence[0] and len(match.group("fence")) >= fence[1] and not match.group("info"):
                fence = None
            continue
        if match:
            fence = (match.group("fence")[0], len(match.group("fence")))
            continue
        if FRAME_HEADER_RE.match(lines[index]):
            header_rows.append(index)

    first = header_rows[0] if header_rows else len(lines)
    preamble = "\n".join(lines[start:first]).strip()
    frames: list[ParsedFrame] = []
    errors: list[str] = []
    for position, row in enumerate(header_rows):
        end = header_rows[position + 1] if position + 1 < len(header_rows) else len(lines)
        frames.append(_parse_frame(lines, row, end))
    return frames, preamble, errors


def _parse_frame(lines: list[str], start: int, end: int) -> ParsedFrame:
    header = FRAME_HEADER_RE.match(lines[start])
    assert header is not None
    frame_id = header.group(1)
    title = (header.group(2) or "").strip()
    meta: dict[str, str] = {}
    blocks: list[PromptBlock] = []
    note_lines: list[str] = []
    errors: list[str] = []

    index = start + 1
    # 帧元数据：标题下方连续的 key: value 行（允许先空行）。
    while index < end and not lines[index].strip():
        index += 1
    while index < end:
        match = META_LINE_RE.match(lines[index].strip())
        if not match or match.group("key").lower() not in FRAME_META_KEYS:
            break
        meta[match.group("key").lower()] = match.group("value")
        index += 1

    while index < end:
        line = lines[index]
        match = FENCE_RE.match(line)
        if not match:
            note_lines.append(line)
            index += 1
            continue
        fence_char = match.group("fence")[0]
        fence_len = len(match.group("fence"))
        info = match.group("info")
        close = None
        for probe in range(index + 1, end):
            closing = FENCE_RE.match(lines[probe])
            if closing and closing.group("fence")[0] == fence_char and len(closing.group("fence")) >= fence_len and not closing.group("info"):
                close = probe
                break
        if close is None:
            errors.append(f"第 {index + 1} 行的代码块没有闭合")
            note_lines.extend(lines[index:end])
            break
        prompt_info = PROMPT_INFO_RE.match(info)
        if prompt_info:
            blocks.append(
                PromptBlock(
                    kind=prompt_info.group("kind").lower(),
                    character=prompt_info.group("character") or None,
                    text="\n".join(lines[index + 1 : close]).strip("\n"),
                    start_line=index + 1,
                    end_line=close,
                )
            )
        else:
            note_lines.extend(lines[index : close + 1])
        index = close + 1

    return ParsedFrame(
        id=frame_id,
        title=title,
        stage=meta.get("stage") or None,
        source=(meta.get("source") or "").strip() or None,
        inspired_by=_split_list(meta.get("inspired_by")),
        characters=_split_list(meta.get("characters")),
        size=(meta.get("size") or "").strip().lower() or None,
        locked=_parse_bool(meta.get("locked")),
        meta=meta,
        blocks=blocks,
        notes="\n".join(note_lines).strip(),
        start_line=start,
        end_line=end,
        parse_errors=errors,
    )


def _parse_bool(value: str | None) -> bool:
    if not value:
        return False
    return value.strip().lower() in {"true", "yes", "1", "on"}


def _split_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in re.split(r"[,，]", value) if item.strip()]


# ---------------------------------------------------------------------------
# 写回
# ---------------------------------------------------------------------------


def splice_frames(
    text: str, frame_id: str, raw: str, *, insert: bool, allow_locked: bool = False,
) -> tuple[str, list[str]]:
    """插入同一编号的扩展帧，或原位替换单帧。只接受完整帧，不接受计划和契约头。"""
    contract = parse_contract(text)
    anchor = contract.frame(frame_id)
    if anchor is None:
        raise KeyError(f"契约中没有帧 {frame_id}")
    if not insert and anchor.locked and not allow_locked:
        raise ValueError(f"帧 {frame_id} 已锁定（locked: true），如需替换请先解锁或显式传入 --unlock")
    ids = [f.id for f in contract.frames]
    if len(set(ids)) != len(ids):
        raise ContractParseError("原契约有重复帧 id，请先消除歧义")
    body = raw.removeprefix("\ufeff").strip().replace("\r\n", "\n")
    incoming, preamble, _ = _parse_frames(body.splitlines(), 0)
    if not incoming or preamble:
        raise ContractParseError("文件只能包含以 ## 帧id 开头的完整帧")
    new_ids = [f.id for f in incoming]
    if insert:
        base = frame_base(frame_id)
        for fid in new_ids:
            if frame_base(fid) != base or fid == base:
                raise ContractParseError(f"只能插入 {base} 的扩展帧，如 {base}a")
        if len(set(new_ids)) != len(new_ids) or set(ids).intersection(new_ids):
            raise ContractParseError("插入帧 id 重复")
    elif new_ids != [frame_id]:
        raise ContractParseError(f"只能替换单帧，且帧 id 必须保持为 {frame_id}")
    for frame in incoming:
        if frame.parse_errors:
            raise ContractParseError("；".join(frame.parse_errors))
        if not frame.source or not frame.positive.strip():
            raise ContractParseError(f"{frame.id} 需要 source 和非空 positive 代码块")
        if len(frame.prompts()) != len(frame.blocks):
            raise ContractParseError(f"{frame.id} 提示词代码块重复")

    lines = text.splitlines(keepends=True)
    start = anchor.end_line if insert else anchor.start_line
    prefix = "".join(lines[:start])
    suffix = "".join(lines[anchor.end_line:])
    if insert and not prefix.endswith("\n\n"):
        prefix += "\n" if prefix.endswith("\n") else "\n\n"
    updated = prefix + body + ("\n\n" if suffix else "\n") + suffix
    index = ids.index(frame_id)
    expected = ids[:index + 1] + new_ids + ids[index + 1:] if insert else ids
    if [f.id for f in parse_contract(updated).frames] != expected:
        raise ContractParseError("写入后帧边界异常，请检查原契约的代码块围栏")
    return updated, new_ids


def replace_frame_prompts(
    text: str, frame_id: str, prompts: dict[str, str], *, allow_locked: bool = False,
    stage: str | None = None,
) -> str:
    """替换某一帧的提示词代码块，可同时更新阶段。stage 为 None 时保留原值，空串时删除。

    prompts 的键为 `positive` / `negative` / `positive c2` 等；值为空字符串时删除该代码块
    （positive 主代码块保留为空块）；该帧原来没有的代码块追加在最后一个代码块之后。
    """
    contract = parse_contract(text)
    frame = contract.frame(frame_id)
    if frame is None:
        raise KeyError(f"契约中没有帧 {frame_id}")
    if frame.locked and not allow_locked:
        raise ValueError(f"帧 {frame_id} 已锁定（locked: true），如需修改请先解锁或显式传入 --unlock")
    lines = text.splitlines()
    trailing_newline = text.endswith("\n")

    edits: list[tuple[int, int, list[str]]] = []
    existing = {block.key: block for block in frame.blocks}
    for key, value in prompts.items():
        normalized_key = _normalize_block_key(key)
        new_lines = _content_lines(value)
        block = existing.get(normalized_key)
        if block is not None:
            if not new_lines and normalized_key != "positive":
                # 删掉整个代码块（含围栏），以及紧跟着的一个空行。
                stop = block.end_line + 1
                if stop < len(lines) and not lines[stop].strip():
                    stop += 1
                edits.append((block.start_line - 1, stop, []))
            else:
                edits.append((block.start_line, block.end_line, new_lines))
    appended: list[str] = []
    for key, value in prompts.items():
        normalized_key = _normalize_block_key(key)
        if normalized_key in existing:
            continue
        new_lines = _content_lines(value)
        if not new_lines:
            continue
        appended.extend(["", f"```{normalized_key}", *new_lines, "```"])
    if appended:
        anchor = max((block.end_line for block in frame.blocks), default=None)
        if anchor is None:
            anchor = _frame_meta_end(lines, frame)
            edits.append((anchor, anchor, appended))
        else:
            edits.append((anchor + 1, anchor + 1, appended))

    if stage is not None:
        stage = stage.strip()
        if len(stage.splitlines()) > 1:
            raise ValueError("阶段 / 幕号只能占一行")
        end = _frame_meta_end(lines, frame)
        rows = [
            i for i in range(frame.start_line + 1, end)
            if (match := META_LINE_RE.match(lines[i].strip())) and match.group("key").lower() == "stage"
        ]
        for i in rows:
            edits.append((i, i + 1, []))
        if stage:
            anchor = rows[0] if rows else end
            edits.append((anchor, anchor, [f"stage: {stage}"]))

    for start, stop, replacement in sorted(edits, key=lambda item: (item[0], item[1]), reverse=True):
        lines[start:stop] = replacement
    result = "\n".join(lines)
    return result + "\n" if trailing_newline or not result.endswith("\n") else result


def replace_many_frame_prompts(
    text: str, updates: dict[str, dict[str, str]], *, allow_locked: bool = False,
) -> str:
    """单事务批量替换多帧提示词代码块：先全量检查存在性与锁定状态，任一失败则整批不落盘。"""
    if not updates:
        raise ValueError("批量更新至少需要包含一帧")
    contract = parse_contract(text)
    locked_hits: list[str] = []
    for frame_id, prompts in updates.items():
        frame = contract.frame(frame_id)
        if frame is None:
            raise KeyError(f"契约中没有帧 {frame_id}")
        if frame.locked and not allow_locked:
            locked_hits.append(frame_id)
        if not isinstance(prompts, dict) or not prompts:
            raise ValueError(f"帧 {frame_id} 至少需要提供一个要修改的代码块")
        for key, value in prompts.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError(f"帧 {frame_id} 的代码块名称必须是非空字符串")
            if not isinstance(value, str):
                raise ValueError(f"帧 {frame_id} 的代码块 {key} 内容必须是字符串")
            _normalize_block_key(key)
            _content_lines(value)
    if locked_hits:
        raise ValueError(
            "包含已锁定帧（locked: true）："
            + ", ".join(locked_hits)
            + "；如需修改请先解锁或显式传入 --unlock"
        )
    updated = text
    for frame_id, prompts in updates.items():
        updated = replace_frame_prompts(updated, frame_id, prompts, allow_locked=allow_locked)
    return updated


def set_frames_locked(text: str, frame_ids: list[str], locked: bool) -> str:
    """在指定帧的元数据区原子写入或移除 `locked: true`，其余内容原样保留。"""
    if not frame_ids:
        raise ValueError("至少需要指定一个帧 id")
    contract = parse_contract(text)
    targets: list[ParsedFrame] = []
    seen: set[str] = set()
    for fid in frame_ids:
        if fid in seen:
            continue
        frame = contract.frame(fid)
        if frame is None:
            raise KeyError(f"契约中没有帧 {fid}")
        seen.add(fid)
        targets.append(frame)

    lines = text.splitlines()
    trailing_newline = text.endswith("\n")
    # 倒序修改避免行号偏移
    for frame in sorted(targets, key=lambda item: item.start_line, reverse=True):
        meta_start = frame.start_line + 1
        while meta_start < frame.end_line and not lines[meta_start].strip():
            meta_start += 1
        meta_end = meta_start
        locked_row: int | None = None
        while meta_end < frame.end_line:
            match = META_LINE_RE.match(lines[meta_end].strip())
            if not match or match.group("key").lower() not in FRAME_META_KEYS:
                break
            if match.group("key").lower() == "locked":
                locked_row = meta_end
            meta_end += 1
        if locked:
            if locked_row is not None:
                lines[locked_row] = "locked: true"
            else:
                lines.insert(meta_end, "locked: true")
        else:
            if locked_row is not None:
                del lines[locked_row]
    result = "\n".join(lines)
    return result + "\n" if trailing_newline or not result.endswith("\n") else result


def _frame_meta_end(lines: list[str], frame: ParsedFrame) -> int:
    """帧标题和元数据行之后的位置：没有代码块的帧，新代码块插在这里。"""
    index = frame.start_line + 1
    probe = index
    while probe < frame.end_line and not lines[probe].strip():
        probe += 1
    while probe < frame.end_line:
        match = META_LINE_RE.match(lines[probe].strip())
        if not match or match.group("key").lower() not in FRAME_META_KEYS:
            break
        probe += 1
        index = probe
    return index


def _normalize_block_key(key: str) -> str:
    parts = str(key).strip().split()
    if not parts or parts[0].lower() not in {"positive", "negative"} or len(parts) > 2:
        raise ValueError(f"无效的提示词代码块名：{key!r}")
    return " ".join([parts[0].lower(), *parts[1:]])


def _content_lines(value: str) -> list[str]:
    text = str(value or "").replace("\r\n", "\n").strip("\n")
    if not text.strip():
        return []
    lines = text.split("\n")
    for line in lines:
        if FENCE_RE.match(line):
            raise ValueError("提示词里不能包含 ``` 代码块围栏")
    return lines


def set_front_matter_fields(text: str, fields: dict[str, str]) -> str:
    """改 front matter 中的顶层标量字段（status / title / author），其余行原样保留。"""
    _, lines, body_start = split_front_matter(text)
    end = body_start - 1
    for key, value in fields.items():
        rendered = f"{key}: {_yaml_scalar(value)}"
        pattern = re.compile(rf"^{re.escape(key)}\s*:")
        row = next((i for i in range(1, end) if pattern.match(lines[i])), None)
        if row is not None:
            # 只替换单行标量；不处理多行块（这些字段 Web 创建时都是单行）。
            lines[row] = rendered
        else:
            lines.insert(end, rendered)
            end += 1
    result = "\n".join(lines)
    return result + "\n" if text.endswith("\n") or not result.endswith("\n") else result


def replace_requirements(text: str, requirements: str) -> str:
    """Replace the user requirements without reserializing the rest of the contract."""
    return replace_header_value(text, "requirements", requirements.replace("\r\n", "\n").strip())


def replace_header_value(text: str, name: str, payload: Any) -> str:
    """只写一个顶层字段，保留其余 YAML 的注释、排版和帧正文。"""
    _, lines, body_start = split_front_matter(text)
    front = "\n".join(lines[1 : body_start - 1])
    node = yaml.compose(front, Loader=yaml.SafeLoader)
    rendered = json.dumps(payload, ensure_ascii=False)
    rendered = re.sub(r"[\x85\u2028\u2029]", lambda match: f"\\u{ord(match[0]):04x}", rendered)
    entries = node.value if isinstance(node, yaml.MappingNode) else []
    for key, value in reversed(entries):
        if not isinstance(key, yaml.ScalarNode) or key.value != name:
            continue
        start, end = value.start_mark.index, value.end_mark.index
        if start < key.end_mark.index:
            raise ContractParseError("无法单独修改此 YAML 引用，请先将定制要求改为独立字段")
        separator = " " if front[start - 1] == ":" else ""
        newline = "\n" if front[start:end].endswith("\n") else ""
        front = front[:start] + separator + rendered + newline + front[end:]
        break
    else:
        if isinstance(node, yaml.MappingNode) and node.flow_style:
            start = node.start_mark.index + 1
            front = front[:start] + f"{name}: {rendered}" + (", " if entries else "") + front[start:]
        else:
            front += ("\n" if front else "") + f"{name}: {rendered}"
    return "\n".join([lines[0], front, *lines[body_start - 1 :]]) + ("\n" if text.endswith("\n") else "")


def replace_body(text: str, body: str) -> str:
    """保留 front matter，替换其后的全部正文（导入帧内容时用）。"""
    _, lines, body_start = split_front_matter(text)
    head = "\n".join(lines[:body_start])
    return f"{head}\n\n{body.strip()}\n"


def _yaml_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    if text and re.fullmatch(r"[A-Za-z0-9_.\-]+", text) and text.lower() not in {"null", "true", "false", "yes", "no", "on", "off", "~"}:
        return text
    return json.dumps(text, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 导入：外部 agent 输出的帧内容
# ---------------------------------------------------------------------------


def extract_import_frames(raw: str) -> tuple[str, dict[str, str]]:
    """从外部 agent 的输出里取出计划区和帧正文，以及可能附带的 title / author。

    兼容：整段包在 ```markdown 代码块里；带一份 front matter；帧前有说明文字。
    """
    text = str(raw or "").replace("\r\n", "\n").strip()
    outer = re.match(r"^(`{3,}|~{3,})[ \t]*(markdown|md)?[ \t]*\n(.*)\n\1[ \t]*$", text, re.DOTALL | re.IGNORECASE)
    if outer:
        text = outer.group(3).strip()
    extra: dict[str, str] = {}
    if text.startswith("---"):
        try:
            data, lines, body_start = split_front_matter(text)
        except ContractParseError:
            data, lines, body_start = {}, text.splitlines(), 0
        for key in ("title", "author"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                extra[key] = value.strip()
        text = "\n".join(lines[body_start:]).strip()
    lines = text.splitlines()
    frames, _, _ = _parse_frames(lines, 0)
    if not frames:
        raise ContractParseError("没有找到帧：每帧需要以「## f01 标题」这样的二级标题开头")
    return text, extra
