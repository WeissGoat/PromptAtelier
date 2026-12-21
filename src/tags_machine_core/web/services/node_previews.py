"""预览图优先使用节点本地图，旧动作没有本地图时才按清单查找原稿图。

1. 先取非生成图（不以 gen_ / blackboard_ 开头）里最早的一张；
2. 没有就取目录里最早的任意一张图；
3. 旧分类先看入口对应的源节点，独立动作没有自己的图片时再看原动作。无图时显示占位。

"最早"按文件修改时间，同一时间再按文件名。结果按目录 mtime 缓存，目录里增删图片后自动失效。
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
from collections.abc import Iterable
from pathlib import Path

from tags_machine_core.nodes.action_legacy import MANIFEST


IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
GENERATED_PREFIXES = ("gen_", "blackboard_")


def pick_preview(node_dir: Path) -> Path | None:
    own: list[tuple[int, str, Path]] = []
    generated: list[tuple[int, str, Path]] = []
    try:
        with os.scandir(node_dir) as entries:
            for entry in entries:
                if Path(entry.name).suffix.lower() not in IMAGE_SUFFIXES:
                    continue
                try:
                    if not entry.is_file():
                        continue
                    key = (entry.stat().st_mtime_ns, entry.name, Path(entry.path))
                except OSError:
                    continue
                (generated if entry.name.lower().startswith(GENERATED_PREFIXES) else own).append(key)
    except OSError:
        return None
    pool = own or generated
    return min(pool)[2] if pool else None


def _component(value: str) -> str:
    if (not isinstance(value, str) or not value or value.rstrip(" .") != value
            or value.casefold() == ".git" or re.search(r'[\\/:*?"<>|\x00-\x1f]', value)
            or re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", value)):
        raise ValueError("Invalid legacy preview component")
    return value


_PreviewSources = dict[tuple[str, str], tuple[str, ...]]


def _category_stamp(root: Path) -> tuple[int, ...]:
    try:
        s = (root / "legacy_category_view_manifest.json").lstat()
        return (s.st_ino, s.st_mtime_ns, s.st_size)
    except OSError:
        return ()


def _source_map(path: Path) -> _PreviewSources:
    manifest = json.loads(path.read_bytes())
    if manifest["schema"] != "action-legacy/v1":
        return {}
    origins = manifest.get("derived_from", {})
    if not isinstance(origins, dict):
        raise ValueError("Invalid legacy preview origins")
    sources: _PreviewSources = {}
    for group in manifest["groups"]:
        name = _component(group["name"])
        if not name.startswith(("st_", "story")):
            raise ValueError("Invalid legacy group")
        for member in group["members"]:
            key = (os.path.normcase(name), os.path.normcase(_component(member["name"])))
            if key in sources:
                raise ValueError("Ambiguous legacy preview")
            source = _component(member["source"])
            if source.casefold() == "_views":
                raise ValueError("Invalid preview source")
            candidates = (source,)
            if source in origins:
                parent = _component(origins[source])
                if parent.casefold() in ("_views", source.casefold()) or parent in origins:
                    raise ValueError("Invalid preview parent")
                candidates += (parent,)
            sources[key] = candidates
    category_path = path.parent / "legacy_category_view_manifest.json"
    if category_path.is_file() and stat.S_ISREG(category_path.lstat().st_mode):
        categories = json.loads(category_path.read_bytes())
        if (categories["source_root"] == "legacy" and
                categories["source_commit"] == manifest["source"]["commit"]):
            for item in categories["items"]:
                album, name = item["dest"].split("/")
                owner, source = item["source"].replace("\\", "/").split("/")
                if not album.startswith("pn_legacy_") or owner != "legacy":
                    raise ValueError("Invalid category view")
                source = _component(source)
                if source in origins:
                    parent = _component(origins[source])
                    if parent in origins or parent.casefold() == "_views":
                        raise ValueError("Invalid preview parent")
                    sources[(os.path.normcase(album), os.path.normcase(name))] = (source, parent)
    return sources


class NodePreviewIndex:
    def __init__(self, action_roots: Iterable[Path] = ()) -> None:
        self._roots = frozenset(action_roots)
        self._sources: dict[Path, tuple[tuple[int, ...], _PreviewSources]] = {}
        self._cache: dict[Path, tuple[tuple[int, ...], Path | None]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def legacy_version(root: Path) -> tuple[int, ...] | None:
        """Invalidate the Web catalog immediately on mount or manifest changes."""
        try:
            manifest = (root / MANIFEST).lstat()
            mount = (root / "legacy").stat()
        except OSError:
            return None
        return (manifest.st_dev, manifest.st_ino, manifest.st_mtime_ns, manifest.st_size,
                mount.st_dev, mount.st_ino, mount.st_mtime_ns, *_category_stamp(root))

    def preview_for(self, node_dir: Path) -> Path | None:
        try:
            direct = self._direct(node_dir, node_dir.stat())
        except OSError:
            return None
        return direct or self.source_preview_for(node_dir)

    def source_preview_for(self, node_dir: Path) -> Path | None:
        root = node_dir.parent.parent
        if root not in self._roots or not node_dir.parent.name.casefold().startswith(("st_", "story", "pn_legacy_")):
            return None
        path = root / MANIFEST
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                return None
            version = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size, *_category_stamp(root))
            with self._lock:
                mapping = self._sources.get(root)
                if mapping is None or mapping[0] != version:
                    try:
                        sources = _source_map(path)
                    except (ValueError, TypeError, KeyError, RecursionError):
                        sources = {}
                    mapping = self._sources[root] = (version, sources)
            key = (os.path.normcase(node_dir.parent.name), os.path.normcase(node_dir.name))
            for name in mapping[1].get(key, ()):
                # Only the mount itself may redirect to another directory.
                source = root / "legacy" / name
                info = source.lstat()
                if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    return None
                image = self._direct(source, info)
                if image is not None:
                    return image
            return None
        except OSError:
            return None

    def _direct(self, node_dir: Path, info: os.stat_result) -> Path | None:
        version = (info.st_dev, info.st_ino, info.st_mtime_ns)
        with self._lock:
            cached = self._cache.get(node_dir)
        if cached is not None and cached[0] == version:
            return cached[1]
        preview = pick_preview(node_dir)
        with self._lock:
            self._cache[node_dir] = (version, preview)
        return preview
