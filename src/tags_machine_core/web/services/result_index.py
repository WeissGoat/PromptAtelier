from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tags_machine_core.verification.image_params import (
    is_png,
    read_image_parameters,
    read_png_dimensions,
)
from tags_machine_core.verification.render_params import (
    compare_render_parameters,
    normalize_render_parameters,
)


THUMBNAIL_SIZES = (160, 240, 320, 480, 640, 960, 1280)


def _generation_nodes(core_info: Any) -> list[dict[str, Any]]:
    """从 core PNG 信息中提取实际参与生成的节点，忽略旧图里的异常条目。"""
    if not isinstance(core_info, dict) or not isinstance(core_info.get("nodes"), list):
        return []
    result: list[dict[str, Any]] = []
    for item in core_info["nodes"]:
        if not isinstance(item, dict):
            continue
        node: dict[str, Any] = {}
        for key in ("role", "id", "kind", "ref", "content_hash"):
            value = item.get(key)
            if value is not None and str(value).strip():
                node[key] = str(value)
        index = item.get("index")
        if isinstance(index, int):
            node["index"] = index
        if node.get("role") or node.get("id") or node.get("ref"):
            result.append(node)
    return result


def _random_generation_nodes(core_info: Any) -> list[dict[str, Any]]:
    """随机节点组抽到的成员；clothing 等覆盖节点不一定出现在 nodes 里。"""
    if not isinstance(core_info, dict) or not isinstance(core_info.get("random_nodes"), list):
        return []
    result: list[dict[str, Any]] = []
    for item in core_info["random_nodes"]:
        if not isinstance(item, dict):
            continue
        candidate = item.get("candidate")
        candidate = candidate if isinstance(candidate, dict) else item
        role = str(item.get("role") or candidate.get("role") or "").strip()
        ref = str(candidate.get("ref") or "").strip()
        name = str(candidate.get("name") or "").strip()
        if not (role or ref or name):
            continue
        node: dict[str, Any] = {
            "role": role,
            "name": name or None,
            "ref": ref or None,
            "slot_id": str(item.get("slot_id") or "").strip() or None,
            "relative": str(candidate.get("relative") or "").strip() or None,
            "draw_index": item.get("draw_index") if isinstance(item.get("draw_index"), int) else None,
            "deck_cycle": item.get("deck_cycle") if isinstance(item.get("deck_cycle"), int) else None,
        }
        result.append(node)
    return result


def image_path_key(absolute_path: Path) -> bytes:
    """Match the canonical absolute path without exposing the rest of its directory."""
    if not absolute_path.is_absolute():
        raise ValueError("Expected absolute image path")
    return hashlib.sha256(os.path.normcase(str(absolute_path)).encode("utf-8")).digest()


