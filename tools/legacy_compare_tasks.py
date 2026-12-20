"""Sample dated Compare jobs from legacy_compare_scan. Run with python -m tools.legacy_compare_tasks."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from html import escape
import json
from pathlib import Path
import re
import sqlite3
from threading import Event
import time
import zlib

from tags_machine_core.verification.image_params import read_image_parameters
from tags_machine_core.web.services.compare_history_diff import canonical, compare, digest, sample_from_metadata
from tags_machine_core.web.services.history_index import read_png_text_chunks_fast
from tools.legacy_compare_scan import DEFAULT_OUT, IMAGE, connect

JOB = re.compile(r"(.+)_(\d{10})_(\d+)_(\d{10})")
VERSION = 1
MISSING = "〈画风未记录〉"


@dataclass(frozen=True)
class Row:
    folder: Path
    seed: int
    files: tuple[Path, ...]


def candidate_rows(names):
    rows = defaultdict(lambda: defaultdict(dict))
    for name in names:
        match = IMAGE.fullmatch(name)
        if not match or not match["seed"].isdigit():
            continue
        slots = rows[match["prefix"].casefold()][int(match["seed"])]
        slot = int(match["slot"])
        if slot not in slots or name.lower().endswith(".png"):
            slots[slot] = name
    for prefix, seeds in rows.items():
        valid = [(seed, files) for seed, files in seeds.items() if len(files) >= 2]
        if valid:
            seed, files = min(valid, key=lambda x: (-len(x[1]), 0 not in x[1], x[0]))
            yield prefix, seed, files


def inventory_pools(out):
    summary = json.loads((out / "summary.json").read_text("utf-8"))
    pools = defaultdict(list)
    unknown = 0
    with closing(sqlite3.connect((out / "inventory.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for root, info in summary["roots"].items():
            size = db.execute("SELECT count(*) FROM days WHERE root=? AND day>=?",
                              (root, summary["start"])).fetchone()[0]
            if size != info["total"]["days"]:
                raise ValueError(f"Incomplete inventory for {root}. Resume legacy_compare_scan first.")
            query = """SELECT day,relative,names FROM folders
                       WHERE root=? AND day>=? AND widths!='{}'"""
            for day, relative, names in db.execute(query, (root, summary["start"])):
                match = JOB.fullmatch(Path(relative).name)
                for prefix, seed, files in candidate_rows(json.loads(names)):
                    if not match:
                        unknown += 1
                        continue
                    kind, start, worker, when = match.groups()
                    key = kind, start, worker, tuple(sorted(files))
                    pools[key].append((when, root, day, relative, prefix, seed))
    if sum(map(len, pools.values())) + unknown != summary["total"]["batches"]:
        raise ValueError("Inventory and summary disagree. Finish legacy_compare_scan first.")
    for pool in pools.values():
        pool.sort()
    return pools, unknown


def select_rows(out, pools, selections):
    result = {}
    with closing(sqlite3.connect((out / "inventory.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for key, indices in selections.items():
            pool = pools[key]
            rows = []
            for i in sorted(indices):
                _, root, day, relative, prefix, seed = pool[i]
                folder = Path(root, day, relative)
                names, = db.execute("SELECT names FROM folders WHERE root=? AND day=? AND relative=?",
                                    (root, day, relative)).fetchone()
                files = next(f for p, _, f in candidate_rows(json.loads(names)) if p == prefix)
                rows.append(Row(folder, seed, tuple(folder / files[s] for s in key[3])))
            result[key] = len(pool), rows
    return result


def sample_indices(size, points=3):
    # 3, 5, 9, 17 ... form nested grids so each pass keeps earlier samples.
    return {min(i * size // (points - 1), size - 1) for i in range(points)}


def plan(out):
    pools, unknown = inventory_pools(out)
    return select_rows(out, pools, {k: sample_indices(len(p)) for k, p in pools.items()}), unknown


def metadata(path):
    chunks = read_png_text_chunks_fast(path, before_idat=True)
    if chunks.get("Comment") and chunks.get("artist") and not chunks.get("tags_machine_core"):
        params = json.loads(chunks["Comment"])
    else:
        meta = read_image_parameters(path)
        chunks, params = meta["png_text"], meta["parameters"]
    if not isinstance(params, dict) or params.get("seed") is None:
        raise ValueError("缺少 PNG 生成参数或 seed")
    # Compare references by content, never persist embedded image payloads.
    for key in ("reference_image", "reference_image_multiple", "director_reference_images", "image", "mask"):
        if params.get(key):
            params[key] = {"sha256": digest(params[key])}
    keys = ("Source", "artist", "artist_path", "character", "tags_machine_core")
    return {"parameters": params, "png_text": {**{k: chunks[k] for k in keys if k in chunks},
                                              "Comment": True}}


def prepare(out):
    database = out / "task_samples.sqlite3"
    with closing(connect(database)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS samples (
            path TEXT PRIMARY KEY, version INTEGER, size INTEGER, modified INTEGER,
            payload BLOB, error TEXT) WITHOUT ROWID""")
    return database


