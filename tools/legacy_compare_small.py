"""Read-only review of small groups in the folded offline gallery."""
from collections import Counter
from difflib import SequenceMatcher
from html import escape
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from tools import legacy_compare_recipes as rec
from tools import legacy_compare_review as review
from tools import legacy_compare_audit as audit

LIMIT = 10


def mappings(options):
    """Find a single consistent column mapping across all batches."""
    def walk(chosen):
        if len(chosen) == len(options):
            yield chosen
            return
        for index in options[len(chosen)]:
            if index not in chosen:
                yield from walk(chosen + [index])
    yield from walk([])


def params(e):
    # Reconstruct all changed fields, including the original values in column 0.
    edits = review.profile(e)[-1]
    base = {k: pair[0] for col in edits for k,pair in col.items()}
    return [base] + [dict(base, **{k: pair[1] for k,pair in col.items()}) for col in edits]


def plans(check, directory):
    variants = json.loads(json.dumps(check["plan"]))
    for v in variants:
        vibe = v.get("vibeOverride", {})
        if "paths" in vibe:
            vibe["paths"] = [str((directory / Path(p).name).resolve()) for p in vibe["paths"]]
    return variants


def apply(base, variant, key):
    return rec.v2.apply_tag_diff(base[key], variant.get(key+"Diff"))


def matches(store, rows, source, plan, indexes):
    for row in rows:
        aligned = [row[j] for j in indexes]
        for j,var in enumerate(plan):
            for key in ("prompt","negative"):
                if rec.TOKEN(apply(aligned[source][0],var,key)) != rec.TOKEN(aligned[j][0][key]):
                    return False
        if rec.validate(store, aligned, plan, source):
            return False
    return True


def assisted_match(store, e, rows, source, plan):
    evidence = []
    for i,row in enumerate(rows):
        errors = {}
        for j,v in enumerate(plan):
            for key in ("negative","prompt"):
                predicted = apply(row[source][0],v,key)
                if rec.TOKEN(predicted) != rec.TOKEN(row[j][0][key]):
                    if key == "negative" or not v.get("promptDiff"):
                        return
                    errors[j] = True
        entries = rec.history_cells(e,i,row,plan,source,errors)
        if len(entries) != len(errors):
            return
        cells = {str(x["slot"]):{"cellOverride":x["cellOverride"]} for x in entries}
        if rec.validate(store,row,plan,source,cells):
            return
        evidence.extend((i,x["slot"],x["reason"],x.get("word")) for x in entries)
    return evidence


def project(profile, indices):
    subset = [profile[i] for i in indices]
    changed = {k for k in subset[0] if any(c[k]!=subset[0][k] for c in subset)}
    return [{k:c[k] for k in changed} for c in subset]


def replay(store, rows, left, right, source, plan):
    """Use no overrides. Screen by parameter transitions then verify full requests."""
    if len(left) != len(right):
        return
    for base, vals in enumerate(left):
        if vals != right[source]:
            continue
        options = []
        for j,v in enumerate(plan):
            if j == source:
                options.append([base])
                continue
            choices = [k for k,p in enumerate(left) if k != base and p == right[j]]
            for row in rows:
                if not choices:
                    break
                for key in ("prompt", "negative"):
                    predicted = rec.TOKEN(apply(row[base][0],v,key))
                    choices = [k for k in choices if predicted == rec.TOKEN(row[k][0][key])]
                    if not choices:
                        break
            if not choices:
                break
            options.append(choices)
        else:
            for order in mappings(options):
                if matches(store, rows, source, plan, order):
                    return order


def delta(row, source, plan):
    for j, variant in enumerate(plan):
        for key, label in (("prompt","正"),("negative","负")):
            a = rec.words(apply(row[source][0],variant,key))
            b = rec.words(row[j][0][key])
            for op,i,k,m,n in SequenceMatcher(None,a,b,autojunk=False).get_opcodes():
                if op != "equal":
                    yield j,label,a[i:k],b[m:n]


