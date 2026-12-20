"""Decide which rows to set aside. This only creates an offline ledger."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path
import json
import re
import zlib

from tools import legacy_compare_quality_recipes as recipes

q,trial,rec = recipes.q,recipes.trial,recipes.rec
MINIMUM = recipes.MINIMUM
KEEP = "保留正常"
LENGTH = "已废弃 · 长度"
OLD = "已废弃 · 旧实验充足"
SHORT = "正常样本不足"
UNRESOLVED = "归属待核"
SPELLING = "拼写待核"
OTHER = "缺词原因待核"
UNUSABLE = "无效或不完整"
REVIEW = "配方待核"


def compatible(actual, normal, missing, trim):
    """Require the same ordered edits with a shared boundary in every column."""
    if len(actual)!=len(normal):
        return False
    for j in range(1,len(actual)):
        for side in (0,1):
            a,b = actual[0][side],actual[j][side]
            x,y = normal[0][side],normal[j][side]
            if trial.review.aligned(a,b,x,y):
                continue
            if not trim or side or j not in missing:
                return False
            # The old length handler could also remove terms containing "blush".
            # Never ignore those terms in another column or in negative prompts.
            def blush(t):
                return tuple(w for w in t if "blush" in w)
            if not blush(a) or blush(b) or blush(x)!=blush(y):
                return False
            if not trial.review.aligned(*(tuple(w for w in t if "blush" not in w) for t in (a,b,x,y))):
                return False
    return True


@lru_cache(maxsize=512)
def replay_length(prompt, expected=None):
    """ThreeState 34285dc: apply the historical cleanup to a recipe prediction, never to a target."""
    for _ in range(2):
        prompt = re.sub(r"([a-zA-Z]{2})_([a-zA-Z]{2})",r"\1 \2",prompt)
    compact = list(dict.fromkeys(rec.TOKEN(prompt)))
    cleaned = [w.replace("sound effect","sound_effect") for w in compact
               if not any(mask in w for mask in trial.QUALITY+["blush"])]
    if expected is not None and tuple(cleaned)!=expected:
        return
    if trial.streams.tokens(",".join(compact))>=225:
        return tuple(cleaned)


@lru_cache(maxsize=256)
def tokens(text):
    return tuple(rec.TOKEN(text))


def explains(raw, missing, exp, order):
    """Check the complete column mapping using the intact source and the existing recipe."""
    base = order[exp["source"]]
    if base in missing:
        return False
    for j,var in enumerate(exp["plan"]):
        target = order[j]
        if target==base:
            continue
        predicted = rec.v2.apply_tag_diff(raw[base].get("uc",""),var.get("negativeDiff"))
        if tokens(predicted)!=tokens(raw[target].get("uc","")):
            return False
        predicted = rec.v2.apply_tag_diff(raw[base]["prompt"],var.get("promptDiff"))
        text = tokens(predicted)
        expected = tokens(raw[target]["prompt"])
        if target in missing:
            anchor = ("absurdres", *trial.QUALITY, trial.ANCHOR)
            if not any(text[i:i+len(anchor)]==anchor for i,t in enumerate(text) if t==anchor[0]):
                return False
        elif text==expected:
            continue
        if replay_length(predicted,expected)!=expected:
            return False
    return True


def decide_length(f, target, exp, proof):
    if f["status"]==q.SPELLING:
        return dict(state=SPELLING, reason="长度处理后仍有下划线或空格差异")
    if not target:
        return dict(state=UNRESOLVED, reason="没有唯一的正常配方和匹配样本")
    if f["status"]!=q.LENGTH or not f["missing"] or len(proof)<2:
        raise ValueError("Length decision requires a corroborated restoration")
    if exp["seeds"]<MINIMUM:
        return dict(state=SHORT, reason=f"同配方直接通过的不同 seed 只有 {exp['seeds']} 个")
    return dict(state=LENGTH,reason="补词后达到阈值，旧规则精确还原。各列改动与正常实验一致")


def decide(out,data,features,exps,failures,*,subset=None):
    rows = data["rows"]
    old = q.scan.read(out/"type_discarded.json")
    previous = {(r["path"],r["seed"]):r["target"] for r in old["rows"]}
    result = {}
    members = defaultdict(lambda:defaultdict(lambda:defaultdict(list)))
    local = defaultdict(lambda:defaultdict(list))
    seen = defaultdict(set)
    for key,e in exps.items():
        for n in e["ids"]:
            g,_,folder,seed,_ = rows[n]
            f = features[n]
            prior = previous.get((folder,seed))
            if prior is not None and prior!=key:
                raise ValueError("Previous discard mismatch")
            old_match = e["old"] and e["priorSeeds"]>=MINIMUM and (len(f["hits"])==1 or prior)
            result[n] = dict(state=OLD if old_match else KEEP, target=key)
            if n in e["overrides"]:
                result[n]["assisted"] = e["overrides"][n]
                continue
            if e["old"] and len(f["hits"])>1 and not prior:
                result[n]["note"]="多个旧配方匹配，仅用于展示共同配方"
                continue
            seen[key].add(seed)
            if not all(c["paired"] for c in f["checks"].values()):
                continue
            order = tuple(e["orders"].get(n,range(len(f["kept"]))))
            local[g,tuple(f["kept"]),f["profile"]][key,order].append(n)
            for attr in ("shape","trimmed"):
                members[attr,f[attr],tuple(f["kept"]),tuple(data["groups"][g]["wanted"])][key][g].append(n)
    for key,e in exps.items():
        e["seeds"]=len(seen[key])
    for n,reason in failures.items():
        result[n]=dict(state=REVIEW,reason=reason)

    db = q.metadata(out,data)

    @lru_cache(maxsize=4096)
    def texts(n):
        f = features[n]
        body, = db.execute("SELECT body FROM batches WHERE id=?",(n,)).fetchone()
        raw = q.restore(json.loads(zlib.decompress(body)),f["missing"])
        columns = data["groups"][rows[n][0]]["slots"]
        return [(rec.words(raw[columns.index(slot)]["parameters"]["prompt"]),
                 rec.words(raw[columns.index(slot)]["parameters"].get("uc") or ""))
                for slot in f["kept"]]

    def resolve(n,f):
        g = rows[n][0]
        kept = tuple(f["kept"])
        slots = data["groups"][g]["slots"]
        missing = {kept.index(slots[j]) for j in f["missing"]}
        for attr in ("shape","trimmed"):
            matched = []
            buckets = members.get((attr,f[attr],kept,tuple(data["groups"][g]["wanted"])),{})
            for k,by_group in buckets.items():
                same = by_group.get(g)
                if not same:
                    continue
                others = (n for h,values in by_group.items() if h!=g for n in values)
                found = {}
                for group in (same,others):
                    for j in group:
                        if rows[j][3] in found:
                            continue
                        if compatible(texts(n),texts(j),missing,attr=="trimmed"):
                            found[rows[j][3]]=j
                            if len(found)==2:
                                break
                    if len(found) in (0,2):
                        break
                if len(found)==2:
                    matched.append((k,list(found.values()),attr))
            if len(matched)==1:
                return matched[0]
            if matched:
                break
        shortlist = {key for key,_,_ in matched}
        # Some long prompts lose duplicates or other masked words as well. Use a
        # stronger test here: predict all targets from the unaffected source first.
        options = local[g,kept,f["profile"]]
        if options:
            body, = db.execute("SELECT body FROM batches WHERE id=?",(n,)).fetchone()
            meta = json.loads(zlib.decompress(body))
            raw = [meta[slots.index(j)]["parameters"] for j in kept]
            matched = []
            for (k,order),examples in options.items():
                if (shortlist and k not in shortlist) or len(examples)<2:
                    continue
                if explains(raw,missing,exps[k],order):
                    other = next((i for i in examples[1:] if rows[i][3]!=rows[examples[0]][3]),None)
                    if other is not None:
                        matched.append((k,[examples[0],other],"replay"))
            if len(matched)==1:
                return matched[0]
        return None,[],None

    try:
        for n,f in features.items():
            if n in result:
                continue
            if f["status"]==q.LENGTH:
                if subset is not None and n not in subset:
                    continue
                key,proof,rule = resolve(n,f)
                result[n]=dict(decide_length(f,key,exps.get(key),proof),target=key,proof=proof,rule=rule)
            elif f["status"]==q.SPELLING:
                result[n]=decide_length(f,None,None,[])
            elif f["status"] in (q.UNCERTAIN,q.BLOCKED):
                result[n]=dict(state=OTHER if f["status"]==q.UNCERTAIN else UNUSABLE,reason=f["reason"])
            elif "shape" in f:
                raise ValueError(f"Missing decision {n}")
    finally:
        db.close()
    return result if not subset else {n:result[n] for n in subset}


def initialize(out,data,features,exps,failures):
    global worker
    worker = out,data,features,exps,failures


def portion(path,ids):
    selected = set(ids)
    decisions = decide(*worker,subset=selected)
    if set(decisions)!=selected:
        raise ValueError("Partial decision checkpoint")
    rec.audit.write(path,rec.jobs.canonical(decisions))


def resume(out,data,features,exps,failures,workers):
    # Membership and seed counts may change when any new normal sample arrives.
    # Never reuse a decision based on an incomplete or different reference set.
    token = rec.jobs.digest([2,data["key"],[(n,f.get("stamp")) for n,f in features.items()],
                            [[k,e["ids"],sorted(e["overrides"]),e["orders"]] for k,e in sorted(exps.items())],
                            MINIMUM,trial.QUALITY])
    directory = out/"quality"/"decisions"/token
    directory.mkdir(parents=True,exist_ok=True)
    result = decide(out,data,features,exps,failures,subset=set())
    ids = [n for n,f in features.items() if f["status"]==q.LENGTH]
    parts = [(directory/f"{i}.json",ids[i:i+512]) for i in range(0,len(ids),512)]
    pending = [(path,group) for path,group in parts if not path.exists()]
    if pending:
        with ProcessPoolExecutor(max_workers=workers,initializer=initialize,
                                 initargs=(out,data,features,exps,failures)) as pool:
            jobs = [pool.submit(portion,path,group) for path,group in pending]
            for i,f in enumerate(as_completed(jobs),1):
                f.result()
                if i%5==0 or i==len(jobs):
                    print("Length checkpoints",i,len(jobs),flush=True)
    for path,group in parts:
        records = {int(n):v for n,v in q.scan.read(path).items()}
        if set(records)!=set(group):
            raise ValueError("Unexpected checkpoint contents")
        result.update(records)
    return result


def summarize(data, features, exps, decisions):
    counts = Counter(r["state"] for r in decisions.values())
    measure = Counter(f["status"] for f in features.values())
    ready = [e for e in exps.values() if e["seeds"]>=MINIMUM]
    singles = sum(e["allSeeds"]<2 for e in exps.values())
    return dict(groups=len(data["groups"]), total=len(decisions), images=sum(len(data["rows"][n][4]) for n in decisions),
                observations=measure,states=counts, experiments=len(exps),singles=singles,
                repeated=len(exps)-singles, existing=sum(e["old"] for e in exps.values()),
                enough=len(ready), enoughBatches=sum(len(e["ids"]) for e in ready),
                enoughExisting=sum(e["old"] for e in ready),
                assisted=sum(len(e["overrides"]) for e in exps.values()),
                active=sum(any(decisions[n]["state"]==KEEP for n in e["ids"]) for e in exps.values()),
                lengthTargets=len({r["target"] for r in decisions.values() if r["state"]==LENGTH}),
                discarded=counts[LENGTH]+counts[OLD])


def run(out,workers,partial=False):
    data,features,prior,exps,failed = recipes.run(out,workers,partial)
    if partial:
        features = {n:f for n,f in features.items() if "shape" in f or f["status"] in (q.BLOCKED,q.UNCERTAIN)}
    decisions = resume(out,data,features,exps,failed,workers)
    summary = summarize(data,features,exps,decisions)
    print(summary,flush=True)
    return data,features,prior,exps,decisions,summary


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=recipes.jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--partial",action="store_true")
    args = parser.parse_args()
    run(args.out.resolve(),args.workers,args.partial)