def collect(database, drive, rows, stop, refresh=False):
    stats = Counter()
    started = time.monotonic()
    with closing(connect(database)) as db:
        for i, row in enumerate(rows, 1):
            if stop.is_set():
                break
            updates = []
            for path in row.files:
                stamp = (str(path), VERSION, None, None)
                try:
                    info = path.stat()
                    stamp = (str(path), VERSION, info.st_size, info.st_mtime_ns)
                    if not refresh and db.execute("""SELECT 1 FROM samples WHERE path=? AND version=?
                        AND size=? AND modified=? AND error IS NULL""", stamp).fetchone():
                        stats["cached"] += 1
                        continue
                    payload = zlib.compress(canonical(metadata(path)).encode(), 1)
                    updates.append((*stamp, payload, None))
                    stats["read"] += 1
                except (OSError, ValueError, zlib.error) as exc:
                    updates.append((*stamp, None, str(exc)))
                    stats["error"] += 1
            if updates:
                with db:
                    db.executemany("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?)", updates)
            if i % 250 == 0 or i == len(rows):
                print(drive, i, "/", len(rows), dict(stats), round(time.monotonic() - started, 1), "s", flush=True)
    return stats


def scan(out, groups, refresh=False):
    database = prepare(out)
    drives = defaultdict(list)
    for _, rows in groups.values():
        for row in rows:
            drives[row.folder.drive].append(row)
    stop = Event()
    with ThreadPoolExecutor(max_workers=max(1, len(drives))) as pool:
        futures = [pool.submit(collect, database, drive, sorted(rows, key=lambda r: r.folder), stop, refresh)
                   for drive, rows in drives.items()]
        try:
            return sum((f.result() for f in futures), Counter())
        finally:
            stop.set()


def pair_diff(left, right):
    _, changes, _, params = compare(left, right)
    types = {key.split("·")[0] for key in changes}
    if MISSING not in (left.artist, right.artist) and left.artist != right.artist:
        types.add("跨画风")
    for key in params:
        if key.startswith("reference_") or "vibe" in key:
            types.add("Vibe")
        elif key.startswith("director_reference"):
            types.add("角色参考")
        else:
            types.add("参数")
    return changes, params, sorted(types or {"无可见差异"})


def short(value, limit=45):
    if isinstance(value, dict) and "sha256" in value:
        return "#" + value["sha256"][:8]
    text = str(value)
    return text if len(text) <= limit else text[:limit] + "…"


def describe(changes, params):
    parts = [f"{k} {short(a)} → {short(b)}" for k, (a, b) in params.items()]
    for channel, edits in changes.items():
        for sign in ("-", "+"):
            if sign in edits:
                words = edits[sign]
                parts.append(f"{channel} {sign}{len(words)} " + short(", ".join(words), 75))
        for word, i, j in edits.get("移位", [])[:2]:
            parts.append(f"{channel} {short(word)} 移位 {i} → {j}")
    return short(" · ".join(parts), 300)


def kept_slots(row):
    skipped = {slot for slot, _ in row.get("duplicates", [])}
    return [slot for slot in row["slots"] if slot not in skipped]


def logical_slots(row):
    # Close only gaps explained by verified duplicates. A missing file is not a duplicate.
    skipped = [slot for slot, _ in row.get("duplicates", [])]
    return [slot - sum(other < slot for other in skipped) for slot in kept_slots(row)]


