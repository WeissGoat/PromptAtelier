"""Audit a curated legacy scan. Write recommendations without changing gallery indices."""
from collections import Counter, defaultdict
from html import escape
import json
import re
from tempfile import TemporaryDirectory

from tools import legacy_compare_review as review
from tools import legacy_compare_small as small
from tools import legacy_compare_streams as streams
from tools import legacy_compare_recipes as rec

DROP = "建议排除"
HOLD = "暂留复核"
KEEP = "保留"
MINIMUM = 30
QUALITY = {"best quality","amazing quality","very aesthetic","absurdres"}


def operations(row, key="prompt"):
    """Count tag changes relative to historical column zero, independent of recipe direction."""
    base = Counter(rec.words(row[0][0][key]))
    result = Counter()
    for j,col in enumerate(row[1:],1):
        target = Counter(rec.words(col[0][key]))
        for sign,changes in (("+",target-base),("-",base-target)):
            for word,n in changes.items():
                result[j,sign,word] = n
    return result


def order(row):
    a = rec.words(row[0][0]["prompt"])
    return tuple(tuple((a[i:j],b[k:l]) for op,i,j,k,l in
                       rec.SequenceMatcher(None,a,b,autojunk=False).get_opcodes() if op!="equal")
                 for b in (rec.words(col[0]["prompt"]) for col in row[1:]))


def clean_indices(e, g):
    skip = {x["batch"] for x in g["historyOverrides"]}
    return [i for i,s in enumerate(e["samples"]) if i not in skip and not s.get("original")]


def neighbors(e, sample, clean):
    return sorted((j for j in clean if review.stream(e["samples"][j])==review.stream(sample)),
                  key=lambda j:abs(review.when(e["samples"][j])-review.when(sample)))[:12]


def describe(counter):
    return "、".join(dict.fromkeys(f"{j} 号{sign}{w[:36]}" for j,sign,w in counter))[:130]


def anomaly(row, refs, overrides):
    if overrides:
        return "历史覆盖", "、".join(c["reason"]+" "+c.get("word","") for c in overrides)
    if len(refs)<2:
        return "参照不足", "同任务同并行编号的原生批次不足两批"
    changes = operations(row)
    matching = [ref for ref in refs if operations(ref)==changes and order(ref)==order(row)]
    if len(matching)>=2:
        same_negative = [ref for ref in matching if operations(ref,"negative")==operations(row,"negative")]
        if len(same_negative)>=2:
            return "操作一致","正面改动及顺序、负面增删与至少两批原生样本相同"
        fixed = [ref for ref in matching if all(a[0]["negative"]==b[0]["negative"]
                                                for a,b in zip(row[1:],ref[1:]))]
        if len(fixed)>=2:
            return "固定负面模板","底图的负面词不同，各变体负面全文相同"
        return "负面差异","未找到两批负面操作或目标一致的样本"
    signatures = Counter(tuple(sorted(operations(ref).items())) for ref in refs)
    mode,n = signatures.most_common(1)[0]
    if n<2 or n*2<=len(refs):
        return "参照不足","周边批次没有一致的多数操作"
    normal = Counter(dict(mode))
    if changes==normal:
        return "位置差异","增删词相同，改动片段或顺序不同"
    extra,lost = changes-normal,normal-changes
    if extra and not lost:
        return "额外改动", "额外 "+describe(extra)
    if lost and not extra and all(sign=="+" and word in rec.words(row[0][0]["prompt"])
                                  for _,sign,word in lost):
        return "新增变移位","底图已含目标词，实际未增加相同数量。"+describe(lost)
    return "其他差异","额外 "+describe(extra)+"　缺少 "+describe(lost)


def subset(e, p, rows, store, source, plan):
    if not set(e["slots"])<set(p["slots"]) or p["slots"][source] not in e["slots"]:
        return False
    idx = [p["slots"].index(n) for n in e["slots"]]
    return (small.project(small.params(p),idx)==small.params(e) and
            small.matches(store,rows,idx.index(source),[plan[i] for i in idx],list(range(len(idx)))))


def secondary(row, refs):
    """Require two actual control batches with all core changes, plus a specific extra edit."""
    changes = operations(row)
    flags = Counter()
    for ref in refs:
        main = operations(ref)
        if not main or operations(row,"negative")!=operations(ref,"negative"):
            continue
        extra = changes-main
        lost = main-changes
        if not extra:
            continue
        if (len(extra)==1 and all(sign=="+" and rec.words(row[j][0]["prompt"]).count(w)>1
                                and lost==Counter({(j,"-",w):1}) for j,sign,w in extra)):
            flags["变体多出重复词"]+=1
        elif lost:
            continue
        elif all(w in QUALITY or (sign=="-" and w in streams.MASK) for _,sign,w in extra):
            flags["额外改变质量词或裁剪词"]+=1
        elif any(sign=="+" and any(j==jj and s=="-" and word!=w and
                    any(w==word+other or w==other+word for col,op,other in main if op=="+" and col==j)
                    for jj,s,word in extra) for j,sign,w in extra):
            flags["新增词与原词粘连"]+=1
    for flag,count in flags.most_common():
        if count>=2:
            return flag


