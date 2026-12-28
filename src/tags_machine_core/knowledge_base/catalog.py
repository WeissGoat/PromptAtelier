from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from uuid import uuid4

from .config import KnowledgeBaseConfig, _lexical_abspath
from .models import (
    ActionCatalogItem,
    CatalogCollection,
    CatalogManifest,
    CatalogPointer,
    CatalogWarning,
    LoadedCatalog,
)
from .normalization import normalize_search_text

CATALOG_DB_FILENAME = "catalog.sqlite"
_BOILERPLATE_DESCRIPTION_MARKERS = ("由旧动作 tags.txt 迁移生成",)
_WEIGHT_PREFIX_RE = re.compile(r"(?<!\w)-?\d+(?:\.\d+)?::")
_FTS_PUNCT_RE = re.compile(r"[_/\\,:;{}\[\]()\"'`|]+")


def is_boilerplate_description(text: str | None) -> bool:
    if not text:
        return True
    return any(marker in text for marker in _BOILERPLATE_DESCRIPTION_MARKERS)


def clean_fts_text(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _WEIGHT_PREFIX_RE.sub(" ", text)
    cleaned = cleaned.replace("::", " ")
    cleaned = _FTS_PUNCT_RE.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned.casefold()).strip()


def _item_classify_tokens(item: ActionCatalogItem) -> str:
    parts: list[str] = []
    cls = item.classification
    for scalar in (cls.phase, cls.species, cls.cast, cls.tone, cls.clothing, item.action.character_scope):
        if scalar:
            parts.append(scalar)
    for seq in (cls.domain, cls.pose, cls.environment, cls.flags):
        parts.extend(seq)
    for key, values in cls.subtype.items():
        parts.append(key)
        parts.extend(values)
    return clean_fts_text(" ".join(parts))


def action_search_fields(item: ActionCatalogItem) -> tuple[str, str, str]:
    """Use the same searchable text for SQLite indexing and in-memory queries."""
    description = item.action.description
    if is_boilerplate_description(description):
        description = None
    name = " ".join(p for p in (item.id, item.action.name, description) if p)
    positive = " ".join(item.action.positive_terms) or item.action.positive_text
    return clean_fts_text(name), clean_fts_text(positive), _item_classify_tokens(item)


def _item_facet_rows(item: ActionCatalogItem) -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(field: str, value: str | None) -> None:
        if not value:
            return
        norm = normalize_search_text(value)
        if not norm:
            return
        key = (field, value)
        if key not in seen:
            seen.add(key)
            rows.append((item.ref, field, value))

    cls = item.classification
    add("source", item.source.group)
    add("source_root", item.source.root_id)
    for category in item.categories:
        add("category", category)
    for collection in item.collections:
        add("collection", collection)
    add("phase", cls.phase)
    add("species", cls.species)
    add("cast", cls.cast)
    add("tone", cls.tone)
    add("clothing", cls.clothing)
    add("character_scope", item.action.character_scope)
    for value in cls.domain:
        add("domain", value)
    for key, values in cls.subtype.items():
        add("subtype", key)
        for value in values:
            add("subtype", value)
    for value in cls.pose:
        add("pose", value)
    for value in cls.environment:
        add("environment", value)
    for value in cls.flags:
        add("flags", value)
    return rows


class CatalogDatabase:
    """只读 SQLite Catalog 句柄（轻量打开，无需反序列化全量节点）。"""

    def __init__(self, db_path: Path, build_dir: Path) -> None:
        self.db_path = db_path
        self.build_dir = build_dir
        self._manifest: CatalogManifest | None = None

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        return conn

    @property
    def manifest(self) -> CatalogManifest:
        if self._manifest is None:
            conn = self.connect()
            try:
                row = conn.execute("SELECT value FROM meta WHERE key = 'manifest'").fetchone()
                if row is None:
                    raise ValueError(f"catalog database missing manifest: {self.db_path}")
                self._manifest = CatalogManifest.model_validate(json.loads(row["value"]))
            finally:
                conn.close()
        return self._manifest


