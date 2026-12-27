from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from tags_machine_core.logging_config import get_logger

from .catalog import CatalogStore
from .config import load_default_knowledge_base_config
from .importer import import_catalog
from .query import (
    ActionSearchFilters,
    audit_catalog,
    build_facets,
    catalog_status,
    find_similar_actions,
    list_categories,
    list_collections,
    related_actions,
    search_actions,
    show_action,
    show_collection,
)

logger = get_logger(__name__)


def add_knowledge_base_subparser(
    subparsers: argparse._SubParsersAction,
    *,
    output_parent: argparse.ArgumentParser | None = None,
) -> None:
    kb = subparsers.add_parser("kb", help="Import and query the action knowledge base (SQLite + FTS5)")
    commands = kb.add_subparsers(dest="kb_command")
    parents = [output_parent] if output_parent is not None else []

    import_parser = commands.add_parser("import", parents=parents, help="Build the SQLite action Catalog")
    _add_common(import_parser)
    import_parser.set_defaults(func=cmd_import)

    audit_parser = commands.add_parser("audit", parents=parents, help="Show Catalog warnings")
    _add_common(audit_parser)
    audit_parser.set_defaults(func=cmd_audit)

    facets_parser = commands.add_parser("facets", parents=parents, help="Count Catalog facets")
    _add_common(facets_parser)
    facets_parser.set_defaults(func=cmd_facets)

    search_parser = commands.add_parser("search", parents=parents, help="Search action Catalog")
    _add_common(search_parser)
    for field in (
        "source",
        "collection",
        "category",
        "phase",
        "species",
        "cast",
        "domain",
        "subtype",
        "pose",
        "environment",
        "tone",
        "flags",
        "clothing",
        "character-scope",
    ):
        search_parser.add_argument(f"--{field}", action="append")
    search_parser.add_argument("--text")
    search_parser.add_argument("--limit", type=int, default=10)
    search_parser.add_argument("--offset", type=int, default=0)
    search_parser.add_argument("--all", dest="show_all", action="store_true", help="显示全部匹配动作")
    search_parser.add_argument("--compact", action="store_true", help="只返回动作摘要和关系")
    search_parser.add_argument(
        "--max-per-group",
        type=int,
        default=2,
        help="同一故事集/作品前缀最多优先返回的代表条数（默认 2 防连拍刷屏，传 0 关闭）",
    )
    search_parser.add_argument("--min-star", type=int, choices=(1, 2, 3, 4, 5), help="最低星级过滤（1~5）")
    classify_group = search_parser.add_mutually_exclusive_group()
    classify_group.add_argument("--missing-classify", action="store_true", help="只看缺少 classify.yaml 的节点")
    classify_group.add_argument("--classified-only", action="store_true", help="只看已有 classify.yaml 的节点")
    search_parser.add_argument("--clean-only", action="store_true", help="过滤掉含旧版权重语法或画风残留的节点")
    search_parser.add_argument("--all-sources", action="store_true")
    search_parser.add_argument("--include-empty", action="store_true")
    search_parser.set_defaults(func=cmd_search)

    show_parser = commands.add_parser("show", parents=parents, help="Show one exact action ref")
    _add_common(show_parser)
    show_parser.add_argument("ref")
    show_parser.add_argument("--raw", action="store_true", help="Read and return full raw YAML/tags.txt from disk")
    show_parser.set_defaults(func=cmd_show)

    collections_parser = commands.add_parser(
        "collections",
        parents=parents,
        help="List and search action groups / story sets (stn_* and st_*)",
    )
    _add_common(collections_parser)
    collections_parser.add_argument("--text")
    collections_parser.add_argument("--kind", choices=("stn", "st", "story"))
    collections_parser.add_argument("--domain", action="append")
    collections_parser.add_argument("--cast", action="append")
    collections_parser.add_argument("--limit", type=int, default=30)
    collections_parser.add_argument("--include-empty", action="store_true")
    collections_parser.set_defaults(func=cmd_collections)

    categories = commands.add_parser("categories", parents=parents, help="按来源和动作属性查询分类目录及成员数")
    _add_common(categories)
    for field in ("source", "cast", "domain", "collection"):
        categories.add_argument(f"--{field}", action="append")
    categories.add_argument("--text", help="分类目录名关键词")
    categories.add_argument("--limit", type=int, default=30)
    categories.add_argument("--offset", type=int, default=0)
    categories.set_defaults(func=cmd_categories)

    related = commands.add_parser("related", parents=parents, help="查同分类、同动作组或相邻成员")
    _add_common(related)
    related.add_argument("ref")
    related.add_argument("--by", choices=("category", "collection"))
    related.add_argument("--collection", help="限定到其中一个动作组")
    related.add_argument("--neighbors", type=int, help="每次出现位置前后各 N 个成员")
    related.add_argument("--limit", type=int, default=10)
    related.add_argument("--compact", action="store_true")
    related.set_defaults(func=cmd_related)

    show_col_parser = commands.add_parser(
        "show-collection",
        parents=parents,
        help="Show ordered members of one action group / story set",
    )
    _add_common(show_col_parser)
    show_col_parser.add_argument("ref")
    show_col_parser.add_argument("--limit", type=int, default=30, help="最多返回的成员数（默认 30，避免大组刷屏）")
    show_col_parser.add_argument("--offset", type=int, default=0, help="从第几个成员开始分页（0-based，默认 0）")
    show_col_parser.add_argument("--all", dest="show_all", action="store_true", help="返回全部成员（忽略 --limit）")
    show_col_parser.set_defaults(func=cmd_show_collection)

    similar_parser = commands.add_parser(
        "similar",
        parents=parents,
        help="Find similar actions by ref or raw tags (Jaccard on normalized tags)",
    )
    _add_common(similar_parser)
    similar_parser.add_argument("ref", nargs="?", default=None, help="已有动作节点 ref（与 --tags 二选一）")
    similar_parser.add_argument("--tags", default=None, help="直接传一段正向标签文本查重/找相似动作（与 ref 二选一）")
    similar_parser.add_argument("--min-sim", type=float, help="最低相似度（默认 0.40，查重 0.80）")
    similar_parser.add_argument("--mode", choices=("similar", "diverse", "duplicate"), default="similar")
    similar_parser.add_argument("--dedup-threshold", type=float, default=0.8, help="diverse 模式的结果间去重阈值")
    similar_parser.add_argument("--compact", action="store_true")
    for field in ("source", "collection", "category"):
        similar_parser.add_argument(f"--{field}", action="append")
    similar_parser.add_argument("--max-sim", type=float, default=1.0, help="最高 Jaccard 相似度（默认 1.0）")
    similar_parser.add_argument("--limit", type=int, default=10, help="最多返回条数（默认 10）")
    similar_parser.add_argument("--cross-collection", action="store_true", help="排除与目标 ref 同属一个动作组的连拍帧")
    similar_parser.add_argument("--all-sources", action="store_true")
    similar_parser.set_defaults(func=cmd_similar)

    status_parser = commands.add_parser(
        "status",
        parents=parents,
        help="Show KB build status, hygiene summary, and staleness check",
    )
    _add_common(status_parser)
    status_parser.set_defaults(func=cmd_status)