def decision(e, prior, trace, groups, sizes, rows, peers, plans, store):
    parent = prior.get("parent")
    for pid in prior["partial"]:
        if pid not in prior["same"] or sizes.get(pid,0)<MINIMUM:
            continue
        p = groups[pid]
        if subset(e,p,rows,store,*plans[pid]):
            return DROP,pid,"缺列且已有完整对比","图号 "+str(e["slots"])+" 的请求全部可由 "+str(p["slots"])+" 对应列还原，部分或全部任务重合"
    if trace and parent in groups and trace["parent"]==parent:
        notes = trace["batches"]
        if len(notes)!=len(rows) or len({b["i"] for b in notes})!=len(rows):
            raise ValueError("stream sample mismatch")
        note = notes[0]["note"]
        if sizes[parent]<MINIMUM:
            return HOLD,parent,"主组样本不足",note
        if all(b["between"] and b["worker"]==review.stream(e["samples"][b["i"]]) for b in notes):
            flags = [secondary(row,refs) for row,refs in zip(rows,peers,strict=True)]
            if flags and all(flags) and len(set(flags))==1:
                return DROP,parent,flags[0],note
            if all(b["note"].startswith("动作节点 ") and "份同词" in b["note"] for b in notes):
                return DROP,parent,"动作词重复，混入额外变化",note
        n = sum(b["state"]==streams.LENGTH for b in notes)
        if n:
            return HOLD,parent,"仅部分还原",f"{n}/{len(notes)} 批能由旧版长度处理解释，未整组排除"
        if all(b["state"]==streams.DIRECT for b in notes):
            return KEEP,parent,"反向删除可能未命中",prior["reason"]
        return HOLD,parent,"同源但实际变化不同",note
    for _,sign,w in operations(rows[0]):
        if sign=="+" and re.fullmatch(r"-?\d+(?:\.\d+)?:(?!:).+::",w):
            return HOLD,prior.get("target"),"疑似权重语法错误",f"新增 {w} 的权重后只有一个冒号，需确认是否有意测试。"
        if sign=="+" and re.search(r"[a-z]\d+(?:girl|boy)s?$",w):
            return HOLD,prior.get("target"),"疑似缺分隔符",f"新增 {w} 可能由两个词粘连而成。未确认同任务主组。"
    if prior["partial"]:
        return HOLD,prior.get("target"),"部分列重合","未找到主组样本充足且任务重合的完整对比"
    if prior["state"] in (small.JOIN,small.FALSE,small.GAP,small.FEWER):
        return HOLD,prior.get("target"),prior["state"],prior["reason"]
    return KEEP,prior.get("target"),prior["state"],prior["reason"]


