"""Verify every batch in the gallery's original candidate groups. Rerun to resume."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from html import escape
import json
from pathlib import Path
import sqlite3
from threading import Event, Lock
import time
import zlib

from tools import legacy_compare_audit as audit
from tools import legacy_compare_gallery as gallery
from tools import legacy_compare_tasks as jobs

VERSION = 1


def plan(out):
    groups = {}
    for g in json.loads((out / "audit_samples.json").read_text("utf-8"))["groups"]:
        if audit.candidate(g):
            kind, start = g["task"].rsplit("_", 1)
            key = kind, start, g["worker"], tuple(g["slots"])
            groups[key] = g
    pools, _ = jobs.inventory_pools(out)
    for key, g in groups.items():
        if len(pools[key]) != g["size"]:
            raise ValueError(f"Inventory changed for {key}. Refresh the audit first.")
        for r in g["rows"]:
            _, root, day, rel, _, seed = pools[key][r["index"]]
            if (Path(root, day, rel), seed) != (Path(r["path"]), r["seed"]):
                raise ValueError(f"Sample changed for {key}. Refresh the audit first.")
    selected = jobs.select_rows(out, pools, {k: range(g["size"]) for k, g in groups.items()})
    return groups, selected


def prepare(out):
    db_path = jobs.prepare(out)
    with closing(jobs.connect(db_path)) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS full_rows(
            base TEXT PRIMARY KEY, stamp TEXT, payload BLOB, error TEXT
        ) WITHOUT ROWID""")
    return db_path


def check_one(db, row, slots, stats, refresh=False):
    updates, stamps = [], []
    for path in row.files:
        stamp = (str(path), jobs.VERSION, None, None)
        try:
            info = path.stat()
            stamp = (str(path), jobs.VERSION, info.st_size, info.st_mtime_ns)
            cached = not refresh and db.execute("""SELECT 1 FROM samples WHERE path=? AND version=?
                    AND size=? AND modified=? AND error IS NULL""", stamp).fetchone()
            if cached:
                stats["cached"] += 1
            else:
                payload = zlib.compress(jobs.canonical(jobs.metadata(path)).encode(), 1)
                updates.append((*stamp, payload, None))
                stats["read"] += 1
        except (OSError, ValueError, zlib.error) as exc:
            if not row.folder.anchor or not Path(row.folder.anchor).exists():
                raise
            updates.append((*stamp, None, str(exc)))
            stats["bad_files"] += 1
        stamps.append(stamp)
    base = str(row.files[0])
    token = jobs.digest([VERSION, slots, stamps])
    if not updates and db.execute(
        "SELECT 1 FROM full_rows WHERE base=? AND stamp=? AND error IS NULL", (base, token)
    ).fetchone():
        stats["resumed"] += 1
        return
    if updates:
        with db:
            db.execute("DELETE FROM full_rows WHERE base=?", (base,))
            db.executemany("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?)", updates)
    result = jobs.inspect_row(db, row, slots, full=True)
    error = result.get("error")
    if error:
        stats["errors"] += 1
    result.pop("details", None)
    result["deduplicated"] = True
    result["files"] = [p.name for p in row.files]
    payload = zlib.compress(jobs.canonical(result).encode(), 1)
    with db:
        db.execute("INSERT OR REPLACE INTO full_rows VALUES(?,?,?,?)", (base, token, payload, error))


