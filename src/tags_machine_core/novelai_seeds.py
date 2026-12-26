"""Seed handling for NovelAI image requests, including seeds recovered from PNGs."""

from __future__ import annotations

from typing import Any

# https://image.novelai.net/docs#schema-image.RequestParameters
# Both seed fields are uint64. Keep random draws in the web client's usual range.
NOVELAI_SEED_MAX = 2**64 - 1
RANDOM_SEED_MAX = 2**32 - 1


def novelai_seed(value: Any, name: str = "seed") -> int:
    """Parse a decimal seed without routing large integers through a float."""
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if isinstance(value, float) and value.is_integer() and abs(value) < 2**53:
        value = int(value)
    if type(value) is not int or not 0 <= value <= NOVELAI_SEED_MAX:
        raise ValueError(
            f"NovelAI parameter {name} must be between 0 and {NOVELAI_SEED_MAX}, got {value!r}"
        )
    return value


def params_with_seed(params: dict[str, Any], seed: int) -> dict[str, Any]:
    """Advance a mirrored noise seed with the main seed, keeping independent overrides."""
    updated = {**params, "seed": novelai_seed(seed)}
    if params.get("extra_noise_seed") is not None:
        noise = novelai_seed(params["extra_noise_seed"], "extra_noise_seed")
        previous = params.get("seed")
        if isinstance(previous, str) and previous.isdecimal():
            previous = int(previous)
        updated["extra_noise_seed"] = updated["seed"] if noise == previous else noise
    return updated
