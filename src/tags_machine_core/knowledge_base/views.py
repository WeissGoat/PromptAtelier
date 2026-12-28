"""Only original directories supply actions. View definitions supply paths and ordered edges."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from .catalog import CatalogDatabase, CatalogStore
from .config import KnowledgeBaseConfig
from .models import ActionCatalogItem

CATEGORY_MANIFESTS = {"new": "category_view_manifest.json", "legacy": "legacy_category_view_manifest.json"}
GROUP_MANIFEST = "legacy_manifest.json"


def _parts(path: str, width: int) -> list[str]:
    parts = path.replace("\\", "/").split("/")
    if len(parts) != width or any(p in {"", ".", ".."} or ":" in p for p in parts):
        raise ValueError(f"无效动作视图路径 {path!r}")
    return parts


def read_views(
    root: Path, realpath_to_ref: dict[str, str], items: dict[str, ActionCatalogItem],
) -> tuple[dict[str, dict[str, str | None]], set[str]]:
    """Read generated relations even if local junctions have not been installed."""
    views: dict[str, dict[str, str | None]] = defaultdict(dict)
    declared: set[str] = set()
    source_version = None

    def add(dest: str, source: str, owner: str) -> None:
        folder, name = _parts(dest, 2)
        src, node = _parts(source, 2)
        if src != owner or not folder.startswith(("pn_", "stn_", "st_", "story")):
            raise ValueError(f"动作视图来源不匹配 {source} -> {dest}")
        ref = f"{src}/{node}"
        if name in views[folder] and views[folder][name] != ref:
            raise ValueError(f"动作视图路径冲突 {dest}")
        views[folder][name] = ref

    for owner, filename in CATEGORY_MANIFESTS.items():
        path = root / filename
        if not path.is_file():
            continue
        doc = json.loads(path.read_bytes())
        if doc.get("source_root", owner) != owner:
            raise ValueError(f"{filename} 的来源必须是 {owner}")
        if owner == "legacy":
            source_version = doc.get("source_commit")
        for row in doc["items"]:
            add(row["dest"], row["source"], owner)
        declared.add(owner)

    groups_path = root / GROUP_MANIFEST
    if groups_path.is_file():
        doc = json.loads(groups_path.read_bytes())
        version = doc.get("source", {}).get("commit")
        if version and source_version and version != source_version:
            raise ValueError("legacy 的分类和动作组清单版本不一致，请先同步视图清单")
        for group in doc["groups"]:
            folder = group["name"]
            if not folder.startswith(("st_", "story")):
                raise ValueError(f"无效旧动作组 {folder}")
            for member in group["members"]:
                add(folder + "/" + member["name"], "legacy/" + member["source"], "legacy")
        declared.add("groups")

    # Without manifests, link targets can still supply relations, never new actions.
    if len(declared) < 3:
        for folder in root.iterdir():
            name = folder.name
            if name.startswith(("st_", "story")):
                owner = "groups"
            elif name.startswith("pn_legacy_"):
                owner = "legacy"
            elif name.startswith(("pn_", "stn_")):
                owner = "new"
            else:
                continue
            if owner in declared or not folder.is_dir():
                continue
            for path in folder.iterdir():
                if path.is_dir():
                    views[name][path.name] = realpath_to_ref.get(os.path.normcase(os.path.realpath(path)))

    groups = {}
    claimed: set[str] = set()
    for folder, entries in sorted(views.items()):
        for name, ref in entries.items():
            path = f"{folder}/{name}"
            claimed.add(path)
            if ref in items:
                item = items[ref]
                item.path_aliases.append(path)
                if folder.startswith("pn_") and folder not in item.categories:
                    item.categories.append(folder)
        if not folder.startswith("pn_"):
            groups[folder] = entries
    return groups, claimed


def retain_aliases(config: KnowledgeBaseConfig, items: dict[str, ActionCatalogItem], claimed: set[str]) -> None:
    """Retain former view paths, not obsolete memberships. Current mappings take priority."""
    if not (config.catalog_dir / "current.json").is_file():
        return
    previous = CatalogStore.from_config(config).open_current()
    if (
        not isinstance(previous, CatalogDatabase)
        or os.path.normcase(os.path.normpath(previous.manifest.action_root))
        != os.path.normcase(os.path.normpath(str(config.action_root)))
    ):
        return
    with closing(previous.connect()) as conn:
        if not previous.manifest.relation_version:
            return
        paths = conn.execute("SELECT alias_ref, action_ref FROM action_aliases")
        for path, ref in paths:
            if ref in items and path not in claimed:
                items[ref].path_aliases.append(path)
