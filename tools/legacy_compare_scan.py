"""Filename-only inventory of dated legacy Compare folders. Re-run to resume."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from html import escape
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from threading import Event
import time

DEFAULT_ROOTS = [r"D:\AI\design\auto", r"G:\ai_auto"]
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "output" / "legacy_compare_scan"
IMAGE = re.compile(r"(?P<prefix>.+)_(?P<seed>[0-9]+|blank)_(?P<slot>[0-9]+)\.(png|jpe?g|webp)$", re.I)
EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
VERSION = 1


def is_date(name):
    if not re.fullmatch("[0-9]{8}", name):
        return False
    try:
        datetime.strptime(name, "%Y%m%d")
    except ValueError:
        return False
    return True


def inventory(names):
    """A row needs distinct slots for one prefix/seed. Never pair across folders."""
    rows = defaultdict(lambda: defaultdict(list))
    blanks = defaultdict(set)
    counts = Counter()
    for name in names:
        counts["images"] += 1
        match = IMAGE.fullmatch(name)
        if not match:
            counts["other"] += 1
            continue
        prefix = match["prefix"].casefold()
        slot = int(match["slot"])
        if match["seed"].lower() == "blank":
            counts["blank"] += 1
            blanks[prefix].add(slot)
            continue
        counts["numbered"] += 1
        rows[prefix, int(match["seed"])][slot].append(name)
    widths = Counter()
    prefixes = set()
    for (prefix, seed), slots in rows.items():
        counts["duplicate_files"] += sum(len(files) - 1 for files in slots.values())
        if len(slots) < 2:
            counts["single_rows"] += 1
            continue
        prefixes.add(prefix)
        widths[len(slots)] += 1
        counts["rows"] += 1
        counts["cells"] += len(slots)
        counts["pairs"] += len(slots) - 1
        counts["missing_zero"] += int(0 not in slots)
        counts["gaps"] += int(max(slots) - min(slots) + 1 != len(slots))
        counts["png_rows"] += int(all(any(f.lower().endswith(".png") for f in files)
                                      for files in slots.values()))
        counts["duplicate_rows"] += int(any(len(files) > 1 for files in slots.values()))
    counts["batches"] = len(prefixes)
    counts["folders"] = int(bool(prefixes))
    counts["blank_only_candidates"] = sum(len(slots) > 1 and prefix not in prefixes
                                          for prefix, slots in blanks.items())
    return counts, widths


def connect(path):
    db = sqlite3.connect(path, timeout=60)
    db.execute("PRAGMA synchronous=NORMAL")
    return db


def initialize(db):
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS folders(
            root TEXT, day TEXT, relative TEXT, modified INTEGER, version INTEGER,
            leaf INTEGER, counts TEXT, widths TEXT, names TEXT,
            PRIMARY KEY(root,day,relative)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS days(
            root TEXT, day TEXT, completed TEXT, PRIMARY KEY(root,day)
        ) WITHOUT ROWID;
    """)


def list_folder(path):
    names, children = [], []
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                info = entry.stat(follow_symlinks=False)
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                children.append(entry.name)
            elif entry.name.lower().endswith(EXTENSIONS) and entry.is_file(follow_symlinks=False):
                names.append(entry.name)
    return names, children


def scan_day(db, root, day, stats, stop, refresh=False):
    old = {rel: (mtime, version, leaf) for rel, mtime, version, leaf in db.execute(
        "SELECT relative,modified,version,leaf FROM folders WHERE root=? AND day=?", (root, day))}
    with db:
        db.execute("DELETE FROM days WHERE root=? AND day=?", (root, day))
    pending = [""]
    errors = []
    while pending:
        if stop.is_set():
            return errors
        rel = pending.pop()
        cached = old.pop(rel, None)
        path = os.path.join(root, day, rel)
        try:
            # NTFS parent listings can expose stale timestamps after a child file changes.
            # Stat the directory itself. Always walk parents to discover nested changes.
            stamp = os.stat(path, follow_symlinks=False).st_mtime_ns if rel else 0
            if rel and not refresh and cached == (stamp, VERSION, 1):
                stats["reused"] += 1
                continue
            names, children = list_folder(path)
        except OSError as exc:
            errors.append(f"{path}: {exc}")
            continue
        pending.extend(os.path.join(rel, name) for name in reversed(children))
        if not rel and not names:
            if cached:
                old[rel] = cached
            continue
        counts, widths = inventory(names)
        record = (root, day, rel, stamp, VERSION, int(not children),
                  json.dumps(counts), json.dumps(widths), json.dumps(sorted(names), ensure_ascii=False))
        # A successful directory listing and its cache stamp become visible together.
        with db:
            db.execute("INSERT OR REPLACE INTO folders VALUES(?,?,?,?,?,?,?,?,?)", record)
        stats["read"] += 1
    if not errors:
        with db:
            db.executemany("DELETE FROM folders WHERE root=? AND day=? AND relative=?",
                           ((root, day, rel) for rel in old))
            db.execute("INSERT OR REPLACE INTO days VALUES(?,?,?)",
                       (root, day, datetime.now().isoformat(timespec="seconds")))
        stats["removed"] += len(old)
    return errors


