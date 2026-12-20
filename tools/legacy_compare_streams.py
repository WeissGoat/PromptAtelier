"""Trace split experiments by original task and worker. Offline diagnostic only."""
from collections import Counter, defaultdict
from functools import lru_cache
from html import escape
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from tokenizers import Tokenizer
from tools import legacy_compare_recipes as rec
from tools import legacy_compare_small as small
from tools import legacy_compare_review as review

# ThreeState 2727c88 tags_machine.py handle_prompt_tokens and nai.py loop_clear.
MASK = ("humid skin,pale skin,female focus,solo focus,dynamic angle,transparency,"
        "blurry background,perspective,depth of field,Realistic Lighting,Realistic Shadows,"
        "lens flare,volumetric lighting,{{{{{highres}}}}},8k,highres,clothed female nude male,blush").split(",")
TOKEN = rec.TOKEN
CLIP = Path.home()/".cache/huggingface/hub/models--openai--clip-vit-base-patch32/snapshots"
BRACE = "括号压缩"
LENGTH = "长度处理"
REPLACE = "全文替换"
NODE = "节点与分隔符"
CONTEXT = "括号变化，来源待核"
DIRECT = "主配方可还原"
OTHER = "未充分解释"


@lru_cache(maxsize=1)
def tokenizer():
    engine = Tokenizer.from_file(str(next(CLIP.glob("*/tokenizer.json"))))
    engine.no_truncation()
    engine.no_padding()
    return engine


def tokens(text):
    return len(tokenizer().encode(re.sub(r"[\[\]{}]", "", text), add_special_tokens=False).ids)


def cleanup(text):
    for a,b in [(",,",","),("  "," "),(",}","}"),("{,","{"),("[,","["),(",]","]"),("{}",""),("[]",""),(",,",",")]:
        while a in text:
            text = text.replace(a,b)
    return text


def compact(text):
    for _ in range(2):
        text = re.sub(r"([a-zA-Z]{2})_([a-zA-Z]{2})",r"\1 \2",text)
    seen = set()
    kept = []
    for tag in TOKEN(text):
        word = re.sub(r"[\[\]{}]","",tag.lower().replace("_"," ")).strip()
        kept.append(re.sub(r"[^\[\]{}]","",tag) if word in seen else tag)
        seen.add(word)
    return ",".join(kept)


def restore_prefix(variant, anchor, block):
    # The shorter variant still contains action tags lost from the longer control.
    old = TOKEN(variant)
    if old.count(anchor)!=1:
        return
    index = old.index(anchor)+1
    raw = ",".join(old[:index]+block+old[index:])
    first = tokens(raw)
    if first<225:
        return
    text = compact(raw)
    second = tokens(text)
    if second>=240:
        text = ",".join(tag for tag in TOKEN(text) if not any(mask in tag for mask in MASK))
    return cleanup(text), first, second


def rounds(text):
    result = []
    for ch in "{}":
        n = max((len(x) for x in re.findall(ch+"+",text)), default=0)
        count = 0
        while n>=4:
            n = (n+1)//2
            count += 1
        result.append(count)
    return tuple(result)


def compress(text, levels):
    for ch,n in zip("{}",levels):
        for _ in range(n):
            text = text.replace(ch*2,ch)
    return text


def adjust(plan, levels):
    def rewrite(x):
        if isinstance(x,list):
            return [rewrite(v) for v in x]
        if isinstance(x,dict):
            return {k:(v if k=="pattern" else rewrite(v)) for k,v in x.items()}
        return compress(x,levels) if isinstance(x,str) else x
    return [dict(v,promptDiff=rewrite(v["promptDiff"])) if "promptDiff" in v else v for v in plan]


def witness(tags, prompt, levels):
    # The opener and closer can be on different tags. Require an independent
    # witness for each reduction, including asymmetric compression.
    words = review.words(prompt)
    matched = [t for t in tags if t.strip("{}") and compress(t,levels) in words and t not in words]
    if not matched:
        return False
    for i,ch in enumerate("{}"):
        if not levels[i]:
            continue
        less = list(levels)
        less[i] -= 1
        if not any(ch in t and compress(t,less)!=compress(t,levels) and compress(t,less) not in words
                   for t in matched):
            return False
    return True


