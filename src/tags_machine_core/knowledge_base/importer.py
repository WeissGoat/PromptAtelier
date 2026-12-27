from __future__ import annotations

import hashlib
import os
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import yaml

from tags_machine_core.logging_config import get_logger
from tags_machine_core.nodes.action_legacy import is_legacy_source
from tags_machine_core.nodes.tags_text import negative_tags, split_tags_text

from .catalog import CatalogStore
from .legacy_identity import matches_legacy_id
from .config import KnowledgeBaseConfig, ResolvedSourceRoot, _lexical_abspath
from .models import (
    ActionCatalogItem,
    CatalogActionSummary,
    CatalogCollection,
    CatalogCollectionItem,
    CatalogFiles,
    CatalogManifest,
    CatalogSource,
    CatalogWarning,
    KnowledgeBaseImportResult,
    Membership,
)
from .views import read_views, retain_aliases
from .normalization import (
    canonicalize_prompt_tags,
    detect_hygiene_flags,
    extract_star_rating,
    normalize_classification,
    normalize_meta,
    stable_json_hash,
    star_quality_rank,
)

logger = get_logger(__name__)
NODE_FILENAMES = ("tags.txt", "classify.yaml", "meta.yaml")
_NODE_FILENAME_SET = frozenset(NODE_FILENAMES)
_LEADING_NUMBER_RE = re.compile(r"^(\d+)[_\-\s]*")


def _original_status(node: Path) -> tuple[Path, bool | None]:
    """A view export cannot turn an unclassified source into a searchable action."""
    if (node / "classify.yaml").is_file():
        return node, True
    if (node / "tags.txt").is_file() or (node / "meta.yaml").is_file():
        return node, False
    return node, None


def _original_nodes(root: Path):
    # Stat the entries once. Windows directory listings already carry reparse attributes.
    with os.scandir(root) as entries:
        for entry in entries:
            if entry.name.startswith(".") or entry.name in {"new_repeat", "repeat", "_views"}:
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            if os.name == "nt" and entry.stat(follow_symlinks=False).st_file_attributes & 0x400:
                continue
            yield Path(entry.path)


