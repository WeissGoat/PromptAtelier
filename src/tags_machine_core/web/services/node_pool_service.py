from __future__ import annotations

from tags_machine_core import background

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Lock, RLock
from typing import Any

from tags_machine_core.node_pools import (
    NodePoolResolver,
    NodePoolScanResult,
    NodePoolSpec,
    ProjectCollectionLoader,
)
from tags_machine_core.nodes.action_legacy import is_internal_source
from tags_machine_core.nodes.role_paths import primary_role_root

from .node_previews import IMAGE_SUFFIXES
from .node_workspace import NodeWorkspace


VALID_ROLES = {"artist", "character", "action", "background", "clothing"}


@dataclass
class _CacheEntry:
    created_at: float
    result: NodePoolScanResult


class NodePoolService:
    def __init__(
        self,
        *,
        workspace: NodeWorkspace,
        project_requires: list[str],
        base_dir: str | Path,
        cache_ttl_seconds: float = 300.0,
    ):
        self.workspace = workspace
        self.project_loader = ProjectCollectionLoader(project_requires, base_dir=base_dir)
        self.cache_ttl_seconds = cache_ttl_seconds
        self._cache: dict[str, _CacheEntry] = {}
        self._lock = RLock()
        self._catalogs: dict[str, tuple[float, dict[str, Any]]] = {}
        self._pool_versions: dict[str, int] = {}
        self._background_catalog_version: str | None = None
        self._action_preview_version: tuple[int, ...] | None = None
        self._catalog_locks = {role: Lock() for role in VALID_ROLES}

    def invalidate(self, role: str) -> None:
        """刷新期间已开始的扫描仍可以完成，但不能填回新版本的缓存。"""
        self._validate_role(role)
        with self._catalog_locks[role]:
            self._catalogs.pop(role, None)
            self._pool_versions[role] = self._pool_versions.get(role, 0) + 1

    def collections(self, role: str) -> list[dict[str, Any]]:
        self._validate_role(role)
        values = self.project_loader.load().get(f"{role}s", {})
        return [
            {"name": name, "item_count": len(items) if isinstance(items, list) else 0}
            for name, items in sorted(values.items())
        ]

    def catalog(self, role: str, *, refresh: bool = False) -> dict[str, Any]:
        self._validate_role(role)
        with self._catalog_locks[role]:
            cached = self._catalogs.get(role)
            if role == "background":
                manifest = background.catalog(self.workspace.design_root / "背景")
                version = manifest.version if manifest else None
                if version != self._background_catalog_version:
                    self._catalogs.pop(role, None)
                    cached = None
                    self._background_catalog_version = version
            elif role == "action":
                root = primary_role_root(self.workspace.design_root, role)
                preview_version = self.workspace.previews.legacy_version(root)
                if preview_version != self._action_preview_version:
                    self._catalogs.pop(role, None)
                    cached = None
                    self._action_preview_version = preview_version
            if not refresh and cached and time.monotonic() - cached[0] < self.cache_ttl_seconds:
                return cached[1]
            result = self._read_catalog(role)
            self._catalogs[role] = time.monotonic(), result
            return result

    def _read_catalog(self, role: str) -> dict[str, Any]:
        """一次读取每个目录的文件名，供选组、选单个节点共用。保留同一节点在不同组里的路径。"""
        root = primary_role_root(self.workspace.design_root, role)
        if not root.is_dir():
            raise FileNotFoundError(f"{role} node root not found: {root}")
        nodes = []
        # 使用逻辑路径构造 ref。只检查当前分支的祖先，避免联接成环或丢掉别组的同名链接。
        stack: list[tuple[Path, frozenset[tuple[int, int]]]] = [(root, frozenset())]
        while stack:
            current, ancestors = stack.pop()
            try:
                with os.scandir(current) as entries:
                    files = set()
                    children = []
                    for entry in entries:
                        if entry.is_dir():
                            child = Path(entry.path)
                            if entry.name != ".git" and not is_internal_source(child) and background.visible(child):
                                children.append(child)
                        elif entry.is_file():
                            files.add(os.path.normcase(entry.name))
                if files.intersection({"meta.yaml", "node.yaml", "tags.txt"}):
                    nodes.append({
                        "relative": current.relative_to(root).as_posix(),
                        "ref": str(current),
                        "has_preview": any(os.path.splitext(name)[1].lower() in IMAGE_SUFFIXES for name in files)
                        or (role == "action" and self.workspace.previews.source_preview_for(current) is not None),
                    })
                if children:
                    info = current.stat()
                    identity = (info.st_dev, info.st_ino)
                    if identity not in ancestors:
                        branch = ancestors | {identity}
                        stack.extend((child, branch) for child in children)
            except OSError:
                if current == root:
                    raise
                # 损坏的链接、无权限的目录不影响其它节点。
                continue
        return {"schema": "tags-machine-core.web.node-pool-catalog/v1", "role": role, "nodes": nodes}

    def scan(
        self,
        *,
        role: str,
        spec: NodePoolSpec,
        query: str | None = None,
        offset: int = 0,
        limit: int = 20,
        refresh: bool = False,
    ) -> dict[str, Any]:
        self._validate_role(role)
        offset = max(0, offset)
        limit = max(1, min(limit, 200))
        cache_key = self._cache_key(role, spec)
        result = None if refresh else self._cached(cache_key)
        if result is None:
            result = self._resolver().scan(role, spec)
            with self._lock:
                self._cache[cache_key] = _CacheEntry(created_at=time.time(), result=result)
        needle = (query or "").strip().lower()
        # position 是候选在整个池里的次序（顺序模式的第几个），搜索过滤后也不变。
        filtered = [
            (position, item)
            for position, item in enumerate(result.candidates)
            if not needle or needle in f"{item.name} {item.ref} {item.relative or ''}".lower()
        ]
        page = filtered[offset : offset + limit]
        return {
            "schema": "tags-machine-core.web.node-pool-scan/v1",
            "scan_id": cache_key[:16],
            "role": role,
            "total": len(filtered),
            "source_total": result.stats.total,
            "items": [
                {
                    **item.model_dump(mode="json"),
                    "position": position,
                    "has_preview": self._has_preview(item.ref),
                }
                for position, item in page
            ],
            "offset": offset,
            "limit": limit,
            "has_more": offset + len(page) < len(filtered),
            "next_offset": offset + len(page) if offset + len(page) < len(filtered) else None,
            "stats": result.stats.model_dump(mode="json"),
            "facets": result.facets,
            "warnings": result.warnings,
        }

    def sample(self, *, role: str, spec: NodePoolSpec, count: int) -> dict[str, Any]:
        self._validate_role(role)
        result = self._resolver().sample(role, spec, count)
        return {
            "schema": "tags-machine-core.web.node-pool-sample/v1",
            "role": role,
            "items": [item.model_dump(mode="json") for item in result.items],
            "stats": result.stats.model_dump(mode="json"),
        }

    def list_all(self, *, role: str, spec: NodePoolSpec, refresh: bool = False) -> dict[str, Any]:
        """Return the complete ordered candidate list for sequential draw mode."""
        self._validate_role(role)
        cache_key = self._cache_key(role, spec)
        result = None if refresh else self._cached(cache_key)
        if result is None:
            result = self._resolver().scan(role, spec)
            with self._lock:
                self._cache[cache_key] = _CacheEntry(created_at=time.time(), result=result)
        return {
            "schema": "tags-machine-core.web.node-pool-list-all/v1",
            "role": role,
            "total": result.stats.total,
            "items": [item.model_dump(mode="json") for item in result.candidates],
            "stats": result.stats.model_dump(mode="json"),
            "facets": result.facets,
            "warnings": result.warnings,
        }

    def _has_preview(self, ref: str) -> bool:
        try:
            return self.workspace.preview_image(ref) is not None
        except ValueError:
            return False

    def _resolver(self) -> NodePoolResolver:
        return NodePoolResolver(
            design_root=self.workspace.design_root,
            collections=self.project_loader.load(),
            node_loader=lambda role, ref: {
                "node": self.workspace.read_runtime_node(ref, role=role).model_dump(mode="json")
            },
        )

    def _cached(self, key: str) -> NodePoolScanResult | None:
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            if time.time() - entry.created_at > self.cache_ttl_seconds:
                self._cache.pop(key, None)
                return None
            return entry.result

    def _cache_key(self, role: str, spec: NodePoolSpec) -> str:
        version = self._pool_versions.get(role)
        if role == "background":
            data = background.catalog(self.workspace.design_root / "背景")
            version = data.version if data else None
        payload = json.dumps(
            {"role": role, "spec": spec.model_dump(mode="json"), "views": version},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _validate_role(role: str) -> None:
        if role not in VALID_ROLES:
            raise ValueError(f"unsupported random node role: {role}")
