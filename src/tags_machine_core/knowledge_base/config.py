from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from tags_machine_core.nodes.action_legacy import is_legacy_source

KNOWLEDGE_BASE_SCHEMA = "tags-machine-core.knowledge-base/v1"
KB_CONFIG_ENV_VAR = "TAGS_MACHINE_KB_CONFIG"
APP_CONFIG_ENV_VAR = "TAGS_MACHINE_CONFIG"
DEFAULT_KB_CONFIGS = (Path("configs/knowledge_base.yaml"),)
DEFAULT_APP_CONFIGS = (
    Path("configs/local.yaml"),
    Path("configs/cloud.yaml"),
    Path("configs/local.example.yaml"),
)


class KnowledgeBaseSourceConfig(BaseModel):
    id: str
    path: str | None = None
    pattern: str | None = None
    enabled: bool = True
    kind: Literal["action", "collection"] = "action"
    collection: bool = False

    @field_validator("collection", mode="before")
    @classmethod
    def normalize_collection_flag(cls, value: object) -> bool:
        if isinstance(value, dict):
            return bool(value.get("enabled", False))
        return bool(value)

    @model_validator(mode="after")
    def validate_source(self) -> KnowledgeBaseSourceConfig:
        self.id = self.id.strip()
        if not self.id:
            raise ValueError("knowledge base source id cannot be empty")
        if bool(self.path) == bool(self.pattern):
            raise ValueError(f"source {self.id!r} must define exactly one of path or pattern")
        if self.kind == "collection":
            self.collection = True
        return self


class ResolvedSourceRoot(BaseModel):
    root_id: str
    path: Path
    kind: Literal["action", "collection"] = "action"
    collection: bool = False


