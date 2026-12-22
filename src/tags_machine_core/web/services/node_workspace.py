from __future__ import annotations

from tags_machine_core import background

import difflib
import os
import uuid
from pathlib import Path
from typing import Any

import yaml

from tags_machine_core.nodes.character_views import entry as character_entry
from tags_machine_core.nodes.models import NodeDocument
from tags_machine_core.nodes.novelai_artist import NovelAIArtistRepository, is_legacy_artist_dir
from tags_machine_core.nodes.path_guard import contained_path, relative_within
from tags_machine_core.nodes.reader import NodeReader
from tags_machine_core.nodes.action_legacy import is_internal_source
from tags_machine_core.nodes.role_paths import role_roots
from tags_machine_core.web.node_editing import FileMutation, NodeSourceAdapterRegistry, create_default_registry
from tags_machine_core.web.node_editing.text_utils import source_hash
from tags_machine_core.web.services.node_previews import NodePreviewIndex
from tags_machine_core.web.services.node_save_preview_store import NodeSavePreview, SourceChangedError


SOURCE_FILE_SUFFIXES = {".txt", ".yaml", ".yml", ".json", ".md"}
SOURCE_FILE_ORDER = ("tags.txt", "meta.yaml", "node.yaml", "classify.yaml")
SOURCE_FILE_MAX_BYTES = 512 * 1024


def _read_source_text(path: Path) -> str:
    # newline="" 保留原文件的 CRLF，保存时 diff 才不会整篇都变。
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as handle:
        return handle.read()


