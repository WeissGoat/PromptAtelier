"""NovelAI 与批量生成错误的统一分类辅助函数。"""

from __future__ import annotations

import math
import re
from typing import Any

FATAL_HTTP_STATUS_CODES: frozenset[int] = frozenset({401, 402, 403})

_STATUS_CODE_RE = re.compile(
    r'(?:http\s+|status_code[=:\s]+|"statuscode"\s*:\s*|too many\s+)(\d{3})\b',
    re.IGNORECASE,
)
_BARE_HTTP_STATUS_PHRASES: dict[int, re.Pattern[str]] = {
    429: re.compile(r"(?:^|:\s*)429(?:\s+(?:too\s+many\s+requests|rate[\s_-]*limit)|\s*$)", re.IGNORECASE),
    500: re.compile(r"(?:^|:\s*)500(?:\s+(?:internal\s+server\s+error|server\s+error)|\s*$)", re.IGNORECASE),
    502: re.compile(r"(?:^|:\s*)502(?:\s+(?:bad\s+gateway|gateway)|\s*$)", re.IGNORECASE),
    503: re.compile(
        r"(?:^|:\s*)503(?:\s+(?:service\s+unavailable|temporarily\s+unavailable|overloaded|upstream|busy)|\s*$)",
        re.IGNORECASE,
    ),
    504: re.compile(r"(?:^|:\s*)504(?:\s+(?:gateway\s+time-?out|time-?out)|\s*$)", re.IGNORECASE),
}
_LOCAL_MISSING_RESOURCE_MARKERS = (
    "no node.yaml, meta.yaml, or tags.txt found",
    "no such file or directory",
)
_TIMEOUT_TEXT_RE = re.compile(r"\b(?:timeout|timed\s+out)\b", re.IGNORECASE)
_RETRY_AFTER_RE = re.compile(
    r"retry[-_\s]?after[:=\s]+(\d+(?:\.\d+)?)s?\b",
    re.IGNORECASE,
)


def _iter_error_chain(error: Exception | str | None):
    if error is None:
        return
    if isinstance(error, Exception):
        seen: set[int] = set()
        current: BaseException | None = error
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            yield current
            current = current.__cause__ or current.__context__
    else:
        yield str(error)


def extract_http_status_code(error: Exception | str | None) -> int | None:
    if error is None:
        return None
    for item in _iter_error_chain(error):
        if isinstance(item, BaseException):
            status_code = getattr(item, "status_code", None)
            if isinstance(status_code, int) and 100 <= status_code <= 599:
                return status_code
            response = getattr(item, "response", None)
            resp_status = getattr(response, "status_code", None)
            if isinstance(resp_status, int) and 100 <= resp_status <= 599:
                return resp_status
            if type(item).__name__ == "RateLimitError":
                return 429

        text = str(item)
        match = _STATUS_CODE_RE.search(text)
        if match:
            code = int(match.group(1))
            if 100 <= code <= 599:
                return code
        if "rate limited" in text.lower():
            return 429
    return None


def extract_retry_after_seconds(error: Exception | str | None) -> float | None:
    if error is None:
        return None
    for item in _iter_error_chain(error):
        if isinstance(item, BaseException):
            retry_after: Any = getattr(item, "retry_after", None)
            if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool):
                val = float(retry_after)
                if math.isfinite(val) and val > 0:
                    return val
        text = str(item)
        match = _RETRY_AFTER_RE.search(text)
        if match:
            val = float(match.group(1))
            if math.isfinite(val) and val > 0:
                return val
    return None


def is_rate_limit_error(error: Exception | str | None) -> bool:
    return extract_http_status_code(error) == 429


def fatal_generation_error_reason(error: Exception | str | None) -> str | None:
    if error is None:
        return None
    status_code = extract_http_status_code(error)
    if status_code == 401:
        return "HTTP 401 (NovelAI token invalid or expired)"
    if status_code == 402:
        return "HTTP 402 (NovelAI payment required / insufficient Anlas or unsupported tier)"
    if status_code == 403:
        return "HTTP 403 (NovelAI forbidden / risk control)"

    for item in _iter_error_chain(error):
        if "missing novelai token" in str(item).lower():
            return "Missing NovelAI token"
    return None


def is_fatal_generation_error(error: Exception | str | None) -> bool:
    return fatal_generation_error_reason(error) is not None


def transport_retries_exhausted(error: Exception | str | None) -> bool:
    if error is None:
        return False
    for item in _iter_error_chain(error):
        text = str(item)
        if "max retries exceeded" in text.lower():
            return True
        if "retry_records=" in text and text.count("RetryRecord(") >= 2:
            return True
    return False


def _is_local_missing_resource_error(error: Exception | str | None) -> bool:
    if error is None:
        return False
    for item in _iter_error_chain(error):
        if isinstance(item, (FileNotFoundError, IsADirectoryError, NotADirectoryError)):
            return True
        low = str(item).lower()
        if any(marker in low for marker in _LOCAL_MISSING_RESOURCE_MARKERS):
            return True
    return False


def _matches_http_code_rule(error: Exception | str, target_code: int) -> bool:
    status_code = extract_http_status_code(error)
    if status_code is not None:
        return status_code == target_code

    phrase_re = _BARE_HTTP_STATUS_PHRASES.get(target_code)
    exact_re = re.compile(rf"(?:^|:\s*){target_code}\s*$")
    for item in _iter_error_chain(error):
        text = str(item).strip()
        if phrase_re is not None and phrase_re.search(text):
            return True
        if exact_re.search(text):
            return True
    return False


def _matches_timeout_rule(error: Exception | str) -> bool:
    for item in _iter_error_chain(error):
        if isinstance(item, TimeoutError):
            return True
        if isinstance(item, BaseException) and "timeout" in type(item).__name__.lower():
            return True
        if _TIMEOUT_TEXT_RE.search(str(item)):
            return True
    return False


def matches_retry_rule(error: Exception | str | None, retry_on: list[str]) -> bool:
    """严格判断异常/错误文本是否命中 retry_on，避免把文件路径或作品 ID 里的数字误判成 HTTP 状态码。"""
    if error is None or not retry_on:
        return False
    if _is_local_missing_resource_error(error):
        return False

    combined_lower = " | ".join(
        f"{type(item).__name__}: {item}" if isinstance(item, BaseException) else str(item)
        for item in _iter_error_chain(error)
    ).lower()

    for raw_rule in retry_on:
        rule = str(raw_rule or "").strip().lower()
        if not rule:
            continue
        if rule.isdigit() and len(rule) == 3:
            if _matches_http_code_rule(error, int(rule)):
                return True
        elif rule == "timeout":
            if _matches_timeout_rule(error):
                return True
        elif rule in combined_lower:
            return True
    return False