class ResultIndex:
    def __init__(self, *, roots: list[str | Path], thumb_dir: str | Path | None = None,
                 image_registry: Path | None = None):
        # 去重：旧的 outputs 目录可能是指向新输出根目录的链接，解析后是同一处。
        self.roots = list(dict.fromkeys(Path(root).resolve() for root in roots))
        self.thumb_dir = Path(thumb_dir) if thumb_dir else None
        self.image_registry = image_registry.resolve() if image_registry is not None else None
        self._thumb_lock = threading.Lock()
        self._roots_lock = threading.Lock()

    def add_root(self, root: str | Path) -> Path:
        """动态登记可访问的图片根目录（用于外部对比目录导入）。"""
        resolved = Path(root).resolve()
        with self._roots_lock:
            if resolved not in self.roots:
                self.roots.append(resolved)
        return resolved

    def thumbnail(self, path: str | Path, size: int) -> Path:
        """缩略图（WebP，长边 size 像素），按原图路径 + mtime 缓存；没有缓存目录时直接返回原图。"""
        return self.thumbnail_for(self.resolve_image(path), size)

    def thumbnail_for(self, target: Path, size: int) -> Path:
        """给已经校验过位置的图片生成缩略图（如节点预览图，可能经目录链接指到 design_root 之外）。"""
        if self.thumb_dir is None:
            return target
        size = min(THUMBNAIL_SIZES, key=lambda allowed: abs(allowed - size))
        stat = target.stat()
        key = hashlib.sha1(f"{target}|{stat.st_mtime_ns}|{stat.st_size}|{size}".encode("utf-8")).hexdigest()
        cached = self.thumb_dir / key[:2] / f"{key}.webp"
        if cached.is_file():
            return cached
        from PIL import Image

        with self._thumb_lock:
            if cached.is_file():
                return cached
            cached.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(target) as image:
                image.draft("RGB", (size, size))
                image = image.convert("RGBA" if image.mode in {"RGBA", "LA", "P"} else "RGB")
                image.thumbnail((size, size), Image.Resampling.LANCZOS)
                temp = cached.with_suffix(".tmp")
                image.save(temp, "WEBP", quality=90 if size >= 960 else 82, method=4)
            temp.replace(cached)
        return cached

    def list_runs(self) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        for root in self.roots:
            if not root.exists():
                continue
            for run in sorted(root.iterdir(), key=lambda path: path.stat().st_mtime, reverse=True):
                if not run.is_dir():
                    continue
                runs.append(
                    {
                        "name": run.name,
                        "path": str(run),
                        "task_count": self._task_count(run),
                    }
                )
        return runs

    def get_task(self, task_dir: str | Path) -> dict[str, Any]:
        task = Path(task_dir)
        files = {
            "generation_result": task / "generation_result.json",
            "prompt_bundle": task / "prompt_bundle.json",
            "render_request": task / "render_request.json",
            "png_params": task / "png_params.json",
        }
        return {
            "schema": "tags-machine-core.web.result-task/v1",
            "task_dir": str(task),
            "files": {key: str(path) for key, path in files.items() if path.exists()},
            "images": [
                str(path)
                for path in sorted(task.glob("*.png"))
                if not path.name.startswith("zz_")
            ],
            "parameter_details": [
                str(path)
                for path in sorted(task.glob("zz_*_parameter_details.png"))
            ],
        }

    def read_file(self, path: str | Path) -> Any:
        target = Path(path)
        if not target.exists():
            raise FileNotFoundError(str(target))
        if target.suffix.lower() == ".json":
            return json.loads(target.read_text(encoding="utf-8-sig"))
        return {
            "path": str(target),
            "text": target.read_text(encoding="utf-8", errors="ignore"),
        }

    def _registered_image(self, target: Path) -> bool:
        # Imported images may be outside the results tree. Never scan their parent folders.
        if self.image_registry is None or not self.image_registry.is_file():
            return False
        try:
            uri = self.image_registry.as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                return db.execute("SELECT 1 FROM images WHERE path_key=?", (image_path_key(target),)).fetchone() is not None
        except sqlite3.Error:
            return False

    def resolve_image(self, path: str | Path) -> Path:
        requested = Path(path)
        candidates = [requested.resolve()]
        if not requested.is_absolute():
            for root in self.roots:
                candidates.extend(((root / requested).resolve(), (root.parent / requested).resolve()))

        for target in candidates:
            if target.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                continue
            if not target.is_file():
                continue
            if any(target.is_relative_to(root) for root in self.roots) or (
                requested.is_absolute() and self._registered_image(target)
            ):
                return target
        raise FileNotFoundError(str(path))

    def image_metadata(self, path: str | Path) -> dict[str, Any]:
        target = self.resolve_image(path)
        stat = target.stat()
        result: dict[str, Any] = {
            "schema": "tags-machine-core.web.image-metadata/v1",
            "path": str(target),
            "filename": target.name,
            "size_bytes": stat.st_size,
            "modified_at": datetime.fromtimestamp(
                stat.st_mtime,
                tz=timezone.utc,
            ).isoformat(),
            "dimensions": None,
            "png_text": {},
            "parameters": {},
            "model": None,
            "timing": None,
            "nodes": [],
            "random_nodes": [],
        }
        # 按文件头认 PNG：存成 .jpg 的 PNG 也读。
        if not is_png(target):
            result["metadata_error"] = "PNG metadata is only available for PNG images"
            return result

        dimensions = read_png_dimensions(target)
        metadata = read_image_parameters(target)
        png_text = metadata.get("png_text", {})
        parameters = metadata.get("parameters", {})
        core_info = png_text.get("tags_machine_core")
        timing = core_info.get("timing") if isinstance(core_info, dict) else None
        result.update(
            dimensions=dimensions,
            png_text=png_text,
            parameters=parameters,
            model=parameters.get("model") or png_text.get("Source"),
            timing=timing if isinstance(timing, dict) else None,
            nodes=_generation_nodes(core_info),
            random_nodes=_random_generation_nodes(core_info),
        )
        return result

    def image_parameter_diff(
        self,
        previous_path: str | Path,
        current_path: str | Path,
    ) -> dict[str, Any]:
        previous = self.resolve_image(previous_path)
        current = self.resolve_image(current_path)
        previous_params = read_image_parameters(previous)
        current_params = read_image_parameters(current)
        diffs = [
            item.as_dict()
            for item in compare_render_parameters(previous_params, current_params)
        ]
        return {
            "schema": "tags-machine-core.web.image-parameter-diff/v1",
            "previous": {
                "path": str(previous),
                "filename": previous.name,
            },
            "current": {
                "path": str(current),
                "filename": current.name,
            },
            "match": not diffs,
            "diff_count": len(diffs),
            "diffs": diffs,
            "previous_normalized": normalize_render_parameters(previous_params),
            "current_normalized": normalize_render_parameters(current_params),
        }

    def _task_count(self, run: Path) -> int:
        tasks = run / "tasks"
        if tasks.exists():
            return len([item for item in tasks.iterdir() if item.is_dir()])
        return len(
            [
                item
                for item in run.iterdir()
                if item.is_dir() and (item / "generation_result.json").exists()
            ]
        )
