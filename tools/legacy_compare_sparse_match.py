"""Probe every sparse batch against the frozen main experiments, never against another sparse row."""
from __future__ import annotations

import argparse
from collections import Counter,defaultdict
from concurrent.futures import ProcessPoolExecutor,as_completed
from functools import lru_cache
from pathlib import Path
import re
import time
import zlib

from tools import legacy_compare_sparse as sp

rec,trial,jobs,splits=sp.rec,sp.trial,sp.jobs,sp.splits
VERSION=2
MINIMUM=trial.cleanup.MINIMUM
DIRECT="主配方直接通过"
SAME="增删量相同，位置或写法待核"
NEAR="少量词差，未能还原"
CHANGE="对比内容不同"
PARAM="参数或素材变化不同"
SLOTS="同画风缺少对应实验列"
NEG="负面词变化不同"
ARTIST="画师词组合不同"
NO_PROOF="直接对照不足"
AMBIGUOUS="多个主实验均可解释"
DISCARD="标记废弃"
SHARED="多个主实验已覆盖"
MOVE="归回保留"
HOLD="保留原组"


@lru_cache(2000)
def tokens(text):
    return tuple(rec.TOKEN(text))


@lru_cache(2000)
def words(text):
    return rec.words(text)


def centered(texts):
    """Per-column counts minus the column mean. Preserve case, signs, multiplicity and weights."""
    if len(set(texts))==1:
        return ((),)*len(texts)
    counts=[Counter(words(text)) for text in texts]
    total=Counter()
    for c in counts:
        total.update(c)
    m=len(texts)
    return tuple(tuple(sorted((word,delta) for word,v in total.items() if (delta:=c[word]*m-v)))
                 for c in counts)


def signature(f):
    return tuple(zip(map(jobs.canonical,f["params"]),centered(f["n"]),centered(f["p"]),strict=True))


def changes(sig):
    first=dict(sig[0][2])
    items=set()
    for j,(_,_,seq) in enumerate(sig[1:],1):
        b=dict(seq)
        for tag in first.keys()|b.keys():
            d=(b.get(tag,0)-first.get(tag,0))//len(sig)
            if d:
                items.add((j,tag,d))
    return frozenset(items)


def alignments(left,right):
    if left==right:
        yield tuple(range(len(left)))
    if sorted(left)!=sorted(right):
        return
    options=[[j for j,x in enumerate(left) if x==v] for v in right]
    for order in trial.small.mappings(options):
        if left!=right or order!=list(range(len(left))):
            yield tuple(order)


def edits(p,n):
    return tuple(tuple((x,y) for x,y,_,_ in trial.review.blocks(words(seq[0]),words(t)))
                 for seq in (p,n) for t in seq[1:])


def movement(p,n):
    return splits.terms([tuple(map(words,seq)) for seq in (p,n)])


def unique(ids,seed,controls):
    seen={seed}
    proof=[]
    for rid in ids:
        s=controls[rid]["s"]
        if s not in seen:
            seen.add(s)
            proof.append(rid)
            if len(proof)==2:
                return proof
    return []


def repair(predicted,target):
    """Replay the two historical length passes, requiring the literal resulting token sequence."""
    a,b=tokens(predicted),tokens(target)
    if a==b or len(b)>len(a):
        return
    raw=",".join(a)
    converted=raw
    for _ in range(2):
        converted=re.sub(r"([a-zA-Z]{2})_([a-zA-Z]{2})",r"\1 \2",converted)
    candidates=[]
    compact=list(dict.fromkeys(tokens(converted)))
    older=[w.replace("sound effect","sound_effect") for w in compact]
    if tuple(older)==b:
        candidates.append(("旧版去重",",".join(compact),225,False))
    removed=[w for w in older if not any(t in w for t in trial.QUALITY+["blush"])]
    if tuple(removed)==b and len(removed)<len(older):
        candidates.append(("旧版长度删词",",".join(compact),225,True))
    condensed=trial.streams.compact(raw)
    if tokens(trial.streams.cleanup(condensed))==b:
        candidates.append(("去重及权重整理",condensed,240,False))
    for mask in (trial.streams.MASK,["Realistic Lighting","Realistic Shadows","volumetric lighting",
                                      "highres","8k","clothed female nude male","blush"]):
        joined=",".join(t for t in tokens(condensed) if not any(w in t for w in mask))
        if joined!=condensed and tokens(trial.streams.cleanup(joined))==b:
            candidates.append(("长度删词",condensed,240,True))
    if candidates:
        size=trial.streams.tokens(raw)
        if size>=225:
            for name,text,threshold,trimmed in candidates:
                after=trial.streams.tokens(text)
                if (after>=threshold)==trimmed:
                    return dict(reason=name,tokens=[size,after],limit=threshold)


