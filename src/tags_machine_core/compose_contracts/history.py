"""Local snapshots of contract Markdown as observed by the Web backend."""

import hashlib
import json
import logging
import sqlite3
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path

from .parser import parse_contract

logger = logging.getLogger(__name__)


class ContractHistory:
    def __init__(self, store, database: Path):
        self.store = store
        self.database = database
        self.root = str(store.root.resolve())
        self.seen = {}
        self.pending = {}
        self.stop_event = threading.Event()
        self.thread = None
        self._restored_versions = {}
        self._version_signatures = {}

    def record(self, contract_id: str, text: str, source: str):
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS revisions (
                revision INTEGER PRIMARY KEY, root TEXT NOT NULL, contract_id TEXT NOT NULL,
                saved_at REAL NOT NULL, source TEXT NOT NULL, digest TEXT NOT NULL, markdown TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS contract_revisions ON revisions(root, contract_id, revision)")
            last = db.execute("SELECT digest FROM revisions WHERE root=? AND contract_id=? "
                              "ORDER BY revision DESC LIMIT 1", (self.root, contract_id)).fetchone()
            if last is None or last[0] != digest:
                if source == "baseline" and last:
                    source = "external"
                db.execute("INSERT INTO revisions(root,contract_id,saved_at,source,digest,markdown) "
                           "VALUES(?,?,?,?,?,?)", (self.root, contract_id, time.time(), source, digest, text))

    @staticmethod
    def signature(path):
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size, stat.st_ino

    def revisions(self, contract_id: str):
        if self.database.is_file():
            with closing(sqlite3.connect(self.database)) as db:
                rows = db.execute("SELECT markdown FROM revisions WHERE root=? AND contract_id=? "
                                  "ORDER BY revision DESC", (self.root, contract_id))
                for (markdown,) in rows:
                    yield markdown

    def image_submission(self, key: tuple):
        if not self.database.is_file():
            return None
        with closing(sqlite3.connect(self.database)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='image_submissions'").fetchone():
                return None
            row = db.execute("SELECT submission FROM image_submissions WHERE root=? AND image_key=?",
                             (self.root, json.dumps(key, ensure_ascii=False))).fetchone()
            return json.loads(row[0]) if row else None

    def record_image_submissions(self, entries):
        """Keep legacy pre-render prompts after their generating job is pruned."""
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS image_submissions (
                root TEXT NOT NULL, image_key TEXT NOT NULL, submission TEXT NOT NULL,
                PRIMARY KEY(root, image_key)
            )""")
            db.executemany("INSERT OR IGNORE INTO image_submissions VALUES(?,?,?)",
                           ((self.root, json.dumps(key, ensure_ascii=False), json.dumps(value, ensure_ascii=False))
                            for key, value in entries))

    @staticmethod
    def version_key(frame_id, positive, negative, size):
        value = json.dumps([frame_id, positive, negative, size or "portrait"], ensure_ascii=False)
        return hashlib.sha256(value.encode()).hexdigest()

    def restored_versions(self, contract_id: str):
        """Cache legacy matches across Web restarts. The cache contains digests only."""
        try:
            signature = self.signature(self.database)
        except FileNotFoundError:
            return {}
        if self._version_signatures.get(contract_id) == signature:
            return self._restored_versions[contract_id][1]
        scope = hashlib.sha256(json.dumps([self.root, contract_id]).encode()).hexdigest()
        path = self.database.parent / "contract-versions-v1" / (scope + ".json")
        if contract_id not in self._restored_versions:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data["signature"] == list(signature) and isinstance(data["versions"], dict):
                    versions = {key: set(values) for key, values in data["versions"].items()}
                    self._restored_versions[contract_id] = tuple(data["stamp"]), versions
                    self._version_signatures[contract_id] = signature
                    return versions
            except (OSError, ValueError, TypeError, KeyError):
                pass
        try:
            versions = self._read_restored_versions(contract_id)
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            # 修订库被写入时沿用最近结果，下一次轮询仍会重试。
            return self._restored_versions.get(contract_id, (None, {}))[1]
        if contract_id not in self._restored_versions or self.signature(self.database) != signature:
            return versions
        self._version_signatures[contract_id] = signature
        temp = None
        try:
            path.parent.mkdir(exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as f:
                temp = Path(f.name)
                json.dump({"signature": signature, "stamp": self._restored_versions[contract_id][0],
                           "versions": {key: sorted(values) for key, values in versions.items()}}, f)
            temp.replace(path)
        except OSError:
            pass  # A read-only cache is optional.
        finally:
            if temp:
                temp.unlink(missing_ok=True)
        return versions

    def _read_restored_versions(self, contract_id: str):
        """Map a saved legacy submission (including frame size) back to its PNG version(s)."""
        with closing(sqlite3.connect(self.database, timeout=0.25)) as db:
            db.execute("BEGIN")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"image_submissions", "revisions"} <= tables:
                return {}
            scope = (self.root, contract_id)
            # Both tables are append-only. Rebuild only after a save or newly recovered images.
            prefix = json.dumps([contract_id], ensure_ascii=False)[:-1]
            bounds = (self.root, prefix, prefix + "\uffff")
            stamp = db.execute("""SELECT
                (SELECT MAX(revision) FROM revisions WHERE root=? AND contract_id=? AND source='web'),
                (SELECT MAX(rowid) FROM image_submissions WHERE root=? AND image_key BETWEEN ? AND ?)""",
                (*scope, *bounds)).fetchone()
            cached = self._restored_versions.get(contract_id)
            if cached and cached[0] == stamp:
                return cached[1]
            if None in stamp:
                self._restored_versions[contract_id] = stamp, {}
                return {}
            candidates = {}
            # image_key 由 record_image_submissions 序列化为 [契约 ID, ...]。
            # 直接用 (root, image_key) 主键范围，避免每次打开契约都解析整个库的 JSON。
            for key, value in db.execute("""SELECT image_key, submission FROM image_submissions
                    WHERE root=? AND image_key BETWEEN ? AND ?""", bounds):
                _, frame_id, digest, *_ = json.loads(key)
                prompts = json.loads(value)["prompts"]
                candidates.setdefault((frame_id, prompts["positive"], prompts.get("negative", "")), set()).add(digest)
            versions = {}
            if candidates and stamp[0] is not None:
                rows = db.execute("""SELECT r.markdown, (SELECT p.markdown FROM revisions p
                    WHERE p.root=r.root AND p.contract_id=r.contract_id AND p.revision<r.revision
                    ORDER BY p.revision DESC LIMIT 1) FROM revisions r
                    WHERE r.root=? AND r.contract_id=? AND r.source='web'""", scope)
                for after, before in rows:
                    try:
                        saved = parse_contract(after)
                    except ValueError:
                        continue
                    matches = [(frame, digests) for frame in saved.frames
                               if (digests := candidates.get((frame.id, frame.positive, frame.negative)))
                               and not any(block.character for block in frame.blocks)]
                    if not matches:
                        continue
                    try:
                        previous = parse_contract(before) if before else None
                    except ValueError:
                        previous = None
                    for frame, digests in matches:
                        prior = previous.frame(frame.id) if previous else None
                        if prior is None or prior.prompts() != frame.prompts():
                            key = self.version_key(frame.id, frame.positive, frame.negative, frame.size)
                            versions.setdefault(key, set()).update(digests)
            self._restored_versions[contract_id] = stamp, versions
            return versions

    def scan(self, initial=False):
        ids = set(self.store.list_ids())
        for contract_id in self.seen.keys() - ids:
            del self.seen[contract_id]
        for contract_id in self.pending.keys() - ids:
            del self.pending[contract_id]
        for contract_id in ids:
            path = self.store.path_for(contract_id)
            try:
                with self.store.write_lock:
                    stamp = self.signature(path)
                    if self.seen.get(contract_id) == stamp:
                        self.pending.pop(contract_id, None)
                        continue
                    if not initial and self.pending.get(contract_id) != stamp:
                        self.pending[contract_id] = stamp
                        continue
                    text = path.read_text(encoding="utf-8")
                    if stamp == self.signature(path):
                        self.record(contract_id, text, "baseline" if initial else "external")
                        self.seen[contract_id] = stamp
                        self.pending.pop(contract_id, None)
            except FileNotFoundError:
                continue
            except (UnicodeError, OSError, sqlite3.Error):
                logger.exception("Cannot snapshot contract %s", contract_id)

    def start(self):
        self.stop_event.clear()
        self.scan(initial=True)
        self.thread = threading.Thread(target=self._watch, name="contract-history", daemon=True)
        self.thread.start()

    def _watch(self):
        while not self.stop_event.wait(2):
            try:
                self.scan()
            except OSError:
                logger.exception("Cannot scan contract directory")

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join()
