"""Read character collection aliases without resolving them into anonymous sources."""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

from .role_paths import role_dir_names

MANIFEST = "character_view_manifest.json"
ROOT_NAMES = {name.casefold() for name in role_dir_names("character")}


def is_storage(path: Path) -> bool:
    """Only hide storage in managed character libraries. Ordinary 'nodes' groups remain valid."""
    return (
        path.name.casefold() in {"nodes", "collections"}
        and path.parent.name.casefold() in ROOT_NAMES
        and ((path.parent / MANIFEST).is_file() or (path.parent / ".character-links.json").is_file())
    )


@lru_cache(maxsize=8)
def _index(path: Path, stamp: tuple[int, ...]) -> dict[str, dict]:
    doc = json.loads(path.read_bytes())
    if doc.get("schema") != "character-views/v1":
        raise ValueError(f"Unsupported character view manifest: {path}")
    items = {}
    for row in doc["items"]:
        name = row["source"]
        parts = row["dest"].split("/")
        if any(not part or part in {".", ".."} or any(c in part for c in "/\\:") for part in (name, *parts)):
            raise ValueError("Invalid character view component")
        key = os.path.normcase(row["dest"])
        if key in items:
            raise ValueError("Duplicate character view")
        items[key] = row
    return items


def entry(path: Path) -> dict | None:
    """Resolve a logical collection member only when the mounted source matches its manifest."""
    logical = Path(os.path.abspath(path))
    for root in logical.parents:
        if root.name.casefold() not in ROOT_NAMES:
            continue
        manifest = root / MANIFEST
        try:
            info = manifest.stat()
        except FileNotFoundError:
            continue
        rel = logical.relative_to(root)
        if rel.parts[0].casefold() in {"nodes", "collections", "tools"}:
            return None
        key = os.path.normcase(str(rel))
        stamp = (info.st_ino, info.st_mtime_ns, info.st_size)
        item = _index(manifest, stamp).get(key)
        if item is None:
            return None
        source = root / "nodes" / item["source"]
        if (source.resolve(strict=True) != source or logical.resolve(strict=True) != source
                or logical.parent.resolve(strict=True) != logical.parent):
            raise ValueError(f"Incorrect character link: {rel}")
        return item
    return None


def apply_entry(data: dict, node_dir: Path) -> None:
    item = entry(node_dir)
    if not item:
        return
    data["id"] = item["dest"].rsplit("/", 1)[-1]
    if order := item.get("tag_order"):
        tags = data.get("tags", {})
        data["tags"] = {k: tags[k] for k in dict.fromkeys([*order, *tags]) if k in tags}
