from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

import yaml
from pydantic import AliasChoices, BaseModel, Field, field_validator

from .catalog import (
    CATALOG_DB_FILENAME,
    CatalogDatabase,
    CatalogStore,
    action_search_fields,
    clean_fts_text,
)
from .config import KnowledgeBaseConfig, _lexical_abspath
from .folding import (
    DEFAULT_FOLD_THRESHOLD, ActionPage, Group, TagSet, group_ranked, jaccard,
    positive_text, prioritize_groups,
)
from .models import (
    COLLECTION_LIST_SCHEMA,
    COLLECTION_SHOW_SCHEMA,
    KB_STATUS_SCHEMA,
    SEARCH_RESULT_SCHEMA,
    SIMILAR_RESULT_SCHEMA,
    ActionCatalogItem,
    CatalogCollection,
    CatalogWarning,
    LoadedCatalog,
)
from .normalization import (
    canonicalize_prompt_tags,
    extract_star_rating,
    normalize_search_text,
    star_quality_rank,
)

CatalogHandle = CatalogDatabase | LoadedCatalog
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_FACET_ORDER = (
    "source",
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
    "character_scope",
)
_SERIES_PREFIX_PATTERNS = (
    re.compile(r"^(\d{4}-\d{2}-\d{2}_\d+_.+?)_\d+_"),
    re.compile(r"^(\d{8}_\d{4})_\d+_"),
    re.compile(r"^(\d{8}_\d+)_\d+_"),
)
_CAST_EXACT_ALIASES: dict[str, str] = {
    "1girl": "solo",
    "1 girl": "solo",
    "solo girl": "solo",
    "single": "solo",
    "mf": "1boy1girl",
    "fm": "1boy1girl",
    "ff": "2girls",
    "ffm": "1boy2girls",
    "fmf": "1boy2girls",
    "mff": "1boy2girls",
    "mmf": "multi_boys1girl",
    "fmm": "multi_boys1girl",
    "mfm": "multi_boys1girl",
    "mmff": "multi_boys2girls",
    "ffmm": "multi_boys2girls",
}
_CAST_BOYS_GIRLS_RE = re.compile(
    r"^(?:(?P<boys>\d+|multi)\s*boys?\s*(?P<girls>\d+|multi)\s*girls?"
    r"|(?P<girls2>\d+|multi)\s*girls?\s*(?P<boys2>\d+|multi)\s*boys?"
    r"|(?P<only_girls>\d+)\s*girls?)$"
)
_VALIDATED_FACET_FIELDS = (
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
    "character_scope",
)


class ActionSearchFilters(BaseModel):
    source: list[str] = Field(default_factory=list)
    collection: list[str] = Field(default_factory=list)
    category: list[str] = Field(default_factory=list)
    exclude_ref: str | None = None  # Implicit anchor for related --by.
    exclude_refs: tuple[str, ...] = ()
    seen_refs: frozenset[str] | None = None
    full: bool = False
    fold_threshold: float = Field(
        default=DEFAULT_FOLD_THRESHOLD, gt=0, le=1,
        validation_alias=AliasChoices("fold_threshold", "dedup_threshold"),
    )
    offset: int = Field(default=0, ge=0)
    phase: list[str] = Field(default_factory=list)
    species: list[str] = Field(default_factory=list)
    cast: list[str] = Field(default_factory=list)
    domain: list[str] = Field(default_factory=list)
    subtype: list[str] = Field(default_factory=list)
    pose: list[str] = Field(default_factory=list)
    environment: list[str] = Field(default_factory=list)
    tone: list[str] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    clothing: list[str] = Field(default_factory=list)
    character_scope: list[str] = Field(default_factory=list)
    text: str | None = None
    limit: int | None = Field(default=10, ge=1)
    max_per_group: int | None = 2
    min_star: int | None = None
    has_classify: bool | None = None
    clean_only: bool = False
    all_sources: bool = False
    include_empty: bool = False

    @field_validator("min_star")
    @classmethod
    def validate_min_star(cls, value: int | None) -> int | None:
        if value is not None and not (1 <= value <= 5):
            raise ValueError("min_star must be between 1 and 5")
        return value

    @field_validator("max_per_group", mode="before")
    @classmethod
    def normalize_max_per_group(cls, value: object) -> int | None:
        if value is None:
            return None
        num = int(value)
        if num < 0:
            raise ValueError("max_per_group cannot be negative")
        return None if num == 0 else num

    @field_validator(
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
        "character_scope",
        mode="before",
    )
    @classmethod
    def normalize_filter_values(cls, value: object) -> list[str]:
        if value is None:
            return []
        values = value if isinstance(value, list) else [value]
        result: list[str] = []
        for item in values:
            result.extend(part.strip() for part in str(item).split(",") if part.strip())
        return list(dict.fromkeys(result))


def _as_db(catalog: CatalogHandle) -> CatalogDatabase | None:
    if isinstance(catalog, CatalogDatabase):
        return catalog
    if catalog.db_path is not None and catalog.db_path.is_file():
        return CatalogDatabase(db_path=catalog.db_path, build_dir=catalog.build_dir)
    return None


def audit_catalog(catalog: CatalogHandle) -> dict[str, Any]:
    db = _as_db(catalog)
    if db is not None:
        conn = db.connect()
        try:
            counts = {
                row["code"]: row["cnt"]
                for row in conn.execute("SELECT code, COUNT(*) AS cnt FROM warnings GROUP BY code ORDER BY code")
            }
            rows = conn.execute("SELECT ref, file, code, message, details_json FROM warnings ORDER BY id").fetchall()
            warnings_payload = [
                {
                    "ref": r["ref"],
                    "file": r["file"],
                    "code": r["code"],
                    "message": r["message"],
                    "details": json.loads(r["details_json"]),
                }
                for r in rows
            ]
        finally:
            conn.close()
        return {
            "schema": "tags-machine-core.kb-audit-result/v1",
            "catalog_hash": db.manifest.catalog_hash,
            "warning_count": len(warnings_payload),
            "warning_counts": counts,
            "warnings": warnings_payload,
        }

    assert isinstance(catalog, LoadedCatalog)
    counts = Counter(warning.code for warning in catalog.warnings)
    return {
        "schema": "tags-machine-core.kb-audit-result/v1",
        "catalog_hash": catalog.manifest.catalog_hash,
        "warning_count": len(catalog.warnings),
        "warning_counts": dict(sorted(counts.items())),
        "warnings": [warning.model_dump(mode="json") for warning in catalog.warnings],
    }


