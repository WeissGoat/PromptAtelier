"""CLI action pages: measure the actual wire format and remember only delivered refs."""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile
from typing import Any

import yaml

from tags_machine_core.file_lock import file_lock

from .config import KnowledgeBaseConfig

DEFAULT_MAX_CHARS = 8000


@contextmanager
def search_session(config: KnowledgeBaseConfig, name: str | None) -> Iterator[set[str] | None]:
    """Serialize searches in one session through filtering, output and atomic save."""
    if name is None:
        yield None
        return
    if (not re.fullmatch(r"[\w-][\w.-]*", name) or PureWindowsPath(name).is_reserved()
            or len(name.encode()) > 240):
        raise ValueError("--session 请输入有效的会话名，可用字母、数字、中文、下划线、点和短横线")
    path = config.catalog_dir.parent / "kb_search_sessions" / f"{name}.json"
    with file_lock(path.with_suffix(".lock"), timeout=30):
        known: list[str] = []
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("action_root") != str(config.action_root):
                raise ValueError(f"会话文件无效或属于其他动作库，请使用新的 --session 名称：{name}")
            known = data.get("seen_refs")
            if not isinstance(known, list) or not all(isinstance(ref, str) for ref in known):
                raise ValueError(f"会话文件的 seen_refs 无效：{name}")
        seen = set(known)
        yield seen
        if seen == set(known):
            return
        data = {"action_root": str(config.action_root), "seen_refs": sorted(seen)}
        tmp = NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")
        temp_path = Path(tmp.name)
        try:
            with tmp:
                json.dump(data, tmp, ensure_ascii=False)
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)


def serialize(payload: dict[str, Any], output_format: str, *, compact: bool) -> str:
    if output_format == "yaml":
        return yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
    if compact:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _measured_text(page: dict[str, Any], output_format: str) -> str:
    # output_chars includes its own digits, the page metadata and the final newline.
    page["output_chars"] = 0
    while True:
        text = serialize(page, output_format, compact=True)
        if len(text) == page["output_chars"]:
            return text
        page["output_chars"] = len(text)


def render_action_page(
    payload: dict[str, Any], output_format: str, *, max_chars: int | None,
    session: str | None, seen: set[str] | None,
) -> tuple[str, set[str]]:
    """Fit a prefix of complete representatives, including all of their variants."""
    key = "items" if "items" in payload else "results"
    rows = payload[key]

    def render(count: int, *, over_budget: bool = False) -> tuple[str, set[str]]:
        selected = rows[:count]
        end = payload["offset"] + count
        more = end < payload["representative_count"]
        reason = "max_chars" if count < len(rows) else "limit"
        page = {**payload, key: selected, "returned_count": count, "max_chars": max_chars}
        page["folded"] = sum(len(row.get("variants", ())) for row in selected)
        returned: set[str] = set()
        if seen is not None:
            for row in selected:
                # An empty collection position must not stall a session at offset zero.
                returned.add(row.get("ref") or row.get("action_ref") or row["member_ref"])
                returned.update(v["ref"] for v in row.get("variants", ()))
            page.update(session=session, session_seen_count=len(seen) + len(returned))
            # Repeated occurrences of a ref disappear together on the next request.
            if not more and payload["offset"]:
                # An explicit jump may have skipped unseen rows at the front.
                reason = "offset"
            more = len(returned) < payload["remaining_distinct"]
        page["truncated"] = more
        page["next_offset"] = (0 if seen is not None else end) if more else None
        page["truncated_by"] = reason if more else None
        if over_budget:
            page["over_budget"] = True
        return _measured_text(page, output_format), returned

    if max_chars is None:
        return render(len(rows))
    # Avoid serializing the entire catalog just to fit a small --all --max-chars page.
    page = None
    low, high = 0, min(10, len(rows))
    while True:
        candidate = render(high)
        if len(candidate[0]) > max_chars:
            break
        if high == len(rows):
            return candidate
        low, page = high, candidate
        high = min(2 * high, len(rows))
    while low + 1 < high:
        middle = (low + high) // 2
        candidate = render(middle)
        if len(candidate[0]) <= max_chars:
            low, page = middle, candidate
        else:
            high = middle
    if page is None:
        # One oversized item (or the empty page metadata) must remain readable.
        return render(min(1, len(rows)), over_budget=True)
    return page