def import_catalog(config: KnowledgeBaseConfig) -> KnowledgeBaseImportResult:
    started = time.monotonic()
    logical_action_root = _lexical_abspath(config.action_root)
    source_roots, source_issues = config.resolve_source_roots()
    collection_roots, collection_issues = config.resolve_collection_roots()
    logger.info(
        "knowledge base import config=%s action_roots=%d collection_roots=%d",
        config.config_path,
        len(source_roots),
        len(collection_roots),
    )
    warnings: list[CatalogWarning] = []
    seen_source_issue: set[tuple[str, str, str]] = set()
    for root_id, relative_path, code in (*source_issues, *collection_issues):
        key = (root_id, relative_path, code)
        if key in seen_source_issue:
            continue
        seen_source_issue.add(key)
        warnings.append(
            CatalogWarning(
                ref=relative_path,
                code=code,
                message=(
                    f"source {root_id!r} 未找到: {relative_path}"
                    if code == "source_missing"
                    else f"source {root_id!r} 重复命中: {relative_path}"
                ),
                details={"root_id": root_id},
            )
        )

    discovered: list[tuple[str, Path]] = []
    skipped: Counter[str] = Counter()
    for source_root in source_roots:
        if config.originals_only:
            with ThreadPoolExecutor() as pool:
                for node, classified in pool.map(_original_status, _original_nodes(source_root.path)):
                    if classified:
                        discovered.append((source_root.root_id, node))
                    elif classified is False:
                        skipped[source_root.path.name] += 1
            continue
        for node_dir in _discover_node_dirs(source_root.path):
            discovered.append((source_root.root_id, node_dir))
    discovered.sort(key=lambda value: value[1].relative_to(logical_action_root).as_posix())
    logger.info("knowledge base discovered action nodes=%d", len(discovered))
    if config.originals_only and not discovered and source_issues:
        raise ValueError("没有可读的动作来源，未切换知识库索引")

    # 物理目录去重（若不同 action 来源通过 Junction 指向同一物理目录，优先保留 new/）。
    deduped_discovered: list[tuple[str, Path, str]] = []
    realpath_owner: dict[str, tuple[int, str, int]] = {}
    resolved_roots = {s.path: s.path.resolve() for s in source_roots} if config.originals_only else {}
    for root_id, node_dir in discovered:
        ref = node_dir.relative_to(logical_action_root).as_posix()
        tier = _source_tier(ref)
        # Original children cannot themselves be junctions. Resolve each mount just once.
        if config.originals_only:
            rp = os.path.normcase(str(resolved_roots[node_dir.parent] / node_dir.name))
        else:
            rp = os.path.normcase(os.path.realpath(node_dir))
        existing = realpath_owner.get(rp)
        if existing is not None:
            prev_tier, prev_ref, prev_idx = existing
            if tier < prev_tier:
                deduped_discovered[prev_idx] = (root_id, node_dir, rp)
                realpath_owner[rp] = (tier, ref, prev_idx)
            continue
        realpath_owner[rp] = (tier, ref, len(deduped_discovered))
        deduped_discovered.append((root_id, node_dir, rp))

    items: list[ActionCatalogItem] = []
    item_warnings: dict[str, list[CatalogWarning]] = defaultdict(list)
    item_prompt_keys: dict[str, str] = {}
    realpath_to_ref: dict[str, str] = {}

    def read_discovered(entry: tuple[str, Path, str]):
        root_id, node_dir, rp = entry
        item, current_warnings, prompt_key = _read_catalog_item(
            logical_action_root=logical_action_root,
            root_id=root_id,
            node_dir=node_dir,
        )
        return item, current_warnings, prompt_key, rp

    # 每个动作目录完全独立，线程池主要用于覆盖 Windows 上大量小文件读取延迟。
    with ThreadPoolExecutor() as executor:
        parsed_items = executor.map(read_discovered, deduped_discovered)
        for item, current_warnings, prompt_key, rp in parsed_items:
            if config.originals_only and not item.has_classify:
                raise ValueError(f"{item.ref} 的 classify.yaml 在导入期间被移除，请重新导入")
            items.append(item)
            item_warnings[item.ref].extend(current_warnings)
            item_prompt_keys[item.ref] = prompt_key
            realpath_to_ref[rp] = item.ref
            logger.trace("knowledge base imported ref=%s hash=%s", item.ref, item.files.content_hash)

    item_by_ref = {item.ref: item for item in items}
    groups = {}
    if config.originals_only:
        groups, claimed = read_views(logical_action_root, realpath_to_ref, item_by_ref)
        retain_aliases(config, item_by_ref, claimed)
    collections = _build_collections(
        logical_action_root=logical_action_root,
        collection_roots=collection_roots,
        realpath_to_ref=realpath_to_ref,
        item_by_ref=item_by_ref,
        groups=groups,
    )

    _apply_aliases(items, item_warnings, item_prompt_keys)
    _detect_duplicate_prompts(items, item_warnings)
    for item in items:
        item.collections = sorted(set(item.collections))
        item.path_aliases.sort()
        item.warnings = _dedupe_preserve([warning.code for warning in item_warnings[item.ref]])
        warnings.extend(item_warnings[item.ref])
    warnings.sort(key=lambda warning: (warning.ref, warning.file or "", warning.code, warning.message))
    items.sort(key=lambda item: item.ref)
    collections.sort(key=lambda col: col.ref)

    catalog_payload = {
        "storage_format": "sqlite/v2",
        "relation_version": 1,
        "originals_only": config.originals_only,
        "action_root": str(logical_action_root),
        "skipped_unclassified": dict(skipped),
        "items": [item.model_dump(by_alias=True, mode="json") for item in items],
        "collections": [col.model_dump(mode="json") for col in collections],
        "warnings": [warning.model_dump(mode="json") for warning in warnings],
    }
    catalog_hash = stable_json_hash(catalog_payload)
    alias_group_count = len({item.alias_group for item in items})
    manifest = CatalogManifest(
        storage_format="sqlite/v2",
        relation_version=1,
        originals_only=config.originals_only,
        skipped_unclassified=dict(skipped),
        catalog_hash=catalog_hash,
        created_at=datetime.now(UTC).isoformat(),
        action_root=str(logical_action_root),
        config_path=str(config.config_path),
        source_roots=[
            {
                "root_id": source_root.root_id,
                "path": source_root.path.relative_to(logical_action_root).as_posix(),
                "kind": source_root.kind,
            }
            for source_root in _dedupe_roots([*source_roots, *collection_roots])
        ],
        record_count=len(items),
        alias_group_count=alias_group_count,
        collection_count=len(collections),
        warning_count=len(warnings),
    )
    build_dir, reused = CatalogStore.from_config(config).publish(
        catalog_hash=catalog_hash,
        manifest=manifest,
        items=items,
        warnings=warnings,
        collections=collections,
    )
    warning_counts = Counter(warning.code for warning in warnings)
    if warning_counts:
        logger.warning(
            "knowledge base warnings total=%d summary=%s",
            len(warnings),
            dict(sorted(warning_counts.items())),
        )
    logger.info(
        "knowledge base catalog hash=%s records=%d collections=%d reused=%s path=%s elapsed=%.2fs",
        catalog_hash,
        len(items),
        len(collections),
        reused,
        build_dir,
        time.monotonic() - started,
    )
    return KnowledgeBaseImportResult(
        catalog_hash=catalog_hash,
        build_dir=str(build_dir),
        record_count=len(items),
        alias_group_count=alias_group_count,
        collection_count=len(collections),
        warning_count=len(warnings),
        reused_build=reused,
    )