def build_facets(catalog: CatalogHandle) -> dict[str, Any]:
    db = _as_db(catalog)
    if db is not None:
        conn = db.connect()
        try:
            record_count = conn.execute("SELECT COUNT(*) FROM actions WHERE has_positive = 1").fetchone()[0]
            collection_count = conn.execute("SELECT COUNT(*) FROM collections").fetchone()[0]
            rows = conn.execute(
                """
                SELECT f.field, f.value, COUNT(*) AS cnt
                FROM action_facets f
                JOIN actions a ON a.ref = f.ref
                WHERE a.has_positive = 1 AND f.field != 'source_root'
                GROUP BY f.field, f.value
                ORDER BY f.field, cnt DESC, f.value ASC
                """
            ).fetchall()
        finally:
            conn.close()
        grouped: dict[str, dict[str, int]] = {name: {} for name in _FACET_ORDER}
        for row in rows:
            if row["field"] in grouped:
                grouped[row["field"]][row["value"]] = row["cnt"]
        return {
            "schema": "tags-machine-core.action-facets/v1",
            "record_count": record_count,
            "collection_count": collection_count,
            "facets": grouped,
        }

    assert isinstance(catalog, LoadedCatalog)
    facets: dict[str, Counter[str]] = defaultdict(Counter)
    searchable = [item for item in catalog.items if positive_text(item)]
    for item in searchable:
        _count(facets["source"], item.source.group)
        _count(facets["phase"], item.classification.phase)
        _count(facets["species"], item.classification.species)
        _count(facets["cast"], item.classification.cast)
        for value in item.classification.domain:
            _count(facets["domain"], value)
        for key, values in item.classification.subtype.items():
            _count(facets["subtype"], key)
            for value in values:
                _count(facets["subtype"], value)
        for value in item.classification.pose:
            _count(facets["pose"], value)
        for value in item.classification.environment:
            _count(facets["environment"], value)
        _count(facets["tone"], item.classification.tone)
        for value in item.classification.flags:
            _count(facets["flags"], value)
        _count(facets["clothing"], item.classification.clothing)
        _count(facets["character_scope"], item.action.character_scope)
    return {
        "schema": "tags-machine-core.action-facets/v1",
        "record_count": len(searchable),
        "collection_count": len(catalog.collections),
        "facets": {
            name: dict(sorted(facets[name].items(), key=lambda pair: (-pair[1], pair[0])))
            for name in _FACET_ORDER
        },
    }


def search_actions(catalog: CatalogHandle, filters: ActionSearchFilters) -> dict[str, Any]:
    prepared, warnings = _prepare_search_filters(catalog, filters)
    db = _as_db(catalog)
    if db is not None:
        result = _search_actions_sqlite(db, prepared)
    else:
        assert isinstance(catalog, LoadedCatalog)
        result = _search_actions_memory(catalog, prepared)
    if not result["total"] and len(_split_query_tokens(prepared.text)) > 1:
        warnings.append("当前条件下没有同时命中全部关键词的动作，可保留核心词并减少次要词后重试")
    if warnings:
        result["warnings"] = warnings
    return result


def _normalize_cast_token(raw: str) -> str:
    norm = normalize_search_text(raw)
    if not norm:
        return raw.strip()
    if norm in _CAST_EXACT_ALIASES:
        return _CAST_EXACT_ALIASES[norm]
    match = _CAST_BOYS_GIRLS_RE.match(norm)
    if not match:
        return raw.strip()
    only_girls = match.group("only_girls")
    if only_girls is not None:
        count = int(only_girls)
        if count == 1:
            return "solo"
        if count in (2, 3):
            return f"{count}girls"
        return raw.strip()
    boys_raw = match.group("boys") or match.group("boys2")
    girls_raw = match.group("girls") or match.group("girls2")
    boys_multi = boys_raw == "multi" or int(boys_raw) >= 2
    girls_multi = girls_raw == "multi" or int(girls_raw) >= 4
    if not boys_multi:
        if int(boys_raw) == 1 and not girls_multi and int(girls_raw) in (1, 2, 3):
            g = int(girls_raw)
            return "1boy1girl" if g == 1 else f"1boy{g}girls"
        return raw.strip()
    if girls_multi:
        return "multi_boys_multi_girls"
    g = int(girls_raw)
    if g == 1:
        return "multi_boys1girl"
    if g in (2, 3):
        return f"multi_boys{g}girls"
    return raw.strip()


def _normalize_cast_values(values: list[str] | None) -> tuple[list[str], list[str]]:
    if not values:
        return [], []
    normalized: list[str] = []
    warnings: list[str] = []
    for raw in values:
        for part in str(raw).split(","):
            piece = part.strip()
            if not piece:
                continue
            mapped = _normalize_cast_token(piece)
            if normalize_search_text(mapped) != normalize_search_text(piece) or (
                mapped != piece and mapped.casefold() != piece.casefold()
            ):
                warnings.append(f"cast 别名已自动归一: {piece!r} -> {mapped!r}")
            if mapped not in normalized:
                normalized.append(mapped)
    return normalized, warnings


def _known_facet_values(catalog: CatalogHandle, fields: list[str]) -> dict[str, list[str]]:
    if not fields:
        return {}
    db = _as_db(catalog)
    if db is not None:
        marks = ",".join("?" for _ in fields)
        grouped: dict[str, list[str]] = {field: [] for field in fields}
        with closing(db.connect()) as conn:
            rows = conn.execute(
                f"""
                SELECT f.field, f.value, COUNT(*) AS cnt
                FROM action_facets f
                JOIN actions a ON a.ref = f.ref
                WHERE a.has_positive = 1 AND f.field IN ({marks})
                GROUP BY f.field, f.value
                ORDER BY f.field, cnt DESC, f.value ASC
                """,
                fields,
            ).fetchall()
        for row in rows:
            grouped[row["field"]].append(row["value"])
        return grouped

    facets = build_facets(catalog)["facets"]
    return {field: list(facets.get(field, {}).keys()) for field in fields}


def _prepare_search_filters(
    catalog: CatalogHandle,
    filters: ActionSearchFilters,
) -> tuple[ActionSearchFilters, list[str]]:
    warnings: list[str] = []
    prepared = filters
    if filters.cast:
        norm_cast, cast_warnings = _normalize_cast_values(filters.cast)
        warnings.extend(cast_warnings)
        if norm_cast != filters.cast:
            prepared = filters.model_copy(update={"cast": norm_cast})

    active_fields = [field for field in _VALIDATED_FACET_FIELDS if getattr(prepared, field)]
    if active_fields:
        known = _known_facet_values(catalog, active_fields)
        for field in active_fields:
            valid_values = known.get(field, [])
            valid_norms = {normalize_search_text(v) for v in valid_values}
            for requested in getattr(prepared, field):
                if normalize_search_text(requested) not in valid_norms:
                    sample = ", ".join(valid_values[:12])
                    if len(valid_values) > 12:
                        sample += f" 等共 {len(valid_values)} 项"
                    suffix = f"，可用值: {sample}" if sample else ""
                    warnings.append(f"{field}={requested!r} 在当前索引中无匹配值{suffix}")
    return prepared, warnings