def scan(out, selected, workers=4, refresh=False):
    database = prepare(out)
    drives = defaultdict(list)
    for key, (_, rows) in selected.items():
        for row in rows:
            drives[row.folder.drive].append((row, key[3]))
    stop = Event()
    started = time.monotonic()

    def run(drive, items, threads):
        items.sort(key=lambda x: (x[0].folder.parent, x[0].folder.name.rsplit("_", 1)[-1]))
        stats = Counter()
        mutex = Lock()
        todo = iter(items)

        def worker():
            with closing(jobs.connect(database)) as db:
                while not stop.is_set():
                    with mutex:
                        item = next(todo, None)
                    if item is None:
                        break
                    row, slots = item
                    try:
                        counts = Counter()
                        check_one(db, row, slots, counts, refresh)
                        counts["done"] = 1
                        with mutex:
                            stats.update(counts)
                            if stats["done"] % 500 == 0 or stats["done"] == len(items):
                                print(drive, stats["done"], "/", len(items), dict(stats),
                                      round(time.monotonic()-started, 1), "s", flush=True)
                    except BaseException:
                        stop.set()
                        raise
        with ThreadPoolExecutor(max_workers=threads) as pool:
            fs = [pool.submit(worker) for _ in range(threads)]
            for future in fs:
                future.result()
        return stats

    with ThreadPoolExecutor(max_workers=max(1, len(drives))) as pool:
        fs = [pool.submit(run, d, items, workers) for d, items in drives.items()]
        try:
            return sum((f.result() for f in fs), Counter())
        finally:
            stop.set()


def exclusion(row):
    if "error" in row:
        return "读取或校验失败"
    if not row["slots"] or row["slots"][0] != 0:
        return "缺少底图"
    if jobs.MISSING in row["artists"]:
        return "画风未记录"
    if len(row["artists"]) != 1:
        return "跨画风"
    if len(row["characters"]) > 1:
        return "同一行出现多个角色名"
    if len(jobs.kept_slots(row)) < 2:
        return "整批生成条件相同"
    if "无可见差异" in row["types"]:
        return "至少一个变体无可见差异"
    return None


def alternate_rows(inventory, row, slots):
    # A failed row can be replaced only as a unit, never one slot at a time.
    prefix = jobs.IMAGE.fullmatch(row.files[0].name)["prefix"].casefold()
    day = row.folder.parent
    while day.parent != day and not (len(day.name) == 8 and day.name.isdigit()):
        day = day.parent
    item = inventory.execute("SELECT names FROM folders WHERE root=? AND day=? AND relative=?",
                             (str(day.parent), day.name, str(row.folder.relative_to(day)))).fetchone()
    if not item:
        return
    seeds = defaultdict(list)
    for name in json.loads(item[0]):
        m = jobs.IMAGE.fullmatch(name)
        if m and m["seed"].isdigit() and m["prefix"].casefold() == prefix:
            seeds[int(m["seed"])].append(name)
    for seed in sorted(seeds.keys() - {row.seed}):
        for _, _, files in jobs.candidate_rows(seeds[seed]):
            if tuple(sorted(files)) == slots:
                yield jobs.Row(row.folder, seed, tuple(row.folder / files[s] for s in slots))


def load_checkpoint(db, row, slots):
    saved = db.execute("SELECT payload FROM full_rows WHERE base=?", (str(row.files[0]),)).fetchone()
    if not saved:
        return None
    result = json.loads(zlib.decompress(saved[0]))
    if (result["files"] != [p.name for p in row.files] or result["seed"] != row.seed
            or result["path"] != str(row.folder) or tuple(result["slots"]) != slots):
        raise ValueError(f"Stale inventory for {row.folder}. Resume the scan first.")
    # Older checkpoints contain per-column edits, not raw request identities.
    # Identical requests must have identical edits (or none versus the baseline).
    # Use these only to rule out impossible duplicates, then check the original metadata.
    if "error" not in result and not result.get("deduplicated"):
        edits = result["edits"]
        if "无可见差异" in result["types"] or any(edit in edits[:i] for i, edit in enumerate(edits)):
            return dict(jobs.inspect_row(db, row, slots, full=True), files=result["files"])
    return result