def inspect_row(db, row, slots, *, full=False, metadata=None):
    result = {"path": str(row.folder), "seed": row.seed, "slots": slots}
    samples, characters = [], []
    seen, duplicates = {}, []
    if metadata is not None and len(metadata) != len(slots):
        raise ValueError("Metadata count does not match historical slots")
    for index, (slot, path) in enumerate(zip(slots, row.files, strict=True)):
        if metadata is not None:
            meta = metadata[index]
        else:
            record = db.execute("SELECT payload,error,size FROM samples WHERE path=? AND version=?",
                                (str(path), VERSION)).fetchone()
            if not record:
                raise RuntimeError(f"Unscanned file: {path}")
            payload, error, size = record
            if error:
                return dict(result, error=f"{path.name} · " + ("空文件" if size == 0 else error))
            meta = json.loads(zlib.decompress(payload))
        chunks = meta["png_text"]
        if not (chunks.get("artist_path") or chunks.get("artist")):
            meta = dict(meta, png_text=dict(chunks, artist=MISSING))
        try:
            sample = sample_from_metadata(path, meta)
        except (ValueError, TypeError, AttributeError) as exc:
            return dict(result, error=f"{path.name} · {exc}")
        if sample.seed != row.seed:
            return dict(result, error=f"{path.name} · seed 与文件名不符")
        characters.append(str(meta["png_text"].get("character") or ""))
        # Compare the complete saved request before normalizing words or extracting edits.
        # References in the metadata cache are hashes of the ordered, embedded encodings.
        key = digest([sample.backend, sample.artist, sample.params.get("model"), meta["parameters"]])
        if key in seen:
            duplicates.append([slot, seen[key]])
            continue
        seen[key] = slot
        samples.append(sample)
    if duplicates:
        result["duplicates"] = duplicates
    base = samples[0]
    strict, content, labels, details, fields = [], [], set(), [], set()
    for slot, other in zip(kept_slots(result)[1:], samples[1:]):
        changes, params, types = pair_diff(base, other)
        labels.update(types)
        fields.update(params)
        # Ignore offsets of additions/removals only. Actual moves stay directional.
        words = {channel: {k: v for k, v in edits.items() if k in {"+", "-", "移位"}}
                 for channel, edits in changes.items()}
        strict.append([changes, params])
        content.append([words, params])
        details.append([slot, types, describe(changes, params)])
    if not strict:
        labels.add("无可见差异")
    identity = [logical_slots(result), [[s.backend, s.artist, s.params.get("model")] for s in samples]]
    # Preserve eligibility when only some batches collapse two otherwise identical
    # edits (for example the same insertion at different positions). Never group by this key.
    if duplicates and all(first != slots[0] for _, first in duplicates):
        kept = kept_slots(result)
        origins = dict(duplicates)
        indexes = [kept.index(origins.get(slot, slot)) for slot in slots]
        result["unfiltered_content"] = digest([
            [slots, [identity[1][i] for i in indexes]], [content[i-1] for i in indexes[1:]]])
    if full:
        result.update(edits=strict, model=base.params.get("model"))
        if "Vibe" in labels:
            result["strengths"] = [s.params.get("reference_strength_multiple") for s in samples]
    return dict(result, strict=digest([identity, strict]), content=digest([identity, content]),
                types=sorted(labels), details=details, fields=sorted(fields),
                artists=list(dict.fromkeys(s.artist for s in samples)),
                characters=list(dict.fromkeys(c for c in characters if c)),
                has_nodes=all(s.nodes for s in samples))


STATES = ("细节一致", "仅增减位置不同", "仅类型一致", "类型变化", "仅一批", "待核实")


def status(rows):
    if any("error" in r for r in rows):
        return STATES[5]
    if len(rows) == 1:
        return STATES[4]
    known = all(MISSING not in r["artists"] for r in rows)
    if known and len({r["strict"] for r in rows}) == 1:
        return STATES[0]
    if known and len({r["content"] for r in rows}) == 1:
        return STATES[1]
    if len({tuple(r["types"]) for r in rows}) == 1:
        return STATES[2]
    return STATES[3]


def analyze(out, groups, unknown):
    tasks, streams = defaultdict(list), defaultdict(list)
    totals = Counter()
    fields, combos, labels = Counter(), Counter(), Counter()
    counts, batches = {}, {}
    with closing(connect(out / "task_samples.sqlite3")) as db:
        for key, (n, sample) in groups.items():
            rows = [inspect_row(db, r, key[3]) for r in sample]
            for row in rows:
                totals["images"] += len(row["slots"])
                totals["rows"] += 1
                if "error" in row:
                    totals["errors"] += 1
                    continue
                totals["pairs"] += len(kept_slots(row)) - 1
                totals["duplicates"] += len(row.get("duplicates", []))
                totals["node_rows"] += row["has_nodes"]
                totals["missing_artist"] += MISSING in row["artists"]
                totals["multi_character"] += len(row["characters"]) > 1
                combos[" + ".join(row["types"])] += 1
                labels.update(row["types"])
                fields.update(row["fields"])
            item = dict(worker=key[2], slots=key[3], count=n, rows=rows, status=status(rows))
            streams[key[:3]].append(item)
            tasks[key[:2]].append(item)
    for level, units in [("tasks", tasks.values()), ("workers", streams.values()),
                         ("groups", ([g] for gs in tasks.values() for g in gs))]:
        counts[level], batches[level] = Counter(), Counter()
        for unit in units:
            state = status([r for g in unit for r in g["rows"]])
            counts[level][state] += 1
            batches[level][state] += sum(g["count"] for g in unit)
    totals["batches"] = sum(batches["tasks"].values())
    totals["unknown"] = unknown
    totals["multi_worker"] = sum(len({g["worker"] for g in gs}) > 1 for gs in tasks.values())
    totals["multi_slots"] = sum(len(gs) > 1 for gs in streams.values())
    return {"total": totals, "counts": counts, "batches": batches, "types": labels,
            "combinations": dict(combos.most_common()), "fields": dict(fields.most_common())}, tasks



