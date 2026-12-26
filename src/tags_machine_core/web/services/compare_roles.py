"""Bind a reusable character/work recipe to the actual tags of one source row."""
from __future__ import annotations

import json
import re
from typing import Any

from .compare_tags import normalize_tag, tokenize_prompt


def prepare(case, resolver):
    binding = case.get("roleBinding")
    if binding:
        return
    resolver._recover_names(case, {"character.name"})
    lines, _ = resolver.read(case, "character")
    if lines and lines[0]:
        first = lines[0]
        case["roleBinding"] = {
            "name": first[0], "work": first[1].replace(" ", "_") if len(first) > 1 else "",
            "source": "node",
        }


def validate(edit):
    if not isinstance(edit, dict):
        raise ValueError("跨角色配方无效")
    for side in ("source", "target"):
        slot = edit.get(side)
        if not isinstance(slot, dict):
            raise ValueError("缺少角色模板")
        for key in ("role", "work"):
            text = slot.get(key)
            if not isinstance(text, str) or len(text) > 180:
                raise ValueError("角色或作品模板无效")
            if (text.count("<name>") != int(key == "role") or text.count("<work>") > 1
                    or (key == "work" and text and "<work>" not in text)):
                raise ValueError("角色模板需要一个 <name>，独立作品模板使用 <work> 或留空")
            literal = text.replace("<name>", "").replace("<work>", "")
            if (not re.fullmatch(r"[0-9.+:,_(){}\[\]-]*", literal)
                    or "," in text and (key != "work" or not text.endswith(",::") or text.count(",") != 1)):
                raise ValueError("模板只可使用角色、作品占位符和权重符号")
    edits = edit.get("edit", [])
    if not isinstance(edits, list) or not all(
        isinstance(pair, list) and len(pair) == 2 and pair[0] and all(
            isinstance(words, list) and all(isinstance(t, str) and t for t in words) for words in pair
        ) for pair in edits
    ):
        raise ValueError("附加提示词片段无效")


def apply(prompt, binding, edit):
    validate(edit)
    if not isinstance(binding, dict) or not isinstance(binding.get("name"), str):
        raise ValueError("未识别角色，请指定底图角色词")
    src, dst = edit["source"], edit["target"]
    work = binding.get("work") or ""
    if not isinstance(work, str) or (not work and any(s["work"] or "<work>" in s["role"] for s in (src, dst))):
        raise ValueError("缺少作品词，请指定底图作品")
    if any(sep in work for sep in ",，\n"):
        raise ValueError("作品必须是单个提示词")
    original, role = replay_role_matrix(prompt, binding["name"], work, [
        {"role": s["role"], "work": s["work"]} for s in (src, dst)
    ], at=binding.get("at"))
    updated = role.copy()
    for before, after in edit.get("edit", []):
        _replace_once(updated, before, after)
    return (prompt if original == updated else ", ".join(updated),
            prompt if original == role else ", ".join(role))


def describe(edit):
    def caption(slot):
        return ", ".join(filter(None, slot)).replace("<name>", "角色").replace("<work>", "作品")
    slots = [[edit[side]["role"], edit[side]["work"]] for side in ("source", "target")]
    return {"key": "ROLE:" + json.dumps(slots, separators=(",", ":")),
            "label": " → ".join(map(caption, slots))}


def _plain(word: str) -> str:
    return normalize_tag(re.sub(r"[-+]?(?:\d*\.)?\d+::|::|[{}\[\]]", "", word))


def _identity(template: str, words: list[str]) -> dict[str, str] | None:
    parts = re.split(r"(<name>|<work>)", template)
    pattern = "".join(
        r"(?P<name>[^,]+)" if s == "<name>" else
        r"(?P<work>[^,]+?)" if s == "<work>" else re.escape(s)
        for s in parts
    )
    match = re.fullmatch(pattern, ",".join(words))
    if not match or any(re.search(r"::|[{}\[\]]", value) for value in match.groups()):
        return None
    return match.groupdict()


def _replace_once(tokens: list[str], source: list[str], target: list[str]) -> None:
    matches = [i for i in range(len(tokens)) if tokens[i:i + len(source)] == source]
    if not source or len(matches) != 1:
        raise ValueError("提示词片段缺失或有多个匹配")
    i = matches[0]
    tokens[i:i + len(source)] = target


def replay_role_matrix(prompt: str, character: str, work: str,
                       matrix: list[dict[str, Any]], *, at: int | None = None) -> list[list[str]]:
    """Apply one common column plan to a new character and its work.

    The character and work come from the source node. Preserve source spelling
    and the distinction between a standalone work and one nested in a name.
    Reject ambiguous anchors and missing inputs before producing any rows.
    """
    if not matrix or not character.strip():
        raise ValueError("缺少配方或角色名")
    source = tokenize_prompt(prompt)
    head = matrix[0]
    if head["role"].count("<name>") != 1:
        raise ValueError("对照列必须有唯一的角色名")
    hits = [i for i, token in enumerate(source) if _plain(token) == _plain(character)]
    if at is not None:
        if type(at) is not int or at not in hits:
            raise ValueError("手动指定的角色位置已失效")
        hits = [at]
    if len(hits) != 1:
        raise ValueError("角色名称缺失或不唯一")
    i = hits[0]
    values = _identity(head["role"], [source[i]])
    if values is None:
        raise ValueError("角色权重起点不一致")
    j = i + 1
    if head["work"]:
        size = len(head["work"].split(","))
        found = _identity(head["work"], source[j:j + size])
        if not found or "work" not in found:
            raise ValueError("作品词起点不一致")
        if "work" in values and _plain(values["work"]) != _plain(found["work"]):
            raise ValueError("角色名内外的作品不一致")
        values["standalone"] = found["work"]
        values.setdefault("work", found["work"])
        j += size
    if "work" in values and work and _plain(values["work"]) != _plain(work):
        raise ValueError("作品与来源节点不一致")
    values.setdefault("work", work)
    values.setdefault("standalone", values["work"])
    if not head["work"] and work and any(col["work"] for col in matrix[1:]):
        if any(_plain(token) == _plain(work) for token in source):
            raise ValueError("底图已有作品词，请核对作品位置")

    result = []
    for column in matrix:
        if not values["work"] and ("<work>" in column["role"] or column["work"]):
            raise ValueError("缺少作品节点")
        role = column["role"].replace("<name>", values["name"]).replace("<work>", values["work"])
        title = column["work"].replace("<work>", values["standalone"])
        updated = source[:i] + [role] + tokenize_prompt(title) + source[j:]
        for before, after in column.get("edit", []):
            _replace_once(updated, before, after)
        result.append(updated)
    if result[0] != source:
        raise ValueError("对照列无法还原底图")
    return result