def _search_actions_sqlite(db: CatalogDatabase, filters: ActionSearchFilters) -> dict[str, Any]:
    where_clauses: list[str] = []
    params: list[Any] = []

    if filters.exclude_ref:
        where_clauses.append("a.ref != ?")
        params.append(filters.exclude_ref)
    if not filters.include_empty:
        where_clauses.append("a.has_positive = 1")

    conn = db.connect()
    try:
        has_v2 = _has_v2_columns(conn)
        if has_v2:
            if filters.min_star is not None:
                where_clauses.append("a.star_rating >= ?")
                params.append(filters.min_star)
            if filters.has_classify is not None:
                where_clauses.append("a.has_classify = ?")
                params.append(1 if filters.has_classify else 0)
            if filters.clean_only:
                where_clauses.append("a.has_legacy_syntax = 0 AND a.has_style_noise = 0")

        _filter_sql(filters, where_clauses, params)

        query_tokens = _split_query_tokens(filters.text)
        ascii_tokens = [tok for tok in query_tokens if not _CJK_RE.search(tok)]
        cjk_tokens = [tok for tok in query_tokens if _CJK_RE.search(tok)]

        if ascii_tokens:
            fts_expr = " AND ".join(_fts_quote(tok) for tok in ascii_tokens)
            where_clauses.append("a.ref IN (SELECT ref FROM actions_fts WHERE actions_fts MATCH ?)")
            params.append(fts_expr)

        for tok in cjk_tokens:
            like_pat = f"%{tok}%"
            where_clauses.append(
                "(a.name_search LIKE ? OR a.positive_search LIKE ? OR a.classify_search LIKE ?)"
            )
            params.extend([like_pat, like_pat, like_pat])

        select_cols = (
            "a.ref, a.id, a.source_tier, a.warning_count, a.collections_json, "
            "a.name_search, a.positive_search, a.classify_search"
            + (", a.star_rating" if has_v2 else "")
        )
        sql = f"SELECT {select_cols} FROM actions a"
        if where_clauses:
            sql += " WHERE " + " AND ".join(where_clauses)
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    phrase = clean_fts_text(filters.text)
    ranked = []
    for row in rows:
        if not has_v2:
            star = extract_star_rating(row["id"])
            if filters.min_star is not None and star < filters.min_star:
                continue
        else:
            star = row["star_rating"]
        score = _score_search_fields(
            name_search=row["name_search"],
            positive_search=row["positive_search"],
            classify_search=row["classify_search"],
            tokens=query_tokens,
            phrase=phrase,
        )
        if query_tokens and score == 0:
            continue
        quality = star_quality_rank(star)
        collections = json.loads(row["collections_json"])
        group_key = _diversity_group_key(row["ref"], row["id"], collections)
        ranked.append(_Hit(row["ref"], score, row["source_tier"], quality, row["warning_count"], group_key))

    return _ranked_result(db, ranked, filters)


class _Hit(NamedTuple):
    ref: str
    score: int
    tier: int
    quality: int
    warnings: int
    group: str


def _filter_sql(filters: ActionSearchFilters, clauses: list[str], params: list) -> None:
    # Directory names are exact identifiers, independent of normalized classify.yaml values.
    for field in (*_FACET_ORDER, "category", "collection"):
        requested = getattr(filters, field)
        if not requested:
            continue
        if field in ("category", "collection"):
            marks = ",".join("?" for _ in requested)
            clauses.append(f"a.ref IN (SELECT ref FROM action_facets WHERE field=? AND value IN ({marks}))")
            params.extend([field, *requested])
        else:
            norms = [normalize_search_text(v) for v in requested]
            marks = ",".join("?" for _ in norms)
            column = "field IN ('source', 'source_root')" if field == "source" else "field=?"
            clauses.append(f"a.ref IN (SELECT ref FROM action_facets WHERE {column} AND value_norm IN ({marks}))")
            if field != "source":
                params.append(field)
            params.extend(norms)


def _lookup_items(catalog: CatalogHandle, refs: list[str]) -> dict[str, ActionCatalogItem]:
    """Only deserialize rows needed on this page, even for broad full-text searches."""
    db = _as_db(catalog)
    if db is None:
        wanted = set(refs)
        return {item.ref: item for item in catalog.items if item.ref in wanted}
    items = {}
    with closing(db.connect()) as conn:
        for start in range(0, len(refs), 500):
            page = refs[start:start + 500]
            marks = ",".join("?" for _ in page)
            for row in conn.execute(f"SELECT item_json FROM actions WHERE ref IN ({marks})", page):
                item = ActionCatalogItem.model_validate_json(row[0])
                items[item.ref] = item
    return items


def _lookup_tags(catalog: CatalogHandle, refs: list[str]) -> dict[str, TagSet]:
    db = _as_db(catalog)
    if db is None or not db.manifest.relation_version:
        return {
            ref: set(item.normalized_tags or canonicalize_prompt_tags(positive_text(item)))
            for ref, item in _lookup_items(catalog, refs).items()
        }
    tags = {}
    with closing(db.connect()) as conn:
        for start in range(0, len(refs), 500):
            chunk = refs[start:start + 500]
            marks = ",".join("?" for _ in chunk)
            for key, data in conn.execute(
                f"SELECT ref, normalized_tags_json FROM actions WHERE ref IN ({marks})", chunk
            ):
                tags[key] = set(json.loads(data))
    return tags


def _action_page(
    catalog: CatalogHandle, refs: list[str | None], *, limit: int | None, offset: int,
    full: bool, fold_threshold: float, tags: dict[str, TagSet] | None = None,
    exclude_refs: tuple[str, ...] = (), seen_refs: frozenset[str] | None = None,
    member_refs: list[str] | None = None,
    group_keys: list[str] | None = None, max_per_group: int | None = None,
) -> ActionPage:
    if not 0 < fold_threshold <= 1:
        raise ValueError("折叠阈值必须大于 0 且不超过 1")
    if offset < 0 or (limit is not None and limit < 1):
        raise ValueError("offset 不能为负，limit 必须是正整数")
    # Keep original indices for collection positions, neighbor distances and scores.
    # A missing position has no action ref, but its member path can still be paged.
    manual = set(_resolve_refs(catalog, exclude_refs).values())
    excluded_manual = excluded_seen = 0
    distinct = set() if seen_refs is not None else None
    eligible = []
    for index, ref in enumerate(refs):
        key = member_refs[index] if ref is None and member_refs is not None else ref
        if key in manual:
            excluded_manual += 1
        elif seen_refs is not None and key in seen_refs:
            excluded_seen += 1
        else:
            eligible.append(index)
            if distinct is not None:
                distinct.add(key)

    if full:
        groups = [Group(i) for i in eligible]
    else:
        if tags is None:
            tags = _lookup_tags(catalog, list(dict.fromkeys(refs[i] for i in eligible if refs[i])))
        groups = group_ranked(refs, tags, fold_threshold, indices=eligible)
    if group_keys is not None and max_per_group:
        groups = prioritize_groups(groups, group_keys, max_per_group)
    selected = groups[offset:offset + limit if limit is not None else None]
    indices = [g.index for g in selected]
    indices.extend(i for g in selected for i, _ in g.variants)
    keys = list(dict.fromkeys(refs[i] for i in indices if refs[i]))
    return ActionPage(
        refs=refs, groups=selected, items=_lookup_items(catalog, keys), group_count=len(groups),
        offset=offset, threshold=None if full else fold_threshold,
        excluded_manual=excluded_manual, excluded_seen=excluded_seen,
        distinct_count=len(distinct) if distinct is not None else None,
    )