class NodeWorkspace:
    def __init__(
        self,
        *,
        design_root: str | Path,
        reader: NodeReader | None = None,
        adapter_registry: NodeSourceAdapterRegistry | None = None,
    ):
        self.design_root = Path(design_root).resolve()
        self.reader = reader or NodeReader()
        self.artist_repository = NovelAIArtistRepository(self.design_root)
        self.adapter_registry = adapter_registry or create_default_registry(self.design_root, self.reader)
        self.previews = NodePreviewIndex(role_roots(self.design_root, "action"))

    def preview_image(self, ref: str | Path) -> Path | None:
        """返回节点本地图，旧动作没有本地图时按清单回查原稿图。

        /nodes/read 返回的是解析链接后的物理路径（如 design 里的目录链接指到 G:\\ 盘），
        所以 design_root 之外的路径只要本身是节点目录也认；其他路径抛 ValueError。
        """
        try:
            node_dir = self.resolve_node_path(ref)
        except ValueError:
            node_dir = Path(ref)
            if not node_dir.is_absolute() or not node_dir.is_dir() or not self._has_node_file(node_dir):
                raise
        return self.previews.preview_for(node_dir) if node_dir.is_dir() else None

    def list_nodes(
        self,
        role: str,
        query: str | None = None,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        nodes, _ = self.list_nodes_page(role, query=query, offset=0, limit=limit)
        return nodes

    def list_nodes_page(
        self,
        role: str,
        query: str | None = None,
        *,
        offset: int = 0,
        limit: int = 20,
        sort: str = "updated",
    ) -> tuple[list[dict[str, Any]], bool]:
        roots = role_roots(self.design_root, role)
        needles = [part for part in (query or "").strip().lower().split() if part]
        offset = max(0, offset)
        limit = max(1, min(limit, 500))
        candidates: list[tuple[Path, str, int]] = []
        for root in roots:
            if not root.exists():
                continue
            for item, updated_at_ns in self._iter_node_dirs_with_mtime(root):
                relative = item.relative_to(root).as_posix()
                searchable = f"{item.name} {relative}".lower()
                if needles and not all(part in searchable for part in needles):
                    continue
                candidates.append((item, relative, updated_at_ns))
        if sort == "updated":
            candidates.sort(key=lambda entry: (-entry[2], entry[1]))
        if needles:
            candidates.sort(
                key=lambda entry: 0 if all(part in entry[0].name.lower() for part in needles) else 1
            )
        page = candidates[offset : offset + limit]
        has_more = offset + limit < len(candidates)
        result: list[dict[str, Any]] = []
        for item, relative, updated_at_ns in page:
            entry: dict[str, Any] = {
                "role": role,
                "name": item.name,
                "ref": str(item),
                "relative": relative,
                "has_preview": self.previews.preview_for(item) is not None,
                "updated_at": round(updated_at_ns / 1_000_000_000, 3) if updated_at_ns else None,
            }
            if role == "artist":
                entry["backends"] = self._artist_backends(item)
            result.append(entry)
        return result, has_more

    def read_artist_node(self, ref: str | Path) -> NodeDocument:
        """生图用的 artist 读取：有 node.yaml/meta.yaml 的结构化节点（含 ComfyUI 画风）优先，
        只有 tags.txt 的旧画风走 NovelAI 兼容读取；相对路径按画风根目录解析。"""
        path = Path(ref)
        if not path.is_absolute():
            candidate = self.artist_repository.artist_root / path
            if candidate.exists():
                path = candidate
        return self.read_runtime_node(path, role="artist")

    def _artist_backends(self, path: Path) -> list[str]:
        for name in ("node.yaml", "meta.yaml"):
            candidate = path / name
            if not candidate.exists():
                continue
            try:
                data = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
            except (OSError, yaml.YAMLError):
                return []
            renderers = data.get("renderers") if isinstance(data, dict) else None
            if isinstance(renderers, dict) and renderers:
                return sorted(str(key) for key in renderers)
            return ["novelai"]
        return ["novelai"] if (path / "tags.txt").exists() else []

    def read_node(self, ref: str | Path, *, role: str | None = None) -> dict[str, Any]:
        member = background.entry(Path(ref))
        logical = Path(os.path.abspath(ref))
        # Keep the collection path for preview fallback and subsequent edits.
        # The physical action directory is outside design_root.
        legacy_view = (
            logical.parent.name.startswith(("st_", "story", "pn_legacy_"))
            and logical.parent.parent in role_roots(self.design_root, "action")
            and (logical.parent.parent / "legacy_manifest.json").is_file()
        )
        path = logical if member or legacy_view or character_entry(logical) else Path(ref).resolve()
        node = self._read_node_document(path, role=role)
        effective_role = role or node.kind
        try:
            adapter = self.adapter_registry.resolve(path, effective_role)
        except ValueError:
            # 没有表单编辑适配器的节点（例如 ComfyUI 画风的 node.yaml）照常可选可用，只是不提供表单编辑。
            editor = None
        else:
            editor = adapter.read_editor(path).model_dump(mode="json")
        return {
            "schema": "tags-machine-core.web.node/v2",
            "ref": str(path),
            **({"background_id": member[1]["node_id"]} if member else {}),
            "node": node.model_dump(mode="json"),
            "form": self.to_form(node),
            "raw": self._raw_file(path),
            "editor": editor,
        }

    def read_runtime_node(self, ref: str | Path, *, role: str | None = None) -> NodeDocument:
        """读取生图链路使用的节点，不要求源文件具备 Web 编辑适配器。"""
        logical = Path(os.path.abspath(ref))
        path = logical if character_entry(logical) else background.public_path(Path(ref))
        return self._read_node_document(path, role=role)

    def preview_editor(self, ref: str | Path, *, role: str, values: dict[str, Any]) -> dict[str, Any]:
        path = self.resolve_node_path(ref)
        adapter = self.adapter_registry.resolve(path, role)
        node = adapter.build_runtime_node(path, values)
        return {
            "schema": "tags-machine-core.web.node-editor-preview/v1",
            "node": node.model_dump(mode="json"),
            "editor": adapter.read_editor(path).model_dump(mode="json") | {"values": values},
        }

    def preview_file_mutations(
        self,
        ref: str | Path,
        *,
        role: str,
        values: dict[str, Any],
    ) -> tuple[NodeDocument, list[FileMutation]]:
        path = self._resolve_save_path(ref)
        adapter = self.adapter_registry.resolve(path, role)
        return adapter.build_runtime_node(path, values), adapter.preview_mutations(path, values)

    def mutation_payload(self, mutation: FileMutation, *, node_dir: str | Path) -> dict[str, Any]:
        relative = mutation.path.resolve().relative_to(Path(node_dir).resolve()).as_posix()
        diff = "".join(
            difflib.unified_diff(
                mutation.before_text.splitlines(keepends=True),
                mutation.after_text.splitlines(keepends=True),
                fromfile=relative,
                tofile=relative,
            )
        )
        return {
            "path": str(mutation.path.resolve()),
            "relative": relative,
            "format": mutation.format,
            "before_sha256": mutation.before_sha256,
            "changed": mutation.changed,
            "diff": diff,
            "after_text": mutation.after_text,
        }

    def commit_preview(self, preview: NodeSavePreview) -> None:
        path = Path(preview.ref)
        match = background.entry(path)
        if not match and not preview.background:
            self.commit_file_mutations(preview.mutations)
            return
        if not match or not preview.background or preview.scope not in ("shared", "entry"):
            raise SourceChangedError("背景库已变更，请重新预览")
        from tags_machine_core.background_views import _sync, fork, lock

        root, _, _ = match
        with lock(root):
            if background.edit_info(path) != preview.background:
                raise SourceChangedError("背景引用已变更，请重新预览")
            mutation, = preview.mutations
            if mutation.path != path / "tags.txt" or source_hash(mutation.path) != mutation.before_sha256:
                raise SourceChangedError("背景源文件已变更，请重新预览")
            if preview.scope == "entry" and len(preview.background["affected"]) > 1 and mutation.changed:
                fork(root, background.entry(path)[1], mutation.after_text)
            else:
                _sync(root, "validate")
                self.commit_file_mutations(preview.mutations)

    def commit_file_mutations(self, mutations: list[FileMutation]) -> None:
        changed = [mutation for mutation in mutations if mutation.changed]
        for mutation in changed:
            current_hash = source_hash(mutation.path)
            if current_hash != mutation.before_sha256:
                raise SourceChangedError(f"Source changed after preview: {mutation.path}")

        temporary: list[tuple[Path, Path]] = []
        try:
            for mutation in changed:
                mutation.path.parent.mkdir(parents=True, exist_ok=True)
                temp = mutation.path.with_name(f".{mutation.path.name}.{uuid.uuid4().hex}.promptatelier.tmp")
                with temp.open("w", encoding="utf-8", newline=mutation.newline) as handle:
                    handle.write(mutation.after_text)
                temporary.append((temp, mutation.path))
            for temp, target in temporary:
                temp.replace(target)
        finally:
            for temp, _ in temporary:
                if temp.exists():
                    temp.unlink()

    def source_files(self, ref: str | Path) -> list[dict[str, Any]]:
        """节点目录里能直接当文本编辑的源文件（tags.txt、meta.yaml、classify.yaml 等），按常用程度排序。"""
        node_dir = self._source_dir(ref)
        files = [
            path for path in node_dir.iterdir()
            if path.is_file()
            and path.suffix.lower() in SOURCE_FILE_SUFFIXES
            and not path.name.startswith(".")
            and path.stat().st_size <= SOURCE_FILE_MAX_BYTES
        ]
        files.sort(key=lambda path: (
            SOURCE_FILE_ORDER.index(path.name) if path.name in SOURCE_FILE_ORDER else len(SOURCE_FILE_ORDER),
            path.name,
        ))
        return [
            {
                "name": path.name,
                "path": str(path),
                "format": path.suffix.lower().lstrip("."),
                "sha256": source_hash(path),
                "text": _read_source_text(path),
            }
            for path in files
        ]

    def preview_source_mutations(self, ref: str | Path, files: list[dict[str, Any]]) -> list[FileMutation]:
        """直接改源文件文本：只允许改节点目录里已有的文本源文件，换行风格跟原文件保持一致。"""
        node_dir = self._source_dir(ref)
        allowed = {item["name"] for item in self.source_files(node_dir)}
        mutations: list[FileMutation] = []
        for item in files:
            name = str(item.get("name") or "").strip()
            text = item.get("text")
            if name not in allowed or not isinstance(text, str):
                raise ValueError(f"不能编辑这个源文件：{name or '(空)'}")
            path = node_dir / name
            before = _read_source_text(path)
            after = text.replace("\r\n", "\n")
            if "\r\n" in before:
                after = after.replace("\n", "\r\n")
            mutations.append(FileMutation(
                path=path,
                format=path.suffix.lower().lstrip("."),
                before_text=before,
                after_text=after,
                before_sha256=source_hash(path),
                newline="",
            ))
        if not mutations:
            raise ValueError("没有要保存的源文件")
        return mutations

    def _source_dir(self, ref: str | Path) -> Path:
        node_dir = self.resolve_node_path(ref)
        background.entry(node_dir)
        character_entry(node_dir)
        if not node_dir.is_dir() or not self._has_node_file(node_dir):
            raise ValueError(f"不是节点目录：{node_dir}")
        return node_dir

    def resolve_node_path(self, ref: str | Path) -> Path:
        candidate = Path(ref)
        if not candidate.is_absolute():
            candidate = self.design_root / candidate

        contained = contained_path(self.design_root, candidate)
        if contained is None:
            raise ValueError("node path must be inside design_root")
        return contained

    def preview_node(self, raw: dict[str, Any]) -> dict[str, Any]:
        node = NodeDocument.model_validate(raw)
        return {
            "schema": "tags-machine-core.web.node-preview/v1",
            "node": node.model_dump(mode="json"),
            "form": self.to_form(node),
        }

    def save_node(self, ref: str | Path, node_data: dict[str, Any]) -> dict[str, Any]:
        path = self._resolve_save_path(ref)
        node = NodeDocument.model_validate(node_data)
        path.mkdir(parents=True, exist_ok=True)
        target = path / "meta.yaml"
        target.write_text(
            yaml.safe_dump(node.model_dump(mode="json"), allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        return self.read_node(path)

    def _read_node_document(self, path: Path, *, role: str | None) -> NodeDocument:
        if role == "artist" and is_legacy_artist_dir(path):
            artist_ref = relative_within(self.artist_repository.artist_root, path) or str(path.resolve())
            return self.artist_repository.load_node(artist_ref)
        return self.reader.read(path)

    def _resolve_save_path(self, ref: str | Path) -> Path:
        candidate = Path(ref)
        if not candidate.is_absolute():
            candidate = self.design_root / candidate

        contained = contained_path(self.design_root, candidate)
        if contained is None:
            raise ValueError("node save target must be inside design_root")
        if background.locate(contained) or background.locate(contained.resolve()):
            raise ValueError("请在集合入口的源文件面板选择背景修改范围")
        return contained

    def to_form(self, node: NodeDocument) -> dict[str, Any]:
        return {
            "kind": node.kind,
            "id": node.id,
            "name": node.name,
            "description": node.description,
            "prompt": {
                "positive": [fragment.text for fragment in node.prompt.positive],
                "negative": [fragment.text for fragment in node.prompt.negative],
            },
            "tags": node.tags,
            "relations": node.relations,
            "composition": node.composition,
        }

    def _has_node_file(self, path: Path) -> bool:
        return any((path / name).exists() for name in ("meta.yaml", "node.yaml", "tags.txt"))

    def _iter_node_dirs(self, root: Path):
        for path, _ in self._iter_node_dirs_with_mtime(root):
            yield path

    def _iter_node_dirs_with_mtime(self, root: Path):
        stack = [root]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as iterator:
                    items = list(iterator)
            except OSError:
                continue
            has_node = False
            max_mtime_ns = 0
            subdirs: list[Path] = []
            for entry in items:
                try:
                    if entry.is_dir():
                        if not is_internal_source(Path(entry.path)) and background.visible(Path(entry.path)):
                            subdirs.append(Path(entry.path))
                        continue
                    name = entry.name
                    if name in ("meta.yaml", "node.yaml", "tags.txt"):
                        has_node = True
                        max_mtime_ns = max(max_mtime_ns, entry.stat().st_mtime_ns)
                    elif Path(name).suffix.lower() in SOURCE_FILE_SUFFIXES:
                        max_mtime_ns = max(max_mtime_ns, entry.stat().st_mtime_ns)
                except OSError:
                    continue
            if current != root and has_node:
                if max_mtime_ns == 0:
                    try:
                        max_mtime_ns = current.stat().st_mtime_ns
                    except OSError:
                        max_mtime_ns = 0
                yield current, max_mtime_ns
                continue
            subdirs.sort(key=lambda path: path.name, reverse=True)
            stack.extend(subdirs)

    def _raw_file(self, path: Path) -> dict[str, str] | None:
        for name in ("meta.yaml", "node.yaml", "tags.txt"):
            candidate = path / name
            if candidate.exists():
                return {
                    "filename": name,
                    "text": candidate.read_text(encoding="utf-8", errors="ignore"),
                }
        return None
