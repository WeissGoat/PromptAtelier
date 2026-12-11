"""Local snapshots of contract Markdown as observed by the Web backend."""

import hashlib
import json
import logging
import sqlite3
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

    def restored_versions(self, contract_id: str):
        """Map a saved legacy submission (including frame size) back to its PNG version(s)."""
        if not self.database.is_file():
            return {}
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("BEGIN")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"image_submissions", "revisions"} <= tables:
                return {}
            scope = (self.root, contract_id)
            # Both tables are append-only. Rebuild only after a save or newly recovered images.
            stamp = db.execute("""SELECT
                (SELECT MAX(revision) FROM revisions WHERE root=? AND contract_id=? AND source='web'),
                (SELECT MAX(rowid) FROM image_submissions)""", scope).fetchone()
            cached = self._restored_versions.get(contract_id)
            if cached and cached[0] == stamp:
                return cached[1]
            candidates = {}
            for key, value in db.execute("""SELECT image_key, submission FROM image_submissions
                    WHERE root=? AND json_extract(image_key, '$[0]')=?""", scope):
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
                            versions.setdefault((frame.id, frame.positive, frame.negative, frame.size or "portrait"), set()).update(digests)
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
