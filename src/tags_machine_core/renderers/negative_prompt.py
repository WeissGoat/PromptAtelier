"""在各后端写入最终参数前，按完整标签消除正负提示词冲突。"""

from __future__ import annotations

import re
from collections.abc import Callable

from tags_machine_core.policies.config import PolicyTarget, PromptPolicyConfig
from tags_machine_core.policies.rendering.negative_suppression import NegativeSuppressionRule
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


def filter_negative(
    negative: str,
    positive_keys: set[str],
    *,
    on_remove: Callable[[str], None] | None = None,
) -> str:
    if not negative or not positive_keys:
        return negative

    def keep(key: str) -> bool:
        if key not in positive_keys:
            return True
        if on_remove is not None:
            on_remove(key)
        return False

    return _filter_tags(negative, keep)


class NegativePromptFilter:
    """每个请求共用一份规则和 trace，每段负面词单独判断正向条件。"""

    def __init__(self, policy: PromptPolicyConfig | None, target: PolicyTarget, artist_ref: str = ""):
        self.rules = NegativeSuppressionRule.active_rules(policy, target, artist_ref)
        self.trace: list[dict[str, str | int]] = []

    def _record(
        self, rule_id: str, action: str, key: str, scope: str, character_index: int | None = None
    ) -> None:
        entry: dict[str, str | int] = {
            "rule": f"{NegativeSuppressionRule.id}@{NegativeSuppressionRule.version}",
            "rule_id": rule_id, "action": action, "token": key, "scope": scope,
        }
        if character_index is not None:
            entry["character_index"] = character_index
        self.trace.append(entry)

    def artist_positive(
        self, user_prompts: list[str], **sources: list[str]
    ) -> dict[str, list[str]]:
        """仅从正文和角色判断条件，避免画风自己的 no text 触发 unless_any。"""
        rules = [rule for rule in self.rules if rule.remove_artist_positive]
        if not rules:
            return sources
        keys: set[str] = set()
        for prompt in user_prompts:
            keys.update(positive_tag_keys(prompt))
        removals: dict[str, str] = {}
        for rule in rules:
            if rule.matches(keys):
                for key in rule.remove_artist_positive:
                    removals.setdefault(key, rule.id)
        if not removals:
            return sources

        def keep(key: str, scope: str) -> bool:
            if key not in removals:
                return True
            self._record(removals[key], "remove", key, scope)
            return False

        return {
            scope: [_filter_tags(part, lambda key: keep(key, scope)) for part in parts]
            for scope, parts in sources.items()
        }

    def _add_defaults(self, negative: str, excluded: set[str]) -> str:
        defaults = [
            (key, rule.id) for rule in self.rules for key in rule.default_negative
            if key not in excluded
        ]
        if not defaults:
            return negative
        existing = positive_tag_keys(negative)
        for key, rule_id in defaults:
            if key in existing:
                continue
            existing.add(key)
            negative = ", ".join(filter(None, [negative.rstrip(" ,"), key.replace("_", " ")]))
            self._record(rule_id, "add", key, "base")
        return negative

    def apply(
        self, negative: str, positive_keys: set[str], *, character_index: int | None = None
    ) -> str:
        removals = NegativeSuppressionRule.apply(positive_keys, self.rules)
        excluded = positive_keys.union(removals) if removals else positive_keys
        if character_index is None and self.rules:
            negative = self._add_defaults(negative, excluded)
        if not removals:
            return filter_negative(negative, positive_keys)

        def trace_removal(key: str) -> None:
            if key not in removals:
                return
            scope = "base" if character_index is None else "character"
            self._record(removals[key], "remove", key, scope, character_index)

        return filter_negative(negative, excluded, on_remove=trace_removal)
