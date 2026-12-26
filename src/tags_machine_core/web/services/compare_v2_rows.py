"""Transactional per-experiment storage. Cases are ordered, cells can be patched independently."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from typing import Any
from uuid import uuid4
import zlib

# Small existing experiments keep their JSON format and public wire contract.
PAGE_THRESHOLD = 500
CELL_THRESHOLD = 1500
MAX_PAGE = 100


def large(exp: dict) -> bool:
    count = len(exp.get("cases") or [])
    return large_counts(count, len(exp.get("variants") or []))


def large_counts(count: int, variants: int) -> bool:
    return count >= PAGE_THRESHOLD or count * variants >= CELL_THRESHOLD


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _pack(obj: Any) -> bytes:
    return zlib.compress(_json(obj).encode(), 1)


def _unpack(blob: bytes) -> Any:
    return json.loads(zlib.decompress(blob))


def _search(case: dict) -> str:
    return "\n".join(str(v or "") for v in (
        case.get("name"), case.get("character"), case.get("action"), case.get("id"),
        str(case["template"].get("seed", "")),
    )).casefold()


def _score(cell: dict, field: str):
    return (((cell.get("similarity") or {}).get(field)) or {}).get("similarity")


_SCHEMA = """
CREATE TABLE meta (id INTEGER PRIMARY KEY, header TEXT NOT NULL, summary TEXT NOT NULL);
CREATE TABLE source (seq INTEGER PRIMARY KEY, cid TEXT UNIQUE NOT NULL, search TEXT NOT NULL, data BLOB NOT NULL);
CREATE TABLE cell (
    seq INTEGER NOT NULL, col INTEGER NOT NULL, vid TEXT NOT NULL, data BLOB NOT NULL,
    dkey TEXT NOT NULL, rating TEXT, runnable INTEGER NOT NULL, done INTEGER NOT NULL,
    sim_base REAL, sim_source REAL, PRIMARY KEY(seq,col), UNIQUE(seq,vid)
) WITHOUT ROWID;
CREATE INDEX cell_group ON cell(dkey,seq,col);
CREATE INDEX cell_variant ON cell(vid,seq);
PRAGMA user_version=1;
"""


class RowFile:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connection(self, *, write=False):
        if not self.path.is_file():
            raise FileNotFoundError(self.path)
        mode = "rw" if write else "ro"
        db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=15)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    @staticmethod
    def meta(db):
        header, summary = db.execute("SELECT header,summary FROM meta WHERE id=1").fetchone()
        return json.loads(header), json.loads(summary)

    @staticmethod
    def _values(case, variants, row, seq):
        from .compare_v2 import resolve_cell_effective
        seen = set()
        for pos, var in enumerate(variants):
            vid = var["id"]
            cell = row.setdefault(vid, {"status": "idle"})
            resolved = resolve_cell_effective(case, var, cell.get("cellOverride"))
            for key in ("actualDiff", "actualDiffKey", "diffKinds", "isNoOp"):
                cell[key] = resolved[key]
            sig = resolved["effectiveSignature"]
            blocked = bool(cell["actualDiff"].get("positionIssue"))
            runnable = not blocked and not cell["isNoOp"] and sig not in seen
            if not blocked:
                seen.add(sig)
            done = cell.get("status") == "succeeded" and bool((cell.get("resultImage") or {}).get("path"))
            key = cell["actualDiffKey"]
            if cell["isNoOp"]:
                key = "__noop__"
            elif var.get("role") == "baseline" and key == "baseline":
                key = "__baseline__"
            yield (seq, pos, vid, _pack(cell), key, cell.get("rating"), int(runnable), int(done),
                   _score(cell, "vsBaseline"), _score(cell, "vsSource"))

    def replace(self, exp: dict) -> dict:
        """Build off to the side. Readers see either the old file or the complete new one."""
        from .compare_v2 import _build_experiment_summary
        if "page" in exp:
            raise ValueError("不能用分页结果覆盖整个实验")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix("." + uuid4().hex + ".tmp")
        header = {k: v for k, v in exp.items() if k not in ("cases", "cells")}
        header["layoutRevision"] = uuid4().hex
        header["storage"] = "sqlite"
        variants = header["variants"]
        if len({v["id"] for v in variants}) != len(variants):
            raise ValueError("重复的变体编号")
        try:
            db = sqlite3.connect(tmp)
            try:
                db.executescript(_SCHEMA)
                counts = [0, 0, 0]
                with db:
                    for seq, case in enumerate(exp["cases"]):
                        cid = case["id"]
                        db.execute("INSERT INTO source VALUES(?,?,?,?)", (seq, cid, _search(case), _pack(case)))
                        row = exp.setdefault("cells", {}).setdefault(cid, {})
                        records = list(self._values(case, variants, row, seq))
                        db.executemany("INSERT INTO cell VALUES(?,?,?,?,?,?,?,?,?,?)", records)
                        for rec in records:
                            counts[0] += rec[6]
                            counts[1] += rec[7]
                            counts[2] += rec[6] * (1 - rec[7])
                    summary = _build_experiment_summary(exp, counts=counts[:2])
                    summary.update(storage="sqlite", pendingCount=counts[2])
                    db.execute("INSERT INTO meta VALUES(1,?,?)", (_json(header), _json(summary)))
            finally:
                db.close()
            tmp.replace(self.path)
            exp.update(storage="sqlite", layoutRevision=header["layoutRevision"])
            return summary
        finally:
            tmp.unlink(missing_ok=True)

    @staticmethod
    def _load(db, header, records):
        cases = []
        cells = {}
        for seq, data in records:
            c = _unpack(data)
            cases.append(c)
            cells[c["id"]] = {vid: _unpack(blob) for vid, blob in db.execute(
                "SELECT vid,data FROM cell WHERE seq=? ORDER BY col", (seq,))}
        return dict(header, cases=cases, cells=cells)

    def read(self, *, offset=0, limit=None, query="", ids=None, pending=False, compact_list=False):
        with self.connection() as db:
            header, summary = self.meta(db)
            if ids is not None:
                rows = db.execute("SELECT seq,data FROM source WHERE cid IN (SELECT value FROM json_each(?)) ORDER BY seq",
                                  (_json(list(ids)),))
                return self._load(db, header, rows)
            if pending:
                return self._load(db, header, db.execute(
                    "SELECT seq,data FROM source WHERE seq IN (SELECT seq FROM cell WHERE runnable=1 AND done=0) ORDER BY seq"))
            if limit is None:
                return self._load(db, header, db.execute("SELECT seq,data FROM source ORDER BY seq"))
            limit = max(1, limit if compact_list else min(MAX_PAGE, limit))
            query = query.strip()
            where = " WHERE instr(search,?)>0" if query else ""
            args = (query.casefold(),) if query else ()
            total = (db.execute("SELECT count(*) FROM source" + where, args).fetchone()[0]
                     if query else summary["caseCount"])
            offset = max(0, offset)
            if not compact_list and offset >= total:
                offset = max(0, (total - 1) // limit * limit)
            exp = self._load(db, header, db.execute("SELECT seq,data FROM source" + where +
                            " ORDER BY seq LIMIT ? OFFSET ?", (*args, limit, offset)))
            exp["page"] = dict(offset=offset, limit=limit, total=total, query=query,
                               caseCount=summary["caseCount"], pendingCount=summary["pendingCount"],
                               ids=[c["id"] for c in exp["cases"]])
            return exp

    @staticmethod
    def _touch(db, header, summary):
        from .compare_v2 import _now_iso
        header["updatedAt"] = summary["updatedAt"] = _now_iso()
        db.execute("UPDATE meta SET header=?,summary=? WHERE id=1", (_json(header), _json(summary)))

    @staticmethod
    def _tags(db, header, summary):
        from .compare_v2 import _experiment_tags, _tags_for_kinds
        if not summary["caseCount"]:
            summary["experimentTags"] = _experiment_tags(header)
            return
        # A diff key describes the same kinds for every matching cell.
        baseline = [v["id"] for v in header["variants"] if v.get("role") == "baseline"]
        kinds = set()
        for (data,) in db.execute(
            "SELECT data FROM cell WHERE vid NOT IN (SELECT value FROM json_each(?)) GROUP BY dkey",
            (_json(baseline),),
        ):
            kinds.update(_unpack(data)["diffKinds"])
        summary["experimentTags"] = _tags_for_kinds(kinds)

    def update_header(self, patch, *, removed=(), additions=(), rebound=()):
        with self.connection(write=True) as db:
            header, summary = self.meta(db)
            header.update(patch)
            if removed or additions:
                self._edit_cases(db, header, summary, removed, additions)
            if rebound:
                header["layoutRevision"] = uuid4().hex
                for case in rebound:
                    seq, data = db.execute("SELECT seq,data FROM source WHERE cid=?", (case["id"],)).fetchone()
                    exp = self._load(db, header, [(seq, data)])
                    exp["cases"][0]["roleBinding"] = case.get("roleBinding")
                    db.execute("UPDATE source SET data=? WHERE seq=?", (_pack(exp["cases"][0]), seq))
                    self._rewrite_row(db, summary, seq, exp)
                self._tags(db, header, summary)
            for k in ("name", "description", "activeJobId"):
                if k in patch:
                    summary[k] = patch[k]
            if "brief" in patch:
                summary["briefGoal"] = (patch["brief"] or {}).get("goal", "")
            self._touch(db, header, summary)
            return summary

    def _edit_cases(self, db, header, summary, removed, additions):
        from .compare_v2 import sanitize_template_for_storage
        header["layoutRevision"] = uuid4().hex
        for cid in removed:
            seq, data = db.execute("SELECT seq,data FROM source WHERE cid=?", (cid,)).fetchone()
            run = _unpack(data).get("historyRun")
            runs = summary.get("historyRuns", {})
            if run and run in runs:
                runs[run] -= 1
                if not runs[run]:
                    del runs[run]
            db.execute("DELETE FROM cell WHERE seq=?", (seq,))
            db.execute("DELETE FROM source WHERE seq=?", (seq,))
        if additions:
            paths, hashes = set(), set()
            for (blob,) in db.execute("SELECT data FROM source"):
                image = _unpack(blob)["template"].get("sourceImage") or {}
                paths.add(str(image.get("sourcePath") or "").lower())
                hashes.add(image.get("sourceHash"))
            seq = db.execute("SELECT coalesce(max(seq), -1) FROM source").fetchone()[0]
            for case in additions:
                cid = case["id"]
                image = case["template"].get("sourceImage") or {}
                path = str(image.get("sourcePath") or "").lower()
                digest = image.get("sourceHash")
                if (path and path in paths) or (digest and digest in hashes):
                    continue
                if db.execute("SELECT 1 FROM source WHERE cid=?", (cid,)).fetchone():
                    continue
                case = dict(case, template=sanitize_template_for_storage(case["template"]))
                seq += 1
                db.execute("INSERT INTO source VALUES(?,?,?,?)", (seq, cid, _search(case), _pack(case)))
                db.executemany("INSERT INTO cell VALUES(?,?,?,?,?,?,?,?,?,?)",
                               self._values(case, header["variants"], {}, seq))
                paths.add(path)
                hashes.add(digest)
        summary["caseCount"] = db.execute("SELECT count(*) FROM source").fetchone()[0]
        counts = db.execute("SELECT sum(runnable),sum(done),sum(runnable*(1-done)) FROM cell").fetchone()
        summary.update(zip(("runnableCount", "succeededCount", "pendingCount"), (v or 0 for v in counts)))
        self._tags(db, header, summary)

    def patch(self, cid, vid, updates):
        """Rating and note writes touch only one cell and the revision, never re-resolve prompts."""
        with self.connection(write=True) as db:
            header, summary = self.meta(db)
            result = db.execute("SELECT seq,data FROM cell WHERE seq=(SELECT seq FROM source WHERE cid=?) AND vid=?",
                                (cid, vid)).fetchone()
            if not result:
                raise KeyError("样本或变体已不存在")
            seq, blob = result
            cell = _unpack(blob)
            for k, v in updates.items():
                if v is None:
                    cell.pop(k, None)
                else:
                    cell[k] = v
            if updates.keys() <= {"rating", "note"}:
                db.execute("UPDATE cell SET data=?,rating=? WHERE seq=? AND vid=?",
                           (_pack(cell), cell.get("rating"), seq, vid))
            else:
                exp = self._load(db, header, db.execute("SELECT seq,data FROM source WHERE seq=?", (seq,)))
                exp["cells"][cid][vid] = cell
                self._rewrite_row(db, summary, seq, exp)
                if "cellOverride" in updates:
                    self._tags(db, header, summary)
            self._touch(db, header, summary)
            return cell, summary

    def _rewrite_row(self, db, summary, seq, exp):
        case = exp["cases"][0]
        old = db.execute("SELECT sum(runnable),sum(done),sum(runnable*(1-done)) FROM cell WHERE seq=?", (seq,)).fetchone()
        records = list(self._values(case, exp["variants"], exp["cells"][case["id"]], seq))
        db.executemany("INSERT OR REPLACE INTO cell VALUES(?,?,?,?,?,?,?,?,?,?)", records)
        summary["runnableCount"] += sum(r[6] for r in records) - (old[0] or 0)
        summary["succeededCount"] += sum(r[7] for r in records) - (old[1] or 0)
        summary["pendingCount"] += sum(r[6] * (1 - r[7]) for r in records) - (old[2] or 0)

    def update_rows(self, ids, change):
        with self.connection(write=True) as db:
            header, summary = self.meta(db)
            for cid in dict.fromkeys(ids):
                result = db.execute("SELECT seq,data FROM source WHERE cid=?", (cid,)).fetchone()
                if result:
                    exp = self._load(db, header, [result])
                    change(exp, cid)
                    self._rewrite_row(db, summary, result[0], exp)
            self._touch(db, header, summary)
            return summary

    def plan_records(self):
        # Completed cells make up almost all historical runs. Read their flags only.
        with self.connection() as db:
            records = db.execute("""
                SELECT s.cid, c.vid, c.dkey='__noop__', c.runnable, c.done, c.dkey LIKE 'PENDING:%',
                       CASE WHEN NOT c.done THEN c.data END
                FROM cell AS c JOIN source AS s ON s.seq=c.seq ORDER BY c.seq,c.col
            """)
            for cid, vid, noop, runnable, done, blocked, blob in records:
                failed = not done and _unpack(blob).get("status") == "failed"
                yield cid, vid, noop, not runnable, done, failed, None, blocked

    @staticmethod
    def summary_records(db):
        """Stream saved cell summaries without fetching source templates or resolving prompts."""
        for vid, blob in db.execute("SELECT vid,data FROM cell ORDER BY seq,col"):
            yield vid, _unpack(blob)

    def column_stats(self):
        with self.connection() as db:
            return {vid: dict(runnable=run, succeeded=done, star=star, passCount=passed,
                              fail=fail, avgSimBase=base, avgSimSrc=source)
                    for vid, run, done, star, passed, fail, base, source in db.execute(
                        """SELECT vid,sum(runnable),sum(done),sum(rating IS 'star'),
                           sum(rating IS 'pass'),sum(rating IS 'fail'),avg(sim_base),avg(sim_source)
                           FROM cell GROUP BY vid""")}

    def group_counts(self, by_variant):
        """Read counts, plus one representative diff per key. No source templates are decoded."""
        from .compare_v2 import format_actual_diff_label
        field = "vid" if by_variant else "dkey"
        with self.connection() as db:
            header, _ = self.meta(db)
            variants = {v["id"]: v for v in header["variants"]}
            # SQLite's single MIN selects the other non-aggregate fields from its row.
            rows = db.execute(f"""SELECT {field},count(*),sum(done),sum(rating IS 'star'),
                sum(rating IS 'pass'),sum(rating IS 'fail'),total(sim_base),count(sim_base),
                total(sim_source),count(sim_source),data,vid,min(seq)
                FROM cell GROUP BY {field}""")
            for key, total, done, star, passed, fail, bs, bn, ss, sn, blob, vid, _ in rows:
                cell = _unpack(blob)
                baseline = variants[vid].get("role") == "baseline" and cell["actualDiffKey"] == "baseline"
                if by_variant:
                    key = f'{header["id"]}::{vid}'
                    label = f'{header["name"]} · {variants[vid]["name"]}'
                elif key == "__noop__":
                    label = "无实际变化 (跳过)"
                else:
                    label = format_actual_diff_label(cell["actualDiff"], is_baseline=baseline)
                yield dict(key=key, label=label, isBaseline=baseline, diffKinds=cell["diffKinds"],
                           actualDiff=cell["actualDiff"], totalCount=total, succeededCount=done,
                           ratings={"star": star, "pass": passed, "fail": fail},
                           metrics=[bs, bn, ss, sn])

    def group_rows(self, key, by_variant, offset, limit):
        field = "vid" if by_variant else "dkey"
        value = key.split("::", 1)[1] if by_variant else key
        with self.connection() as db:
            header, _ = self.meta(db)
            cells = db.execute(f"SELECT seq,vid FROM cell WHERE {field}=? ORDER BY seq,col LIMIT ? OFFSET ?",
                               (value, limit, offset)).fetchall()
            seqs = list(dict.fromkeys(seq for seq, _ in cells))
            records = db.execute("SELECT seq,data FROM source WHERE seq IN (SELECT value FROM json_each(?)) ORDER BY seq",
                                 (_json(seqs),))
            exp = self._load(db, header, records)
            cids = dict(zip(seqs, (c["id"] for c in exp["cases"]), strict=True))
            return exp, {(cids[seq], vid) for seq, vid in cells}


def grouped_page(store, artist_id, exp_ids, group_by, *, offset, limit, group_key, item_offset, item_limit, kind, sort):
    """Merge JSON and SQLite counts before paging. Fetch items only for the selected groups."""
    by_variant = group_by == "variant"
    combined = {}
    sources = {}

    def add(grp, src):
        key = grp["key"]
        if group_key and group_key != key:
            return
        if kind and kind != "all":
            if not (grp["isBaseline"] if kind == "baseline" else kind in grp["diffKinds"]):
                return
        sources.setdefault(key, []).append((src, grp["totalCount"]))
        if key not in combined:
            combined[key] = grp
            return
        dest = combined[key]
        for count in ("totalCount", "succeededCount"):
            dest[count] += grp[count]
        for rating in dest["ratings"]:
            dest["ratings"][rating] += grp["ratings"][rating]
        dest["metrics"] = [x+y for x, y in zip(dest["metrics"], grp["metrics"], strict=True)]

    for eid in exp_ids:
        db = store._rows(eid)
        if db:
            for grp in db.group_counts(by_variant):
                add(grp, db)
        elif store._experiment_path(eid).is_file():
            exp = store._load_experiment_unlocked(eid)
            for grp in store._diff_groups([exp], group_by):
                items = grp.pop("items")
                metrics = []
                for which in ("vsBaseline", "vsSource"):
                    vals = [v for it in items if (v := _score(it, which)) is not None]
                    metrics.extend([sum(vals), len(vals)])
                add(dict(grp, metrics=metrics), items)
    for grp in combined.values():
        bs, bn, ss, sn = grp.pop("metrics")
        grp.update(avgSimVsBaseline=round(bs/bn, 4) if bn else None,
                   avgSimVsSource=round(ss/sn, 4) if sn else None)

    def order(grp):
        impact = 0
        if sort == "impact":
            impact = next((v for v in (grp["avgSimVsBaseline"], grp["avgSimVsSource"]) if v is not None), 2)
        return not grp["isBaseline"], impact, -grp["totalCount"], grp["label"], grp["key"]

    selected = sorted(combined.values(), key=order)[offset:offset+limit]
    for grp in selected:
        key = grp["key"]
        grp["items"] = items = []
        skip = item_offset
        for src, count in sources[key]:
            if count <= skip:
                skip -= count
                continue
            remaining = item_limit - len(items)
            if isinstance(src, list):
                items.extend(src[skip:skip+remaining])
            else:
                exp, wanted = src.group_rows(key, by_variant, skip, remaining)
                for part in store._diff_groups([exp], group_by, wanted):
                    if part["key"] == key:
                        items.extend(part["items"])
            skip = 0
            if len(items) >= item_limit:
                break
    return dict(artistId=artist_id, groupBy=group_by, groups=selected, totalGroups=len(combined),
                offset=offset, limit=limit, itemOffset=item_offset)