def sample_html(row):
    folder = Path(row["path"])
    link = f'<a href="{escape(folder.as_uri())}">{escape(folder.parent.name)} / {escape(folder.name)}</a>'
    title = f'{link} · seed {row["seed"]}'
    if "error" in row:
        return f'<p>{title}<br><b>{escape(row["error"])}</b></p>'
    artist = escape("、".join(row["artists"]))
    char = escape("、".join(row["characters"]))
    if row.get("duplicates"):
        title += " · 跳过重复图号 " + "、".join(f"{s}（同 {first}）" for s, first in row["duplicates"])
    pairs = "".join(f'<li><b>{row["slots"][0]} → {slot}　{" + ".join(types)}</b>　{escape(text)}</li>'
                    for slot, types, text in row["details"])
    return (f'<section>{title}<br>{artist}　{char}<br>差异指纹 {row["content"][:10]}'
            f' · 含增减位置 {row["strict"][:10]}<ul>{pairs}</ul></section>')


def task_html(key, groups):
    rows = [r for g in groups for r in g["rows"]]
    state = status(rows)
    types = sorted({t for row in rows for t in row.get("types", [])})
    days = sorted({Path(r["path"]).parent.name for r in rows})
    n = sum(g["count"] for g in groups)
    labels = " + ".join(types)
    title = (f'<summary><span>{state}</span>　{days[0]}　{escape(key[0])}_{key[1]}'
             f'　<b>{n:,} 批</b> · 抽 {len(rows)} 批　{labels}</summary>')
    content = []
    for g in sorted(groups, key=lambda x: (int(x["worker"]), -x["count"])):
        numbers = ", ".join(map(str, g["slots"]))
        content.append(f'<h3>并行编号 {g["worker"]}　图号 {numbers}　{g["count"]:,} 批 · {g["status"]}</h3>')
        content.extend(sample_html(r) for r in g["rows"])
    return (f'<details class="task" data-state="{state}" data-types="{labels}">'
            f'{title}{"".join(content)}</details>')