def core(word):
    value=word.lower()
    while len(value)>2 and value[0]+value[-1] in ("{}","[]"):
        value=value[1:-1]
    return "" if any(c in value for c in "{}[]:") else value


def node_difference(base,predicted,actual):
    """Only a single extra, suppressed or relocated *whole* action tag can qualify."""
    a,b=words(predicted),words(actual)
    if abs(len(a)-len(b))>1 or a==b:
        return
    src=words(base)
    after=Counter(a)
    before=Counter(src)
    if len(a)==len(b):
        if after!=Counter(b):
            return
        candidates=[w for w in after if after[w]==b.count(w)==1 and a.index(w)!=b.index(w)
                    and tuple(t for t in a if t!=w)==tuple(t for t in b if t!=w)]
        if len(candidates)!=1 or not before[candidates[0]]:
            return
        tag=candidates[0]
        if not core(tag) or not any(count>before[w] and core(w)==core(tag) for w,count in after.items()):
            return
        return "动作词移位",tag,b.index(tag),b
    larger,other=(a,b) if len(a)>len(b) else (b,a)
    at=next((i for i,w in enumerate(other) if larger[i]!=w),len(other))
    if larger[:at]+larger[at+1:]!=other:
        return
    tag=larger[at]
    stem=core(tag)
    if not stem:
        return
    if len(a)>len(b):
        # The variant adds another spelling/weight of this action word.
        if not before[tag] or not any(core(w)==stem and after[w]>before[w] for w in b):
            return
        return "动作词与新增词重复",tag,at,larger
    # A word previously suppressed by the style prefix appears again inside the action.
    if not any(core(w)==stem and before[w]>after[w] for w in src):
        return
    return "动作词重新出现",tag,at,larger


def node_proof(candidate,tags):
    reason,tag,at,larger=candidate
    tag=tag.lower()
    if tags.count(tag)!=1:
        return
    # At least two adjacent action words must corroborate the location, keeping
    # the original weight and case of the observed edit in the audit record.
    for start in range(max(0,at-2),min(at+1,len(larger)-2)):
        context=tuple(w.lower() for w in larger[start:start+3])
        j=tags.index(tag)-(at-start)
        if j>=0 and tags[j:j+3]==context:
            return dict(reason=reason,word=larger[at],context=context,position=at+1)


def correction(item,order,src,j,predicted,actual,base,legacy):
    if words(predicted)==words(actual):
        return dict(reason="下划线与空格")
    if legacy:
        outcome=repair(predicted,actual)
        if outcome:
            return outcome
    sample=dict(slots=list(range(len(order))),samples=[dict(images=[item["urls"][i] for i in order])])
    candidate=node_difference(base,predicted,actual)
    if candidate:
        name,tags=trial.review.action_tags(sample,0,j,trial.review.ACTION_ROOT,source=src)
        if tags and (proof:=node_proof(candidate,tags)):
            return dict(proof,action=name)
    if len(words(actual))==len(words(predicted)) or len(words(actual))>len(words(predicted))+1:
        return
    return rec.override_evidence(sample,0,src,j,base,predicted,actual)


def decision(hits,reason,near=None):
    direct=[h for h in hits if not h["evidence"]]
    best=direct or hits
    if len(best)>1:
        if (all(h["seeds"]>=MINIMUM for h in best) and
                len({h["request"] for h in best})==1):
            return dict(state=DISCARD,reason=SHARED,matches=[h["target"] for h in best],alternatives=best)
        return dict(state=HOLD,reason=AMBIGUOUS,matches=[h["target"] for h in best],near=near)
    if not best:
        return dict(state=HOLD,reason=reason,near=near)
    pick=best[0]
    if direct:
        return dict(state=MOVE,reason=DIRECT,**pick)
    if pick["seeds"]<MINIMUM:
        return dict(state=HOLD,reason="异常可解释，主实验正常样本不足",**pick)
    return dict(state=DISCARD,reason="、".join(sorted({v["reason"] for v in pick["evidence"].values()})),**pick)