def bracket_boundary(plan, base, errors):
    # nai.py joins "{,tag" to "{tag". Let the existing rule start inside that
    # opening brace, then repeat the same separator cleanup.
    cells = {}
    for j in errors:
        rule = json.loads(json.dumps(plan[j].get("promptDiff",{})))
        for op in rule.get("regexReplaces",[]):
            op["pattern"] = op["pattern"].replace(r"(?<=[,，\n])",r"(?<=[,，\n{])")
        if rule == plan[j].get("promptDiff",{}):
            return {}
        cells[plan[j]["id"]] = {"cellOverride":{"prompt":cleanup(rec.v2.apply_tag_diff(base,rule))}}
    return cells


def trial(store, row, e, i, plan, source, parents):
    errors = rec.validate(store,row,plan,source)
    if not errors:
        return DIRECT,"主组配方整批通过"
    prompts = [col[0]["prompt"] for col in row]
    base = prompts[source]
    def validate_recovered(j, predicted):
        if set(errors)!={j} or TOKEN(predicted)!=TOKEN(prompts[j]):
            return False
        cell = {plan[j]["id"]:{"cellOverride":{"prompt":predicted}}}
        return not rec.validate(store,row,plan,source,cell)

    if e["model"]==rec.LEGACY and len(row)==2 and source==0:
        rule = plan[1].get("promptDiff",{})
        block = rule.get("removed")
        if block and set(rule)=={"removed"}:
            anchors = []
            for sample in parents:
                left,right = [TOKEN(c[0]["prompt"]) for c in sample]
                if not all(t in left for t in block):
                    continue
                n = left.index(block[0])
                if n and left[n:n+len(block)]==block and left[:n]+left[n+len(block):]==right:
                    anchors.append(left[n-1])
            for anchor,count in Counter(anchors).most_common():
                if count<2:
                    continue
                candidate = restore_prefix(prompts[1],anchor,block)
                if candidate and TOKEN(candidate[0])==TOKEN(prompts[0]):
                    # Replay backwards as a diagnostic. Both columns must have identical other inputs.
                    inverse = [dict(id=plan[0]["id"],role="variant"),
                               dict(rec.studio.BASE,id=plan[1]["id"])]
                    cell = {plan[0]["id"]:{"cellOverride":{"prompt":candidate[0]}}}
                    if not rec.validate(store,row,inverse,1,cell):
                        _,first,second = candidate
                        return LENGTH, f"1 号补回 {len(block)} 词，CLIP {first} → {second}，" + (
                            "达到 240 再按旧清单删词" if second>=240 else "仅去重和拼写处理")
    if e["model"]!=rec.LEGACY:
        # A str.replace in the original callback affected *every* occurrence of 8K.
        if source!=0 and 0 in errors and len(row)>1 and prompts[0].count("8K")>1:
            pattern = "8k,highres,incredibly absurdres,shiny skin"
            if (TOKEN(prompts[0].replace("8K",pattern))==TOKEN(prompts[1])
                    and sum(TOKEN(p[0][0]["prompt"].replace("8K",pattern))==TOKEN(p[1][0]["prompt"])
                            and "8K" in p[0][0]["prompt"] for p in parents)>=2):
                rebuilt = ",".join(TOKEN(prompts[1])).replace(pattern,"8K")
                if validate_recovered(0,rebuilt):
                    return REPLACE, f"0 号中 {prompts[0].count('8K')} 处 8K 被一起展开，含权重内的词"
        if any("input" in err for err in errors.values()):
            name,tags = review.action_tags(e,i,next(iter(errors)),review.ACTION_ROOT,source=source)
            levels = rounds(",".join(tags))
            choices = [levels,(1,1),(2,2),(0,1),(1,0),(1,2),(2,1),(0,2),(2,0)]
            candidates = list(dict.fromkeys(choices))
            candidates.sort(key=lambda x:not witness(tags,base,x))
            for trial_levels in candidates:
                if trial_levels==(0,0):
                    continue
                adjusted = adjust(plan,trial_levels)
                if adjusted==plan:
                    continue
                remaining = rec.validate(store,row,adjusted,source)
                if remaining:
                    cells = bracket_boundary(adjusted,base,remaining)
                    if not cells or rec.validate(store,row,adjusted,source,cells):
                        continue
                note = f"左、右括号各压缩 {trial_levels[0]}、{trial_levels[1]} 次，整批通过"
                if remaining:
                    note += "，插入点紧接左括号"
                if witness(tags,base,trial_levels):
                    return BRACE,note+"，动作节点 "+name+" 可佐证"
                return CONTEXT,note+"，动作节点未独立证实次数"

    if len(errors)==1:
        j = next(iter(errors))
        predicted = small.apply(row[source][0],plan[j],"prompt")
        name,tags = review.action_tags(e,i,j,review.ACTION_ROOT,source=source)
        if ("highres" in json.dumps(plan[j].get("promptDiff",{})).lower()
                and any(t.strip("{}[]")=="highres" for t in tags)):
            # The old script can leave a dangling comma behind a weight opener.
            for k,t in enumerate(tags[:-1]):
                if t.strip("{}[]")!="highres":
                    continue
                next_tag = tags[k+1].strip("{}[]")
                for word in TOKEN(predicted):
                    m = re.fullmatch(r"(\{+)(.+)",word)
                    if m and m[2].strip("{}[]").lower().replace("_"," ")==next_tag:
                        rebuilt = predicted.replace(word,m[1]+","+m[2],1)
                        if validate_recovered(j,rebuilt):
                            return NODE,f"动作 {name} 含 highres，{j} 号只多出权重开头后的逗号，完整请求可还原"
    diff = list(small.delta(row,source,plan))
    note = "；".join(small.summary(x) for x in diff[:3]) or "请核对参数与原始拼写"
    if diff and all(label=="负" for _,label,_,_ in diff) and len(row)>=3:
        extra = Counter()
        for ref in parents:
            tails = []
            for col,orig in zip(row[1:],ref[1:]):
                a,b = TOKEN(col[0]["negative"]),TOKEN(orig[0]["negative"])
                if a[:len(b)]!=b or len(a)==len(b):
                    break
                tails.append(tuple(a[len(b):]))
            else:
                if len(set(tails))==1:
                    extra.update(tails[:1])
        if extra and extra.most_common(1)[0][1]>=2:
            note = "各变体与相邻主组负面模板只差同一段结尾，底图负面词也有变化。"+note
    elif diff and all(not old and len(new)==1 for _,_,old,new in diff):
        added = {new[0] for _,_,_,new in diff}
        if len(added)==1:
            word = added.pop()
            name,tags = review.action_tags(e,i,diff[0][0],review.ACTION_ROOT,source=source)
            if tags.count(word.lower())>=2:
                note = f"动作节点 {name} 原有 {tags.count(word.lower())} 份同词，无法确定保留位置。"+note
    return OTHER,note


