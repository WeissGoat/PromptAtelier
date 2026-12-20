"""Inspect the non-Vibe gallery and separately triage the archived audit samples."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
from html import escape
import json
import re
import sqlite3

from tools import legacy_compare_audit as audit
from tools import legacy_compare_full as full
from tools import legacy_compare_review as review
from tools import legacy_compare_tasks as jobs


@lru_cache(maxsize=6000)
def unweighted(words):
    result = []
    for word in words:
        text = re.sub(r"[-+]?\d+(?:\.\d+)?::|::|[{}\[\]]", "", word).strip()
        if text:
            result.append(text)
    return tuple(result)


def subsequence(short, long):
    source = iter(long)
    return all(word in source for word in short)


def action(a, b):
    if a == b:
        return ""
    if unweighted(a) == unweighted(b):
        return "权重或括号"
    if Counter(a) == Counter(b):
        return "仅换序"
    if subsequence(a, b):
        return "仅添加"
    if subsequence(b, a):
        return "仅删除"
    return "替换或多项"


def signature(pair):
    changes, params = pair
    content = {ch: {k: v for k, v in d.items() if k in ("+", "-", "移位")}
               for ch, d in changes.items()}
    return jobs.digest([content, params])


def negative_core(row):
    # Remove only the exact suffix shared by control and ALL variants of this batch.
    result = []
    for ch, values in row.items():
        if not ch.startswith("负面"):
            continue
        n = 0
        for column in zip(*(reversed(words) for words in values)):
            if len(set(column)) != 1:
                break
            n += 1
        result.append((ch, tuple(words[:len(words)-n] for words in values)))
    return tuple(result)


def inspect(e, read):
    edits = next(iter(e["edits"].values()))
    fields = sorted({key for _, params in edits for key in params})
    targets = [set() for _ in e["slots"]]
    cores, outputs = set(), set()
    variants = [Counter() for _ in edits]
    moves = Counter()
    examples = {}
    patterns = Counter()
    for i, sample in enumerate(e["samples"]):
        row = read(e, i)
        if "负面" in e["types"]:
            core = negative_core(row)
            cores.add(core)
            outputs.add(tuple((ch, values[1:]) for ch, values in core))
            for j in range(len(targets)):
                targets[j].add(tuple((ch, values[j]) for ch, values in row.items() if ch.startswith("负面")))
        pattern = []
        for j, (changes, params) in enumerate(e["edits"][sample["diff"]], 1):
            effects = []
            for ch, values in row.items():
                kind = action(values[0], values[j])
                if not kind:
                    continue
                effects.append(ch+" "+kind)
                if changes.get(ch, {}).get("移位"):
                    moves[kind] += 1
            if params:
                effects.append("参数 "+"、".join(sorted(params)))
            label = " + ".join(effects) or "无词项变化"
            variants[j-1][label] += 1
            pattern.append(label)
        key = " / ".join(pattern)
        patterns[key] += 1
        examples.setdefault(key, i)
    return dict(id=e["id"], count=e["batches"], artist=e["artist"], types=e["types"],
                slots=e["slots"], fields=fields, first=signature(edits[0]),
                signatures=[signature(pair) for pair in edits], variants=variants,
                patterns=patterns, examples=examples, moves=moves, title=review.headline(e),
                cores=len(cores), outputs=len(outputs),
                targets=list(map(len, targets)) if "负面" in e["types"] else [])


def non_vibe(data, out):
    path = out / "task_samples.sqlite3"
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as db:
        read = review.reader(db)
        results = []
        for e in data:
            if "Vibe" not in e["types"]:
                results.append(inspect(e, read))
    return results


def triage(group, destinations):
    hits, observed, failures = Counter(), Counter(), Counter()
    for r in group["rows"]:
        error = full.exclusion(r)
        if error:
            failures[error] += 1
            continue
        key = r["content"]
        if key in destinations:
            hits[destinations[key]] += 1
        observed[destinations.get(key, key)] += 1
    size = group["size"]
    sampled = len(group["rows"])
    if failures:
        label = "样本有异常"
    elif sampled == 1:
        label = "单批命中" if hits else "单批未命中"
    elif len(hits) == 1 and sum(hits.values()) == sampled:
        label = "全部样本指向同组"
    elif hits and max(hits.values()) * 2 > sampled:
        label = "过半样本指向同组"
    elif hits:
        label = "部分命中已有组"
    elif max(observed.values()) * 2 > sampled:
        label = "新差异占多数"
    elif max(observed.values()) > 1:
        label = "新差异重复"
    else:
        label = "样本各不相同"
    return dict(task=group["task"], worker=group["worker"], slots=group["slots"],
                size=size, sampled=sampled, label=label, hits=hits, failures=failures,
                status=group["after"], distinct=len(observed),
                types=sorted({t for r in group["rows"] for t in r.get("types", [])}))


def run(out=jobs.DEFAULT_OUT):
    out = out.resolve()
    data = review.read_data(out / "gallery_folded.html")
    groups = json.loads((out / "audit_samples.json").read_text("utf-8"))["groups"]
    destinations = {s.get("original", e["id"]): e["id"] for e in data for s in e["samples"]}
    archive = [triage(g, destinations) for g in groups if not audit.candidate(g)]
    rows = non_vibe(data, out)
    result = dict(rows=rows, archive=archive)
    audit.write(out / "analysis.json", json.dumps(result, ensure_ascii=False, indent=2))
    publish(result, out)
    return result


def first_matches(rows):
    by_first = defaultdict(list)
    for r in rows:
        by_first[r["first"]].append(r)
    return {key: matches for key, matches in by_first.items()
            if len({tuple(r["signatures"]) for r in matches}) > 1}


def parameter_controls(edits, slots):
    """Pairs that change exactly one parameter, even if neither is slot zero."""
    base = {k: before for _, params in edits for k, (before, _) in params.items()}
    values = [base] + [{**base, **{k: after for k, (_, after) in params.items()}}
                       for _, params in edits]
    pairs = []
    for i, a in enumerate(values):
        for j in range(i+1, len(values)):
            b = values[j]
            keys = [k for k in base if a[k] != b[k]]
            if len(keys) == 1:
                k = keys[0]
                pairs.append(f'{slots[i]} → {slots[j]} 号　{k}　{a[k]} → {b[k]}')
    return pairs


def link(sid, text, i=0, variant=1):
    return f'<a target="_blank" rel="noopener" href="gallery_folded.html#{sid}/b{i}/{variant}">{escape(text)} ↗</a>'


def row_html(r, group, siblings):
    sid = r["id"]
    items = []
    for n, counts in enumerate(r["variants"], 1):
        description = "，".join(f'{k} × {v}' for k, v in Counter(counts).most_common())
        items.append(f'<li>{link(sid,r["title"][n-1],variant=n)}<br><small>{escape(description)}</small></li>')
    extra = ""
    if r["types"] == ["参数"]:
        controls = parameter_controls(next(iter(group["edits"].values())), r["slots"])
        extra += '<p>单参数对照</p>' + '<br>'.join(map(escape, controls or ["没有仅差一项的两栏"]))
    if r["targets"]:
        extra += '<p>各编号的负面全文种数　' + '　'.join(
            f'{n} 号 × {c}' for n, c in zip(r["slots"], r["targets"])) + '</p>'
        extra += f'<p>扣除同批共有的负面尾词后，含底图有 {r["cores"]} 套，单看变体有 {r["outputs"]} 套。</p>'
    if len(r["patterns"]) > 1:
        extra += '<p>操作组合出现变化，点开对应样本</p>' + '<br>'.join(
            link(sid, f'{pattern} · {n} 批', r["examples"][pattern])
            for pattern,n in Counter(r["patterns"]).most_common())
    if siblings:
        extra += '<p>首个变体词差和参数相同，后续方案不同　' + '　'.join(
            link(s["id"],s["id"][:8]) for s in siblings if s["signatures"] != r["signatures"]) + '</p>'
    category = " + ".join(r["types"])
    flags = []
    if siblings:
        flags.append("首项相同")
    if len(r["patterns"]) > 1:
        flags.append("操作组合变化")
    if r["moves"]:
        flags.append("含移位")
    if r["targets"] and max(r["targets"][1:]) == 1:
        flags.append("负面目标固定")
    elif r["targets"] and r["outputs"] == 1:
        flags.append("负面尾词变化")
    return f"""<details data-tag="{category}" data-n="{r['count']}" data-flags="{' '.join(flags)}">
    <summary><b>{category}　{r['count']:,} 批</b>　{escape(r['artist'])}　<code>{sid[:8]}</code>　{' · '.join(flags)}
    <div>{escape(' ｜ '.join(r['title']))}</div></summary><ol>{''.join(items)}</ol>{extra}</details>"""


def archive_html(g, samples):
    hits = "　".join(link(sid, f"{sid[:8]} × {n} 批") for sid,n in Counter(g["hits"]).most_common())
    errors = "　".join(f"{k} × {v}" for k,v in g["failures"].items())
    lines = []
    for r in samples:
        detail = " ｜ ".join(f"{slot} 号　{text}" for slot, _, text in r.get("details", []))
        lines.append(f'<li>第 {r["index"]+1:,} 批　{escape(detail or r.get("error", "无记录"))}</li>')
    return f"""<details data-tag="{g['label']}" data-n="{g['size']}" data-flags="">
    <summary><b>{g['label']}</b>　抽查 {g['sampled']} / {g['size']:,} 批　{' + '.join(g['types'])}
    <div>{escape(g['task'])}　并行编号 {g['worker']}　图号 {', '.join(map(str,g['slots']))}</div></summary>
    原判定为“{g['status']}”。有效样本按当前归属计 {g['distinct']} 种差异。
    <p>{hits or '没有命中已有实验'}</p>{errors}<ul>{''.join(lines)}</ul></details>"""


def table(rows, key, metric):
    stats = Counter(key(r) for r in rows)
    totals = Counter()
    for r in rows:
        totals[key(r)] += r[metric]
    return '<table><tr><th>分类</th><th>组数</th><th>批数</th></tr>' + ''.join(
        f'<tr><th>{tag}</th><td>{stats[tag]}</td><td>{n:,}</td></tr>'
        for tag,n in totals.most_common()) + '</table>'


def publish(report, out):
    rows = report["rows"]
    archive = sorted(report["archive"], key=lambda g: (g["label"] != "全部样本指向同组", -g["size"]))
    groups = {e["id"]: e for e in review.read_data(out / "gallery_folded.html")}
    def source(g):
        return g["task"], g["worker"], tuple(g["slots"])
    samples = {source(g):g["rows"] for g in json.loads((out / "audit_samples.json").read_text("utf-8"))["groups"]}
    same = first_matches(rows)
    n = sum(len(s) for s in same.values())
    negative = [r for r in rows if r["targets"]]
    varying = [r for r in negative if max(r["targets"][1:]) > 1]
    matching = [g for g in archive if g["label"] == "全部样本指向同组"]
    controls = [r for r in rows if r["types"] == ["参数"]]
    def category(r):
        return " + ".join(r["types"])
    def filters(tags):
        return '<option value="">全部分类</option>' + ''.join(f'<option>{t}</option>' for t in dict.fromkeys(tags))
    def nav(tags, flags):
        return f"""<nav><select>{filters(tags)}</select>
        <select {'hidden' if not flags else ''}><option value="">全部特征</option>{''.join('<option>'+s+'</option>' for s in flags)}</select>
        <input type="search" placeholder="搜索编号、任务、画风或词"><button>全部折叠</button><small></small></nav>"""
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>历史对比 · 实验分析</title>
<style>
body{{max-width:1100px;margin:24px auto;padding:0 14px;background:#f2f5f7;color:#192f40;font:15px/1.7 system-ui}}
h1{{font-size:24px}}h2{{font-size:19px}}a,b{{color:#00695e}}a{{text-underline-offset:3px}}small,summary div{{color:#536879;font-size:13px}}
summary div{{white-space:nowrap;text-overflow:ellipsis;overflow:hidden}}section,details{{background:white;border:1px solid #dfe8e9;border-radius:10px;padding:12px 16px;margin:7px 0;overflow-wrap:anywhere}}
table{{border-collapse:collapse;width:100%}}td,th{{padding:4px 10px;text-align:right;border-bottom:1px solid #ecf0f3}}th:first-child{{text-align:left}}
nav{{position:sticky;top:0;background:#d9eeea;padding:7px;border-radius:6px}}select,input,button{{padding:7px;margin:3px;border-radius:6px;border:1px solid #b8cacc;background:white}}
summary,select,button{{cursor:pointer}}button[aria-pressed=true]{{background:#00695e;color:white}}li{{margin-bottom:8px}}
</style><h1>历史对比 · 实验分析</h1>
<p><a href="gallery_folded.html">合并预览</a>　<a href="review_all.html">分组复核</a>　<a href="audit.html">原抽样记录</a></p>
<header><button>已入预览 · 非 Vibe 实验</button><button>未入预览 · 历史抽样</button></header>
<main><section><h2>{len(rows)} 组 · {sum(r['count'] for r in rows):,} 批 · {sum(r['count']*len(r['variants']) for r in rows):,} 个变体对照</h2>
{table(rows,category,'count')}
<p>逐批读取缓存，每批沿用预览中的一个种子。{n} 组与其他组首项差异相同，但后续方案不同。首项比较增删词、移位和参数，忽略增删位置，不限制画风。</p>
<p>纯参数中 {sum(len(r['fields'])==1 for r in controls)} 组只改变一种参数。展开实验可看任意两栏之间仅差一项的对照。</p>
<p>{len(negative)} 组涉及负面词，其中 {len(varying)} 组变体负面全文随批次变化。逐批扣掉底图和所有变体共有的尾词后，{sum(r['outputs']==1 for r in varying)} 组各自只有一套变体目标。</p>
<small>操作按每个变体的完整词序判断。只改括号或数字权重的情况单列。移位标记沿用历史差异记录，可能与增删同时出现。所有判断只作分析，未改分组。</small></section>
{nav(map(category,rows),['首项相同','操作组合变化','含移位','负面目标固定','负面尾词变化'])}
{''.join(row_html(r,groups[r["id"]],same.get(r["first"])) for r in rows)}</main>
<main hidden><section><h2>未进入首轮全量核对的 {sum(g['size']for g in archive):,} 批</h2>
按任务、并行编号和图号划分 {len(archive):,} 组，共抽查 {sum(g['sampled']for g in archive):,} 批，包含 Vibe 实验。
表中批数为各组的完整规模，尚未逐批验证。另有首轮核对后排除的批次，见<a href="full.html">逐批核对报告</a>。
{table(archive,lambda g:g['label'],'size')}
<p>优先复核前 {len(matching)} 组，共 {sum(g['size']for g in matching):,} 批。已抽的 {sum(g['sampled'] for g in matching)} 批在各自组内都指向同一已有实验。展开可看逐批抽样摘要。</p>
<small>命中指抽样差异指纹与已有原始组一致，再按合并预览映射。按样本筛选，未据此导入或合并。单批单列，任一样本未通过基础检查的组另列。</small></section>
{nav((g['label'] for g in archive),[])}
{''.join(archive_html(g, samples[source(g)]) for g in archive)}</main>
<script>
const pages=[...document.querySelectorAll('main')],buttons=[...document.querySelectorAll('header button')];
function show(){{const n=location.hash==='#archive'?1:0;pages.forEach((p,i)=>{{p.hidden=i!==n;buttons[i].setAttribute('aria-pressed',String(i===n))}})}}
buttons.forEach((b,i)=>b.onclick=()=>location.hash=i?'archive':'experiments');window.onhashchange=show;show();
for(const page of pages){{
 const [tag,flag]=page.querySelectorAll('select'),search=page.querySelector('input'),items=page.querySelectorAll('details');
 function filter(){{
  let count=0,total=0;
  for(const item of items){{
   const d=item.dataset;
   item.hidden=!!((tag.value&&tag.value!==d.tag)||!d.flags.includes(flag.value)||!item.textContent.toLowerCase().includes(search.value.trim().toLowerCase()));
   if(!item.hidden){{count++;total+=Number(d.n)}}
  }}
  page.querySelector('nav small').textContent=count+' 组 · '+total.toLocaleString()+' 批';
 }}
 page.querySelector('nav').oninput=filter;
 page.querySelector('nav button').onclick=()=>items.forEach(item=>item.open=false);
 filter();
}}
</script></html>"""
    audit.write(out / "analysis.html", html)


if __name__ == "__main__":
    run()