def _source_tier(ref: str) -> int:
    group = ref.split("/", 1)[0]
    return 0 if group == "new" else (2 if group.startswith("pn_legacy_") else 1)


def _dedupe_roots(roots: list[ResolvedSourceRoot]) -> list[ResolvedSourceRoot]:
    seen: set[str] = set()
    result: list[ResolvedSourceRoot] = []
    for root in roots:
        key = os.path.normcase(str(root.path))
        if key not in seen:
            seen.add(key)
            result.append(root)
    return result


def _discover_node_dirs(source_root: Path) -> list[Path]:
    """用 os.scandir 快速发现动作节点目录，跳过只含图片的空壳目录与无关子文件。"""
    result: list[Path] = []
    stack: list[Path] = [source_root]
    while stack:
        current = stack.pop()
        has_node_file = False
        subdirs: list[Path] = []
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.name in _NODE_FILENAME_SET and entry.is_file():
                        has_node_file = True
                    elif entry.is_dir() and not is_legacy_source(current / entry.name):
                        subdirs.append(current / entry.name)
        except OSError:
            continue
        if has_node_file:
            result.append(current)
            continue
        stack.extend(subdirs)
    return sorted(set(result), key=lambda path: path.as_posix())


def _build_collections(
    *,
    logical_action_root: Path,
    collection_roots: list[ResolvedSourceRoot],
    realpath_to_ref: dict[str, str],
    item_by_ref: dict[str, ActionCatalogItem],
    groups: dict[str, dict[str, str | None]],
) -> list[CatalogCollection]:
    collections: list[CatalogCollection] = []
    root_ids = {}
    for root in collection_roots:
        col_dir = root.path
        col_ref = col_dir.relative_to(logical_action_root).as_posix()
        if col_ref in groups:
            continue
        root_ids[col_ref] = root.root_id

        child_dirs: list[Path] = []
        try:
            with os.scandir(col_dir) as entries:
                for entry in entries:
                    if entry.is_dir() and not is_legacy_source(col_dir / entry.name):
                        child_dirs.append(col_dir / entry.name)
        except OSError:
            continue
        groups[col_ref] = {
            child.name: realpath_to_ref.get(os.path.normcase(os.path.realpath(child)))
            for child in child_dirs
        }

    for col_ref, members in sorted(groups.items()):
        col_kind = next((kind for kind in ("stn", "st") if col_ref.startswith(kind + "_")), "collection")
        if col_ref.startswith("story"):
            col_kind = "story"
        col_items: list[CatalogCollectionItem] = []
        domains: Counter[str] = Counter()
        casts: Counter[str] = Counter()
        poses: Counter[str] = Counter()
        tones: Counter[str] = Counter()
        flags: Counter[str] = Counter()
        indexed_count = 0

        for idx, name in enumerate(sorted(members, key=_natural_key), start=1):
            member_ref = f"{col_ref}/{name}"
            action_ref = members[name] if members[name] in item_by_ref else None
            has_action = action_ref is not None
            if has_action and action_ref is not None:
                indexed_count += 1
                action_item = item_by_ref[action_ref]
                action_item.collections.append(col_ref)
                action_item.memberships.append(
                    Membership(ref=col_ref, position=idx, total=len(members), member_ref=member_ref)
                )
                if member_ref != action_ref and member_ref not in action_item.path_aliases:
                    action_item.path_aliases.append(member_ref)
                for value in action_item.classification.domain:
                    domains[value] += 1
                if action_item.classification.cast:
                    casts[action_item.classification.cast] += 1
                for value in action_item.classification.pose:
                    poses[value] += 1
                if action_item.classification.tone:
                    tones[action_item.classification.tone] += 1
                for value in action_item.classification.flags:
                    flags[value] += 1
            col_items.append(
                CatalogCollectionItem(
                    order=idx,
                    name=name,
                    member_ref=member_ref,
                    action_ref=action_ref,
                    has_action=has_action,
                )
            )

        collections.append(
            CatalogCollection(
                ref=col_ref,
                kind=col_kind,
                source_root_id=root_ids.get(col_ref, "action_new" if col_kind == "stn" else "action_legacy"),
                member_count=len(col_items),
                indexed_member_count=indexed_count,
                domains=[k for k, _ in domains.most_common()],
                casts=[k for k, _ in casts.most_common()],
                poses=[k for k, _ in poses.most_common()],
                tones=[k for k, _ in tones.most_common()],
                flags=[k for k, _ in flags.most_common()],
                items=col_items,
            )
        )
    return collections