class Inspector:
    def __init__(self,out,data,features):
        self.controls=data["controls"]
        self.rows=features
        self.plans={k:dict(v,plan=trial.small.plans(v,out/"recipe_assets")) for k,v in data["experiments"].items() if v["ready"]}
        self.profiles=set()
        self.parameters=set()
        self.negatives=set()
        self.peers=defaultdict(lambda:defaultdict(list))
        self.same=defaultdict(set)
        self.local=defaultdict(set)
        self.choices=defaultdict(set)
        self.operations={}
        self.forms={}
        for rid,item in self.controls.items():
            k=item["k"]
            e=self.plans[k]
            row=features[rid]
            sig=signature(row)
            profile=e["artist"],e["model"],len(sig)
            self.profiles.add(profile)
            self.parameters.add((profile,tuple(sorted(x[0] for x in sig))))
            self.negatives.add((profile,tuple(sorted(x[:2] for x in sig))))
            self.peers[k,sig][item["g"]].append(rid)
            self.same[profile,tuple(sorted(sig))].add((k,sig))
            self.local[profile,item["g"],tuple(x[:2] for x in sig)].add((k,sig))
            self.choices[profile,tuple(x[:2] for x in sig)].add((k,sig))
            self.operations[k,sig]=changes(sig)
        self.describe=lru_cache(maxsize=5000)(self._describe)

    def _describe(self,rid,method):
        row=self.rows[rid]
        return method(row["p"],row["n"])

    def proof(self,k,sig,item,p,n,assisted):
        peers=self.peers.get((k,sig))
        if not peers or assisted and item["g"] not in peers:
            return
        local=peers.get(item["g"],[])
        others=[r for g,rows in peers.items() if g!=item["g"] for r in rows]
        for method in (edits,movement):
            wanted=method(p,n)
            def aligned(rid):
                return self.describe(rid,method)==wanted
            same=[r for r in local if aligned(r)]
            if assisted and not same:
                continue
            proof=unique(same,item["s"],self.controls)
            if not proof:
                proof=unique(same+[r for r in others if aligned(r)],item["s"],self.controls)
            if proof and (not assisted or proof[0] in same):
                return proof

    def inspect(self,rid,item,e,f):
        sig=signature(f)
        profile=e["artist"],e["model"],len(sig)
        if profile not in self.profiles:
            return decision([],SLOTS)
        if (profile,tuple(sorted(x[0] for x in sig))) not in self.parameters:
            return decision([],PARAM)
        if (profile,tuple(sorted(x[:2] for x in sig))) not in self.negatives:
            return decision([],NEG)
        identity=tuple(range(len(sig)))
        exact=self.same.get((profile,tuple(sorted(sig))),set())
        key=tuple(x[:2] for x in sig)
        local=self.local.get((profile,item["g"],key),set())
        targets={(k,o) for k,op in exact for o in alignments(sig,op)}
        targets.update((k,identity) for k,_ in local)
        seen=set()
        hits=[]
        truth=None
        no_proof=False
        @lru_cache(None)
        def predict(src,rule,field):
            return rec.v2.apply_tag_diff(f[field][src],self.forms[rule])
        @lru_cache(None)
        def applied(src,k,j,field):
            name="promptDiff" if field=="p" else "negativeDiff"
            rule=self.plans[k]["plan"][j].get(name)
            if not rule:
                return f[field][src]
            signature=jobs.canonical(rule)
            self.forms[signature]=rule
            return predict(src,signature,field)
        for k,order in sorted(targets):
            if k in seen:
                continue
            main=self.plans[k]
            src=main["source"]
            origin=order[src]
            p=[applied(origin,k,j,"p") for j in identity]
            n=[f["n"][z] for z in order]
            if any(tokens(applied(origin,k,j,"n"))!=tokens(n[j]) for j in identity):
                continue
            incorrect=[j for j,z in enumerate(order) if tokens(p[j])!=tokens(f["p"][z])]
            if incorrect and order!=identity:
                continue
            if any(v.get("promptDiff") and tokens(p[j])==tokens(p[src]) or
                   v.get("negativeDiff") and tokens(n[j])==tokens(n[src]) for j,v in enumerate(main["plan"])):
                continue
            op=signature(dict(params=[f["params"][z] for z in order],p=p,n=n)) if incorrect else tuple(sig[z] for z in order)
            proof=self.proof(k,op,item,p,n,bool(incorrect))
            if not proof:
                no_proof|=not incorrect
                continue
            evidence={}
            cells={}
            for j in incorrect:
                actual=f["p"][order[j]]
                info=correction(item,order,src,j,p[j],actual,p[src],main["model"]==rec.LEGACY)
                if not info:
                    break
                evidence[j]=info
                cells[main["plan"][j]["id"]]=dict(cellOverride=dict(prompt=actual))
            if len(evidence)!=len(incorrect):
                continue
            if truth is None:
                truth=sp.load(rid,item)
            if rec.validate(sp.store,[truth[z] for z in order],main["plan"],src,cells):
                continue
            request=jobs.digest([[(tokens(p[j]),tokens(n[j])) for j in map(order.index,identity)],
                                 sorted(order[j] for j in evidence)])
            hits.append(dict(target=k,proof=proof,order=order,evidence=evidence,seeds=main["seeds"],request=request))
            seen.add(k)
        if hits:
            return decision(hits,AMBIGUOUS)
        if not local and not exact and not self.choices.get((profile,key)):
            return decision([],CHANGE)
        op=changes(sig)
        options=local or self.choices.get((profile,key),set())
        closest=None
        if options:
            k,ref=min(options,key=lambda x:(len(self.operations[x]^op),x[0],x[1]))
            pattern=self.operations[k,ref]
            extra,missing=sorted(op-pattern),sorted(pattern-op)
            closest=dict(k=k,local=bool(local),extra=extra[:8],missing=missing[:8],distance=len(extra)+len(missing))
        if no_proof:
            reason=NO_PROOF
        elif exact or closest and not closest["distance"]:
            reason=SAME
        elif closest and any(w.strip("{}[]").lower() in trial.ARTISTS for _,w,_ in op^pattern):
            reason=ARTIST
        elif closest and closest["distance"]<=3:
            reason=NEAR
        else:
            reason=CHANGE
        return decision([],reason,closest)