def _resolve_refs(catalog: CatalogHandle, refs: Sequence[str]) -> dict[str, str]:
    """Map input paths to original actions, preserving request order and distinct source refs."""
    paths = {ref: ref.replace("\\", "/").removeprefix("./") for ref in refs}
    if not paths:
        return {}
    db = _as_db(catalog)
    aliases: dict[str, str] = {}
    if db is None:
        wanted = set(paths.values())
        for item in catalog.items:
            for alias in item.path_aliases:
                if alias in wanted:
                    aliases.setdefault(alias, item.ref)
    elif db.manifest.relation_version:
        keys = list(dict.fromkeys(paths.values()))
        with closing(db.connect()) as conn:
            for start in range(0, len(keys), 500):
                chunk = keys[start:start + 500]
                marks = ",".join("?" for _ in chunk)
                aliases.update(conn.execute(
                    f"SELECT alias_ref, action_ref FROM action_aliases WHERE alias_ref IN ({marks})", chunk,
                ))
    return {ref: aliases.get(path, path) for ref, path in paths.items()}


def _group_order(catalog: CatalogHandle, group: str) -> dict[str, int]:
    db = _as_db(catalog)
    if db is not None:
        with closing(db.connect()) as conn:
            return dict(conn.execute(
                "SELECT action_ref, MIN(item_order) FROM collection_items "
                "WHERE collection_ref=? AND has_action GROUP BY action_ref", (group,)
            ))
    return {m.action_ref: m.order for c in catalog.collections if c.ref == group
            for m in reversed(c.items) if m.action_ref}


def _ranked_result(catalog: CatalogHandle, hits: list[_Hit], filters: ActionSearchFilters) -> dict:
    # Group after filtering so an alias outside the requested scope cannot hide a hit.
    if len(filters.collection) == 1:
        order = _group_order(catalog, filters.collection[0])
        hits.sort(key=lambda h: order[h.ref])
    else:
        hits.sort(key=lambda h: (-h.score, h.tier, -h.quality, h.warnings, h.ref))
    page = _action_page(
        catalog, [h.ref for h in hits], limit=filters.limit, offset=filters.offset,
        full=filters.full or filters.all_sources, fold_threshold=filters.fold_threshold,
        exclude_refs=filters.exclude_refs, seen_refs=filters.seen_refs,
        group_keys=[h.group for h in hits],
        max_per_group=None if len(filters.collection) == 1 else _effective_max_per_group(filters),
    )
    return {
        "schema": SEARCH_RESULT_SCHEMA,
        "total": len(hits),
        **page.metadata,
        "limit": filters.limit,
        "results": [
            {**_action_result(page.items[hits[group.index].ref]), **page.fields(group)}
            for group in page.groups
        ],
    }


def _search_actions_memory(catalog: LoadedCatalog, filters: ActionSearchFilters) -> dict[str, Any]:
    candidates = catalog.items
    query_tokens = _split_query_tokens(filters.text)
    phrase = clean_fts_text(filters.text)
    matches = []
    for item in candidates:
        if not filters.include_empty and not item.action.positive_terms:
            continue
        if filters.min_star is not None and (item.star_rating or extract_star_rating(item.id)) < filters.min_star:
            continue
        if filters.has_classify is not None and item.has_classify is not filters.has_classify:
            continue
        if filters.clean_only and (item.has_legacy_syntax or item.has_style_noise):
            continue
        if not _matches_filters(item, filters):
            continue
        name_search, positive_search, classify_search = action_search_fields(item)
        score = _score_search_fields(
            name_search=name_search,
            positive_search=positive_search,
            classify_search=classify_search,
            tokens=query_tokens,
            phrase=phrase,
        )
        if query_tokens and score == 0:
            continue
        quality = star_quality_rank(item.star_rating or extract_star_rating(item.id))
        group_key = _diversity_group_key(item.ref, item.id, item.collections)
        matches.append(_Hit(item.ref, score, item.source_tier, quality, len(item.warnings), group_key))
    return _ranked_result(catalog, matches, filters)


def _get_action(catalog: CatalogHandle, ref: str) -> ActionCatalogItem:
    key = _resolve_refs(catalog, [ref])[ref]
    item = _lookup_items(catalog, [key]).get(key)
    if item is None:
        raise KeyError(f"action ref not found: {ref}")
    return item


def show_actions(
    catalog: CatalogHandle,
    refs: list[str],
    *,
    compact: bool = True,
) -> dict[str, Any]:
    if not refs:
        raise ValueError("show 需要至少一个动作 ref")
    if len(refs) == 1:
        return show_action(catalog, refs[0], compact=compact)

    resolved = _resolve_refs(catalog, refs)
    keys = list(dict.fromkeys(resolved.values()))
    items = _lookup_items(catalog, keys)
    missing = [ref for ref, key in resolved.items() if key not in items]
    if not items:
        raise KeyError(f"action ref not found: {', '.join(missing)}")

    results = [_show_item(catalog, items[key], compact=compact) for key in keys if key in items]
    payload: dict[str, Any] = {
        "schema": "tags-machine-core.action-show-batch/v1",
        "requested_count": len(refs),
        "returned_count": len(results),
        "results": results,
    }
    if missing:
        payload["missing"] = missing
    return payload


def show_action(
    catalog: CatalogHandle,
    ref: str,
    *,
    compact: bool = False,
) -> dict[str, Any]:
    item = _get_action(catalog, ref)
    return {
        "schema": "tags-machine-core.action-show-result/v1",
        **_show_item(catalog, item, compact=compact),
    }