def checked_rows(out, selected, *, recover=False):
    inv = (out / "inventory.sqlite3").resolve().as_uri() + "?mode=ro"
    with closing(jobs.connect(out / "task_samples.sqlite3")) as db, closing(sqlite3.connect(inv, uri=True)) as inventory:
        for key, (count, rows) in selected.items():
            if len(rows) != count:
                raise ValueError(f"Partial group {key}")
            for row in rows:
                result = load_checkpoint(db, row, key[3])
                if result is None:
                    raise ValueError(f"Missing checkpoint for {row.files[0]}. Resume the scan first.")
                if "error" in result or jobs.MISSING in result["artists"]:
                    for other in alternate_rows(inventory, row, key[3]):
                        if recover:
                            check_one(db, other, key[3], Counter())
                        alt = load_checkpoint(db, other, key[3])
                        if alt and not exclusion(alt):
                            alt["replaced"] = dict(seed=row.seed, reason=exclusion(result), error=result.get("error"))
                            row, result = other, alt
                            break
                yield key, row, result


def sample(row, result, index):
    # Compact the repeated directory and filename prefix in file:// URLs.
    urls, provenance = gallery.retained_files(row, result)
    prefix = urls[0].rsplit("_", 1)[0]
    compact = all(url == f"{prefix}_{slot}.png" for slot, url in zip(jobs.logical_slots(result), urls))
    return dict(folder=row.folder.name, day=row.folder.parent.name, seed=row.seed,
                character="、".join(result["characters"]), strengths=result.get("strengths"),
                diff=index, **provenance, **({"prefix": prefix} if compact else {"images": urls}))


def regroup(groups, checked):
    sources = defaultdict(Counter)
    previous = defaultdict(list)
    for g in groups.values():
        signature = g["rows"][0]["content"]
        sources[signature]["size"] += g["size"]
        sources[signature]["sampled"] += len(g["rows"])
        previous[signature].extend(g["rows"])
    partial = {sid for sid, counts in sources.items() if counts["sampled"] < counts["size"]}
    by_source = defaultdict(Counter)
    output, offsets = {}, defaultdict(dict)
    rejected, reasons, recovered = [], Counter(), []
    totals = Counter()
    for key, row, actual in checked:
        g = groups[key]
        sid = g["rows"][0]["content"]
        totals["checked"] += 1
        totals["images"] += len(row.files)
        if actual.get("duplicates"):
            totals["duplicate_batches"] += 1
            totals["duplicates"] += len(actual["duplicates"])
        if "replaced" in actual:
            recovered.append(dict(path=str(row.folder), used=row.seed, **actual["replaced"]))
        reason = exclusion(actual)
        if reason:
            reasons[reason] += 1
            sources[sid]["excluded"] += 1
            rejected.append(dict(path=str(row.folder), seed=row.seed, reason=reason,
                                 error=actual.get("error"), source=sid))
            continue
        signature = actual["content"]
        by_source[sid][signature] += 1
        totals["included"] += 1
        totals["pairs"] += len(jobs.kept_slots(actual)) - 1
        totals["matching"] += sid == signature
        if signature not in output:
            output[signature] = dict(id=signature, artist=actual["artists"][0], slots=jobs.logical_slots(actual),
                                     types=actual["types"], model=actual["model"], samples=[],
                                     edits={}, tasks=set(), groups=set(), origins=set())
        exp = output[signature]
        exp["tasks"].add(g["task"])
        exp["groups"].add(key)
        exp["origins"].add(sid)
        diff = offsets[signature].setdefault(actual["strict"], str(len(offsets[signature])))
        exp["edits"].setdefault(diff, actual["edits"])
        exp["samples"].append(sample(row, actual, diff))
    if sum(s["size"] for s in sources.values()) != totals["checked"]:
        raise ValueError("Scan incomplete. Existing gallery retained.")
    experiments = sorted(output.values(), key=lambda e: (-len(e["samples"]), e["id"]))
    types = Counter()
    for e in experiments:
        sid = e["id"]
        e["batches"] = len(e["samples"])
        e["groups"] = len(e["groups"])
        e["tasks"] = len(e["tasks"])
        e["origins"] = sorted(e["origins"])
        e["discovered"] = sid not in sources
        types[" + ".join(e["types"])] += 1
        e["samples"].sort(key=lambda r: (r["day"], r["folder"].rsplit("_", 1)[-1], r["seed"]), reverse=True)
        # Translate the previous gallery's numeric links to the same batch in the expanded list.
        if sid in previous:
            positions = {(s["day"], s["folder"], s["seed"]): i for i, s in enumerate(e["samples"])}
            old = sorted(previous[sid], key=lambda r: (Path(r["path"]).parent.name,
                         Path(r["path"]).name.rsplit("_", 1)[-1], r["seed"]), reverse=True)
            e["legacy"] = [positions.get((Path(r["path"]).parent.name, Path(r["path"]).name, r["seed"]))
                           for r in old]
    def stats(ids):
        counts = Counter()
        for sid in ids:
            counts.update(by_source[sid])
        return dict(original=len(ids), batches=sum(sources[s]["size"] for s in ids),
                    sampled=sum(sources[s]["sampled"] for s in ids), accepted=sum(counts.values()),
                    split=sum(len(by_source[s]) > 1 for s in ids), distinct=len(counts),
                    multiple=sum(n >= 2 for n in counts.values()), single=sum(n == 1 for n in counts.values()))
    totals["new"] = len(output.keys() - sources.keys())
    totals["missing"] = len(sources.keys() - output.keys())
    totals["shared"] = sum(len(e["origins"]) > 1 for e in experiments)
    totals["excluded"] = len(rejected)
    details = {sid: dict(size=c["size"], sampled=c["sampled"], excluded=c["excluded"],
                         artist=previous[sid][0]["artists"][0], types=previous[sid][0]["types"],
                         results=dict(by_source[sid].most_common())) for sid, c in sources.items()}
    report = dict(total=totals, partial=stats(partial), previous=stats(sources.keys() - partial),
                  all=stats(sources), types=types, reasons=reasons, sources=details,
                  rejected=rejected, recovered=recovered)
    return experiments, report



