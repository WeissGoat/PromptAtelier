"""Resolve material groups and build per-recipe test snapshots."""

from __future__ import annotations

import re
from collections import defaultdict
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from tags_machine_core.novelai_seeds import params_with_seed

from .recipe import RecipeMaterial


def item_requests(item: dict) -> list[dict]:
    """Expand a saved test item identically for pricing, reuse and execution."""
    request = item["request"]
    if not item.get("seeds") and not item.get("sizes"):
        return [request]
    seeds = item.get("seeds") or [request["seed"]]
    sizes = item.get("sizes") or [request["size"]] * len(seeds)
    return [
        {
            **request,
            "seed": seed,
            "size": size,
            "params": {**params_with_seed(request["params"], seed), **size},
        }
        for seed, size in zip(seeds, sizes, strict=True)
    ]


class MaterialSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    character_group: str | None = None
    action_group: str | None = None
    character_count: int | None = Field(default=None, ge=0, strict=True)
    action_count: int | None = Field(default=None, ge=0, strict=True)


def library_groups(index, role):
    # Include aliases: the canonical node can live outside the selected folder.
    groups = defaultdict(dict)
    for entry in index.entries(role):
        for relative in [entry.relative, *entry.copies]:
            path = relative.split("/")
            for depth in range(len(path)):
                group = "/".join(path[:depth]) or "."
                groups[group].setdefault(entry.path, (relative, entry))
    return groups


def select_cards(index, shelf, selection):
    cards = []
    for role in ("character", "action"):
        group = getattr(selection, role + "_group")
        count = getattr(selection, role + "_count")
        existing = {card.ref: card for card in shelf.materials if card.role == role}
        if group is None:
            candidates = list(existing.values())
        else:
            groups = library_groups(index, role)
            if group not in groups:
                raise ValueError(f"素材组不存在 ({role})：{group}")

            def member_order(pair):
                return [
                    int(x) if i % 2 else x.casefold()
                    for i, x in enumerate(re.split(r"(\d+)", pair[0]))
                ]

            members = sorted(groups[group].values(), key=member_order)
            candidates = [
                existing.get(str(e.path)) or RecipeMaterial(role=role, ref=str(e.path), name=e.name)
                for _, e in members
            ]
        if count is not None and count > len(candidates):
            raise ValueError(f"{role} 要取 {count} 个，当前来源只有 {len(candidates)} 个")
        cards.extend(candidates[:count])
    return cards


def sample_pairs(cards: list[dict], limit: int) -> list[list[dict]]:
    """Match the Web matrix sample order, starting with different rows and columns."""
    characters = [card for card in cards if card["role"] == "character"] or [None]
    actions = [card for card in cards if card["role"] == "action"] or [None]
    rows, cols = len(characters), len(actions)
    pairs = []
    for i in range(min(limit, rows * cols)):
        shift, diagonal = divmod(i, max(rows, cols))
        row = (diagonal + (shift if rows < cols else 0)) % rows
        col = (diagonal + (shift if rows >= cols else 0)) % cols
        pairs.append([card for card in (characters[row], actions[col]) if card is not None])
    return pairs


def material_target(recipe: dict, role: str) -> int | None:
    def marked(tokens):
        return any(origin.startswith(role + ":") for token in tokens for origin in token["origins"])

    character = recipe["character"]
    captions = character["captions"] if character["enabled"] else []
    for index, caption in enumerate(captions):
        if marked(caption["tokens"]):
            return index
    if role == "character" and captions and not marked(recipe["subject"]):
        return 0
    return None  # subject


def material_variant(recipe: dict, cards: list[dict], tag_map: dict) -> dict:
    captions = [
        {**caption, "tokens": [], "negative": []} for caption in recipe["character"]["captions"]
    ]
    snapshot = {
        **recipe,
        "subject": [],
        "character": {**recipe["character"], "captions": captions},
        "materials": cards,
    }
    for card in cards:
        role, ref = card["role"], card["ref"]
        target = material_target(recipe, role)
        tags = tag_map[(role, ref)]
        if role == "character" and target is not None:
            gender_tags = {"girl", "boy", "1girl", "1boy", "woman", "man", "other"}
            if not any(tag.lower() in gender_tags for tag in tags):
                tags = ["girl", *tags]
        tokens = snapshot["subject"] if target is None else captions[target]["tokens"]
        tokens.append(
            {
                "id": uuid4().hex[:12],
                "text": ", ".join(tags),
                "sep": "",
                "origins": [f"{role}:{ref}"],
            }
        )
    return {
        "recipe_id": recipe["id"],
        "label": " × ".join(card["name"] for card in cards),
        "recipe": snapshot,
    }