def scan_root(database, root, start, stop, refresh):
    stats, errors = Counter(), []
    started = time.monotonic()
    try:
        with os.scandir(root) as entries:
            days = sorted(e.name for e in entries if e.name >= start and is_date(e.name)
                          and e.is_dir(follow_symlinks=False)
                          and not getattr(e.stat(follow_symlinks=False), "st_file_attributes", 0)
                          & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError as exc:
        return stats, [str(exc)]
    if not days:
        return stats, [f"No calendar folders from {start} under {root}"]
    with closing(connect(database)) as db:
        for i, day in enumerate(days, 1):
            errors.extend(scan_day(db, root, day, stats, stop, refresh))
            if stop.is_set():
                return stats, errors
            if i == 1 or i % 10 == 0 or i == len(days):
                print(f"{root} {i}/{len(days)} {day} read={stats['read']} reused={stats['reused']} "
                      f"errors={len(errors)} elapsed={time.monotonic()-started:.1f}s", flush=True)
        if not errors:
            known = {row[0] for row in db.execute(
                "SELECT day FROM folders WHERE root=? AND day>=? UNION SELECT day FROM days WHERE root=? AND day>=?",
                (root, start, root, start))}
            with db:
                for missing in known.difference(days):
                    stats["removed"] += db.execute("DELETE FROM folders WHERE root=? AND day=?",
                                                   (root, missing)).rowcount
                    db.execute("DELETE FROM days WHERE root=? AND day=?", (root, missing))
    return stats, errors


def summarize(db, root, start):
    total, widths, months = Counter(), Counter(), defaultdict(Counter)
    for day, in db.execute("SELECT day FROM days WHERE root=? AND day>=?", (root, start)):
        months[day[:6]]["days"] += 1
    for day, raw_counts, raw_widths in db.execute(
            "SELECT day,counts,widths FROM folders WHERE root=? AND day>=?", (root, start)):
        counts = json.loads(raw_counts)
        month = months[day[:6]]
        month["directories"] += 1
        month.update(counts)
        widths.update(json.loads(raw_widths))
    for month in months.values():
        total.update(month)
    return dict(total=total, widths=widths, months=dict(sorted(months.items())))


def write_html(report, target):
    total = report["total"]
    columns = [
        ("days", "日期目录"), ("directories", "已列目录"), ("images", "图片文件"),
        ("batches", "候选批次"), ("rows", "Seed 行"), ("cells", "候选图位"), ("pairs", "候选对"),
    ]

    def table(rows):
        head = "".join(f"<th>{label}</th>" for _, label in columns)
        body = []
        for name, counts in rows:
            values = "".join(f"<td>{counts.get(key, 0):,}</td>" for key, _ in columns)
            body.append(f"<tr><th>{escape(name)}</th>{values}</tr>")
        return (f'<div class="scroll"><table><thead><tr><th>范围</th>{head}</tr></thead>'
                f'<tbody>{"".join(body)}</tbody></table></div>')

    roots = [(root, data["total"]) for root, data in report["roots"].items()]
    monthly = []
    for root, data in report["roots"].items():
        rows = [(month[:4] + "-" + month[4:], counts) for month, counts in data["months"].items()]
        monthly.append(f"<details><summary>{escape(root)} · {len(rows)} 个月</summary>{table(rows)}</details>")
    widths = []
    for key, count in sorted(report["widths"].items(), key=lambda x: int(x[0])):
        share = 100 * count / max(1, total.get("rows", 0))
        widths.append(f"<tr><th>{key} 个编号</th><td>{count:,}</td><td>{share:.2f}%</td>"
                      f"<td>{count * (int(key) - 1):,}</td></tr>")
    metrics = [
        ("numbered", "符合 Seed 和参数编号格式的文件"),
        ("blank", "blank 辅助图"), ("other", "其他命名的图片"),
        ("single_rows", "只有一个参数编号的 Seed 行"),
        ("blank_only_candidates", "有多个 blank 编号、缺少同 Seed 图对的批次"),
        ("png_rows", "每个编号都有 PNG 的候选行"),
        ("missing_zero", "缺少 0 号的候选行"), ("gaps", "中间缺号的候选行"),
        ("duplicate_rows", "同一编号有多个文件的候选行"),
    ]
    checks = "".join(f"<tr><th>{label}</th><td>{total.get(key, 0):,}</td></tr>" for key, label in metrics)
    start = datetime.strptime(report["start"], "%Y%m%d").date()
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>历史 Compare · 文件名普查</title>
<style>
body{{margin:32px auto;padding:0 18px;max-width:1060px;font:15px/1.7 system-ui;color:#192f43;background:#f6f8fa}}
h1{{font-size:26px}} h2{{font-size:19px;margin-top:26px}} p{{color:#526477}}
table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;background:white}}
th,td{{padding:8px 12px;text-align:right;border-bottom:1px solid #dde5ea;white-space:nowrap}}
th:first-child{{text-align:left}} thead{{background:#e2eee9;color:#1a554b}}
tbody th{{font-weight:500}} .scroll{{overflow:auto}} summary{{padding:8px 0;cursor:pointer;color:#126960}}
</style><h1>历史 Compare · 文件名普查</h1>
<p>自 {start} 起 · 完成于 {report["finished"].replace("T", " ")} · 读取错误 0</p>
{table(roots + [("合计", total)])}
<p>同目录同前缀算一批。同一 Seed 至少有两个不同编号才纳入。每行优先以 0 号为基准，缺失时取最小编号，
其余每个编号各计一对。图位按编号去重。文件名只能确认候选关系，实际差异和重生成能力待核对原图参数。</p>
<h2>按月查看</h2>{"".join(monthly)}
<h2>每行的参数编号数量</h2><div class="scroll"><table><thead><tr><th>编号数</th>
<th>Seed 行</th><th>占比</th><th>候选对</th></tr></thead><tbody>{"".join(widths)}</tbody></table></div>
<h2>文件和完整性检查</h2><div class="scroll"><table><tbody>{checks}</tbody></table></div>
<p>辅助图单独统计。缺少 0 号、中间缺号、同编号多文件的行可能重叠。</p></html>"""
    temp = target.with_suffix(".tmp")
    temp.write_text(html, encoding="utf-8")
    temp.replace(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="*", default=DEFAULT_ROOTS)
    parser.add_argument("--start", default="20250101")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--refresh", action="store_true", help="Re-list even unchanged leaf directories")
    args = parser.parse_args()
    if not is_date(args.start):
        parser.error("--start must be YYYYMMDD")
    roots = list(dict.fromkeys(os.path.normcase(os.path.abspath(root)) for root in args.roots))
    args.out.mkdir(parents=True, exist_ok=True)
    database = args.out / "inventory.sqlite3"
    stop = Event()
    with closing(sqlite3.connect(args.out / "scan.lock", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        with closing(connect(database)) as db:
            initialize(db)
            with ThreadPoolExecutor(max_workers=len(roots)) as pool:
                tasks = {r: pool.submit(scan_root, database, r, args.start, stop, args.refresh) for r in roots}
                try:
                    results = {r: task.result() for r, task in tasks.items()}
                except BaseException:
                    stop.set()
                    raise
            report = {"start": args.start, "finished": datetime.now().isoformat(timespec="seconds"),
                      "roots": {}, "total": Counter(), "widths": Counter(), "errors": []}
            for root, (stats, errors) in results.items():
                data = summarize(db, root, args.start)
                report["roots"][root] = {**data, "scan": stats}
                report["total"].update(data["total"])
                report["widths"].update(data["widths"])
                report["errors"].extend(errors)
            temp = args.out / "summary.tmp"
            temp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            temp.replace(args.out / ("partial.json" if report["errors"] else "summary.json"))
            if not report["errors"]:
                write_html(report, args.out / "report.html")
            print(dict(report["total"]), "errors", len(report["errors"]))
            return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