def _show_item(
    catalog: CatalogHandle, item: ActionCatalogItem, *, compact: bool,
) -> dict[str, Any]:
    if compact:
        return _action_result(item)

    # Explicit raw inspection is kept separate from prompt selection.
    ref = item.ref
    manifest = catalog.manifest
    db = _as_db(catalog)
    if db is not None:
        with closing(db.connect()) as conn:
            source_warnings = [
                CatalogWarning(
                    ref=w["ref"], file=w["file"], code=w["code"], message=w["message"],
                    details=json.loads(w["details_json"]),
                )
                for w in conn.execute(
                    "SELECT ref, file, code, message, details_json FROM warnings WHERE ref = ? ORDER BY id",
                    (ref,),
                )
            ]
    else:
        source_warnings = [warning for warning in catalog.warnings if warning.ref == ref]

    action_root = _lexical_abspath(Path(manifest.action_root))
    dynamic_warnings: list[CatalogWarning] = []
    classify = _read_yaml_source(
        action_root,
        item.files.classify_path,
        ref,
        "classify.yaml",
        dynamic_warnings,
    )
    meta = _read_yaml_source(
        action_root,
        item.files.meta_path,
        ref,
        "meta.yaml",
        dynamic_warnings,
    )
    tags_text = _read_text_source(
        action_root,
        item.files.tags_path,
        ref,
        "tags.txt",
        dynamic_warnings,
    )
    return {
        "catalog_hash": manifest.catalog_hash,
        "item": item.model_dump(by_alias=True, mode="json"),
        "classify": classify if isinstance(classify, dict) else {},
        "meta": meta if isinstance(meta, dict) else {},
        "tags_text": tags_text,
        "collections": item.collections,
        "categories": item.categories,
        "memberships": [m.model_dump() for m in item.memberships],
        "warnings": [
            warning.model_dump(mode="json") for warning in [*source_warnings, *dynamic_warnings]
        ],
    }


def list_collections(
    catalog: CatalogHandle,
    *,
    text: str | None = None,
    kind: str | None = None,
    domain: list[str] | None = None,
    cast: list[str] | None = None,
    limit: int = 30,
    include_empty: bool = False,
) -> dict[str, Any]:
    if limit < 1:
        raise ValueError("collections limit must be at least 1")
    db = _as_db(catalog)
    if db is not None:
        conn = db.connect()
        try:
            where = []
            params: list[Any] = []
            if kind:
                where.append("kind = ?")
                params.append(kind.strip().casefold())
            if not include_empty:
                where.append("indexed_member_count > 0")
            sql = "SELECT search_text, collection_json FROM collections"
            if where:
                sql += " WHERE " + " AND ".join(where)
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
        raw_cols = [(r["search_text"], CatalogCollection.model_validate(json.loads(r["collection_json"]))) for r in rows]
    else:
        assert isinstance(catalog, LoadedCatalog)
        raw_cols = [
            (
                clean_fts_text(" ".join([c.ref, c.kind, *c.domains, *c.casts, *c.poses, *(i.name for i in c.items)])),
                c,
            )
            for c in catalog.collections
            if (not kind or c.kind == kind.strip().casefold()) and (include_empty or c.indexed_member_count > 0)
        ]

    domain_norms = {normalize_search_text(v) for item in (domain or []) for v in str(item).split(",") if v.strip()}
    norm_cast, _ = _normalize_cast_values(cast)
    cast_norms = {normalize_search_text(v) for v in norm_cast}
    tokens = _split_query_tokens(text)

    matches: list[tuple[int, int, str, CatalogCollection]] = []
    for search_text, col in raw_cols:
        if domain_norms and not any(normalize_search_text(d) in domain_norms for d in col.domains):
            continue
        if cast_norms and not any(normalize_search_text(c) in cast_norms for c in col.casts):
            continue
        score = 0
        if tokens:
            ref_norm = clean_fts_text(col.ref)
            if not all(_token_in_field(tok, search_text) for tok in tokens):
                continue
            for tok in tokens:
                if _token_in_field(tok, ref_norm):
                    score += 10
                if _token_in_field(tok, search_text):
                    score += 4
        kind_rank = 0 if col.kind == "stn" else 1
        matches.append((score, kind_rank, col.ref, col))

    matches.sort(key=lambda pair: (-pair[0], pair[1], pair[2]))
    total = len(matches)
    results = [
        {
            "ref": col.ref,
            "kind": col.kind,
            "member_count": col.member_count,
            "indexed_member_count": col.indexed_member_count,
            "domains": col.domains[:5],
            "casts": col.casts[:4],
            "poses": col.poses[:5],
            "tones": col.tones[:3],
            "flags": col.flags[:5],
            "sample_members": [item.name for item in col.items[:5]],
        }
        for _, _, _, col in matches[:limit]
    ]
    return {
        "schema": COLLECTION_LIST_SCHEMA,
        "total": total,
        "limit": limit,
        "results": results,
    }


def _read_collection(catalog: CatalogHandle, ref: str) -> CatalogCollection:
    db = _as_db(catalog)
    if db is not None:
        with closing(db.connect()) as conn:
            row = conn.execute("SELECT collection_json FROM collections WHERE ref = ?", (ref,)).fetchone()
            if row is not None:
                return CatalogCollection.model_validate_json(row["collection_json"])
    else:
        for collection in catalog.collections:
            if collection.ref == ref:
                return collection
    raise KeyError(f"collection ref not found: {ref}")


def show_collection(
    catalog: CatalogHandle,
    ref: str,
    *,
    limit: int | None = None,
    offset: int = 0,
    full: bool = False,
    fold_threshold: float = DEFAULT_FOLD_THRESHOLD,
    exclude_refs: tuple[str, ...] = (),
    seen_refs: frozenset[str] | None = None,
) -> dict[str, Any]:
    col = _read_collection(catalog, ref)
    page = _action_page(
        catalog, [member.action_ref for member in col.items], limit=limit, offset=offset,
        full=full, fold_threshold=fold_threshold,
        exclude_refs=exclude_refs, seen_refs=seen_refs,
        member_refs=[member.member_ref for member in col.items],
    )
    rows = []
    for group in page.groups:
        member = col.items[group.index]
        row = member.model_dump(exclude={"name"})
        if member.action_ref is not None:
            action = _action_result(page.items[member.action_ref])
            # The ordered member already exposes the original ref as action_ref.
            del action["ref"]
            row.update(action)
            row.update(page.fields(group))
        rows.append(row)
    return {
        "schema": COLLECTION_SHOW_SCHEMA,
        "ref": col.ref,
        "kind": col.kind,
        "member_count": col.member_count,
        "indexed_member_count": col.indexed_member_count,
        **page.metadata,
        "limit": limit,
        "domains": col.domains,
        "casts": col.casts,
        "poses": col.poses,
        "tones": col.tones,
        "flags": col.flags,
        "items": rows,
    }