def scan(out):
    data = review.read_data(out/"gallery_folded.html")
    meta = {e["id"]:e for e in data}
    checks = json.loads((out/"recipe_checks.json").read_text("utf-8"))
    stream = defaultdict(lambda:defaultdict(list))
    for key,e in meta.items():
        for i,s in enumerate(e["samples"]):
            stream[review.stream(s)][key].append(i)
    divided = {k:v for k,v in stream.items() if len(v)>1}
    counts = {k:{key:len(ii) for key,ii in v.items()} for k,v in divided.items()}
    directory,stamp = out/"recipe_cache",rec.pack.snapshot(out)
    def read(e,indices):
        path = directory/(rec.pack.token(e,stamp)+".pack")
        for i,raw in enumerate(rec.pack.read_pack(path)):
            if i in indices:
                yield i,[rec.image(m,directory) for m in raw]
    results = []
    with TemporaryDirectory(prefix="stream_dry_") as tmp:
        store = rec.v2.CompareV2Store(root=tmp)
        for key,e in meta.items():
            for pid in e["origins"]:
                if pid==key or pid not in meta:
                    continue
                p = meta[pid]
                if review.profile(e)!=review.profile(p):
                    continue
                ids = {}
                for i,s in enumerate(e["samples"]):
                    k = review.stream(s)
                    if k not in divided or pid not in divided[k]:
                        continue
                    nearest = sorted(divided[k][pid],key=lambda j:abs(review.when(s)-review.when(p["samples"][j])))[:6]
                    ids[i] = nearest
                if not ids:
                    continue
                parent_rows = dict(read(p,{j for nn in ids.values() for j in nn}))
                source = checks[pid]["source"]
                plan = small.plans(checks[pid],out/"recipe_assets")
                batches = []
                for i,row in read(e,ids):
                    s = e["samples"][i]
                    nearest = ids[i]
                    state,note = trial(store,row,e,i,plan,source,[parent_rows[j] for j in nearest])
                    delta = [review.when(p["samples"][j])-review.when(s) for j in divided[review.stream(s)][pid]]
                    batches.append(dict(i=i,worker=review.stream(s),j=nearest[0],gap=min(map(abs,delta)),
                                        between=min(delta)<0<max(delta),state=state,note=note))
                results.append(dict(id=key,parent=pid,count=e["batches"],batches=batches))
    return dict(streams=len(stream),divided=counts,results=results)


