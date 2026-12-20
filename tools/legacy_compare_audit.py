"""Recheck historical Compare groups with nested samples. Run with python -m tools.legacy_compare_audit."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from html import escape
import json
from pathlib import Path
import sqlite3

from tools import legacy_compare_tasks as jobs

EXACT, OFFSETS, TYPE_ONLY, MIXED, SINGLE, ERROR = jobs.STATES
CONSISTENT = (EXACT, OFFSETS)


def extra_check(before, after):
    # Inspect intermittent changes and broken batches more closely.
    return after in (MIXED, ERROR) or (before in CONSISTENT and after == TYPE_ONLY)


def audit(out, refresh=False):
    pools, unknown = jobs.inventory_pools(out)
    samples = defaultdict(dict)
    stats = Counter()

    def check(grids):
        selected = {}
        for key, points in grids.items():
            indices = jobs.sample_indices(len(pools[key]), points) - samples[key].keys()
            if indices:
                selected[key] = sorted(indices)
        if not selected:
            return
        groups = jobs.select_rows(out, pools, selected)
        count = sum(len(rows) for _, rows in groups.values())
        print(f"Checking {count} batches in {len(groups)} groups", flush=True)
        stats.update(jobs.scan(out, groups, refresh))
        with closing(jobs.connect(out / "task_samples.sqlite3")) as db:
            for key, (_, rows) in groups.items():
                for i, row in zip(selected[key], rows):
                    sample = jobs.inspect_row(db, row, key[3])
                    sample["index"] = i
                    samples[key][i] = sample

    check({k: 5 if 9 < len(pool) < 500 else 9 for k, pool in pools.items()})
    initial = {k: jobs.status([rows[i] for i in jobs.sample_indices(len(pools[k]))])
               for k, rows in samples.items()}
    check({k: 17 for k, rows in samples.items()
           if extra_check(initial[k], jobs.status(list(rows.values())))})
    groups = []
    for key, indexed in samples.items():
        kind, start, worker, slots = key
        rows = [indexed[i] for i in sorted(indexed)]
        groups.append(dict(task=f"{kind}_{start}", worker=worker, slots=slots, size=len(pools[key]),
                           rows=rows, before=initial[key], after=jobs.status(rows)))
    return dict(groups=groups, unknown=unknown, scan=stats)


def write(path, body):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(body, "utf-8")
    temp.replace(path)


def run_scan(out, refresh=False):
    data = audit(out, refresh)
    write(out / "audit_samples.json", json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    return data


def candidate(group):
    if group["slots"][0] != 0:
        return False
    if group["after"] not in CONSISTENT:
        rows = group["rows"]
        if (group["after"] != TYPE_ONLY or len(rows) != group["size"]
                or len({r.get("unfiltered_content", r["content"]) for r in rows}) != 1):
            return False
    for row in group["rows"]:
        if (len(row["characters"]) > 1 or len(row["artists"]) != 1 or
                jobs.MISSING in row["artists"] or "无可见差异" in row["types"]):
            return False
    return True


def candidate_parts(group):
    # A fully inspected task can have fewer surviving columns in some batches.
    # Expose each actual experiment separately in the sample gallery and statistics.
    by_content = defaultdict(list)
    for row in group["rows"]:
        by_content[row["content"]].append(row)
    for signature, rows in by_content.items():
        size = len(rows) if len(by_content) > 1 else group["size"]
        yield signature, dict(group, rows=rows, size=size)


def type_runs(group):
    runs = []
    for row in group["rows"]:
        label = " + ".join(row.get("types", ["异常"]))
        if not runs or runs[-1][0] != label:
            runs.append([label, 0])
        runs[-1][1] += 1
    return runs


def variation(group):
    if group["after"] != MIXED:
        return ""
    seen = set()
    previous = None
    for row in group["rows"]:
        types = frozenset(row["types"]) - {"无可见差异"}
        if not types or types == previous:
            continue
        if types in seen:
            return "类型反复出现"
        seen.add(types)
        previous = types
    return "差异时有时无" if len(seen) == 1 else "未观察到类型回切"


def summarize(data):
    total, before, after, sizes = Counter(), Counter(), Counter(), Counter()
    transitions = defaultdict(Counter)
    by_content = defaultdict(list)
    by_task = defaultdict(list)
    patterns = Counter()
    for g in data["groups"]:
        old, new, rows = g["before"], g["after"], g["rows"]
        before[old] += 1
        after[new] += 1
        sizes[new] += g["size"]
        transitions[old][new] += 1
        by_task[g["task"]].extend(rows)
        total["batches"] += g["size"]
        total["sampled"] += len(rows)
        total["original"] += min(3, g["size"])
        total["expanded"] += len(rows) > 3
        total["all_batches_sampled"] += len(rows) == g["size"]
        total["images"] += len(g["slots"]) * len(rows)
        total["errors"] += sum("error" in r for r in rows)
        total["pairs"] += sum(len(jobs.kept_slots(r)) - 1 for r in rows if "error" not in r)
        total["duplicates"] += sum(len(r.get("duplicates", [])) for r in rows)
        total["all_duplicate"] += sum(len(jobs.kept_slots(r)) == 1 for r in rows if "error" not in r)
        total["missing_artist"] += sum(jobs.MISSING in r.get("artists", []) for r in rows)
        total["new_mixed"] += new == MIXED and old != MIXED
        total["lost_content"] += old in CONSISTENT and new in (TYPE_ONLY, MIXED)
        if new == MIXED:
            patterns[variation(g)] += 1
        if candidate(g):
            for signature, part in candidate_parts(g):
                by_content[signature].append(part)
            total["candidates"] += 1
            total["fully_sampled_candidates"] += len(rows) == g["size"]
    recurring = []
    for signature, groups in by_content.items():
        tasks = sorted({g["task"] for g in groups})
        if len(tasks) < 2:
            continue
        recurring.append(dict(content=signature, tasks=tasks, groups=len(groups),
                              exact=len({r["strict"] for g in groups for r in g["rows"]}) == 1,
                              types=groups[0]["rows"][0]["types"], artist=groups[0]["rows"][0]["artists"][0]))
    recurring.sort(key=lambda r: (-len(r["tasks"]), r["content"]))
    total["distinct"] = len(by_content)
    total["recurring"] = len(recurring)
    total["recurring_groups"] = sum(r["groups"] for r in recurring)
    total["recurring_exact"] = sum(r["exact"] for r in recurring)
    candidate_types = Counter(" + ".join(groups[0]["rows"][0]["types"]) for groups in by_content.values())
    return dict(total=total, before=before, after=after, sizes=sizes, transitions=transitions,
                tasks=Counter(jobs.status(rows) for rows in by_task.values()), patterns=patterns,
                scan=data["scan"], unknown=data["unknown"], recurring=recurring, candidate_types=candidate_types)


def group_html(g, recurring):
    old, new = g["before"], g["after"]
    flags = []
    if new != old:
        flags.append("结论变化")
    if new == MIXED and old != MIXED:
        flags.append("新增混合")
    if new == MIXED:
        flags.append(variation(g))
    if old in CONSISTENT and new in (TYPE_ONLY, MIXED):
        flags.append("内容不再一致")
    signature = ""
    if candidate(g):
        flags.append("逐批核对的候选" if len(g["rows"]) == g["size"] else "抽样候选")
        signatures = list(dict.fromkeys(r["content"] for r in g["rows"]))
        signature = " ".join(signatures)
        if any(s in recurring for s in signatures):
            flags.append("跨任务重复")
    labels = "、".join(sorted({t for r in g["rows"] for t in r.get("types", [])}))
    runs = " → ".join(f"{label} × {n}" for label, n in type_runs(g))
    state = f"{old} → {new}" if old != new else new
    title = escape(g["task"]) + " / " + g["worker"]
    slots = ", ".join(str(s) for s in g["slots"])
    day = Path(g["rows"][0]["path"]).parent.name
    original = jobs.sample_indices(g["size"])
    rows = []
    for r in g["rows"]:
        source = "原抽样" if r["index"] in original else "补抽"
        rows.append(f'<h4>第 {r["index"]+1:,} 批 · {source}</h4>{jobs.sample_html(r)}')
    return (f'<details class="group" data-after="{new}" data-flags="{" ".join(flags)}" '
            f'data-content="{signature}" data-types="{labels}">'
            f'<summary><strong>{state}</strong>　{day} · {title}　图号 {slots}　'
            f'抽 {len(rows)} / {g["size"]:,} 批　{labels}　<em>{" · ".join(flags)}</em></summary>'
            f'<p>按抽样顺序　{runs}</p>{"".join(rows)}</details>')



def render(data, report):
    t = report["total"]
    states = jobs.STATES
    after = report["after"]
    comparable = sum(after[s] for s in (*CONSISTENT, TYPE_ONLY, MIXED))
    rate = (comparable - after[MIXED]) / max(1, comparable)
    def row(s):
        return (f'<tr><th>{s}</th><td>{report["before"][s]:,}</td><td>{after[s]:,}</td>'
                f'<td>{report["sizes"][s]:,}</td></tr>')

    def options(keys):
        return "".join(f"<option>{escape(k)}</option>" for k in keys)

    def button(r):
        note = "含位置一致" if r["exact"] else "增减位置有差异"
        return (f'<button data-key="{r["content"]}">{len(r["tasks"])} 个任务 · '
                f'{escape(r["artist"])} · {" + ".join(r["types"])} · {note} · {r["content"][:10]}</button>')

    recurring = {r["content"] for r in report["recurring"]}
    kinds = sorted({t for g in data["groups"] for r in g["rows"] for t in r.get("types", [])})
    order = sorted(data["groups"], key=lambda g: (g["after"] == g["before"], -g["size"], g["task"]))
    listing = "".join(group_html(g, recurring) for g in order)
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>历史 Compare · 补抽复核</title>
<style>
body{{max-width:1180px;margin:32px auto;padding:0 16px;background:#f3f6fa;color:#1b3347;font:15px/1.65 system-ui}}
h1{{font-size:26px}}h2{{font-size:20px}}h4{{margin:14px 0 0}}a,strong{{color:#076861}}
.card,details{{padding:10px 16px;margin:6px 0;background:white;border-radius:8px;overflow-wrap:anywhere}}
section{{border-left:3px solid #abdad6;padding:5px 14px}}ul{{margin:5px 0;padding-left:20px}}
summary,button{{cursor:pointer}}summary{{padding:4px 0}}em{{color:#905217;font-style:normal}}
nav{{position:sticky;top:0;background:#dceced;padding:8px;border-radius:7px}}
input,button,select{{background:white;padding:7px;margin:3px;border:1px solid #b1c4d2;border-radius:5px}}
button:hover{{background:#e4f7ef}}input{{width:195px}}
table{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}}
th,td{{text-align:right;padding:6px;border-bottom:1px solid #dde5ee}}th:first-child{{text-align:left}}
</style><h1>历史 Compare · 补抽复核</h1>
<p><a href="tasks.html">上轮任务抽查</a>　<a href="report.html">文件名普查</a>　{len(order):,} 组 ·
{t["batches"]:,} 批 · 未识别 {report["unknown"]:,} 批</p>
<div class="card">原抽样 {t["original"]:,} 批，补抽 {t["sampled"]-t["original"]:,} 批，
共查 <b>{t["sampled"]:,}</b> 批、{t["images"]:,} 张图。完整样本得到 {t["pairs"]:,} 对，
有 {t["errors"]} 批读取或校验异常。{t["all_batches_sampled"]:,} 组抽到了每一批，每批只核对一行 seed。
<p>在可跨批复核的 {comparable:,} 组中，<strong>{rate:.1%}</strong> 的样本类型相同。
补抽发现 {t["new_mixed"]} 组类型变化。原先内容一致的组中，{t["lost_content"]} 组补抽后出现不同改动。</p>
<table><thead><tr><th>抽样结论</th><th>上轮组数</th><th>本轮组数</th><th>本轮各组包含批数</th></tr></thead>
<tbody>{"".join(row(s) for s in states)}</tbody></table>
<p>类型变化的组里，{report["patterns"]["差异时有时无"]} 组仅有个别对比是否出现差异的变化。
其余有 {report["patterns"]["类型反复出现"]} 组在抽样中出现了先切换又切回的情况，
{report["patterns"]["未观察到类型回切"]} 组没有观察到切回。</p>
<p>分组依据为任务名前缀、启动时间、并行编号和完整图号集合。9 批以内逐批核对，10 至 499 批先抽 5 批，500 批及以上抽 9 批。
遇到类型变化、原有内容不再一致或异常，增加到 17 批。数量不足则逐批查。上轮列按同一批缓存重算首、中、尾。
最后一列含未抽批次。</p>
<p>逐行跳过 {t["duplicates"]:,} 张生成条件相同的重复图，其中 {t["all_duplicate"]:,} 批仅有一种条件。
“细节一致”要求模型、画风、去重后的变体顺序和每对差异都相同。“仅增减位置不同”允许增删词的相对位置变化，
仍保留移位。类型仅比较每行出现的差异种类。缺画风记录 {t["missing_artist"]} 批。
没有角色节点引用时保留原始词差。抽查不能证明未抽的批次也一致。</p></div>
<h2>跨任务复核</h2>
<div class="card">保留有 0 号、单一已知画风、同一行未记录多个角色名、各对均有可见差异的内容一致组。
若已逐批核对且仅因跳过重复列导致内容分组变化，按各批保留的变体分别归组。共
<b>{t["candidates"]:,}</b> 组，其中 {t["fully_sampled_candidates"]:,} 组每批都查过一行，其余为部分抽样。
忽略增删位置后得到 {t["distinct"]:,} 种差异，其中
<b>{t["recurring"]:,}</b> 种在多个任务中重复出现，{t["recurring_exact"]:,} 种连位置也相同。
点击下方条目查看原组。这里只列候选，未合并或导入。
<p>{"　".join(f"{k} · {n}" for k,n in report["candidate_types"].most_common())}</p></div>
<details id="repeats"><summary>查看跨任务重复的差异 · 按任务数排序</summary>
{"".join(button(r) for r in report["recurring"])}</details>
<h2>分组明细</h2><nav id="filters"><select id="state"><option value="">全部结论</option>{options(states)}</select>
<select id="flag"><option value="">全部分组</option>{options(["结论变化","新增混合","内容不再一致","候选","逐批核对的候选","抽样候选","跨任务重复", *report["patterns"]])}</select>
<select id="kind"><option value="">全部类型</option>{options(kinds)}</select>
<input id="query" placeholder="日期、任务名或差异指纹"><button id="reset">重置</button>
<button id="collapse">折叠</button> <b id="hits"></b></nav>
{listing}
<script>
const items=[...document.querySelectorAll('.group')], el=id=>document.getElementById(id);
function filter(){{
 const state=el('state').value,flag=el('flag').value,kind=el('kind').value,q=el('query').value.trim().toLowerCase();
 let n=0;
 for(const item of items){{
  let d=item.dataset;
  item.hidden=!!((state && state!==d.after) || !d.flags.includes(flag) || !d.types.includes(kind)
      || (q && !d.content.split(' ').some(id=>id.startsWith(q)) && !item.firstElementChild.textContent.toLowerCase().includes(q)));
  if(!item.hidden)n++;
 }}
 el('hits').textContent=n+' 组';
}}
function reset(q=''){{
 for(const id of ['state','flag','kind'])el(id).value='';
 el('query').value=q;
 filter();
}}
el('filters').oninput=filter;
el('reset').onclick=()=>reset();
el('collapse').onclick=()=>items.forEach(x=>x.open=false);
el('repeats').onclick=e=>{{
 if(e.target.dataset.key){{
  reset(e.target.dataset.key);
  el('repeats').open=false;
  el('filters').scrollIntoView();
 }}
}};
filter();
</script></html>"""


def publish(out, data):
    report = summarize(data)
    write(out / "audit.html", render(data, report))
    write(out / "audit.json", json.dumps(report, ensure_ascii=False, indent=2))
    print(report["total"], report["after"], report["patterns"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=jobs.DEFAULT_OUT)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--refresh", action="store_true", help="Ignore cached PNG metadata")
    mode.add_argument("--report-only", action="store_true", help="Use the last completed audit snapshot")
    args = parser.parse_args()
    with closing(sqlite3.connect(args.out / "scan.lock", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        if args.report_only:
            data = json.loads((args.out / "audit_samples.json").read_text("utf-8"))
        else:
            data = run_scan(args.out, args.refresh)
        publish(args.out, data)


if __name__ == "__main__":
    main()