def insertions(row):
    base = rec.words(row[0][0]["prompt"])
    for j,cell in enumerate(row[1:],1):
        target = rec.words(cell[0]["prompt"])
        edits = [op for op in SequenceMatcher(None,base,target,autojunk=False).get_opcodes() if op[0]!="equal"]
        if len(edits)==1 and edits[0][0]=="insert":
            _,i,_,m,n = edits[0]
            yield j,target[m:n],base[i-1:i],base[i:i+1]


def position_matches(e, rows, p, larger):
    # Only a contextual hint. Do not equate this with a full request match.
    witnesses = {}
    for s,row in zip(p["samples"],larger,strict=True):
        for j,block,left,right in insertions(row):
            for side,adjacent in enumerate((left,right)):
                witnesses.setdefault((review.stream(s),block,side,adjacent),set()).add(p["slots"][j])
    counts = Counter()
    for s,row in zip(e["samples"],rows,strict=True):
        for _,block,left,right in insertions(row):
            matches = set()
            for side,adjacent in enumerate((left,right)):
                matches.update(witnesses.get((review.stream(s),block,side,adjacent),()))
            if len(matches)==1:
                counts[next(iter(matches))]+=1
    return counts


def summary(diff):
    j,label,a,b = diff
    def brief(block):
        return ", ".join(block[:3]) + (" …" if len(block)>3 else "")
    change = (brief(a)+" → "+brief(b) if a and b else ("＋"+brief(b) if b else "－"+brief(a)))
    return f"{j} 号{label}面 {change}"


def scan(out):
    data = review.read_data(out/"gallery_folded.html")
    checks = json.loads((out/"recipe_checks.json").read_text("utf-8"))
    meta = {e["id"]:e for e in data}
    cache, stamp = out/"recipe_cache", rec.pack.snapshot(out)
    plans_by_id = {k:plans(v, out/"recipe_assets") for k,v in checks.items()}
    profiles = {k:params(e) for k,e in meta.items()}
    streams = {k:set(map(review.stream,e["samples"])) for k,e in meta.items()}
    terms = {k:review.terms(e) for k,e in meta.items()}
    results = []
    def read(e):
        for raw in rec.pack.read_pack(cache/(rec.pack.token(e,stamp)+".pack")):
            yield [rec.image(m,cache) for m in raw]
    with TemporaryDirectory(prefix="review_small_") as path:
        store = rec.v2.CompareV2Store(root=path)
        for e in data:
            if e["batches"] > LIMIT:
                continue
            key = e["id"]
            rows = list(read(e))
            assert len(rows) == e["batches"]
            item = dict(id=key, count=len(rows), exact=[], assistedMatches=[], partial=[], similar=[], same=[], positions={}, compared=0)
            results.append(item)
            for pid,p in meta.items():
                if key==pid or (e["model"],e["artist"]) != (p["model"],p["artist"]):
                    continue
                shared = streams[key] & streams[pid]
                if shared:
                    item["same"].append(pid)
                source, plan = checks[pid]["source"], plans_by_id[pid]
                if len(plan) == len(e["slots"]):
                    item["compared"] += 1
                    order = replay(store, rows, profiles[key], profiles[pid], source, plan)
                    if order:
                        item["exact"].append(dict(id=pid,order=order))
                    elif e["slots"] == p["slots"] and profiles[key] == profiles[pid]:
                        proof = assisted_match(store,e,rows,source,plan)
                        if proof:
                            item["assistedMatches"].append(dict(id=pid,proof=proof))
                    if profiles[key] == profiles[pid] and terms[key]:
                        common = sum((terms[key] & terms[pid]).values())
                        score = 2*common/(sum(terms[key].values())+sum(terms[pid].values()))
                        if score >= 0.6:
                            item["similar"].append(dict(id=pid,score=round(score,3)))
                elif set(e["slots"]) < set(p["slots"]) and p["slots"][source] in e["slots"]:
                    indices = [p["slots"].index(slot) for slot in e["slots"]]
                    if project(profiles[pid], indices) != profiles[key]:
                        continue
                    subset = [plan[j] for j in indices]
                    if matches(store,rows,indices.index(source),subset,list(range(len(subset)))):
                        item["partial"].append(pid)
                    elif shared and len(rows[0])==2 and not any(profiles[key]):
                        counts = position_matches(e, rows, p, read(p))
                        if counts:
                            item["positions"][pid] = dict(counts)
            item["similar"].sort(key=lambda x:-x["score"])
            if e["discovered"] and len(e["origins"]) == 1 and e["origins"][0] in meta:
                pid = e["origins"][0]
                p = meta[pid]
                if review.profile(e)!=review.profile(p):
                    classify(item,meta,terms,checks)
                    continue
                source, plan = checks[pid]["source"], plans_by_id[pid]
                diffs = Counter()
                gaps = []
                hit, assisted = 0,0
                for i,row in enumerate(rows):
                    sample = e["samples"][i]
                    peers = review.peers_for(sample,p)
                    if peers:
                        gaps.append(min(abs(review.when(sample)-review.when(p["samples"][j])) for j in peers))
                    errors = rec.validate(store,row,plan,source)
                    if not errors:
                        hit += 1
                        continue
                    entries = rec.history_cells(e,i,row,plan,source,errors)
                    cells = {str(x["slot"]):{"cellOverride":x["cellOverride"]} for x in entries}
                    if cells and not rec.validate(store,row,plan,source,cells):
                        assisted += 1
                    diffs.update(delta(row,source,plan))
                item.update(parent=pid,hit=hit,assisted=assisted,gap=max(gaps,default=None),
                            overlap=sum((terms[key]&terms[pid]).values()), size=sum(terms[pid].values()),
                            residual=[summary(d) for d,n in diffs.most_common(6)])
            classify(item,meta,terms,checks)
    return results,meta


