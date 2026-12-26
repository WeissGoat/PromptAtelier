"""Tag splitting and comparison shared by Compare Studio recipes."""
import re


def tokenize_prompt(prompt: str | None) -> list[str]:
    if not prompt:
        return []
    return [item.strip() for item in re.split(r"[,，\n]", prompt) if item.strip()]


def normalize_tag(tag: str) -> str:
    return re.sub(r"[\s_]+", " ", tag.strip().lower())