class KnowledgeBaseConfig(BaseModel):
    schema_id: str = Field(alias="schema")
    action_root: Path
    catalog_dir: Path
    sources: list[KnowledgeBaseSourceConfig]
    config_path: Path
    # Older, explicitly configured catalogs can still index standalone story directories.
    originals_only: bool = False

    @model_validator(mode="after")
    def validate_config(self) -> KnowledgeBaseConfig:
        if self.schema_id != KNOWLEDGE_BASE_SCHEMA:
            raise ValueError(
                f"unsupported knowledge base schema: {self.schema_id!r}; "
                f"expected {KNOWLEDGE_BASE_SCHEMA!r}"
            )
        ids = [source.id for source in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("knowledge base source ids must be unique")
        action_paths = {s.path for s in self.sources if s.enabled and s.kind == "action"}
        if "originals_only" not in self.model_fields_set:
            self.originals_only = bool(action_paths) and action_paths <= {"new", "legacy"}
        if self.originals_only and not action_paths <= {"new", "legacy"}:
            raise ValueError("originals_only 仅支持 new / legacy 作为动作来源")
        if not self.action_root.is_dir():
            raise ValueError(f"action_root does not exist or is not a directory: {self.action_root}")
        return self

    def resolve_source_roots(
        self,
    ) -> tuple[list[ResolvedSourceRoot], list[tuple[str, str, str]]]:
        """解析需要导入动作节点的来源目录（仅包含 kind='action'）。"""
        return self._resolve_roots(kind_filter="action")

    def resolve_collection_roots(
        self,
    ) -> tuple[list[ResolvedSourceRoot], list[tuple[str, str, str]]]:
        """解析需要导入故事集/动作组的来源目录（kind='collection' 或 collection=True）。"""
        return self._resolve_roots(kind_filter="collection")

    def _resolve_roots(
        self,
        *,
        kind_filter: Literal["action", "collection"],
    ) -> tuple[list[ResolvedSourceRoot], list[tuple[str, str, str]]]:
        roots: list[ResolvedSourceRoot] = []
        issues: list[tuple[str, str, str]] = []
        seen: dict[str, str] = {}
        logical_action_root = _lexical_abspath(self.action_root)
        for source in self.sources:
            if not source.enabled:
                continue
            if kind_filter == "action" and source.kind != "action":
                continue
            if kind_filter == "collection" and not (source.kind == "collection" or source.collection):
                continue
            candidates: list[Path]
            if source.path:
                candidates = [logical_action_root / source.path]
            else:
                candidates = sorted(
                    (path for path in logical_action_root.glob(source.pattern or "")
                     if not (path.is_relative_to(logical_action_root / "legacy")
                             and is_legacy_source(logical_action_root / "legacy")) and path.is_dir()),
                    key=lambda path: path.name.casefold(),
                )
                if not candidates:
                    issues.append((source.id, source.pattern or "", "source_missing"))
            for candidate in candidates:
                logical = _lexical_abspath(candidate)
                _ensure_within_root(logical, logical_action_root)
                if not logical.is_dir():
                    relative = logical.relative_to(logical_action_root).as_posix()
                    issues.append((source.id, relative, "source_missing"))
                    continue
                dedupe_key = os.path.normcase(str(logical))
                if dedupe_key in seen:
                    issues.append(
                        (
                            source.id,
                            logical.relative_to(logical_action_root).as_posix(),
                            "duplicate_source_match",
                        )
                    )
                    continue
                seen[dedupe_key] = source.id
                roots.append(
                    ResolvedSourceRoot(
                        root_id=source.id,
                        path=logical,
                        kind=source.kind,
                        collection=source.collection,
                    )
                )
        return roots, issues


def load_knowledge_base_config(path: str | Path, *, cwd: Path | None = None) -> KnowledgeBaseConfig:
    # The caller's directory locates the file only. Values inside the file must
    # resolve identically for --config, environment variables and discovery.
    config_path = _resolve_config_path(path, cwd or Path.cwd(), "config")
    with config_path.open("r", encoding="utf-8") as stream:
        raw = yaml.safe_load(stream) or {}
    if not isinstance(raw, dict):
        raise TypeError(f"knowledge base config must be a YAML mapping: {config_path}")
    base_dir = config_path.parent
    if _looks_like_app_config(raw):
        project = base_dir.parent if base_dir.name.casefold() == "configs" else base_dir
        return _derive_from_app_config_raw(config_path, raw, base=project)
    action_root = _resolve_config_path(raw.get("action_root"), base_dir, "action_root")
    catalog_dir = _resolve_config_path(raw.get("catalog_dir"), base_dir, "catalog_dir")
    payload = dict(raw)
    payload.update(
        action_root=action_root,
        catalog_dir=catalog_dir,
        config_path=config_path,
    )
    return KnowledgeBaseConfig.model_validate(payload)


def load_default_knowledge_base_config(
    config_path: str | Path | None = None,
    *,
    cwd: Path | None = None,
) -> KnowledgeBaseConfig:
    """按显式路径 -> 环境变量 -> configs/knowledge_base.yaml -> 应用配置自动推导加载 KB 配置。"""
    base = _lexical_abspath(cwd or Path.cwd())
    if config_path is not None:
        return load_knowledge_base_config(config_path, cwd=base)

    env_kb = os.environ.get(KB_CONFIG_ENV_VAR, "").strip()
    if env_kb:
        return load_knowledge_base_config(env_kb, cwd=base)

    for rel in DEFAULT_KB_CONFIGS:
        candidate = base / rel
        if candidate.is_file():
            return load_knowledge_base_config(candidate)

    env_app = os.environ.get(APP_CONFIG_ENV_VAR, "").strip()
    if env_app:
        candidate = _resolve_config_path(env_app, base, APP_CONFIG_ENV_VAR)
        if candidate.is_file():
            return load_knowledge_base_config(candidate)

    for rel in DEFAULT_APP_CONFIGS:
        candidate = base / rel
        if candidate.is_file():
            return load_knowledge_base_config(candidate)
    raise FileNotFoundError(
        "未找到知识库配置（configs/knowledge_base.yaml）或应用配置（configs/local.yaml），"
        "请通过 --config 指定知识库配置文件"
    )


def _looks_like_app_config(raw: dict[str, object]) -> bool:
    if raw.get("schema") == KNOWLEDGE_BASE_SCHEMA or raw.get("action_root"):
        return False
    legacy = raw.get("legacy")
    return isinstance(legacy, dict) and bool(legacy.get("design_root"))


def _derive_from_app_config_raw(
    app_config_path: Path,
    raw: dict[str, object],
    *,
    base: Path,
) -> KnowledgeBaseConfig:
    legacy = raw.get("legacy") or {}
    if not isinstance(legacy, dict):
        legacy = {}
    design_root_raw = legacy.get("design_root")
    if not design_root_raw:
        raise ValueError(f"应用配置缺少 legacy.design_root，无法自动推导动作库路径: {app_config_path}")
    design_root = _resolve_config_path(design_root_raw, base, "legacy.design_root")
    action_root = _lexical_abspath(design_root / "动作改2")

    runtime = raw.get("runtime") or {}
    if not isinstance(runtime, dict):
        runtime = {}
    cache_dir_raw = runtime.get("cache_dir") or "cache"
    cache_dir = _resolve_config_path(cache_dir_raw, base, "runtime.cache_dir")
    catalog_dir = _lexical_abspath(cache_dir / "action_catalog")

    sources = [{"id": "action_new", "path": "new"}]
    # Only pre-migration installations have independent st_* folders and no legacy mount.
    standalone = (
        not os.path.lexists(action_root / "legacy")
        and not (action_root / "legacy_manifest.json").exists()
        and not (action_root / "legacy_category_view_manifest.json").exists()
        and any(p.is_dir() for p in action_root.glob("st_*"))
    )
    if standalone:
        sources.append({"id": "legacy_action_folders", "pattern": "st_*", "collection": True})
        sources.append({"id": "new_story_sets", "pattern": "stn_*", "kind": "collection"})
    else:
        sources.append({"id": "action_legacy", "path": "legacy"})
    return KnowledgeBaseConfig.model_validate(
        {
            "schema": KNOWLEDGE_BASE_SCHEMA,
            "action_root": action_root,
            "catalog_dir": catalog_dir,
            "sources": sources,
            "originals_only": not standalone,
            "config_path": _lexical_abspath(app_config_path),
        }
    )


def _resolve_config_path(value: object, base_dir: Path, field_name: str) -> Path:
    if value is None or not str(value).strip():
        raise ValueError(f"knowledge base config requires {field_name}")
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return _lexical_abspath(path)


def _lexical_abspath(path: Path) -> Path:
    """规范化绝对路径并消解 `..`，但不跟随 symlink/Windows Junction，保留逻辑目录归属。"""
    return Path(os.path.normpath(os.path.abspath(str(path))))


def _ensure_within_root(path: Path, root: Path) -> None:
    logical_path = _lexical_abspath(path)
    logical_root = _lexical_abspath(root)
    try:
        logical_path.relative_to(logical_root)
    except ValueError as exc:
        raise ValueError(f"knowledge base source escapes action_root: {path}") from exc