JOIN = "建议归并"
KEEP = "保留为主组"
GAP = "同配方，图号有缺口"
FEWER = "同任务，少列"
FALSE = "反向回放误命中"
RELATED = "同源，配方不同"
NOTSAME = "同源，改动不同"
PART = "仅部分列匹配"
NEAR = "词差相近"
NONE = "未发现归属"
STATES = [JOIN, KEEP, GAP, FEWER, FALSE, RELATED, NOTSAME, PART, NEAR, NONE]


def classify(item, meta, terms, checks):
    key = item["id"]
    e = meta[key]
    def mark(state, reason, target=None):
        item.update(state=state,reason=reason,target=target)

    false = []
    for hit in item["exact"] + item["assistedMatches"]:
        pid = hit["id"]
        p = meta[pid]
        if checks[pid]["failed"]:
            continue
        proof = hit.get("proof",[])
        if e["slots"] != p["slots"]:
            if not terms[key] and not terms[pid]:
                return mark(GAP, "参数起点、终点相同，逐批回放通过。图号不同，先核对是否为同任务多列实验的残缺记录。",pid)
            continue
        extra,missing = terms[key]-terms[pid],terms[pid]-terms[key]
        if not extra and not missing:
            if (p["batches"],key) < (e["batches"],pid):
                return mark(KEEP,"两组的操作一致，可用同一套配方。等大时按组号选定保留的一方。",pid)
            why = "全部增删词和移位词相同，完整请求逐批一致。"
            moved = sorted({term[-1] for term in terms[key] if term[2]=="移"})
            if moved:
                why += "移位词为「" + "、".join(moved) + "」，不同底图的绝对词位可不同。"
            if proof:
                why += "其中 " + str(len(proof)) + " 格需保留历史写法。"
            return mark(JOIN,why,pid)
        # Removal is permissive. A missing tag can silently make a reverse rule a no-op.
        if proof and len(extra)==len(missing)==1:
            j,channel,op,word = next(iter(extra))
            if (op=="移" and channel=="正面" and missing==Counter({(j,channel,"-",word):1})
                    and all(slot==j and reason=="动作节点同词" and token.lower()==word
                            for _,slot,reason,token in proof)):
                return mark(JOIN,f"唯一差别为「{word}」从删除变为移位。{len(proof)} 格均有动作节点和相邻词佐证，覆盖后整批通过。",pid)
        def tags(c):
            return "、".join(dict.fromkeys(t[-1] for t in c))[:90] or "无"
        details = []
        if missing:
            details.append(f"参照组独有「{tags(missing)}」")
        if extra:
            details.append(f"本组独有「{tags(extra)}」")
        false.append(pid[:8]+" "+"，".join(details)+"。")
    if false:
        return mark(FALSE,"反向删除可以跳过不存在的词，或由覆盖抵消差异。"+" ".join(false), (item["exact"]+item["assistedMatches"])[0]["id"])
    for pid in item["partial"]:
        if pid in item["same"]:
            return mark(FEWER, "与大组存在相同任务和并行编号，已有各列请求均能还原，缺少其余列。",pid)
    for pid,hits in item["positions"].items():
        if sum(hits.values())==item["count"]:
            msg = "、".join(f"{n} 批对应 {j} 号" for j,n in sorted(hits.items()))
            return mark(FEWER,"同任务新增词及顺序相同，按插入点邻词匹配，"+msg+"。列号不能统一对应，暂不合并。",pid)
    if item.get("parent"):
        if item["size"] and not item["overlap"]:
            return mark(NOTSAME,"与抽样来源没有共同的提示词操作，同任务包含不同的对比。",item["parent"])
        return mark(RELATED,"同任务、并行编号、画风、模型和参数变化一致，原配方无法还原全部请求。",item["parent"])
    if item["partial"]:
        return mark(PART,"已有列可还原，但没有相同任务及并行编号证明缺列，保留独立。",item["partial"][0])
    if item["similar"]:
        return mark(NEAR,"有相似的提示词操作，无法用对方配方逐批复现全部列。",item["similar"][0]["id"])
    mark(NONE,"未找到整组可复用的配方或同源主组，暂按独立实验保留。")