def list_categories(
    catalog: CatalogHandle, *, source=None, cast=None, domain=None, collection=None,
    text: str | None = None, limit: int = 30, offset: int = 0,
) -> dict[str, Any]:
    """Count matching physical members, including nodes with identical prompts."""
    norm_cast, _ = _normalize_cast_values(cast if isinstance(cast, list) else ([cast] if cast else None))
    filters = ActionSearchFilters(source=source, cast=norm_cast, domain=domain, collection=collection,
                                  limit=limit, offset=offset)
    db = _as_db(catalog)
    counts = Counter()
    if db is not None:
        conditions = ["f.field='category'", "a.has_positive=1"]
        params: list = []
        _filter_sql(filters, conditions, params)
        with closing(db.connect()) as conn:
            counts.update(dict(conn.execute(
                "SELECT f.value,COUNT(*) FROM action_facets f JOIN actions a ON f.ref=a.ref "
                "WHERE " + " AND ".join(conditions) + " GROUP BY f.value", params
            )))
    else:
        for item in catalog.items:
            if item.action.positive_terms and _matches_filters(item, filters):
                counts.update(item.categories)
    tokens = _split_query_tokens(text)
    matches = [(ref, n) for ref, n in counts.items() if all(t in clean_fts_text(ref) for t in tokens)]
    matches.sort(key=lambda kv: (-kv[1], kv[0]))
    return {
        "schema": "tags-machine-core.action-categories/v1",
        "total": len(matches), "offset": offset, "limit": limit,
        "results": [{"ref": ref, "member_count": n} for ref, n in matches[offset:offset + limit]],
    }


def related_actions(
    catalog: CatalogHandle, ref: str, *, by: str | None = None, neighbors: int | None = None,
    collection: str | None = None, limit: int | None = 10, offset: int = 0,
    full: bool = False, fold_threshold: float = DEFAULT_FOLD_THRESHOLD,
    exclude_refs: tuple[str, ...] = (), seen_refs: frozenset[str] | None = None,
) -> dict[str, Any]:
    if by not in (None, "collection", "category") or (not by and neighbors is None):
        raise ValueError("related 请指定 --by category|collection 或 --neighbors N")
    if neighbors is not None and (neighbors < 1 or by == "category"):
        raise ValueError("--neighbors 必须为正整数，只能用于动作组")
    target = _get_action(catalog, ref)
    ref = target.ref
    if collection and collection not in target.collections:
        raise ValueError(f"{ref} 不在动作组 {collection} 中")
    groups = [collection] if collection else target.collections
    related = {
        "schema": "tags-machine-core.action-related/v1",
        "query_ref": ref, "by": by or "collection", "limit": limit,
    }
    if neighbors is None:
        keys = target.categories if by == "category" else groups
        if not keys:
            empty = _action_page(
                catalog, [], limit=limit, offset=offset, full=full, fold_threshold=fold_threshold,
                exclude_refs=exclude_refs, seen_refs=seen_refs,
            )
            return {**related, **empty.metadata, "total": 0, "results": []}
        filters = ActionSearchFilters(
            category=keys if by == "category" else [],
            collection=groups if by == "collection" or collection else [],
            exclude_ref=ref, exclude_refs=exclude_refs, seen_refs=seen_refs, limit=limit,
            offset=offset, full=full, fold_threshold=fold_threshold,
        )
        return {**search_actions(catalog, filters), **related}

    # Compute each window against the original positions, including holes and repeated anchors.
    windows = []
    for name in groups:
        members = _read_collection(catalog, name).items
        for i, anchor in enumerate(members):
            if anchor.action_ref != ref:
                continue
            for row in members[max(i - neighbors, 0):i + neighbors + 1]:
                if row.order != anchor.order and row.has_action:
                    windows.append((name, anchor.order, row))
    page = _action_page(
        catalog, [row.action_ref for _, _, row in windows], offset=offset, limit=limit,
        full=full, fold_threshold=fold_threshold,
        exclude_refs=exclude_refs, seen_refs=seen_refs,
    )
    results = []
    for group in page.groups:
        name, anchor, row = windows[group.index]
        results.append({
            **_action_result(page.items[row.action_ref]),
            "collection": name, "anchor_position": anchor, "position": row.order,
            "distance": row.order - anchor, "member_ref": row.member_ref,
            **page.fields(group),
        })
    return {**related, **page.metadata, "total": len(windows), "results": results}


class _SimilarHit(NamedTuple):
    similarity: float
    tier: int
    quality: int
    ref: str
    tags: TagSet


def _similar_candidates(catalog: CatalogHandle, filters: ActionSearchFilters):
    db = _as_db(catalog)
    if db is not None:
        clauses = ["a.has_positive=1"]
        params: list = []
        _filter_sql(filters, clauses, params)
        with closing(db.connect()) as conn:
            v2 = _has_v2_columns(conn)
            sql = (
                "SELECT a.ref, a.id, a.source_tier, a.collections_json, "
                + ("a.star_rating, a.normalized_tags_json" if v2 else "a.positive_text")
                + " FROM actions a WHERE " + " AND ".join(clauses)
            )
            for row in conn.execute(sql, params):
                tags = (json.loads(row["normalized_tags_json"]) if v2
                        else canonicalize_prompt_tags(row["positive_text"]))
                star = row["star_rating"] if v2 else extract_star_rating(row["id"])
                yield row["ref"], row["source_tier"], star, json.loads(row["collections_json"]), set(tags)
    else:
        for item in catalog.items:
            if not positive_text(item) or not _matches_filters(item, filters):
                continue
            tags = item.normalized_tags or canonicalize_prompt_tags(positive_text(item))
            star = item.star_rating or extract_star_rating(item.id)
            yield item.ref, item.source_tier, star, item.collections, set(tags)