def audit(out):
    def load(file):
        return json.loads((out/file).read_text("utf-8"))
    data = review.read_data(out/"gallery_folded.html")
    snapshot = load("recipes_before_cleanup.json" if (out/"discarded.json").exists() else "recipes_curated.json")
    if snapshot["gallery"]!=rec.jobs.digest(data):
        raise ValueError("Curated gallery mismatch")
    ready = {g["id"]:g for g in snapshot["groups"]}
    groups = {e["id"]:e for e in data if e["id"] in ready}
    clean = {k:clean_indices(e,ready[k]) for k,e in groups.items()}
    sizes = {k:len({groups[k]["samples"][i]["seed"] for i in ii}) for k,ii in clean.items()}
    prior = {v["id"]:v for v in load("small_review.json")}
    traces = {v["id"]:v for v in load("streams.json")["results"]}
    checks = load("recipe_checks.json")
    plans = {k:(checks[k]["source"],small.plans(checks[k],out/"recipe_assets")) for k in groups}
    needs = defaultdict(set)
    compare = {}
    folded,short = [],[]
    for k,e in groups.items():
        if e["batches"]!=ready[k]["count"]:
            raise ValueError(k)
        for i,s in enumerate(e["samples"]):
            if e["batches"]<=small.LIMIT:
                needs[k].add(i)
            parents = [k] if s.get("original") else []
            if e["batches"]<=small.LIMIT and k in traces:
                parents.append(traces[k]["parent"])
            for pid in parents:
                if pid in groups:
                    indices = neighbors(groups[pid],s,clean[pid])
                    compare[k,i,pid] = indices
                    needs[pid].update(indices)
                    needs[k].add(i)
    directory,stamp = out/"recipe_cache",rec.pack.snapshot(out)
    cache = {}
    for k,indices in needs.items():
        e = groups[k]
        for i,raw in enumerate(rec.pack.read_pack(directory/(rec.pack.token(e,stamp)+".pack"))):
            if i in indices:
                cache[k,i] = [rec.image(m,directory) for m in raw]
                if any(c[0]["seed"]!=e["samples"][i]["seed"] for c in cache[k,i]):
                    raise ValueError("seed mismatch")
    with TemporaryDirectory(prefix="cleanup_dry_") as tmp:
        store = rec.v2.CompareV2Store(root=tmp)
        for k,e in groups.items():
            rows,peers = [],[]
            for i,s in enumerate(e["samples"]):
                if not s.get("original") and e["batches"]>small.LIMIT:
                    continue
                row = cache[k,i]
                source,plan = plans[k]
                overrides = [c for c in ready[k]["historyOverrides"] if c["batch"]==i]
                cells = {str(c["slot"]):{"cellOverride":c["cellOverride"]} for c in overrides}
                if rec.validate(store,row,plan,source,cells):
                    raise ValueError(f"Request mismatch {k} {i}")
                if s.get("original"):
                    indices = compare[k,i,k]
                    refs = [cache[k,j] for j in indices]
                    category,note = anomaly(row,refs,overrides)
                    if category in ("历史覆盖","额外改动","新增变移位"):
                        state = DROP if sizes[k]>=MINIMUM else HOLD
                    elif category in ("操作一致","固定负面模板"):
                        state = KEEP
                    else:
                        state = HOLD
                    folded.append(dict(id=k,original=s["original"],index=i,seed=s["seed"],folder=s["folder"],
                                       state=state,category=category,note=note,seeds=sizes[k],peers=indices[:2]))
                rows.append(row)
                pid = traces.get(k,{}).get("parent")
                peers.append([cache[pid,j] for j in compare.get((k,i,pid),[])])
            if e["batches"]<=small.LIMIT:
                state,pid,category,note = decision(e,prior[k],traces.get(k),groups,sizes,rows,peers,plans,store)
                short.append(dict(id=k,count=len(rows),state=state,parent=pid,category=category,note=note,seeds=sizes.get(pid)))
    return dict(gallery=snapshot["gallery"],minimum=MINIMUM,short=short,folded=folded),ready


def selection(report,ready):
    groups = {r["id"] for r in report["short"] if r["state"]==DROP}
    skip = defaultdict(set)
    for r in report["folded"]:
        if r["state"]==DROP and r["id"] not in groups:
            skip[r["id"]].add(r["index"])
    remain = {k:g["count"]-len(skip.get(k,())) for k,g in ready.items() if k not in groups}
    if any(remain[k]<report["minimum"] for k in skip):
        raise ValueError("Too few samples after exclusions")
    return dict(excludeGroups=sorted(groups),excludeIndices={k:sorted(v) for k,v in skip.items()},
                groups=len(remain),batches=sum(remain.values()),
                smallGroups=sum(n<=small.LIMIT for n in remain.values()),
                smallBatches=sum(n for n in remain.values() if n<=small.LIMIT))