def render(results, groups):
    def link(key):
        g = groups[key]
        return f'<a href="recipes.html#{key}" target="_blank">{key[:8]} · {g["count"]} 批 ↗</a>'

    def card(r):
        key = r["id"]
        g = groups[key]
        target = r["target"]
        parts = [f'<article id="{key}"><div>{link(key)}　{escape(g["artist"])}']
        if target:
            parts.append("　参照 " + link(target))
        parts.append("</div><h3>"+escape(g["title"])+"</h3><p>"+escape(r["reason"])+"</p>")
        if target:
            ref = groups[target]
            parts.append("<small>参照实验　"+escape(ref["title"])+"</small>")
            if r["state"] in (FEWER,GAP):
                parts.append("<p>现有图号 "+ "、".join(str(c["slot"]) for c in g["columns"]) +
                             "　参照图号 "+ "、".join(str(c["slot"]) for c in ref["columns"])+"</p>")
        if r.get("parent"):
            parts.append("<p>原抽样组 "+link(r["parent"])+f'　直接通过 {r["hit"]}/{r["count"]} 批')
            if r["assisted"]:
                parts.append(f'　另有 {r["assisted"]} 批可用历史覆盖还原')
            parts.append("</p>")
            if r["residual"]:
                parts.append("<small>原抽样组配方与实际记录的差异节选</small><ul>" +
                             "".join("<li>"+escape(t)+"</li>" for t in r["residual"][:3])+"</ul>")
        parts.append(f'<details><summary>查看核对记录和原图 · {r["count"]} 批</summary>')
        parts.append(f'<p>同画风、同模型、同列数的其他组共 {r["compared"]} 个。</p>')
        for hit in r["exact"]:
            parts.append("<p>整组直接回放通过　"+link(hit["id"])+"</p>")
        for hit in r["assistedMatches"]:
            reasons = Counter(x[2] for x in hit["proof"])
            parts.append("<p>覆盖后通过　"+link(hit["id"])+"　"+escape("、".join(f"{k} {n} 格" for k,n in reasons.items()))+"</p>")
        for name, ids in [("仅已保存的列匹配",r["partial"]),("任务及并行编号有交集",r["same"]),
                          ("提示词操作相近",[x["id"] for x in r["similar"][:4]])]:
            if ids:
                parts.append("<p>"+name+"　"+"　".join(map(link,ids))+"</p>")
        parts.append("　".join(f'<a href="gallery_folded.html#{key}/b{i}/1" target="_blank">第 {i+1} 批</a>' for i in range(r["count"])))
        return "".join(parts)+"</details></article>"

    body = []
    for state in STATES:
        rows = sorted((r for r in results if r["state"]==state),
                      key=lambda r:(r["target"] or "",-r["count"]))
        if rows:
            count = sum(r["count"] for r in rows)
            opened = " open" if state in (JOIN,GAP,FEWER) else ""
            body.append(f'<details class="section"{opened}><summary>{state}　{len(rows)} 组 · {count} 批</summary>')
            body.extend(map(card,rows))
            body.append("</details>")
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>少批次实验归属复核</title><style>
body{{background:#f3f6f8;color:#14334b;font:15px/1.6 system-ui;margin:30px auto;padding:0 16px;max-width:1040px}}
a{{color:#006c72}}p,h3,ul{{margin:6px 0}}h3{{font-size:16px}}small,li{{color:#465e70;font-size:14px}}
.section{{background:white;border:1px solid #d9e2e7;border-radius:10px;margin:12px 0;overflow:hidden}}
summary{{cursor:pointer;color:#075c68}}.section>summary{{background:#e8f3f4;font-weight:650;padding:14px 18px}}
article{{padding:16px 20px;border-top:1px solid #d6e3e6;overflow-wrap:anywhere}}article>details{{margin-top:10px}}
input{{padding:10px;border-radius:6px;border:1px solid #aac5c9;width:min(76%,520px)}}
</style><a href="recipes.html">全部配方 ↗</a>　<a href="small_review.json">复核数据 ↗</a>
<h1>少批次实验归属复核</h1>
<p>含 {LIMIT} 批，共 {len(results)} 组、{sum(r["count"] for r in results)} 批。与合并预览中的 {len(groups)} 组交叉核对，未修改原分组。</p>
<p>同画风、同模型下核对参数变化和变体顺序，再用对方配方核对完整请求。重复词和拼写差异沿用历史覆盖规则。词差相近只用于寻找参照，缺列、反向删除未命中及同一任务记录都不能单独证明实验相同。</p>
<input type="search" placeholder="搜索组号、画风、差异词或参照实验" aria-label="搜索实验">　<span></span>
<main>{"".join(body)}</main>
<script>
const input=document.querySelector("input");
input.oninput=()=>{{
 const q=input.value.toLowerCase().trim();let total=0;
 for(const group of document.querySelectorAll(".section")){{
  let n=0;
  for(const card of group.querySelectorAll("article")){{
   card.hidden=!card.textContent.toLowerCase().includes(q)&&!card.id.includes(q);
   if(!card.hidden)n++;
  }}
  group.hidden=!n;group.open=q?!!n:group.hasAttribute("data-expanded");total+=n;
 }}
 document.querySelector("span").textContent=total+" 组";
}};
for(const s of document.querySelectorAll(".section[open]"))s.dataset.expanded="1";
</script></html>"""


def publish(out, results):
    groups = {g["id"]:g for g in json.loads((out/"recipes.json").read_text("utf-8"))["groups"]}
    assert {r["id"]:r["count"] for r in results} == {k:g["count"] for k,g in groups.items() if g["count"]<=LIMIT}
    audit.write(out/"small_review.json",json.dumps(results,ensure_ascii=False))
    audit.write(out/"small_review.html",render(results,groups))
    print(Counter(r["state"] for r in results))


if __name__ == "__main__":
    out = rec.jobs.DEFAULT_OUT
    publish(out, scan(out)[0])