def open_worker(out,data,control_features):
    global engine
    sp.start(out)
    engine=Inspector(out,data,control_features)


def probe(job):
    path,items=job
    result={rid:engine.inspect(rid,item,e,f) for rid,item,e,f in items}
    sp.write(path,jobs.canonical(result))
    return Counter(r["state"] for r in result.values())


def run(out,workers):
    data=sp.inputs(out)
    paths=sp.index(out,data,workers)
    features=dict(sp.read_features(paths))
    if set(features)!=(data["controls"].keys()|data["small"].keys()):
        raise ValueError("Feature index incomplete")
    controls={rid:features[rid] for rid in data["controls"]}
    token=jobs.digest([VERSION,data["token"],rec.VERSION,splits.VERSION,MINIMUM])
    directory=out/"sparse"/"probes"/token
    directory.mkdir(parents=True,exist_ok=True)
    tasks=[]
    files=[]
    source=list(data["small"].items())
    for i in range(0,len(source),64):
        group=source[i:i+64]
        path=directory/(jobs.digest(group)+".json")
        files.append(path)
        if not path.exists():
            tasks.append((path,[(rid,item,data["experiments"][item["k"]],features[rid]) for rid,item in group]))
    print("Probing",len(source),"batches",len(controls),"controls",len(tasks),"chunks",flush=True)
    if tasks:
        start=time.monotonic()
        summary=Counter()
        with ProcessPoolExecutor(max_workers=workers,initializer=open_worker,
                                 initargs=(out,dict(experiments=data["experiments"],controls=data["controls"]),controls)) as pool:
            for i,f in enumerate(as_completed([pool.submit(probe,x) for x in tasks]),1):
                summary.update(f.result())
                if i%30==0 or i==len(tasks):
                    print(i,"/",len(tasks),summary,round(time.monotonic()-start,1),flush=True)
    result={k:r for path in files for k,r in sp.read(path).items()}
    if result.keys()!=data["small"].keys():
        raise ValueError("Missing decisions")
    print(Counter(r["reason"] for r in result.values()).most_common(15),flush=True)
    sp.write(out/"sparse"/"matches.json",jobs.canonical(dict(token=token,rows=result)))
    return data,result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers",type=int,default=4)
    args=parser.parse_args()
    run(args.out.resolve(),args.workers)
