"""在各后端写入最终参数前，按完整标签消除正负提示词冲突。"""

from __future__ import annotations

import re
from collections.abc import Callable

from tags_machine_core.policies.tokens import canonicalize_tag
from tags_machine_core.prompt_syntax import serialize, tokenize, weight_groups


def _tag_key(text: str, *, in_parens: bool) -> str:
    # 专名中的括号、比例和表情符号有意义，例如 name_(series)、16:9、:3。
    text = re.sub(r"\\([()\[\]{}])", r"\1", text)
    if in_parens:
        text = re.sub(r"(?<=\S):\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)$", "", text)
    return canonicalize_tag(text)


def _filter_tags(
    text: str, keep: Callable[[str], bool], depth: int = 0, *, in_parens: bool = False
) -> str:
    # 过深的嵌套按原文保留。逐层处理，避免删除组首/尾时丢掉其他标签的权重。
    if depth >= 64:
        return text
    parts = tokenize(text, protect_choices=True)
    kept = []
    for token in parts.tokens:
        groups = weight_groups(token.text)
        if groups:
            remaining = []
            for prefix, body, suffix in groups:
                filtered = _filter_tags(body, keep, depth + 1, in_parens=prefix == "(")
                if filtered or not body:
                    remaining.append(prefix + filtered + suffix)
            if not remaining:
                continue
            token.text = "".join(remaining).lstrip()
        elif "||" not in token.text:
            key = _tag_key(token.text, in_parens=in_parens)
            if key and key != "::" and not keep(key):
                continue
        kept.append(token)
    if not kept:
        return "" if parts.tokens else text
    parts.tokens = kept
    return serialize(parts)


def positive_tag_keys(positive: str) -> set[str]:
    keys: set[str] = set()

    def collect(key: str) -> bool:
        keys.add(key)
        return True

    _filter_tags(positive, collect)
    return keys


def filter_negative(negative: str, positive_keys: set[str]) -> str:
    if not negative or not positive_keys:
        return negative
    return _filter_tags(negative, lambda key: key not in positive_keys)
