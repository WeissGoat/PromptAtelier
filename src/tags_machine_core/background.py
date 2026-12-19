"""Public paths identify collection entries. Only the backing files are shared."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PureWindowsPath

MANIFEST = "background_view_manifest.json"
SCHEMA = "background-view-manifest/v2"


def segment(value: str) -> str:
    if (not isinstance(value, str) or not value or value.startswith(".")
            or value.rstrip(" .") != value or re.search(r'[<>:/\\|?*"\x00-\x1f]', value)
            or PureWindowsPath(value).is_reserved() or len(value.encode()) > 255):
        raise ValueError(f"Invalid background path component: {value!r}")
    return value


def folder(value: str) -> str:
    if segment(value).casefold() in {"nodes", "collections", "tools", MANIFEST}:
        raise ValueError(f"Reserved background folder: {value}")
    return value


@dataclass(frozen=True)
class Catalog:
    items: dict[str, dict[str, str]]
    groups: frozenset[str]
    version: str


def parse(data: dict, version: str = "") -> Catalog:
    if data.get("schema") != SCHEMA or not isinstance(data.get("items"), list):
        raise ValueError("Invalid background manifest")
    items, sources, groups, names = {}, {}, {}, set()
    for item in data["items"]:
        ref, group = item["node_id"], item["collection"]
        if not re.fullmatch(r"bg_[0-9]{4,}", ref) or not re.fullmatch(r"bgset_[0-9]{3,}", group):
            raise ValueError(f"Invalid background ID: {ref}, {group}")
        dest, src = item["dest"], item["source"]
        parent, name = dest.split("/")
        prefix, node = src.split("/")
        folder(parent)
        segment(name)
        segment(node)
        if prefix != "nodes" or not node.startswith(ref + "__") or not node.split("__", 1)[1]:
            raise ValueError(f"Invalid background source: {src}")
        if sources.setdefault(ref, src) != src or groups.setdefault(group, parent) != parent:
            raise ValueError(f"Conflicting ID: {ref}, {group}")
        if dest.casefold() in names:
            raise ValueError(f"Duplicate background path: {dest}")
        items[dest] = item
        names.add(dest.casefold())
    if not items or len({g.casefold() for g in groups.values()}) != len(groups):
        raise ValueError("Empty library or duplicate group folder")
    return Catalog(items, frozenset(groups.values()), version)


@lru_cache(maxsize=16)
def _load(path: Path, signature: tuple[int, ...]) -> Catalog:
    return parse(json.loads(path.read_text("utf-8-sig")), str(signature))


def catalog(root: Path) -> Catalog | None:
    marker = root / MANIFEST
    try:
        info = marker.stat()
    except FileNotFoundError:
        if (root / "nodes").is_dir() and (root / "collections").is_dir():
            raise ValueError(f"Missing {marker}")
        return None
    return _load(marker, (info.st_mtime_ns, info.st_size, info.st_ino))


def locate(path: Path) -> tuple[Path, str, Catalog] | None:
    if "背景" not in path.parts:
        return None
    path = Path(os.path.abspath(path))
    root = Path(*path.parts[:path.parts.index("背景") + 1])
    data = catalog(root)
    return (root, path.relative_to(root).as_posix(), data) if data else None


def visible(path: Path) -> bool:
    found = locate(path)
    if not found:
        return True
    _, rel, data = found
    return rel in data.groups or rel in data.items


def check_source(root: Path, source: str) -> Path:
    src = root.resolve() / source
    tags = src / "tags.txt"
    if not tags.is_file() or tags.resolve() != tags:
        raise ValueError(f"Missing or redirected source: {source}")
    return src


def entry(path: Path) -> tuple[Path, dict, Catalog] | None:
    found = locate(path)
    if not found:
        return None
    root, rel, data = found
    item = data.items.get(rel)
    if not item:
        raise ValueError(f"Not a public background entry: {rel}")
    src = check_source(root, item["source"])
    if path.parent.resolve() != root.resolve() / path.parent.name or path.resolve() != src:
        raise ValueError(f"Background view out of sync: {rel}")
    return root, item, data


def public_path(path: Path) -> Path:
    return Path(os.path.abspath(path)) if entry(path) else path.resolve()


def unique_refs(refs: list[str]) -> list[str]:
    kept = {}
    for ref in refs:
        path = Path(ref)
        match = locate(path)
        if match and match[1] in match[2].items:
            root, rel, data = match
            kept.setdefault((root, data.items[rel]["node_id"]), ref)
        else:
            kept.setdefault(ref, ref)
    return list(kept.values())


def edit_info(path: Path) -> dict | None:
    match = entry(path)
    if not match:
        return None
    _, item, data = match
    ref = item["node_id"]
    return {
        "background_id": ref, "version": data.version, "dest": item["dest"],
        "affected": [dest for dest, row in data.items.items() if row["node_id"] == ref],
    }