def _natural_key(name: str) -> tuple[int, str]:
    match = _LEADING_NUMBER_RE.match(name)
    return (int(match.group(1)) if match else 1_000_000, name.casefold())


def _read_catalog_item(
    *,
    logical_action_root: Path,
    root_id: str,
    node_dir: Path,
) -> tuple[ActionCatalogItem, list[CatalogWarning], str]:
    ref = node_dir.relative_to(logical_action_root).as_posix()
    warnings: list[CatalogWarning] = []
    file_bytes: dict[str, bytes | None] = {}
    file_hashes: dict[str, str | None] = {}
    file_exists: dict[str, bool] = {}
    for filename in NODE_FILENAMES:
        path = node_dir / filename
        if not path.is_file():
            file_exists[filename] = False
            file_bytes[filename] = None
            file_hashes[filename] = None
            if filename == "meta.yaml" and ref.startswith("legacy/"):
                # Legacy actions store prompt and classification without optional node metadata.
                continue
            warnings.append(
                CatalogWarning(
                    ref=ref,
                    file=filename,
                    code="missing_file",
                    message=f"缺少 {filename}",
                )
            )
            continue
        file_exists[filename] = True
        try:
            content = path.read_bytes()
        except OSError as exc:
            file_bytes[filename] = None
            file_hashes[filename] = None
            warnings.append(
                CatalogWarning(
                    ref=ref,
                    file=filename,
                    code="parse_error",
                    message=f"无法读取 {filename}: {type(exc).__name__}",
                    details={"errno": getattr(exc, "errno", None)},
                )
            )
            continue
        file_bytes[filename] = content
        file_hashes[filename] = "sha256:" + hashlib.sha256(content).hexdigest()

    classify_raw = _load_yaml(file_bytes["classify.yaml"], ref, "classify.yaml", warnings)
    meta_raw = _load_yaml(file_bytes["meta.yaml"], ref, "meta.yaml", warnings)
    if file_bytes["tags.txt"] is not None:
        try:
            positive, _, extensions = split_tags_text(file_bytes["tags.txt"].decode("utf-8-sig"))
        except UnicodeDecodeError:
            positive, extensions = [], []
            warnings.append(
                CatalogWarning(
                    ref=ref,
                    file="tags.txt",
                    code="parse_error",
                    message="tags.txt 不是有效 UTF-8 文本",
                )
            )
        meta_raw = {
            **(meta_raw if isinstance(meta_raw, dict) else {}),
            "tags": {"action": positive},
            "negative_prompt": negative_tags(extensions),
        }
    classification, classify_warnings = normalize_classification(classify_raw, ref=ref)
    meta, meta_warnings = normalize_meta(meta_raw, ref=ref)
    warnings.extend(classify_warnings)
    warnings.extend(meta_warnings)

    if isinstance(classify_raw, dict):
        schema_version = classify_raw.get("schema_version")
        if schema_version not in (None, 1, "1"):
            warnings.append(
                CatalogWarning(
                    ref=ref,
                    file="classify.yaml",
                    code="schema_mismatch",
                    message=f"不支持 classify schema_version: {schema_version!r}",
                )
            )
        classify_node_id = str(classify_raw.get("node_id") or "").strip()
        if (classify_node_id and classify_node_id not in {ref, node_dir.name}
                and not matches_legacy_id(node_dir, classify_node_id)):
            warnings.append(
                CatalogWarning(
                    ref=ref,
                    file="classify.yaml",
                    code="id_mismatch",
                    message=f"classify node_id {classify_node_id!r} 与 ref {ref!r} 不一致",
                )
            )
    if meta.schema_id and meta.schema_id != "tags-machine.action/v1":
        warnings.append(
            CatalogWarning(
                ref=ref,
                file="meta.yaml",
                code="schema_mismatch",
                message=f"不支持 meta schema: {meta.schema_id!r}",
            )
        )
    if meta.kind and meta.kind != "action":
        warnings.append(
            CatalogWarning(
                ref=ref,
                file="meta.yaml",
                code="kind_mismatch",
                message=f"meta kind 应为 action，实际为 {meta.kind!r}",
            )
        )
    if meta.id and meta.id != node_dir.name:
        warnings.append(
            CatalogWarning(
                ref=ref,
                file="meta.yaml",
                code="id_mismatch",
                message=f"meta id {meta.id!r} 与目录名 {node_dir.name!r} 不一致",
            )
        )
    if classification.clothing and meta.clothing_state and classification.clothing != meta.clothing_state:
        warnings.append(
            CatalogWarning(
                ref=ref,
                file="meta.yaml",
                code="meta_classify_mismatch",
                message="classify.clothing 与 meta.clothing.state 不一致",
                details={
                    "classify": classification.clothing,
                    "meta": meta.clothing_state,
                },
            )
        )
    if not meta.positive_terms:
        warnings.append(
            CatalogWarning(
                ref=ref,
                file="tags.txt" if file_exists["tags.txt"] else "meta.yaml",
                code="empty_action_prompt",
                message="动作节点没有可用的正向提示词",
            )
        )

    content_hash = stable_json_hash(
        {
            name: {"exists": file_exists[name], "hash": file_hashes[name]}
            for name in NODE_FILENAMES
        }
    )
    negative_hash = stable_json_hash(meta.negative_raw)
    positive_text = ", ".join(meta.positive_raw) if meta.positive_raw else ", ".join(meta.positive_terms)
    negative_text = ", ".join(meta.negative_raw) if meta.negative_raw else ", ".join(meta.negative_terms)
    normalized_pos = canonicalize_prompt_tags(positive_text or meta.positive_terms)
    normalized_neg = canonicalize_prompt_tags(negative_text or meta.negative_terms)
    has_legacy_syntax, has_style_noise = detect_hygiene_flags(positive_text, normalized_pos)
    item_id = meta.id or node_dir.name
    star_rating = extract_star_rating(item_id) or extract_star_rating(meta.name)
    prompt_key = (
        stable_json_hash({"positive": normalized_pos, "negative": normalized_neg})
        if normalized_pos
        else content_hash
    )
    item = ActionCatalogItem(
        ref=ref,
        id=item_id,
        source=CatalogSource(
            root_id=root_id,
            relative_path=ref,
            group=ref.split("/", 1)[0],
        ),
        source_tier=_source_tier(ref),
        star_rating=star_rating,
        tag_count=len(meta.positive_terms),
        has_classify=file_exists["classify.yaml"],
        has_legacy_syntax=has_legacy_syntax,
        has_style_noise=has_style_noise,
        normalized_tags=normalized_pos,
        files=CatalogFiles(
            tags_path=f"{ref}/tags.txt" if file_exists["tags.txt"] else None,
            classify_path=f"{ref}/classify.yaml" if file_exists["classify.yaml"] else None,
            meta_path=f"{ref}/meta.yaml" if file_exists["meta.yaml"] else None,
            tags_hash=file_hashes["tags.txt"],
            classify_hash=file_hashes["classify.yaml"],
            meta_hash=file_hashes["meta.yaml"],
            content_hash=content_hash,
        ),
        classification=classification,
        action=CatalogActionSummary(
            name=meta.name or meta.id or node_dir.name,
            description=meta.description,
            character_scope=meta.character_scope,
            clothing_state=meta.clothing_state,
            positive_terms=meta.positive_terms,
            positive_text=positive_text,
            negative_text=negative_text,
            negative_terms_count=len(meta.negative_terms),
            negative_hash=negative_hash,
        ),
        alias_group=prompt_key,
        canonical_ref=ref,
        aliases=[ref],
    )
    return item, warnings, prompt_key