def render(out, report):
    groups = {e["id"]:e for e in json.loads((out/"recipes.json").read_text("utf-8"))["groups"]}
    prior = {e["id"]:e for e in json.loads((out/"small_review.json").read_text("utf-8")) if e["same"]}
    focus = {k for k,v in prior.items() if v["state"]==small.RELATED}
    divided = report["divided"]
    results = report["results"]
    selected = [t for t in results if t["id"] in focus]
    if {t["id"]:len(t["batches"]) for t in selected}!={k:prior[k]["count"] for k in focus}:
        raise ValueError("Small group review and current gallery disagree")
    flat = [b for t in selected for b in t["batches"]]
    different = sum(len({len(groups[k]["columns"]) for k in v})>1 for v in divided.values())
    def ref(k):
        return f'<a target="_blank" href="recipes.html#{k}">{k[:8]} · {groups[k]["count"]} 批 ↗</a>'
    def image(k,i,text):
        return f'<a target="_blank" href="gallery_folded.html#{k}/b{i}/1">{text} {i+1}</a>'
    def entry(t):
        key,pid = t["id"],t["parent"]
        states = Counter(b["state"] for b in t["batches"])
        summary = "、".join(f"{k} {n} 批" for k,n in states.items())
        body = [f'<details class="item" id="{key}"><summary>{key[:8]} → {pid[:8]}　{summary}</summary>',
                f'<p>本组 {ref(key)}　原抽样组 {ref(pid)}　{escape(groups[key]["artist"])}</p>',
                '<p>'+escape(groups[key]["title"])+'</p>']
        for b in t["batches"]:
            info = "前后都有主组" if b["between"] else "主组在一侧"
            body.append('<section>'+image(key,b["i"],"本组第")+'　'+image(pid,b["j"],"最近主组第")+
                        f'　{escape(b["worker"])}　相隔 {b["gap"]} 秒 · {info}<br>'+
                        f'<b>{b["state"]}</b>　{escape(b["note"])}</section>')
        return "".join(body)+"</details>"
    def block(title, items, expanded=False):
        if not items:
            return ""
        items = sorted(items,key=lambda t:(t["parent"],-len(t["batches"])))
        n = sum(len(t["batches"]) for t in items)
        return f'<details class="block" {"open" if expanded else ""}><summary>{title}　{len(items)} 组 · {n} 批</summary>'+ "".join(map(entry,items))+"</details>"
    parts = []
    for state in (BRACE,LENGTH,REPLACE,NODE,CONTEXT,DIRECT,OTHER):
        parts.append(block(state,[t for t in selected if {b["state"] for b in t["batches"]}=={state}],state in (BRACE,LENGTH,REPLACE)))
    parts.append(block("多种结果",[t for t in selected if len({b["state"] for b in t["batches"]})>1]))
    parts.append("<h2>扩大范围核对</h2><p>只计算与原抽样组处于同一任务、同一并行编号的批次。反向删除可忽略不存在的词，主配方通过也要检查实际变化。</p>")
    parts.append(block("前次复核的其他小组",[t for t in results if t["id"] in prior and t["id"] not in focus]))
    parts.append(block("超过 10 批的组",[t for t in results if t["count"]>10]))
    unmatched = [v for k,v in prior.items() if k not in {t["id"] for t in results}]
    parts.append('<details class="block"><summary>其他同任务小组 · 没有同结构的原抽样组</summary>')
    for item in unmatched:
        parts.append(f'<p>{ref(item["id"])}　{escape(item["reason"])}</p>')
    parts.append('</details><h2>全部拆分记录</h2><p>以下按目录名去掉末尾生成时间后统计。单组链接显示全库批数，括号中为该任务内批数。</p>')
    for task,v in sorted(divided.items(),key=lambda x:-len(x[1])):
        parts.append(f'<details class="item"><summary>{escape(task)}　{len(v)} 组 · {sum(v.values())} 批</summary>')
        for k,n in v.items():
            parts.append(f'<p>{ref(k)}（本任务 {n} 批）　{len(groups[k]["columns"])} 列　{escape(groups[k]["title"])}</p>')
        parts.append("</details>")
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>同任务拆分复核</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{{margin:26px auto;max-width:1060px;padding:0 14px;font:15px/1.65 system-ui;color:#16384e;background:#f4f7fa}}
a,b{{color:#006b70}}details{{border-radius:8px;background:white;margin:8px 0;padding:10px 15px;overflow-wrap:anywhere}}
summary{{cursor:pointer;font-weight:600}}.block{{background:#e5eff3}}.item,section{{border:1px solid #dae4ea}}
section{{padding:10px;margin:6px 0;background:#f8fafb}}input{{padding:10px;width:65%;border:1px solid #abcbd2;border-radius:6px}}</style>
<a href="small_review.html">少批次复核</a>　<a href="recipes.html">配方核对</a>　<a href="streams.json">逐批数据</a>
<h1>同任务、同并行编号的拆分</h1>
<p>共 {report["streams"]} 个任务与并行编号组合，其中 {len(divided)} 个分到多个组，{different} 个存在列数差异。原分组和配方均保持不变。</p>
<h2>重点复核 {len(selected)} 组 · {len(flat)} 批</h2>
<p>{sum(b["between"] for b in flat)} 批前后都存在同任务同编号的原抽样组。时间只用于定位参照，未据此归并。</p>
<details><summary>核对依据与限制</summary>
<p>从原图参数缓存恢复完整请求。括号压缩按 ThreeState 的 nai.py 分别对左右括号折半，并从独立动作节点找相同的缩减。节点能佐证压缩，未保存生成前的完整输入，无法确定唯一触发词。</p>
<p>长度处理以较短变体反推底图，使用本地 CLIP 分词器，按 tags_machine.py 的 225、240 阈值重演去重和删词。全文替换核对 blackboard.py 中的 8K 替换操作。依据包括旧仓库快照 2727c88，不能据此确定每批实际运行的代码版本。</p>
<p>节点与分隔符表示动作节点有 highres 和相邻词，只需补上一个逗号就能还原请求。逗号成因尚不确定。所有回放仅供诊断，未生成图片，未将动态规则写入 Studio。</p></details>
<input type="search" placeholder="输入组号、任务时间戳或差异词筛选" aria-label="筛选记录">
{"".join(parts)}
<script>const input=document.querySelector('input');
const blocks=[...document.querySelectorAll('.block')];const initial=blocks.map(x=>x.open);
input.oninput=()=>{{const q=input.value.trim().toLowerCase();
document.querySelectorAll('.item').forEach(x=>{{x.hidden=!(x.id+' '+x.textContent).toLowerCase().includes(q);x.open=!!q&&!x.hidden}});
blocks.forEach((x,i)=>{{x.hidden=!x.querySelector('.item:not([hidden])')&&!x.textContent.toLowerCase().includes(q);
x.open=q?!x.hidden:initial[i]}})}};</script></html>"""


def publish(out, report):
    html = render(out,report)
    rec.audit.write(out/"streams.json",json.dumps(report,ensure_ascii=False))
    rec.audit.write(out/"streams.html",html)


if __name__=="__main__":
    out = rec.jobs.DEFAULT_OUT
    publish(out,scan(out))
