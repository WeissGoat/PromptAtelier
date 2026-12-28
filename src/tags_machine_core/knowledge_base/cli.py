from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pydantic import ValidationError

from tags_machine_core.logging_config import get_logger

from .catalog import CatalogStore
from .config import KnowledgeBaseConfig, load_default_knowledge_base_config
from .folding import DEFAULT_FOLD_THRESHOLD
from .importer import import_catalog
from .paging import DEFAULT_MAX_CHARS, render_action_page, search_session, serialize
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
    show_actions,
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
    search_parser.add_argument("query", nargs="*", help="和 --text 合并查询，每个关键词都必须命中")
    search_parser.add_argument("--text", help="多个关键词取交集，零命中时可手动减少次要词再查")
    search_parser.add_argument("--limit", type=int, default=10)
    _add_action_view(search_parser)
    search_parser.add_argument(
        "--max-per-group",
        type=int,
        default=2,
        help="先折叠，再优先展示每个动作组或作品系列的前几条代表动作（默认 2，传 0 关闭）",
    )
    search_parser.add_argument("--min-star", type=int, choices=(1, 2, 3, 4, 5), help="最低星级过滤（1~5）")
    classify_group = search_parser.add_mutually_exclusive_group()
    classify_group.add_argument("--missing-classify", action="store_true", help="只看缺少 classify.yaml 的节点")
    classify_group.add_argument("--classified-only", action="store_true", help="只看已有 classify.yaml 的节点")
    search_parser.add_argument("--clean-only", action="store_true", help="过滤掉含旧版权重语法或画风残留的节点")
    search_parser.add_argument("--all-sources", action="store_true", help=argparse.SUPPRESS)
    search_parser.add_argument("--include-empty", action="store_true")
    search_parser.set_defaults(func=cmd_search)

    show_parser = commands.add_parser("show", parents=parents, help="Show one or more exact action refs")
    _add_common(show_parser)
    show_parser.add_argument("ref", nargs="+", help="传多个 ref 时固定返回批量结构，按原始 ref 去重并保留首次出现顺序")
    show_parser.add_argument("--raw", action="store_true", help="Read and return full raw YAML/tags.txt from disk")
    show_parser.set_defaults(func=cmd_show)

    collections_parser = commands.add_parser(
        "collections",
        parents=parents,
        help="List and search action groups / story sets (stn_*, st_* and story*)",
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
    _add_action_view(related)
    related.set_defaults(func=cmd_related)

    show_col_parser = commands.add_parser(
        "show-collection",
        parents=parents,
        help="Show ordered members of one action group / story set",
    )
    _add_common(show_col_parser)
    show_col_parser.add_argument("ref")
    show_col_parser.add_argument("--limit", type=int, default=30, help="最多返回的成员数（默认 30，避免大组刷屏）")
    _add_action_view(show_col_parser)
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
    similar_parser.add_argument("--mode", choices=("similar", "diverse", "duplicate"), default="similar",
                                help="duplicate 默认将输入相似度下限提高到 0.80，展开用 --full")
    _add_action_view(similar_parser)
    for field in ("source", "collection", "category"):
        similar_parser.add_argument(f"--{field}", action="append")
    similar_parser.add_argument("--max-sim", type=float, default=1.0, help="最高 Jaccard 相似度（默认 1.0）")
    similar_parser.add_argument("--limit", type=int, default=10, help="最多返回条数（默认 10）")
    similar_parser.add_argument("--cross-collection", action="store_true", help="排除与目标 ref 同属一个动作组的连拍帧")
    similar_parser.add_argument("--all-sources", action="store_true", help=argparse.SUPPRESS)
    similar_parser.set_defaults(func=cmd_similar)

    status_parser = commands.add_parser(
        "status",
        parents=parents,
        help="Show KB build status, hygiene summary, and staleness check",
    )
    _add_common(status_parser)
    status_parser.set_defaults(func=cmd_status)


def _add_action_view(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(action_list=True)
    parser.add_argument("--offset", type=int, default=0, help="从 0 起算，默认按代表项分页，--full 按原始结果分页")
    parser.add_argument("--all", dest="show_all", action="store_true", help="取消条数和默认字符限制，仍遵守显式 --max-chars")
    parser.add_argument("--session", help="同一选材任务复用会话名，跳过已返回的动作和变体。继续搜索时从 0 开始")
    parser.add_argument("--exclude-ref", action="append", default=[], help="排除原始 ref 或对应视图路径，可重复指定")
    parser.add_argument(
        "--max-chars", type=int,
        help=f"每页字符预算（默认 {DEFAULT_MAX_CHARS}），首条超限时仍保留全文和全部变体",
    )
    parser.add_argument("--full", action="store_true", help="关闭折叠，按原始命中逐条分页。--all --full 取所有页")
    parser.add_argument(
        "--fold-threshold", "--dedup-threshold", type=float, default=DEFAULT_FOLD_THRESHOLD,
        help="候选之间的正向标签相似度达到该值时折叠，范围 (0, 1]，默认 %(default)s",
    )
    # Earlier agent scripts passed --compact. It no longer changes the result fields.
    parser.add_argument("--compact", action="store_true", help=argparse.SUPPRESS)
    parser.epilog = (
        "默认按相似度折叠，variants 中仅返回 ref、similarity 和正向词 diff。两种模式都不返回负向词。"
        "继续翻页时将 next_offset 传给 --offset，null 表示结束。"
    )


def cmd_import(args: argparse.Namespace) -> int:
    return _run(args, lambda config: import_catalog(config).model_dump(by_alias=True, mode="json"))


def cmd_audit(args: argparse.Namespace) -> int:
    return _run(args, lambda config: audit_catalog(CatalogStore.from_config(config).open_current()))


def cmd_facets(args: argparse.Namespace) -> int:
    return _run(args, lambda config: build_facets(CatalogStore.from_config(config).open_current()))


def cmd_search(args: argparse.Namespace) -> int:
    def execute(catalog, **view):
        has_classify = False if args.missing_classify else (True if args.classified_only else None)
        text_parts = [part.strip() for part in (args.query or []) if part and part.strip()]
        if args.text and args.text.strip():
            text_parts.append(args.text.strip())
        merged_text = " ".join(text_parts) or None
        filters = ActionSearchFilters(
            source=args.source,
            collection=args.collection,
            category=args.category,
            **view,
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
            text=merged_text,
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
        lambda config: show_actions(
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
    return _run(args, lambda catalog, **view: related_actions(
        catalog, args.ref, by=args.by, collection=args.collection, neighbors=args.neighbors, **view,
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
    return _run(args, lambda catalog, **view: show_collection(catalog, args.ref, **view))


def cmd_similar(args: argparse.Namespace) -> int:
    return _run(
        args,
        lambda catalog, **view: find_similar_actions(
            catalog,
            ref=args.ref,
            tags=args.tags,
            min_sim=args.min_sim,
            max_sim=args.max_sim,
            mode=args.mode,
            source=args.source,
            collection=args.collection,
            category=args.category,
            **view,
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
        help="知识库配置或应用配置。省略时按 $TAGS_MACHINE_KB_CONFIG、configs/knowledge_base.yaml、$TAGS_MACHINE_CONFIG、默认应用配置查找",
    )
    parser.add_argument("--format", default="json", choices=("json", "yaml"))


def _run(args: argparse.Namespace, operation) -> int:
    try:
        config = load_default_knowledge_base_config(args.config)
        if getattr(args, "action_list", False):
            _run_action_list(args, config, operation)
        else:
            payload = operation(config)
            _write_text(serialize(payload, args.format, compact=args.kb_command == "show"))
        return 0
    except (FileNotFoundError, KeyError, TypeError, ValueError, ValidationError, OSError) as exc:
        logger.error("knowledge base command failed: %s", exc)
        print(f"knowledge base command failed: {exc}", file=sys.stderr)
        return 2


def _run_action_list(args: argparse.Namespace, config: KnowledgeBaseConfig, operation) -> None:
    max_chars = args.max_chars
    if max_chars is not None and max_chars < 1:
        raise ValueError("--max-chars 必须是正整数")
    if max_chars is None and not args.show_all:
        max_chars = DEFAULT_MAX_CHARS
    with search_session(config, args.session) as seen:
        catalog = CatalogStore.from_config(config).open_current()
        payload = operation(
            catalog, limit=None if args.show_all else args.limit, offset=args.offset,
            full=args.full, fold_threshold=args.fold_threshold,
            exclude_refs=tuple(args.exclude_ref), seen_refs=frozenset(seen) if seen is not None else None,
        )
        text, returned = render_action_page(
            payload, args.format, max_chars=max_chars, session=args.session, seen=seen,
        )
        _write_text(text)
        if seen is not None:
            sys.stdout.flush()
            seen.update(returned)


def _write_text(text: str) -> None:
    # Windows text streams expand LF to CRLF after page sizing, especially for YAML.
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is None:
        sys.stdout.write(text)
    else:
        sys.stdout.flush()
        buffer.write(text.encode("utf-8"))