def _load_yaml(
    content: bytes | None,
    ref: str,
    filename: str,
    warnings: list[CatalogWarning],
) -> object:
    if content is None:
        return None
    try:
        text = content.decode("utf-8")
        return yaml.safe_load(text)
    except (UnicodeError, yaml.YAMLError) as exc:
        warnings.append(
            CatalogWarning(
                ref=ref,
                file=filename,
                code="parse_error",
                message=f"解析 {filename} 失败: {exc}",
            )
        )
        return None


def _apply_aliases(
    items: list[ActionCatalogItem],
    warnings: dict[str, list[CatalogWarning]],
    prompt_keys: dict[str, str],
) -> None:
    groups: dict[str, list[ActionCatalogItem]] = defaultdict(list)
    for item in items:
        groups[prompt_keys[item.ref]].append(item)
    for group_key, group_items in groups.items():
        ranked = sorted(
            group_items,
            key=lambda item: (
                item.source_tier,
                -star_quality_rank(item.star_rating),
                1 if "select" in item.source.group.casefold() else 0,
                len(warnings[item.ref]),
                item.ref,
            ),
        )
        canonical_ref = ranked[0].ref
        aliases = sorted(item.ref for item in group_items)
        for item in group_items:
            item.alias_group = group_key
            item.canonical_ref = canonical_ref
            item.aliases = aliases
            if len(aliases) > 1:
                warnings[item.ref].append(
                    CatalogWarning(
                        ref=item.ref,
                        code="duplicate_content",
                        message=f"节点提示词与 {canonical_ref} 完全相同",
                        details={"canonical_ref": canonical_ref, "aliases": aliases},
                    )
                )


def _detect_duplicate_prompts(
    items: list[ActionCatalogItem],
    warnings: dict[str, list[CatalogWarning]],
) -> None:
    prompt_groups: dict[str, list[ActionCatalogItem]] = defaultdict(list)
    for item in items:
        if item.action.positive_terms:
            prompt_groups[stable_json_hash(item.action.positive_terms)].append(item)
    for group_items in prompt_groups.values():
        classification_hashes = {
            stable_json_hash(item.classification.model_dump(mode="json")) for item in group_items
        }
        if len(group_items) < 2 or len(classification_hashes) < 2:
            continue
        refs = sorted(item.ref for item in group_items)
        for item in group_items:
            warnings[item.ref].append(
                CatalogWarning(
                    ref=item.ref,
                    file="meta.yaml",
                    code="duplicate_content",
                    message="动作 prompt 相同但分类不同",
                    details={"refs": refs},
                )
            )


def _dedupe_preserve(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))