def report_html(report):
    totals = report["total"]
    def line(title, s):
        cells = "".join(f"<td>{s[k]:,}</td>" for k in
                        ("original", "batches", "sampled", "accepted", "split", "distinct", "multiple", "single"))
        return f"<tr><th>{title}</th>{cells}</tr>"

    def link(signature):
        return f'<a href="gallery.html#{signature}" target="_blank" rel="noopener">{signature[:10]} ↗</a>'

    details = []
    for sid, source in sorted(report["sources"].items(), key=lambda x: -len(x[1]["results"])):
        results = source["results"]
        links = "".join(f'<li>{link(sig)}　{n:,} 批　{"原差异" if sig == sid else "不同差异"}</li>'
                        for sig, n in results.items())
        title = f'{escape(source["artist"])} · {" + ".join(source["types"])} · {sid[:10]}'
        details.append(f'<details><summary><b>{len(results)} 种</b>　{title}　原组 {source["size"]:,} 批'
                       f' · 排除 {source["excluded"]} 批</summary><ul>{links}</ul></details>')
    exceptions = "".join(f'<li>{escape(r["reason"])} · <a href="{escape(Path(r["path"]).as_uri())}">'
                         f'{escape(r["path"])}</a> · Seed {r["seed"]} {escape(r["error"] or "")}</li>'
                         for r in report["rejected"])
    reasons = "　".join(f"{k} {n} 批" for k, n in report["reasons"].items())
    swaps = "".join(f'<li>{escape(r["path"])} · {r["reason"]} · Seed {r["seed"]} → {r["used"]}</li>'
                    for r in report["recovered"])
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>历史对比 · 逐批核对</title>
<style>
body{{max-width:1150px;margin:32px auto;padding:0 16px;color:#1b3347;background:#f3f6fa;font:15px/1.7 system-ui}}
a,b{{color:#006d63}}h1{{font-size:26px}}h2{{font-size:18px}}
section,details{{background:white;padding:10px 16px;border-radius:9px;margin:6px 0;overflow-wrap:anywhere}}
section{{overflow:auto}}table{{border-collapse:collapse;width:100%;white-space:nowrap}}
th,td{{border-bottom:1px solid #dde5ee;text-align:right;padding:7px}}th:first-child{{text-align:left}}
summary{{cursor:pointer}}input{{font:inherit;padding:7px;width:min(92%,420px);border:1px solid #aec6d4;border-radius:6px}}
</style><h1>历史对比 · 逐批核对</h1>
<p><a href="gallery.html">打开全量预览</a>　<a href="audit.html">回看抽样报告</a></p>
<section>已检查 {totals["checked"]:,} 批，共 {totals["images"]:,} 个图位。
纳入 {totals["included"]:,} 批、{totals["pairs"]:,} 对。每批检查图号最多的一行 Seed。
在 {totals.get("duplicate_batches",0):,} 批中跳过 {totals.get("duplicates",0):,} 张重复图，同一组生成条件仅保留首次出现的图号。
<table><tr><th>原范围</th><th>候选</th><th>来源批数</th><th>曾抽查</th><th>纳入批数</th>
<th>发生拆分</th><th>不同差异</th><th>至少两批</th><th>仅一批</th></tr>
{line("原部分抽样", report["partial"])}{line("原逐批核对", report["previous"])}{line("合并去重", report["all"])}
</table><p>按去重后的变体顺序、画风、模型和每个变体的实际差异归组。忽略增删词的相对位置，保留词序移动及参数值。
一次偶发的词差也会形成独立条目。不同范围可能出现同一差异，合并行重新去重。</p>
原候选以外新增 {totals["new"]:,} 种，原候选中未再出现 {totals["missing"]:,} 种。
有 {totals["shared"]:,} 种差异来自多个原候选。{totals["matching"]:,} 批与所属原候选一致。</section>
<details><summary>未纳入预览 · {totals["excluded"]:,} 批　{reasons}</summary><ul>{exceptions}</ul></details>
<details><summary>同批改用另一整行 Seed · {len(report["recovered"])} 批</summary><ul>{swaps}</ul></details>
<h2>每个原候选实际包含哪些差异</h2>
<input type="search" placeholder="按画风、差异类型或编号搜索" oninput="for(const d of document.querySelectorAll('main details'))d.hidden=!d.textContent.toLowerCase().includes(this.value.trim().toLowerCase())">
<main>{"".join(details)}</main></html>"""


def publish(out, groups, selected, *, recover=False):
    experiments, report = regroup(groups, checked_rows(out, selected, recover=recover))
    if not experiments and groups:
        raise ValueError("No usable rows. Existing gallery retained.")
    page = gallery.render(experiments, full=report["total"], out=out)
    audit.write(out / "full.json", json.dumps(report, ensure_ascii=False, indent=2))
    audit.write(out / "full.html", report_html(report))
    audit.write(out / "gallery.html", page)
    print(report["total"], report["partial"], report["all"], report["reasons"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers", type=int, default=4, help="I/O workers per drive")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--refresh", action="store_true", help="Re-read PNG metadata even when unchanged")
    mode.add_argument("--report-only", action="store_true", help="Rebuild from a completed scan without checking disks")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be positive")
    out = args.out.resolve()
    with closing(sqlite3.connect(out / "scan.lock", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        groups, selected = plan(out)
        print("groups", len(groups), "batches", sum(n for n, _ in selected.values()), flush=True)
        if not args.report_only:
            stats = scan(out, selected, args.workers, args.refresh)
            audit.write(out / "full_scan.json", json.dumps(stats))
        publish(out, groups, selected, recover=not args.report_only)


if __name__ == "__main__":
    main()