class CatalogStore:
    def __init__(self, catalog_dir: str | Path) -> None:
        self.catalog_dir = _lexical_abspath(Path(catalog_dir).expanduser())

    @classmethod
    def from_config(cls, config: KnowledgeBaseConfig) -> CatalogStore:
        return cls(config.catalog_dir)

    def publish(
        self,
        *,
        catalog_hash: str,
        manifest: CatalogManifest,
        items: list[ActionCatalogItem],
        warnings: list[CatalogWarning],
        collections: list[CatalogCollection] | None = None,
        keep_builds: int = 2,
    ) -> tuple[Path, bool]:
        collections = collections or []
        builds_dir = self.catalog_dir / "builds"
        builds_dir.mkdir(parents=True, exist_ok=True)
        build_name = catalog_hash.replace(":", "-")
        build_dir = builds_dir / build_name
        db_file = build_dir / CATALOG_DB_FILENAME
        reused = build_dir.is_dir() and db_file.is_file()
        if not reused:
            temp_dir = builds_dir / f".tmp-{uuid4().hex}"
            temp_dir.mkdir(parents=False)
            try:
                _write_json(
                    temp_dir / "manifest.json",
                    manifest.model_dump(by_alias=True, mode="json"),
                )
                _write_sqlite_catalog(
                    temp_dir / CATALOG_DB_FILENAME,
                    manifest=manifest,
                    items=items,
                    warnings=warnings,
                    collections=collections,
                )
                if build_dir.exists():
                    _remove_tree(build_dir)
                os.replace(temp_dir, build_dir)
            except Exception:
                _remove_tree(temp_dir)
                raise

        pointer = CatalogPointer(
            catalog_hash=catalog_hash,
            build=(Path("builds") / build_name).as_posix(),
        )
        self.catalog_dir.mkdir(parents=True, exist_ok=True)
        pointer_temp = self.catalog_dir / f".current-{uuid4().hex}.json"
        _write_json(pointer_temp, pointer.model_dump(by_alias=True, mode="json"))
        os.replace(pointer_temp, self.catalog_dir / "current.json")
        if keep_builds > 0:
            _prune_old_builds(builds_dir, active_build_name=build_name, keep_builds=keep_builds)
        return build_dir, reused

    def open_current(self) -> CatalogDatabase | LoadedCatalog:
        """优先打开轻量 SQLite 句柄；若指向旧版 JSONL 构建则兼容回退为 LoadedCatalog。"""
        pointer, build_dir = self._resolve_current_build()
        db_path = build_dir / CATALOG_DB_FILENAME
        if db_path.is_file():
            db = CatalogDatabase(db_path=db_path, build_dir=build_dir)
            if db.manifest.catalog_hash != pointer.catalog_hash:
                raise ValueError("catalog pointer hash does not match manifest")
            return db
        return self.load_current()

    def load_current(self) -> LoadedCatalog:
        pointer, build_dir = self._resolve_current_build()
        db_path = build_dir / CATALOG_DB_FILENAME
        if db_path.is_file():
            return _load_sqlite_catalog(db_path=db_path, build_dir=build_dir, expected_hash=pointer.catalog_hash)
        manifest = CatalogManifest.model_validate(_read_json(build_dir / "manifest.json"))
        if manifest.catalog_hash != pointer.catalog_hash:
            raise ValueError("catalog pointer hash does not match manifest")
        items = [ActionCatalogItem.model_validate(value) for value in _read_jsonl(build_dir / "actions.jsonl")]
        warnings = [CatalogWarning.model_validate(value) for value in _read_jsonl(build_dir / "warnings.jsonl")]
        return LoadedCatalog(
            manifest=manifest,
            items=items,
            warnings=warnings,
            collections=[],
            build_dir=build_dir,
            db_path=None,
        )

    def _resolve_current_build(self) -> tuple[CatalogPointer, Path]:
        pointer_path = self.catalog_dir / "current.json"
        if not pointer_path.is_file():
            raise FileNotFoundError(
                f"knowledge base current catalog not found: {pointer_path}; "
                "动作库还没有构建，先运行 `uv run tm-core kb import`"
            )
        pointer = CatalogPointer.model_validate(_read_json(pointer_path))
        build_dir = _lexical_abspath(self.catalog_dir / pointer.build)
        _ensure_within(build_dir, self.catalog_dir)
        return pointer, build_dir


