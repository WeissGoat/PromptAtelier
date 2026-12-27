"""Resolve an action ID for an explicitly registered directory link."""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

CATEGORIES = "legacy_category_view_manifest.json"
COLLECTIONS = "legacy_manifest.json"


@lru_cache(maxsize=4)
def _registered(root: Path, versions: tuple) -> dict[str, tuple[str, str]]:
    categories = json.loads((root / CATEGORIES).read_bytes())
    groups = json.loads((root / COLLECTIONS).read_bytes())
    if (categories["source_root"] != "legacy" or
            categories["source_commit"] != groups["source"]["commit"]):
        return {}
    result = {}
    ids = {}
    for item in categories["items"]:
        owner, source = item["source"].replace("\\", "/").split("/")
        if owner != "legacy" or source in ("", ".", "..", "_views") or ":" in source:
            raise ValueError("Invalid legacy source")
        ids[source] = item["source_id"]
        result["legacy/" + source] = source, item["source_id"]
        result[item["dest"]] = source, item["source_id"]
    for group in groups["groups"]:
        for entry in group["members"]:
            source = entry["source"]
            if source in ids:
                result[group["name"] + "/" + entry["name"]] = source, ids[source]
    return result


def matches_legacy_id(node_dir: Path, value: str) -> bool:
    """Preserve mismatch warnings for real folders, changed IDs and misdirected links."""
    if node_dir.parent.name != "legacy" and not node_dir.parent.name.startswith(("st_", "story", "pn_legacy_")):
        return False
    root = node_dir.parent.parent
    try:
        versions = tuple((s.st_mtime_ns, s.st_size, s.st_ino)
                         for s in ((root / CATEGORIES).stat(), (root / COLLECTIONS).stat()))
        info = _registered(root, versions).get(node_dir.relative_to(root).as_posix())
        if not info or value != info[1]:
            return False
        mount = (root / "legacy").resolve(strict=True)
        target = mount / info[0]
        return target.parent == mount and os.path.samefile(node_dir, target)
    except (OSError, KeyError, ValueError, TypeError, AttributeError, RuntimeError):
        return False