def render(report,ready):
    short,folded,proposal = report["short"],report["folded"],report["selection"]
    applied = report.get("applied",False)
    drop = "已废弃" if applied else DROP
    def link(k):
        if not k:
            return "—"
        return f'<a href="recipes.html#{k}" target="_blank">{k[:8]} ↗</a>'
    def sample(k,i):
        return f'<a target="_blank" href="gallery_folded.html#{k}/b{i}/1">第 {i+1} 批</a>'
    def short_row(x):
        k = x["id"]
        parent = link(x["parent"])
        if x["seeds"] is not None:
            parent += f' · {x["seeds"]} 个种子'
        return (f'<article><b>{link(k)}　{x["count"]} 批　{escape(x["category"])}</b>'
                f'<div>{escape(ready[k]["title"])}</div><div>{escape(x["note"])}</div>'
                f'<small>参照组　{parent}　·　{escape(ready[k]["artist"])}</small></article>')
    parts = []
    for state in (drop,HOLD,KEEP):
        items = [x for x in short if x["state"]==state]
        opened = " open" if state==drop else ""
        parts.append(f'<details{opened}><summary>小组 · {state}　{len(items)} 组 / {sum(x["count"] for x in items)} 批</summary>')
        parts.extend(short_row(x) for x in sorted(items,key=lambda x:(x["category"],-x["count"])))
        parts.append("</details>")
        by_group = defaultdict(list)
        for x in folded:
            if x["state"]==state:
                by_group[x["id"]].append(x)
        parts.append(f'<details{opened}><summary>已合并批次 · {state}　{sum(map(len,by_group.values()))} 批 / 涉及 {len(by_group)} 个主组</summary>')
        for k,items in sorted(by_group.items(),key=lambda pair:-len(pair[1])):
            parts.append(f'<article><b>{link(k)}　{len(items)} 批 · 主组自身 {items[0]["seeds"]} 个种子</b>'
                         f'<div>{escape(ready[k]["title"])}</div>')
            for reason,n in Counter(x["category"] for x in items).items():
                parts.append(f'<details><summary>{escape(reason)} · {n} 批</summary>')
                for x in items:
                    if x["category"]==reason:
                        refs = "、".join(sample(k,j) for j in x["peers"])
                        parts.append(f'<p>{sample(k,x["index"])} · 来自 {x["original"][:8]} · 种子 {x["seed"]}　'
                                     f'{escape(x["note"])}<br><small>附近原生批次　{refs}</small></p>')
                parts.append("</details>")
            parts.append("</article>")
        parts.append("</details>")
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>候选清单二次复核</title>
<style>body{{font:15px/1.65 system-ui;color:#173950;background:#f4f7fa;max-width:1060px;margin:28px auto;padding:0 14px}}
a,b{{color:#00665f}}article,p{{border-top:1px solid #d9e3eb;padding:12px 0;overflow-wrap:anywhere}}
summary{{cursor:pointer;font-weight:650;padding:9px 0}}main>details{{margin:12px 0;padding:6px 18px;background:white;border:1px solid #dbe4ea;border-radius:10px}}
small{{color:#456582}}input{{padding:11px;width:76%;border:1px solid #a7b9c6;border-radius:6px}}
article details p{{margin:0;background:#f7fbfc;padding:8px}}h1{{font-size:26px}}</style>
<a href="curated.html">候选清单</a>　<a href="streams.html">同任务复核</a>　<a href="cleanup_review.json">逐批复核数据</a>
<h1>候选清单二次复核 · {"已执行" if applied else "仅预览"}</h1>
<div>{len(ready)} 组、{sum(x['count'] for x in ready.values()):,} 批　→　{"当前保留" if applied else "按建议保留"} <b>{proposal['groups']} 组、{proposal['batches']:,} 批</b></div>
<div>不超过 {small.LIMIT} 批的实验　{len(short)} 组、{sum(x['count'] for x in short)} 批　→　{proposal['smallGroups']} 组、{proposal['smallBatches']} 批</div>
<p>另逐批核对已合并的 {len({x['original'] for x in folded})} 个来源组、{len(folded)} 批。
按原清单中的批号定位，同一批若属于两项检查，计算总数时只排除一次。主组至少有 {report["minimum"]} 个不同种子才建议排除，计数不含后来并入或需要历史覆盖的批次。</p>
<div>核对完整请求后，再检查各列相对 0 号图的词差。合并记录与同任务、同并行编号下最近的至多 12 批原生样本比较。新增变移位表示底图已有该词，变体没有按主组配方增加一份。所有暂留项均计入保留数量。</div>
<p><input type="search" placeholder="按组号、画风、差异词、种子搜索" aria-label="搜索复核记录"></p>
<main>{"".join(parts)}</main>
<script>
const sections=[...document.querySelectorAll("details")],opened=sections.map(s=>s.open);
document.querySelector("input").oninput=e=>{{
 const q=e.target.value.trim().toLowerCase();
 for(const a of document.querySelectorAll("article"))a.hidden=!a.textContent.toLowerCase().includes(q);
 sections.forEach((s,i)=>{{
  s.hidden=q&&!s.textContent.toLowerCase().includes(q);
  s.open=q?!s.hidden:opened[i];
 }});
}};
</script></html>"""


def publish(out, report, ready):
    report["selection"] = selection(report, ready)
    page = render(report,ready)
    # A later audit is a proposal, never an automatic change to accepted decisions.
    stem = "cleanup_proposal" if (out/"discarded.json").exists() else "cleanup_review"
    rec.audit.write(out/(stem+".json"),json.dumps(report,ensure_ascii=False))
    rec.audit.write(out/(stem+".html"),page)


if __name__=="__main__":
    out = rec.jobs.DEFAULT_OUT
    publish(out,*audit(out))