def _write_sqlite_catalog(
    db_path: Path,
    *,
    manifest: CatalogManifest,
    items: list[ActionCatalogItem],
    warnings: list[CatalogWarning],
    collections: list[CatalogCollection],
) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode = OFF")
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.executescript(
            """
            CREATE TABLE meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE actions (
                ref TEXT PRIMARY KEY,
                id TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT,
                source_root_id TEXT NOT NULL,
                source_group TEXT NOT NULL,
                source_tier INTEGER NOT NULL,
                star_rating INTEGER NOT NULL,
                tag_count INTEGER NOT NULL,
                has_classify INTEGER NOT NULL,
                has_legacy_syntax INTEGER NOT NULL,
                has_style_noise INTEGER NOT NULL,
                phase TEXT,
                species TEXT,
                cast_type TEXT,
                tone TEXT,
                clothing TEXT,
                character_scope TEXT,
                clothing_state TEXT,
                alias_group TEXT NOT NULL,
                canonical_ref TEXT NOT NULL,
                is_canonical INTEGER NOT NULL,
                has_positive INTEGER NOT NULL,
                positive_text TEXT NOT NULL,
                negative_text TEXT NOT NULL,
                positive_count INTEGER NOT NULL,
                negative_count INTEGER NOT NULL,
                warning_count INTEGER NOT NULL,
                collections_json TEXT NOT NULL,
                normalized_tags_json TEXT NOT NULL,
                name_search TEXT NOT NULL,
                positive_search TEXT NOT NULL,
                classify_search TEXT NOT NULL,
                item_json TEXT NOT NULL
            );

            CREATE TABLE action_facets (
                ref TEXT NOT NULL,
                field TEXT NOT NULL,
                value TEXT NOT NULL,
                value_norm TEXT NOT NULL
            );

            CREATE VIRTUAL TABLE actions_fts USING fts5(
                ref UNINDEXED,
                name_text,
                positive_text,
                classify_text,
                tokenize = 'unicode61'
            );

            CREATE TABLE collections (
                ref TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                source_root_id TEXT NOT NULL,
                member_count INTEGER NOT NULL,
                indexed_member_count INTEGER NOT NULL,
                search_text TEXT NOT NULL,
                collection_json TEXT NOT NULL
            );

            CREATE TABLE collection_items (
                collection_ref TEXT NOT NULL,
                item_order INTEGER NOT NULL,
                name TEXT NOT NULL,
                member_ref TEXT NOT NULL,
                action_ref TEXT,
                has_action INTEGER NOT NULL
            );

            CREATE TABLE action_aliases (
                alias_ref TEXT PRIMARY KEY,
                action_ref TEXT NOT NULL REFERENCES actions(ref)
            );
            CREATE VIEW category_items AS
                SELECT value AS category_ref, ref AS action_ref FROM action_facets WHERE field = 'category';
            CREATE VIEW categories AS
                SELECT category_ref AS ref, COUNT(*) AS member_count FROM category_items GROUP BY category_ref;

            CREATE TABLE warnings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ref TEXT NOT NULL,
                file TEXT,
                code TEXT NOT NULL,
                message TEXT NOT NULL,
                details_json TEXT NOT NULL
            );
            """
        )

        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?)",
            ("manifest", json.dumps(manifest.model_dump(by_alias=True, mode="json"), ensure_ascii=False)),
        )

        action_rows = []
        facet_rows = []
        fts_rows = []
        for item in items:
            pos_text = item.action.positive_text or ", ".join(item.action.positive_terms)
            name_fts, pos_fts, cls_fts = action_search_fields(item)
            item_json = json.dumps(item.model_dump(by_alias=True, mode="json"), ensure_ascii=False, separators=(",", ":"))

            action_rows.append(
                (
                    item.ref,
                    item.id,
                    item.action.name,
                    item.action.description,
                    item.source.root_id,
                    item.source.group,
                    item.source_tier,
                    item.star_rating,
                    item.tag_count,
                    1 if item.has_classify else 0,
                    1 if item.has_legacy_syntax else 0,
                    1 if item.has_style_noise else 0,
                    item.classification.phase,
                    item.classification.species,
                    item.classification.cast,
                    item.classification.tone,
                    item.classification.clothing,
                    item.action.character_scope,
                    item.action.clothing_state,
                    item.alias_group,
                    item.canonical_ref,
                    1 if item.ref == item.canonical_ref else 0,
                    1 if item.action.positive_terms else 0,
                    pos_text,
                    item.action.negative_text,
                    len(item.action.positive_terms),
                    item.action.negative_terms_count,
                    len(item.warnings),
                    json.dumps(item.collections, ensure_ascii=False),
                    json.dumps(item.normalized_tags, ensure_ascii=False, separators=(",", ":")),
                    name_fts,
                    pos_fts,
                    cls_fts,
                    item_json,
                )
            )
            fts_rows.append((item.ref, name_fts, pos_fts, cls_fts))
            for ref, field, value in _item_facet_rows(item):
                facet_rows.append((ref, field, value, normalize_search_text(value)))

        conn.executemany(
            """
            INSERT INTO actions (
                ref, id, name, description, source_root_id, source_group, source_tier,
                star_rating, tag_count, has_classify, has_legacy_syntax, has_style_noise,
                phase, species, cast_type, tone, clothing, character_scope, clothing_state,
                alias_group, canonical_ref, is_canonical, has_positive,
                positive_text, negative_text, positive_count, negative_count,
                warning_count, collections_json, normalized_tags_json,
                name_search, positive_search, classify_search, item_json
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?
            )
            """,
            action_rows,
        )
        conn.executemany(
            "INSERT INTO action_facets (ref, field, value, value_norm) VALUES (?, ?, ?, ?)",
            facet_rows,
        )
        conn.executemany(
            "INSERT INTO action_aliases (alias_ref, action_ref) VALUES (?, ?)",
            ((alias, item.ref) for item in items for alias in item.path_aliases),
        )
        conn.executemany(
            "INSERT INTO actions_fts (ref, name_text, positive_text, classify_text) VALUES (?, ?, ?, ?)",
            fts_rows,
        )

        collection_rows = []
        collection_item_rows = []
        for col in collections:
            member_names = " ".join(ci.name for ci in col.items)
            search_text = clean_fts_text(
                " ".join(
                    [
                        col.ref,
                        col.kind,
                        *col.domains,
                        *col.casts,
                        *col.poses,
                        *col.tones,
                        *col.flags,
                        member_names,
                    ]
                )
            )
            col_json = json.dumps(col.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"))
            collection_rows.append(
                (
                    col.ref,
                    col.kind,
                    col.source_root_id,
                    col.member_count,
                    col.indexed_member_count,
                    search_text,
                    col_json,
                )
            )
            for ci in col.items:
                collection_item_rows.append(
                    (
                        col.ref,
                        ci.order,
                        ci.name,
                        ci.member_ref,
                        ci.action_ref,
                        1 if ci.has_action else 0,
                    )
                )

        conn.executemany(
            """
            INSERT INTO collections (
                ref, kind, source_root_id, member_count, indexed_member_count, search_text, collection_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            collection_rows,
        )
        conn.executemany(
            """
            INSERT INTO collection_items (
                collection_ref, item_order, name, member_ref, action_ref, has_action
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            collection_item_rows,
        )

        warning_rows = [
            (
                w.ref,
                w.file,
                w.code,
                w.message,
                json.dumps(w.details, ensure_ascii=False, separators=(",", ":")),
            )
            for w in warnings
        ]
        conn.executemany(
            "INSERT INTO warnings (ref, file, code, message, details_json) VALUES (?, ?, ?, ?, ?)",
            warning_rows,
        )

        conn.executescript(
            """
            CREATE INDEX idx_actions_canonical ON actions (is_canonical, has_positive, source_tier, ref);
            CREATE INDEX idx_actions_quality ON actions (star_rating, has_classify, tag_count);
            CREATE INDEX idx_actions_alias ON actions (alias_group);
            CREATE INDEX idx_facets_field_norm ON action_facets (field, value_norm, ref);
            CREATE INDEX idx_facets_ref ON action_facets (ref);
            CREATE INDEX idx_view_members ON action_facets (field, value, ref)
                WHERE field IN ('collection', 'category');
            CREATE INDEX idx_collection_items_col ON collection_items (collection_ref, item_order);
            CREATE INDEX idx_collection_items_act ON collection_items (action_ref);
            CREATE INDEX idx_warnings_ref ON warnings (ref);
            CREATE INDEX idx_warnings_code ON warnings (code);
            """
        )
        conn.commit()
    finally:
        conn.close()


def _load_sqlite_catalog(
    *,
    db_path: Path,
    build_dir: Path,
    expected_hash: str,
) -> LoadedCatalog:
    db = CatalogDatabase(db_path=db_path, build_dir=build_dir)
    manifest = db.manifest
    if manifest.catalog_hash != expected_hash:
        raise ValueError("catalog pointer hash does not match manifest")
    conn = db.connect()
    try:
        items = [
            ActionCatalogItem.model_validate(json.loads(row["item_json"]))
            for row in conn.execute("SELECT item_json FROM actions ORDER BY ref")
        ]
        collections = [
            CatalogCollection.model_validate(json.loads(row["collection_json"]))
            for row in conn.execute("SELECT collection_json FROM collections ORDER BY ref")
        ]
        warnings = [
            CatalogWarning(
                ref=row["ref"],
                file=row["file"],
                code=row["code"],
                message=row["message"],
                details=json.loads(row["details_json"]),
            )
            for row in conn.execute("SELECT ref, file, code, message, details_json FROM warnings ORDER BY id")
        ]
    finally:
        conn.close()
    return LoadedCatalog(
        manifest=manifest,
        items=items,
        warnings=warnings,
        collections=collections,
        build_dir=build_dir,
        db_path=db_path,
    )


def _write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[object]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _ensure_within(path: Path, root: Path) -> None:
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"catalog build escapes catalog_dir: {path}") from exc


def _prune_old_builds(builds_dir: Path, *, active_build_name: str, keep_builds: int) -> None:
    if not builds_dir.is_dir():
        return
    candidates = [
        p
        for p in builds_dir.iterdir()
        if p.is_dir() and not p.name.startswith(".tmp-") and p.name != active_build_name
    ]
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    retain_others = max(0, keep_builds - 1)
    for stale in candidates[retain_others:]:
        try:
            _remove_tree(stale)
        except OSError:
            pass


def _remove_tree(path: Path) -> None:
    if not path.exists():
        return
    for child in path.iterdir():
        if child.is_dir():
            _remove_tree(child)
        else:
            child.unlink()
    path.rmdir()
