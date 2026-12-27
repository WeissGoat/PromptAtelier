"""Group ranked action references and retain enough information to inspect every variant."""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from tags_machine_core.nodes.tags_text import prompt_tags

from .models import ActionCatalogItem

TagSet = set[str]
DEFAULT_FOLD_THRESHOLD = 0.80


def jaccard(first: TagSet, second: TagSet) -> float:
    common = len(first & second)
    return common / (len(first) + len(second) - common) if common else 0.0


@dataclass
class Group:
    index: int
    variants: list[tuple[int, float]] = field(default_factory=list)


def group_ranked(
    refs: list[str | None], tags: dict[str, TagSet], threshold: float, *,
    indices: Iterable[int] | None = None,
) -> list[Group]:
    """Attach to the closest earlier representative. A tie favors the higher rank.

    For Jaccard >= t, the common tags must cover at least ceil(t * n) tags
    of each n-tag set. In a shared sort order the first common tag must be in
    both prefixes of length n - ceil(t * n) + 1. Indexing just those prefixes
    (rare tags first) avoids a quadratic scan on broad queries at normal cutoffs.
    """
    frequency = Counter(tag for values in tags.values() for tag in values)
    order = {tag: index for index, tag in enumerate(sorted(frequency, key=lambda t: (frequency[t], t)))}
    buckets: dict[str, list[int]] = defaultdict(list)
    groups: list[Group] = []
    if indices is None:
        indices = range(len(refs))
    for index in indices:
        ref = refs[index]
        current = tags.get(ref) if ref else None
        if not current:
            # Unindexed positions and empty prompts are not interchangeable.
            groups.append(Group(index))
            continue
        n = len(current)
        minimum = math.ceil(n * threshold - 1e-10)
        prefix = sorted(current, key=order.__getitem__)[:n - minimum + 1]
        best, score = None, 0.0
        candidates = {g for tag in prefix for g in buckets.get(tag, ())}
        for g in sorted(candidates):
            other = tags[refs[groups[g].index]]
            if not minimum <= len(other) <= n / threshold + 1e-10:
                continue
            similarity = jaccard(current, other)
            if similarity >= threshold and similarity > score:
                best, score = g, similarity
                if score == 1:
                    break
        if best is not None:
            groups[best].variants.append((index, score))
        else:
            for tag in prefix:
                buckets[tag].append(len(groups))
            groups.append(Group(index))
    return groups


def prioritize_groups(groups: list[Group], keys: list[str], maximum: int) -> list[Group]:
    """Stable soft cap on representatives. A folded variant never consumes a slot."""
    counts: Counter[str] = Counter()
    primary, overflow = [], []
    for group in groups:
        key = keys[group.index]
        counts[key] += 1
        if counts[key] <= maximum:
            primary.append(group)
        else:
            overflow.append(group)
    return primary + overflow


def _term_diff(original: str, variant: str) -> dict:
    """Compare unnormalized positive terms so weights and reordering stay visible."""
    if original == variant:
        return {}

    first, second = prompt_tags(original.splitlines()), prompt_tags(variant.splitlines())
    left, right = Counter(first), Counter(second)
    result = {}
    if added := right - left:
        result["added"] = list(added.elements())
    if removed := left - right:
        result["removed"] = list(removed.elements())
    if left == right and first != second:
        result["order_changed"] = True
    return result


def positive_text(item: ActionCatalogItem) -> str:
    return item.action.positive_text or ", ".join(item.action.positive_terms)


@dataclass
class ActionPage:
    """Page by representative, retaining the original occurrence of each member."""
    refs: list[str | None]
    groups: list[Group]
    items: dict[str, ActionCatalogItem]
    group_count: int
    offset: int
    threshold: float | None
    excluded_manual: int
    excluded_seen: int
    distinct_count: int | None

    @property
    def metadata(self) -> dict:
        remaining = len(self.refs) - self.excluded_manual - self.excluded_seen
        end = self.offset + len(self.groups)
        more = end < self.group_count
        return {
            "excluded_manual": self.excluded_manual,
            "excluded_seen": self.excluded_seen,
            "remaining": remaining,
            **({"remaining_distinct": self.distinct_count} if self.distinct_count is not None else {}),
            "offset": self.offset,
            "returned_count": len(self.groups),
            "representative_count": self.group_count,
            "folded": sum(len(group.variants) for group in self.groups),
            "folded_total": remaining - self.group_count,
            "truncated": more,
            "next_offset": end if more else None,
            **({"fold_threshold": self.threshold} if self.threshold is not None else {}),
        }

    def fields(self, group: Group) -> dict:
        ref = self.refs[group.index]
        if ref is None or not group.variants:
            return {}
        base = positive_text(self.items[ref])
        variants = []
        for index, similarity in group.variants:
            key = self.refs[index]
            assert key is not None
            variants.append({
                "ref": key,
                "similarity": round(similarity, 4),
                "diff": _term_diff(base, positive_text(self.items[key])),
            })
        return {"variants": variants}
