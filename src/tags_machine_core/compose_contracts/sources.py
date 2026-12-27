"""契约的来源节点：动作组（st_* / stn_*）及其成员、角色、服装、背景。

动作内容统一由 NodeReader 读取：有 tags.txt 时正负面均以文本为准，
没有文本时回退 YAML；名称、角色范围等元数据仍来自 YAML。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache, partial
from pathlib import Path
from typing import Any

import yaml

from tags_machine_core.nodes import NodeReader
from tags_machine_core.nodes.action_legacy import is_legacy_source
from tags_machine_core.nodes.models import NodeDocument
from tags_machine_core.nodes.role_paths import primary_role_root


ACTION_GROUP_PREFIXES = ("st_", "stn_")
NODE_FILES = ("node.yaml", "meta.yaml", "tags.txt")
_MEMBER_FILES = {*NODE_FILES, "classify.yaml", "action_profile.yaml", "run-prompt-prompt.md"}
_SOURCE_READS = ThreadPoolExecutor(max_workers=6, thread_name_prefix="contract-source")
CLASSIFY_SUMMARY_KEYS = ("phase", "cast", "pose", "environment", "clothing", "domain", "tone", "flags")
_LEADING_NUMBER_RE = re.compile(r"^(\d+)[_\-\s]*")


def content_hash(payload: Any) -> str:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def node_content_hash(node: NodeDocument) -> str:
    return content_hash(node.model_dump(mode="json", by_alias=True, exclude_none=True, exclude={"path"}))


def has_node_file(path: Path) -> bool:
    return any((path / name).exists() for name in NODE_FILES)


def is_action_group_name(name: str) -> bool:
    return name.startswith(ACTION_GROUP_PREFIXES)


def _natural_key(name: str) -> tuple[int, str]:
    match = _LEADING_NUMBER_RE.match(name)
    return (int(match.group(1)) if match else 1_000_000, name)


def _strip_order_prefix(name: str) -> str:
    stripped = _LEADING_NUMBER_RE.sub("", name, count=1)
    return stripped or name


@dataclass
class ActionMember:
    index: int
    name: str
    ref: str
    group_ref: str | None
    path: Path
    node: NodeDocument
    positive: str
    negative: str
    source_file: str
    classify: dict[str, Any] = field(default_factory=dict)
    # 成员链接指向的目录名（new/<id> 的 <id>），机器上没有 new/ 时也能按它找到成员。
    link_name: str | None = None
    # Kept separately from the group position so existing contract hashes do not change.
    original_ref: str | None = None

    @property
    def title(self) -> str:
        # new/20260922_0028_01_俯身吐舌 → 俯身吐舌；01_推门进教室 → 推门进教室
        tail = self.name
        match = re.match(r"^\d{8}_\d{4}_\d+_(.+)$", tail)
        if match:
            return match.group(1)
        return _strip_order_prefix(tail)

    @property
    def character_scope(self) -> str | None:
        return self.node.character_scope or (self.node.composition or {}).get("character_scope")

    @property
    def clothing_state(self) -> str | None:
        state = (self.node.clothing or {}).get("state")
        return str(state) if state else None

    def aliases(self) -> set[str]:
        values = {self.ref, self.name, self.ref.rsplit("/", 1)[-1], f"#{self.index}", str(self.index)}
        if self.link_name:
            values.add(self.link_name)
        if self.group_ref:
            values.add(self.group_ref)
        return {_normalize_ref(value) for value in values if value}

    def summary(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "title": self.title,
            "ref": self.ref,
            "group_ref": self.group_ref,
            "original_ref": self.original_ref,
            "path": str(self.path),
            "positive": self.positive,
            "negative": self.negative,
            "source_file": self.source_file,
            "classify": self.classify,
            "character_scope": self.character_scope,
            "clothing_state": self.clothing_state,
        }


@dataclass
class ActionGroup:
    ref: str
    path: Path
    members: list[ActionMember]
    groups: tuple[ActionGroup, ...] = ()

    @classmethod
    def combine(cls, groups: list[ActionGroup]) -> ActionGroup | None:
        if len(groups) < 2:
            return groups[0] if groups else None
        members = []
        for group in groups:
            for member in group.members:
                # The same linked action can occupy distinct positions in different groups.
                ref = f"{group.ref}/{member.name}"
                members.append(replace(member, index=len(members) + 1, ref=ref, group_ref=ref))
        return cls(ref="", path=groups[0].path.parent, members=members, groups=tuple(groups))

    @property
    def name(self) -> str:
        if self.groups:
            return " → ".join(group.name for group in self.groups)
        return self.path.name

    @cached_property
    def _by_alias(self) -> dict[str, ActionMember]:
        aliases = {}
        for member in self.members:
            for key in member.aliases():
                aliases.setdefault(key, member)
        return aliases

    def find_member(self, value: str | None) -> ActionMember | None:
        if not value:
            return None
        key = _normalize_ref(value)
        if key.startswith(("new/", "legacy/")):
            original = [m for m in self.members if m.original_ref == key]
            if original:
                return original[0] if len(original) == 1 else None
            # A same-named node in the other library is a cross-group action.
            if any(m.original_ref and m.link_name == key.split("/", 1)[1] for m in self.members):
                return None
        if self.groups:
            if key.removeprefix("#").isdecimal():
                index = int(key.removeprefix("#"))
                return self.members[index - 1] if 1 <= index <= len(self.members) else None
            if "/" in key:
                exact = next((m for m in self.members if _normalize_ref(m.ref) == key), None)
                if exact:
                    return exact
                if not key.startswith("new/"):
                    return None
                key = key.rsplit("/", 1)[-1]
            matches = [m for m in self.members if key in (m.name, m.link_name)]
            return matches[0] if len(matches) == 1 else None
        found = self._by_alias.get(key)
        if found is None and "/" in key:
            # 别的机器写的 ref（如 new/<id>）在本机换算不出来时，按最后一段再找一次。
            tail = key.rsplit("/", 1)[-1]
            found = self._by_alias.get(tail)
        return found

    def content_hash(self) -> str:
        return content_hash([[m.ref, m.positive, m.negative] for m in self.members])

    def summary(self, *, include_members: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "ref": self.ref,
            "name": self.name,
            "path": str(self.path),
            "kind": "stn" if self.name.startswith("stn_") else "st",
            "member_count": len(self.members),
            "content_hash": self.content_hash(),
        }
        if include_members:
            data["members"] = [member.summary() for member in self.members]
        if self.groups:
            data["kind"] = "multiple"
            data["groups"] = [group.summary(include_members=False) for group in self.groups]
        return data


def _normalize_ref(value: str) -> str:
    text = str(value).strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.rstrip("/")


def link_target(path: Path) -> Path | None:
    """符号链接或 Windows 目录联接（junction）指向的路径；不是链接时返回 None。"""
    try:
        target = os.readlink(path)
    except (OSError, ValueError):
        return None
    if target.startswith("\\\\?\\UNC\\"):
        target = "\\\\" + target[8:]
    elif target.startswith("\\\\?\\"):
        target = target[4:]
    return Path(target) if os.path.isabs(target) else Path(os.path.normpath(path.parent / target))


def _path_key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


class ContractSources:
    """按设计库目录读取契约用到的节点。ref 可以是相对角色根目录的路径或绝对路径。"""

    def __init__(self, design_root: str | Path, reader: NodeReader | None = None):
        self.design_root = Path(design_root)
        self.reader = reader or NodeReader()
        self._read_member = lru_cache(maxsize=512)(self._load_member)
        self.role_root = lru_cache(maxsize=8)(self.role_root)

    # ---- 路径 ----

    def role_root(self, role: str) -> Path:
        return primary_role_root(self.design_root, role)

    @property
    def action_root(self) -> Path:
        return self.role_root("action")

    def resolve(self, role: str, ref: str) -> Path:
        raw = Path(str(ref).strip())
        if raw.is_absolute():
            return raw
        root = self.role_root(role)
        candidate = Path(os.path.normpath(root / raw))
        try:
            candidate.relative_to(Path(os.path.normpath(root)))
        except ValueError as exc:
            raise ValueError(f"{role} ref 必须位于 {role} 根目录内：{ref}") from exc
        return candidate

    def relative_ref(self, role: str, path: str | Path) -> str:
        """存进契约的 ref：能相对角色根目录就写相对路径，否则保留绝对路径。"""
        path = Path(path)
        root = self.role_root(role)
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            try:
                return path.resolve().relative_to(root.resolve()).as_posix()
            except ValueError:
                return str(path)

    # ---- 动作组 ----

    def list_action_groups(self, query: str | None = None) -> list[dict[str, Any]]:
        root = self.action_root
        if not root.is_dir():
            return []
        needle = (query or "").strip().lower()
        groups: list[dict[str, Any]] = []
        for entry in sorted(root.iterdir(), key=lambda item: item.name, reverse=True):
            if not entry.is_dir() or not is_action_group_name(entry.name):
                continue
            if needle and needle not in entry.name.lower():
                continue
            members = self._member_entries(entry)
            if not members:
                # 没有动作节点的 st_/stn_ 目录（如只放了 AlbumPlan.yaml 的相册方案）不能当契约来源。
                continue
            groups.append(
                {
                    "ref": entry.name,
                    "name": entry.name,
                    "path": str(entry),
                    "kind": "stn" if entry.name.startswith("stn_") else "st",
                    "member_count": len(members),
                    "first_member": str(members[0]) if members else None,
                }
            )
        return groups

    def load_action_group(self, ref: str) -> ActionGroup:
        path = self.resolve("action", ref)
        if not path.is_dir():
            raise FileNotFoundError(f"动作组不存在：{ref}")
        if not is_action_group_name(path.name):
            raise ValueError(f"动作组必须是 st_* 或 stn_* 目录：{ref}")
        entries = sorted(path.iterdir(), key=lambda item: _natural_key(item.name))
        load = partial(self._member, group_dir=path)
        rows = _SOURCE_READS.map(load, entries) if len(entries) > 4 else map(load, entries)
        members = [replace(member, index=index) for index, member in
                   enumerate((row for row in rows if row is not None), start=1)]
        return ActionGroup(ref=self.relative_ref("action", path), path=path, members=members)

    def load_action_node(self, ref: str) -> ActionMember:
        """读取单个动作节点（`inspired_by` 引用的参考动作）。"""
        path = self.resolve("action", ref)
        member = self._member(path, group_dir=None)
        if member is None:
            raise FileNotFoundError(f"动作节点不存在：{ref}")
        return member

    def action_references(self, refs: list[str]) -> dict[str, ActionMember | None]:
        def read(ref: str):
            try:
                return self.load_action_node(ref)
            except (FileNotFoundError, ValueError):
                return None

        rows = _SOURCE_READS.map(read, refs) if len(refs) > 4 else map(read, refs)
        return dict(zip(refs, rows))

    def _member(self, entry: Path, group_dir: Path | None) -> ActionMember | None:
        # 一次列目录取得节点正文、分类与角色配置的版本。目录 mtime 无法反映原地改词。
        files = {}
        try:
            with os.scandir(entry) as entries:
                for item in entries:
                    if item.name.lower() in _MEMBER_FILES:
                        stat = item.stat()
                        files[item.name.lower()] = (stat.st_mtime_ns, stat.st_size)
        except (FileNotFoundError, NotADirectoryError):
            return None
        if not any(name in files for name in NODE_FILES):
            return None
        return self._read_member(entry, group_dir, link_target(entry), tuple(sorted(files.items())))

    def _member_entries(self, group_dir: Path) -> list[Path]:
        try:
            entries = [item for item in group_dir.iterdir() if item.is_dir() and has_node_file(item)]
        except OSError:
            return []
        return sorted(entries, key=lambda item: _natural_key(item.name))

    @cached_property
    def _action_link_dirs(self) -> dict[str, str]:
        """动作根目录下本身是链接的普通目录（如 Windows 上 `new` → G:/GoogleDrive/action）：目标路径 → 目录名。"""
        dirs = {}
        try:
            entries = list(self.action_root.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            if is_action_group_name(entry.name) or is_legacy_source(entry):
                continue
            target = link_target(entry)
            if target is not None:
                dirs.setdefault(_path_key(target), entry.name)
        return dirs

    @cached_property
    def _legacy_target(self) -> Path:
        mount = self.action_root / "legacy"
        return link_target(mount) or mount

    def canonical_action_ref(self, path: Path) -> str:
        """动作节点的 ref，与机器上用相对符号链接还是绝对链接 / junction 无关。

        Linux：成员 → ../new/<id>，直接得到 new/<id>。
        Windows：成员和 new 都是指向同一个外部目录（如 G:/GoogleDrive/action）的 junction，
        按 new 指向的目录换算回 new/<id>。
        """
        if path.is_relative_to(self.action_root):
            return path.relative_to(self.action_root).as_posix()
        name = self._action_link_dirs.get(_path_key(path.parent))
        return f"{name}/{path.name}" if name else self.relative_ref("action", path)

    def _load_member(self, entry: Path, group_dir: Path | None, target: Path | None, _signature: tuple) -> ActionMember:
        canonical = target or entry
        ref = self.canonical_action_ref(canonical)
        original_ref = ref if ref.startswith(("new/", "legacy/")) else None
        if target is not None and target.parent == self._legacy_target:
            original_ref = f"legacy/{target.name}"
        if Path(ref).is_absolute() and group_dir is not None:
            ref = f"{group_dir.name}/{entry.name}"
        node = self.reader.read(entry)
        positive, negative, source_file = action_prompt(node, entry)
        return ActionMember(
            index=0,
            name=canonical.name if group_dir is None else entry.name,
            ref=ref,
            group_ref=f"{group_dir.name}/{entry.name}" if group_dir is not None else None,
            path=entry,
            node=node,
            positive=positive,
            negative=negative,
            source_file=source_file,
            classify=_classify_summary(entry),
            link_name=target.name if target is not None else None,
            original_ref=original_ref,
        )

    # ---- 角色 / 服装 / 背景 ----

    def load_node(self, role: str, ref: str) -> NodeDocument:
        path = self.resolve(role, ref)
        return self.reader.read(path)

    def node_summary(self, role: str, ref: str) -> dict[str, Any]:
        path = self.resolve(role, ref)
        node = self.reader.read(path)
        sections = {key: list(values) for key, values in node.tags.items() if values}
        positive_texts = node.positive_texts()
        if positive_texts and not sections:
            sections["prompt"] = positive_texts
        return {
            "ref": ref,
            "path": str(path),
            "id": node.id,
            "name": node.name or node.id,
            "character_id": node.character_id,
            "variant": node.variant,
            "sections": sections,
            "negative": list(node.negative_prompt) + node.negative_texts(),
            "content_hash": node_content_hash(node),
        }


def action_prompt(node: NodeDocument, node_dir: Path) -> tuple[str, str, str]:
    """动作节点的原始正向 / 负面提示词，以及读取自哪个文件。"""
    yaml_file = next((name for name in ("node.yaml", "meta.yaml") if (node_dir / name).exists()), None)
    negative = ", ".join([*node.negative_prompt, *node.negative_texts()])
    if (node_dir / "tags.txt").is_file() and node.kind in {"action", "unknown"}:
        return "\n".join(node.positive_texts()), negative, "tags.txt"
    if yaml_file:
        action_tags = node.tags.get("action")
        if action_tags:
            return ", ".join(action_tags), negative, yaml_file
        texts = node.all_tags() + node.positive_texts()
        return ", ".join(texts), negative, yaml_file
    return "\n".join(node.positive_texts()), negative, "tags.txt"


def _classify_summary(node_dir: Path) -> dict[str, Any]:
    path = node_dir / "classify.yaml"
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: data[key] for key in CLASSIFY_SUMMARY_KEYS if data.get(key) not in (None, [], "")}