def cmd_import(args: argparse.Namespace) -> int:
    return _run(args, lambda config: import_catalog(config).model_dump(by_alias=True, mode="json"))


def cmd_audit(args: argparse.Namespace) -> int:
    return _run(args, lambda config: audit_catalog(CatalogStore.from_config(config).open_current()))


def cmd_facets(args: argparse.Namespace) -> int:
    return _run(args, lambda config: build_facets(CatalogStore.from_config(config).open_current()))


def cmd_search(args: argparse.Namespace) -> int:
    def execute(config):
        catalog = CatalogStore.from_config(config).open_current()
        has_classify = False if args.missing_classify else (True if args.classified_only else None)
        filters = ActionSearchFilters(
            source=args.source,
            collection=args.collection,
            category=args.category,
            compact=args.compact,
            offset=args.offset,
            phase=args.phase,
            species=args.species,
            cast=args.cast,
            domain=args.domain,
            subtype=args.subtype,
            pose=args.pose,
            environment=args.environment,
            tone=args.tone,
            flags=args.flags,
            clothing=args.clothing,
            character_scope=args.character_scope,
            text=args.text,
            limit=max(1, catalog.manifest.record_count) if args.show_all else args.limit,
            max_per_group=args.max_per_group,
            min_star=args.min_star,
            has_classify=has_classify,
            clean_only=args.clean_only,
            all_sources=args.all_sources,
            include_empty=args.include_empty,
        )
        return search_actions(catalog, filters)

    return _run(args, execute)


