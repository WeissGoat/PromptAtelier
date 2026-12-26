"""Ordered, token-safe edits shared by Compare Studio preview and render planning."""
from __future__ import annotations

import json
from collections import Counter

from tags_machine_core.prompt_syntax import Token, serialize, tokenize


SECTIONS = {
    "action.main": "动作正文", "character.name": "角色名称", "character.traits": "角色特征",
    "character.outfit": "服装", "background": "背景", "prompt": "提示词", "phrase": "",
}


def section(target):
    name = target.get("section", "phrase")
    if name == "artist":
        return f"artist.{target.get('index')}"
    return name


def caption(target):
    name = section(target)
    label = "画风 " + name[-1] if name.startswith("artist.") else SECTIONS.get(name, "")
    if target.get("after") or target.get("before"):
        after, before = target.get("after"), target.get("before")
        phrase = ", ".join(after or before)
        return (label + " · " if label else "") + phrase + (" 后" if after else " 前")
    if name == "prompt":
        return "开头" if target.get("edge") == "before" else "末尾"
    return label + ("前" if target.get("edge") == "before" else "后")


def words(value):
    if not isinstance(value, list) or not value or not all(isinstance(w, str) and w.strip() for w in value):
        raise ValueError("需要非空的连续词块")
    result = [w.strip() for w in value]
    if tokenize(", ".join(result), protect_choices=True).texts() != result:
        raise ValueError("请按完整词或权重组选择")
    return result


def matches(text, block, lo=0, hi=None):
    end = len(text) if hi is None else hi
    return [i for i in range(lo, end - len(block) + 1) if text[i:i+len(block)] == block]


def unique(hits, what):
    if len(hits) != 1:
        raise ValueError(what + ("存在多个匹配" if hits else "未找到"))
    return hits[0]


def locate(target, seq, original, layout):
    if not isinstance(target, dict) or not isinstance(target.get("section", "phrase"), str):
        raise ValueError("请选择位置")
    key = section(target)
    if key not in SECTIONS and key not in {"artist.1", "artist.2", "artist.3"}:
        raise ValueError("未知提示词段落")
    lo, hi = 0, len(seq)
    if key not in ("prompt", "phrase"):
        span = layout.get(key) or layout.get(key + "." + str(target.get("edge")))
        if not span:
            raise ValueError(caption({"section": target.get("section"), "index": target.get("index"),
                                      "edge": "after"})[:-1] + "边界不明确")
        lo, hi = span
        if not 0 <= lo <= hi <= len(original):
            raise ValueError("底图已变化，请重新定位")
        if seq != original:
            window = original[lo:hi]
            if not window:
                raise ValueError("编辑后边界不明确")
            lo = unique(matches(seq, window), "编辑后的节点片段")
            hi = lo + len(window)
    left = words(target["after"]) if target.get("after") else []
    right = words(target["before"]) if target.get("before") else []
    if left or right:
        return unique(matches(seq, left + right, lo, hi), "参照词") + len(left)
    if key == "phrase" or target.get("edge") not in ("before", "after"):
        raise ValueError("请选择前后位置或参照词")
    return lo if target["edge"] == "before" else hi


def apply(text, edits, *, base=None, layout=None, move_layouts=None, channel="prompt", pick=None):
    """All edits on one channel succeed together. Positions are gaps in the pre-edit prompt."""
    if not edits:
        return text, []
    if not isinstance(edits, list):
        raise ValueError("位置操作格式错误")
    original = tokenize(text if base is None else base, protect_choices=True).texts()
    doc = tokenize(text, protect_choices=True)
    changes = []
    for n, edit in enumerate(edits):
        if not isinstance(edit, dict) or edit.get("op") not in ("insert", "move"):
            raise ValueError("未知位置操作")
        seq = doc.texts()
        block = words(edit.get("block"))
        op = edit["op"]
        start = None
        reduced = None
        if not isinstance(edit.get("to"), dict):
            raise ValueError("请选择目标位置")
        if op == "move":
            hits = matches(seq, block)
            if len(hits) == 1 and seq == original:
                reduced = (move_layouts or {}).get(f"{hits[0]}:{len(block)}")
                rest = seq[:hits[0]] + seq[hits[0]+len(block):]
            if edit.get("from"):
                source = edit["from"]
                if reduced is not None:
                    point = locate(source, rest, rest, reduced)
                    hits = [i for i in hits if i == point]
                else:
                    point = locate(source, seq, original, layout or {})
                    hits = [i for i in hits if point == i or point == i+len(block)]
            start = unique(hits, "待移动的词块")
        manual = isinstance(pick, dict) and pick.get("index") == n
        if manual:
            if pick.get("text") != text or pick.get("edits") != edits:
                raise ValueError("本行定位已失效，请重新指定")
            dest = pick.get("at")
            if type(dest) is not int or not 0 <= dest <= len(seq):
                raise ValueError("本行位置超出范围")
        elif reduced is not None and section(edit.get("to") or {}) not in ("prompt", "phrase"):
            dest = locate(edit.get("to"), rest, rest, reduced)
            if dest > start:
                dest += len(block)
        else:
            dest = locate(edit.get("to"), seq, original, layout or {})
        if start is not None:
            if start < dest < start+len(block):
                raise ValueError("目标位于待移动词块内部")
            del doc.tokens[start:start+len(block)]
            if dest > start:
                dest -= len(block)
        doc.tokens[dest:dest] = [Token(text=w) for w in block]
        if doc.texts() == seq:
            continue
        change = dict(channel=channel, op=op, block=block, at=dest,
                      target="本行指定" if manual else caption(edit["to"]),
                      to={"manual": dest} if manual else edit["to"])
        if start is not None:
            change.update(start=start, origin=caption(edit["from"]) if edit.get("from") else "原位置")
            if edit.get("from"):
                change["from"] = edit["from"]
        changes.append(change)
    if doc.texts() == tokenize(text, protect_choices=True).texts():
        return text, []
    result = serialize(doc)
    if tokenize(result, protect_choices=True).texts() != doc.texts():
        raise ValueError("编辑会破坏原权重边界")
    return result, changes


def order_change(base, value, channel):
    """Recognise an actual reorder even when an older override has no explicit move."""
    a = tokenize(base, protect_choices=True).texts()
    b = tokenize(value, protect_choices=True).texts()
    if a == b or Counter(a) != Counter(b):
        return []
    i, j = 0, len(a)
    while a[i] == b[i]:
        i += 1
    while a[j-1] == b[j-1]:
        j -= 1
    return [dict(channel=channel, op="order", block=b[i:j], previous=a[i:j], at=i, target="词序变化")]


def diff_key(changes):
    # Exclude per-row offsets and display text from the grouping key.
    values = [[c["channel"], c["op"], c["block"], c.get("from"), c.get("to"), c.get("previous")]
              for c in changes]
    return "POS:" + json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def label(change):
    prefix = "负面 " if change["channel"] == "negative" else ""
    if change["op"] == "order":
        return prefix + "词序变化"
    action = "移动" if change["op"] == "move" else "新增"
    origin = change["origin"] + " → " if "origin" in change else ""
    return f"{prefix}{action} {len(change['block'])} 词 · {origin}{change['target']}"