def find_similar_actions(
    catalog: CatalogHandle, *, ref: str | None = None, tags: str | None = None,
    min_sim: float | None = None, max_sim: float = 1.0, limit: int | None = 10,
    cross_collection: bool = False, all_sources: bool = False, mode: str = "similar",
    fold_threshold: float = DEFAULT_FOLD_THRESHOLD, offset: int = 0, full: bool = False,
    exclude_refs: tuple[str, ...] = (), seen_refs: frozenset[str] | None = None,
    source=None, collection=None, category=None,
) -> dict[str, Any]:
    """Score against the input first, then group the matching actions independently."""
    if bool(ref) == bool(tags):
        raise ValueError("similar 需要且仅能指定 <ref> 或 --tags 之一")
    if mode not in ("similar", "diverse", "duplicate"):
        raise ValueError("无效的相似检索模式")
    if min_sim is None:
        min_sim = 0.80 if mode == "duplicate" else 0.40
    if not 0 <= min_sim <= max_sim <= 1:
        raise ValueError("min_sim / max_sim 需在 [0, 1] 之间且 min_sim <= max_sim")
    filters = ActionSearchFilters(source=source, collection=collection, category=category)
    groups: set[str] = set()
    if ref:
        item = _get_action(catalog, ref)
        ref = item.ref
        groups = set(item.collections)
        query_tags = set(item.normalized_tags or canonicalize_prompt_tags(positive_text(item)))
    else:
        query_tags = set(canonicalize_prompt_tags(tags))

    scored: list[_SimilarHit] = []
    if query_tags:
        for key, tier, star, cols, candidate in _similar_candidates(catalog, filters):
            if key == ref or (cross_collection and groups.intersection(cols)):
                continue
            sim = jaccard(query_tags, candidate)
            if sim and min_sim - 1e-9 <= sim <= max_sim + 1e-9:
                scored.append(_SimilarHit(sim, tier, star_quality_rank(star), key, candidate))
    scored.sort(key=lambda r: (-r.similarity, r.tier, -r.quality, r.ref))
    page = _action_page(
        catalog, [row.ref for row in scored], limit=limit, offset=offset,
        full=full or all_sources, fold_threshold=fold_threshold, tags={row.ref: row.tags for row in scored},
        exclude_refs=exclude_refs, seen_refs=seen_refs,
    )
    results = []
    for group in page.groups:
        row = scored[group.index]
        results.append({
            **_action_result(page.items[row.ref]),
            "similarity": round(row.similarity, 4),
            **page.fields(group),
        })
    return {
        "schema": SIMILAR_RESULT_SCHEMA,
        "query_ref": ref, "query_tag_count": len(query_tags),
        "min_sim": min_sim, "max_sim": max_sim, "total": len(scored),
        "limit": limit, **page.metadata, "results": results,
    }


def catalog_status(config: KnowledgeBaseConfig) -> dict[str, Any]:
    """检查当前知识库构建状态、健康指标与磁盘新鲜度。"""
    store = CatalogStore.from_config(config)
    pointer_path = store.catalog_dir / "current.json"
    builds_dir = store.catalog_dir / "builds"
    build_count = (
        sum(1 for p in builds_dir.iterdir() if p.is_dir() and not p.name.startswith(".tmp-"))
        if builds_dir.is_dir()
        else 0
    )
    if not pointer_path.is_file():
        return {
            "schema": KB_STATUS_SCHEMA,
            "exists": False,
            "catalog_dir": str(store.catalog_dir),
            "action_root": str(config.action_root),
            "build_count": build_count,
            "is_stale": True,
            "hint": "知识库尚未构建，请运行 `uv run tm-core kb import`",
        }

    handle = store.open_current()
    db = _as_db(handle)
    manifest = db.manifest if db is not None else handle.manifest
    db_path = db.db_path if db is not None else None
    db_size_bytes = db_path.stat().st_size if db_path and db_path.is_file() else None

    stats: dict[str, Any] = {}
    if db is not None:
        conn = db.connect()
        try:
            has_v2 = _has_v2_columns(conn)
            stats["new_count"] = conn.execute("SELECT COUNT(*) FROM actions WHERE source_group = 'new'").fetchone()[0]
            stats["legacy_st_count"] = conn.execute("SELECT COUNT(*) FROM actions WHERE source_group != 'new'").fetchone()[0]
            stats["canonical_count"] = conn.execute("SELECT COUNT(*) FROM actions WHERE is_canonical = 1").fetchone()[0]
            stats["searchable_count"] = conn.execute(
                "SELECT COUNT(*) FROM actions WHERE has_positive = 1"
            ).fetchone()[0]
            stats["legacy_count"] = conn.execute("SELECT COUNT(*) FROM actions WHERE source_group='legacy'").fetchone()[0]
            if manifest.relation_version:
                stats["category_count"] = conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]
                stats["path_alias_count"] = conn.execute("SELECT COUNT(*) FROM action_aliases").fetchone()[0]
                stats["story_count"] = conn.execute("SELECT COUNT(*) FROM collections WHERE kind='story'").fetchone()[0]
                stats["unmapped_members"] = conn.execute(
                    "SELECT COUNT(*) FROM collection_items WHERE NOT has_action"
                ).fetchone()[0]
            stats["stn_indexed"] = conn.execute("SELECT COUNT(*) FROM collections WHERE kind = 'stn' AND indexed_member_count > 0").fetchone()[0]
            stats["stn_total"] = conn.execute("SELECT COUNT(*) FROM collections WHERE kind = 'stn'").fetchone()[0]
            stats["st_indexed"] = conn.execute("SELECT COUNT(*) FROM collections WHERE kind = 'st' AND indexed_member_count > 0").fetchone()[0]
            if has_v2:
                if not manifest.originals_only:
                    stats["new_missing_classify"] = conn.execute(
                        "SELECT COUNT(*) FROM actions WHERE source_group = 'new' AND has_classify = 0"
                    ).fetchone()[0]
                stats["star_rated_count"] = conn.execute(
                    "SELECT COUNT(*) FROM actions WHERE has_positive = 1 AND star_rating > 0"
                ).fetchone()[0]
                stats["legacy_syntax_count"] = conn.execute(
                    "SELECT COUNT(*) FROM actions WHERE has_positive = 1 AND has_legacy_syntax = 1"
                ).fetchone()[0]
                stats["style_noise_count"] = conn.execute(
                    "SELECT COUNT(*) FROM actions WHERE has_positive = 1 AND has_style_noise = 1"
                ).fetchone()[0]
        finally:
            conn.close()

    # 新鲜度检查：比对 manifest.created_at 与 action_root/new 及 category_view_manifest.json 的 mtime
    stale_reasons: list[str] = []
    created_ts: float | None = None
    try:
        created_dt = datetime.fromisoformat(manifest.created_at)
        if created_dt.tzinfo is None:
            created_dt = created_dt.replace(tzinfo=UTC)
        created_ts = created_dt.timestamp()
    except ValueError:
        created_ts = None

    action_root = _lexical_abspath(config.action_root)
    if not manifest.relation_version or manifest.originals_only != config.originals_only:
        stale_reasons.append("需重建动作来源和关系索引")
    paths = {"new_dir": "new", "category_view_manifest": "category_view_manifest.json"}
    if config.originals_only:
        paths.update(legacy_dir="legacy", legacy_manifest="legacy_manifest.json",
                     legacy_category_view_manifest="legacy_category_view_manifest.json")
    source_mtimes: dict[str, str] = {}
    for label, name in paths.items():
        path = action_root / name
        if path.exists():
            mt = path.stat().st_mtime
            source_mtimes[label] = datetime.fromtimestamp(mt, tz=UTC).isoformat()
            if created_ts is not None and mt > created_ts + 2.0:
                stale_reasons.append(f"{label} 在上次 kb import 之后有更新")

    is_stale = bool(stale_reasons) or manifest.storage_format != "sqlite/v2"
    if manifest.storage_format != "sqlite/v2":
        stale_reasons.append(f"当前索引格式为 {manifest.storage_format}，建议重跑 kb import 升级至 sqlite/v2")

    return {
        "schema": KB_STATUS_SCHEMA,
        "exists": True,
        "storage_format": manifest.storage_format,
        "relation_version": manifest.relation_version,
        "originals_only": manifest.originals_only,
        "skipped_unclassified": manifest.skipped_unclassified,
        "catalog_hash": manifest.catalog_hash,
        "created_at": manifest.created_at,
        "catalog_dir": str(store.catalog_dir),
        "action_root": str(action_root),
        "build_count": build_count,
        "db_size_bytes": db_size_bytes,
        "record_count": manifest.record_count,
        "alias_group_count": manifest.alias_group_count,
        "collection_count": manifest.collection_count,
        "warning_count": manifest.warning_count,
        "stats": stats,
        "source_mtimes": source_mtimes,
        "is_stale": is_stale,
        "stale_reasons": stale_reasons,
        "hint": "建议运行 `uv run tm-core kb import` 刷新索引" if is_stale else "索引已是最新",
    }