def report_html(report, tasks):
    total = report["total"]
    counts = report["counts"]
    task_counts = counts["tasks"]
    comparable = sum(task_counts[s] for s in STATES[:4])
    same_type = comparable - task_counts["类型变化"]
    same_content = task_counts["细节一致"] + task_counts["仅增减位置不同"]
    table = ""
    for state in STATES:
        table += (f'<tr><th>{state}</th><td>{counts["tasks"][state]:,}</td>'
                  f'<td>{counts["workers"][state]:,}</td><td>{counts["groups"][state]:,}</td>'
                  f'<td>{report["batches"]["groups"][state]:,}</td></tr>')
    def options(keys):
        return "".join(f"<option>{escape(k)}</option>" for k in keys)

    def distribution(key):
        return "　".join(f'{escape(k)} <b>{v:,}</b>' for k, v in report[key].items())

    listing = "".join(task_html(k, groups) for k, groups in
                      sorted(tasks.items(), key=lambda item: item[0][1], reverse=True))
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>历史 Compare · 任务抽查</title>
<style>
body{{max-width:1180px;margin:32px auto;padding:0 16px;font:15px/1.7 system-ui;color:#1b3347;background:#f3f6fa}}
a,summary span{{color:#086c66}}summary{{cursor:pointer;padding:10px}}h1{{font-size:26px}}h2{{font-size:20px}}
section,details,.card{{background:white;padding:6px 14px;border-radius:8px;margin:6px 0;overflow-wrap:anywhere}}
h3{{font-size:15px;background:#edf4f6;padding:8px}}section{{border-left:3px solid #bbd8d3}}
table{{width:100%;background:white;border-collapse:collapse;font-variant-numeric:tabular-nums}}
th,td{{padding:6px 12px;border-bottom:1px solid #dfe9ee;text-align:right}}th:first-child{{text-align:left}}
nav{{position:sticky;top:0;background:#e1edee;padding:10px;border-radius:6px}}
select,input,button{{padding:7px;margin:4px 2px;border:1px solid #a9bec7;border-radius:5px;background:white}}
.task[open]>summary{{font-weight:bold}}li{{margin:4px 0}}ul{{padding-left:22px}}
</style><h1>历史 Compare · 任务抽查</h1>
<p><a href="report.html">第一轮文件名普查</a>　已识别 {total["batches"]:,} 批 · 未识别 {total["unknown"]:,} 批　
抽 {total["rows"]:,} 批 / {total["images"]:,} 张 · 跳过重复图 {total["duplicates"]:,} 张 · 有效 {total["pairs"]:,} 对 · 异常 {total["errors"]} 批</p>
<div class="card"><p>可跨批核对的 <b>{comparable:,}</b> 个任务中，<b>{same_type:,}</b> 个抽样类型一致
（{same_type/max(1,comparable):.1%}），其中 <b>{same_content:,}</b> 个在忽略增删词的位置后差异内容也一致。</p>
<p>按目录名前缀和启动时间识别任务。每个并行编号再按实际图号集合分组，每组按批次时间取首、中、尾。
每批只取图号最多的一行，优先有 0 号，再取最小 seed。同一行以最小编号为基准，核对 PNG 内实际 seed 后逐项比较。</p>
<table><thead><tr><th>抽样结论</th><th>任务</th><th>按并行编号</th><th>再按图号分组</th><th>这些分组包含的批次</th></tr></thead>
<tbody>{table}<tr><th>总计</th><td>{len(tasks):,}</td><td>{sum(counts["workers"].values()):,}</td>
<td>{sum(counts["groups"].values()):,}</td><td>{total["batches"]:,}</td></tr></tbody></table>
<p>三列各自统计。最后一列为整组规模，不能当作逐批验证结果。细节一致要求图号、画风、模型及各对差异一致。
仅增减位置不同仍保留真正移位。类型按一行出现的差异种类取集合，不区分顺序、次数、具体词和参数值。
跨画风只说明画风标记变化。无可见差异仅针对已记录并参与比较的字段。</p>
<p>{total["multi_worker"]} 个任务有多个并行编号，{total["multi_slots"]} 条并行记录出现多种图号组合。
{total["multi_character"]} 个样本在同一行中出现不同角色名。
{total["missing_artist"]} 个有效样本缺画风记录，最多判为类型一致。
{total["node_rows"]} 个有效样本有完整角色节点引用。没有引用时保留原词差，不按角色名猜测并删词。</p></div>
<h2>有效样本的差异分布</h2><div class="card">{distribution("types")}　（可重叠，按批计）</div>
<details><summary>展开类型组合与参数字段</summary><p>{distribution("combinations")}</p><p>{distribution("fields")}</p></details>
<h2>按任务复核</h2><nav><select id="state"><option value="">全部结论</option>{options(STATES)}</select>
<select id="kind"><option value="">全部类型</option>{options(report["types"])}</select>
<input id="query" placeholder="任务时间戳、日期或名称"><button id="close">全部折叠</button> <b id="hits"></b></nav>
{listing}
<script>
const all=[...document.querySelectorAll('.task')], pick=id=>document.getElementById(id);
function filter(){{
 let n=0;
 for(const el of all){{
  el.hidden=!!((pick('state').value && el.dataset.state!==pick('state').value) ||
   !el.dataset.types.includes(pick('kind').value) ||
   !el.firstElementChild.textContent.toLowerCase().includes(pick('query').value.trim().toLowerCase()));
  if(!el.hidden)n++;
 }}
 pick('hits').textContent=n+' 个任务';
}}
document.querySelector('nav').oninput=filter;
pick('close').onclick=()=>all.forEach(el=>el.open=false);
filter();
</script></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--refresh", action="store_true", help="Discard cached metadata for current sample")
    args = parser.parse_args()
    out = args.out
    with closing(sqlite3.connect(out / "scan.lock", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        groups, unknown = plan(out)
        print("groups", len(groups), "unrecognized batches", unknown, flush=True)
        stats = scan(out, groups, args.refresh)
        report, tasks = analyze(out, groups, unknown)
        report["scan"] = stats
        print(report["total"], report["counts"], flush=True)
        for suffix, body in [("html", report_html(report, tasks)),
                             ("json", json.dumps(report, ensure_ascii=False, indent=2))]:
            temp = out / f"tasks.{suffix}.tmp"
            temp.write_text(body, encoding="utf-8")
            temp.replace(out / f"tasks.{suffix}")


if __name__ == "__main__":
    main()