def cmd_show(args: argparse.Namespace) -> int:
    return _run(
        args,
        lambda config: show_action(
            CatalogStore.from_config(config).open_current(),
            args.ref,
            compact=not args.raw,
        ),
    )


def cmd_categories(args: argparse.Namespace) -> int:
    return _run(args, lambda config: list_categories(
        CatalogStore.from_config(config).open_current(), source=args.source, cast=args.cast,
        collection=args.collection, domain=args.domain, text=args.text, limit=args.limit, offset=args.offset,
    ))


def cmd_related(args: argparse.Namespace) -> int:
    return _run(args, lambda config: related_actions(
        CatalogStore.from_config(config).open_current(), args.ref, by=args.by,
        collection=args.collection, neighbors=args.neighbors, limit=args.limit, compact=args.compact,
    ))


def cmd_collections(args: argparse.Namespace) -> int:
    return _run(
        args,
        lambda config: list_collections(
            CatalogStore.from_config(config).open_current(),
            text=args.text,
            kind=args.kind,
            domain=args.domain,
            cast=args.cast,
            limit=args.limit,
            include_empty=args.include_empty,
        ),
    )


def cmd_show_collection(args: argparse.Namespace) -> int:
    return _run(
        args,
        lambda config: show_collection(
            CatalogStore.from_config(config).open_current(),
            args.ref,
            limit=None if args.show_all else args.limit,
            offset=args.offset,
        ),
    )


def cmd_similar(args: argparse.Namespace) -> int:
    return _run(
        args,
        lambda config: find_similar_actions(
            CatalogStore.from_config(config).open_current(),
            ref=args.ref,
            tags=args.tags,
            min_sim=args.min_sim,
            max_sim=args.max_sim,
            mode=args.mode,
            dedup_threshold=args.dedup_threshold,
            source=args.source,
            collection=args.collection,
            category=args.category,
            compact=args.compact,
            limit=args.limit,
            cross_collection=args.cross_collection,
            all_sources=args.all_sources,
        ),
    )


def cmd_status(args: argparse.Namespace) -> int:
    return _run(args, catalog_status)


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="知识库配置文件；省略时按 $TAGS_MACHINE_KB_CONFIG -> configs/knowledge_base.yaml -> configs/local.yaml 自动推导",
    )
    parser.add_argument("--format", default="json", choices=("json", "yaml"))


def _run(args: argparse.Namespace, operation) -> int:
    try:
        config = load_default_knowledge_base_config(args.config)
        payload = operation(config)
        _print_payload(payload, args.format, compact=getattr(args, "compact", False))
        return 0
    except (FileNotFoundError, KeyError, TypeError, ValueError, ValidationError, OSError) as exc:
        logger.error("knowledge base command failed: %s", exc)
        print(f"knowledge base command failed: {exc}", file=sys.stderr)
        return 2


def _print_payload(payload: dict[str, Any], output_format: str, *, compact: bool = False) -> None:
    if output_format == "yaml":
        text = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
    elif compact:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(payload, ensure_ascii=False, indent=2)
    try:
        print(text, end="" if text.endswith("\n") else "\n")
    except UnicodeEncodeError:
        sys.stdout.buffer.write(text.encode("utf-8"))
        if not text.endswith("\n"):
            sys.stdout.buffer.write(b"\n")