def _has_v2_columns(conn) -> bool:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(actions)")}
    return {"star_rating", "has_classify", "has_legacy_syntax", "has_style_noise", "normalized_tags_json"}.issubset(cols)


def _hygiene_notes(item: ActionCatalogItem) -> list[str]:
    notes: list[str] = []
    if item.has_legacy_syntax:
        notes.append("legacy_syntax")
    if item.has_style_noise:
        notes.append("style_noise")
    if not item.has_classify:
        notes.append("missing_classify")
    return notes


def _split_query_tokens(text: str | None) -> list[str]:
    cleaned = clean_fts_text(text)
    if not cleaned:
        return []
    return list(dict.fromkeys(tok for tok in cleaned.split() if tok))


def _fts_quote(token: str) -> str:
    escaped = token.replace('"', '""')
    return f'"{escaped}"'


def _token_in_field(token: str, field_text: str) -> bool:
    if not token or not field_text:
        return False
    if _CJK_RE.search(token):
        return token in field_text
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", field_text))


def _score_search_fields(
    *,
    name_search: str,
    positive_search: str,
    classify_search: str,
    tokens: list[str],
    phrase: str,
) -> int:
    if not tokens:
        return 0
    score = 0
    if len(tokens) > 1 and phrase:
        if _token_in_field(phrase, name_search):
            score += 24
        if _token_in_field(phrase, positive_search):
            score += 16
    for tok in tokens:
        # FTS5 can normalize punctuation differently. Check every requested token
        # against the same fields in both storage backends.
        before = score
        if _token_in_field(tok, name_search):
            score += 8
        if _token_in_field(tok, positive_search):
            score += 4
        if _token_in_field(tok, classify_search):
            score += 2
        if score == before:
            return 0
    return score


def _diversity_group_key(ref: str, item_id: str, collections: list[str]) -> str:
    if collections:
        return f"col:{collections[0]}"
    for pattern in _SERIES_PREFIX_PATTERNS:
        match = pattern.match(item_id)
        if match:
            return f"series:{match.group(1).casefold()}"
    return f"ref:{ref}"


def _effective_max_per_group(filters: ActionSearchFilters) -> int | None:
    if filters.max_per_group is None:
        return None
    if len(filters.source) == 1 and normalize_search_text(filters.source[0]) not in {
        "legacy",
        "action legacy",
        "new",
        "action new",
        "legacy action folders",
    }:
        return None
    return filters.max_per_group


def _action_result(item: ActionCatalogItem) -> dict[str, Any]:
    """The same public action fields for every query, independent of grouping."""
    memberships = [
        {"ref": m.ref, "position": m.position, "total": m.total}
        for m in item.memberships
    ]
    result = {
        "ref": item.ref,
        "positive": positive_text(item),
        "classification": item.classification.model_dump(mode="json"),
        "character_scope": item.action.character_scope,
        "clothing_state": item.action.clothing_state,
        "categories": item.categories,
        # Catalogs built before position tracking only have the group names.
        "memberships": memberships or [{"ref": name} for name in item.collections],
    }
    if star := item.star_rating or extract_star_rating(item.id):
        result["star_rating"] = star
    if notes := _hygiene_notes(item):
        result["hygiene_notes"] = notes
    return result


def _matches_filters(item: ActionCatalogItem, filters: ActionSearchFilters) -> bool:
    if filters.exclude_ref == item.ref:
        return False
    if filters.category and not set(filters.category).intersection(item.categories):
        return False
    if filters.collection and not set(filters.collection).intersection(item.collections):
        return False
    subtype_values = list(item.classification.subtype)
    for values in item.classification.subtype.values():
        subtype_values.extend(values)
    values_by_field = {
        "source": [item.source.group, item.source.root_id],
        "phase": [item.classification.phase],
        "species": [item.classification.species],
        "cast": [item.classification.cast],
        "domain": item.classification.domain,
        "subtype": subtype_values,
        "pose": item.classification.pose,
        "environment": item.classification.environment,
        "tone": [item.classification.tone],
        "flags": item.classification.flags,
        "clothing": [item.classification.clothing],
        "character_scope": [item.action.character_scope],
    }
    for field, item_values in values_by_field.items():
        requested = getattr(filters, field)
        if requested and not _has_any(item_values, requested):
            return False
    return True


def _has_any(values: list[object], requested: list[str]) -> bool:
    normalized_values = {normalize_search_text(value) for value in values if value is not None}
    return any(normalize_search_text(value) in normalized_values for value in requested)


def _count(counter: Counter[str], value: str | None) -> None:
    if value:
        counter[value] += 1


def _read_yaml_source(
    action_root: Path,
    relative_path: str | None,
    ref: str,
    filename: str,
    warnings: list[CatalogWarning],
) -> object:
    text = _read_text_source(action_root, relative_path, ref, filename, warnings)
    if text is None:
        return {}
    try:
        return yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        warnings.append(
            CatalogWarning(
                ref=ref,
                file=filename,
                code="parse_error",
                message=f"show 时解析 {filename} 失败: {exc}",
            )
        )
        return {}


def _read_text_source(
    action_root: Path,
    relative_path: str | None,
    ref: str,
    filename: str,
    warnings: list[CatalogWarning],
) -> str | None:
    if not relative_path:
        return None
    logical_root = _lexical_abspath(action_root)
    path = _lexical_abspath(logical_root / relative_path)
    try:
        path.relative_to(logical_root)
    except ValueError as exc:
        raise ValueError(f"catalog source path escapes action_root: {relative_path}") from exc
    if not path.is_file():
        warnings.append(
            CatalogWarning(
                ref=ref,
                file=filename,
                code="source_missing",
                message=f"Catalog 导入后源文件已不存在: {relative_path}",
            )
        )
        return None
    return path.read_text(encoding="utf-8", errors="replace")
