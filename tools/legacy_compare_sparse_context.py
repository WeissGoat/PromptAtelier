"""Expand the direct historical controls without admitting any previously reassigned row."""
from __future__ import annotations

import argparse
from collections import Counter,defaultdict
from concurrent.futures import ProcessPoolExecutor,as_completed
from functools import lru_cache
import json
from pathlib import Path
import zlib

from tools import legacy_compare_sparse_secondary as secondary

sp,match,jobs=secondary.sp,secondary.match,secondary.jobs
VERSION=1


def eligible(row):
    # A historical direct duplicate excluded for sample count is still an
    # observation. Never use an anomaly, inferred style, or manual override.
    return row["c"] in (0,2) and "e" in row and not any(
        row.get(k) for k in ("rule","corrections","assisted","artistProof","order","note","matches"))


def inventory(out,data):
    directory=out/"sparse"/"context"
    directory.mkdir(exist_ok=True)
    token=jobs.digest([data["token"],VERSION])
    path=directory/(token+".json")
    if not path.exists():
        extra={}
        for prefix,name in (("r","archive"),("q","quality")):
            doc=sp.read(directory.parent/"base"/(name+".json"))
            for n,r in enumerate(doc["rows"]):
                rid=prefix+str(n)
                if not eligible(r) or rid in data["controls"]:
                    continue
                k=doc["experiments"][r["e"]]["id"]
                if k not in data["experiments"] or not data["experiments"][k]["ready"]:
                    continue
                g=doc["groups"][r["g"]]
                drop={s for s,_ in r.get("duplicates",[])}
                pos=[j for j,s in enumerate(g["slots"]) if s not in drop]
                if len(pos)!=len(data["experiments"][k]["plan"]):
                    raise ValueError(f"Unaligned historical control {rid}")
                urls=r["u"] if isinstance(r["u"],list) else [r["u"]+f"_{s}.png" for s in g["slots"]]
                extra[rid]=dict(k=k,s=r["s"],pos=pos,g=prefix+str(r["g"]),
                                urls=[urls[j] for j in pos],redundant=r["c"]==2)
            del doc
        if extra.keys()&data["small"].keys():
            raise ValueError("A review subject cannot be its own control")
        sp.write(path,jobs.canonical(extra))
    return dict(experiments=data["experiments"],token=token,small={},controls=sp.read(path))


def index_chunk(task):
    src,dst=task
    index=defaultdict(list)
    for i,f in sp.read_features([src]):
        sig=match.signature(f)
        changes=jobs.digest(match.edits(f["p"],f["n"]))
        index[sig,changes].append(i)
    tmp=dst.with_suffix(".tmp")
    tmp.write_bytes(zlib.compress(jobs.canonical([[key,values] for key,values in index.items()]).encode(),2))
    tmp.replace(dst)


def records(out,data,extra,workers):
    """Build one timeline per actual signed edit, including its order and independent seeds."""
    directory=out/"sparse"/"context"/extra["token"]
    target=directory/"timelines.json"
    if target.exists():
        return sp.read(target)
    directory.mkdir(exist_ok=True)
    lookup=data["controls"]|extra["controls"]
    paths=sp.index(out,data,workers)+sp.index(out,extra,workers)
    tasks=[(path,directory/path.name) for path in paths if not (directory/path.name).exists()]
    print("Operation index",len(tasks),"chunks pending",flush=True)
    if tasks:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for n,task in enumerate(as_completed([pool.submit(index_chunk,t) for t in tasks]),1):
                task.result()
                if n%200==0:
                    print("Operations",n,"/",len(tasks),flush=True)
    groups=defaultdict(list)
    for path in paths:
        for (sig,changes),ids in json.loads(zlib.decompress((directory/path.name).read_bytes())):
            key=jobs.canonical(sig)
            for i in ids:
                if i not in lookup:
                    continue
                x=lookup[i]
                time=secondary.when(x["urls"][0]) if i[0]!="s" else 0
                groups[x["k"],x["g"],key,changes].append([time,i,x["s"],x.get("redundant",False)])
    seen=[r[1] for seq in groups.values() for r in seq]
    if len(seen)!=len(lookup) or set(seen)!=lookup.keys():
        raise ValueError("Historical control index is incomplete")
    rows=[[k,g,json.loads(key),changes,sorted(seq)] for (k,g,key,changes),seq in groups.items()]
    sp.write(target,jobs.canonical(rows))
    return rows


def freeze(value):
    return tuple(map(freeze,value)) if isinstance(value,list) else value


def by_word(sig):
    """Keep every column's signed count, grouping all occurrences of one word together."""
    words=defaultdict(list)
    for j,(_,_,edits) in enumerate(sig):
        for word,delta in edits:
            words[word].append((j,delta))
    return frozenset((w,tuple(pos)) for w,pos in words.items())


class Book:
    """Track time and independent sources for each column mapping and ordered edit."""
    def __init__(self,experiments,records):
        self.plans=experiments
        self.local=defaultdict(set)
        self.exact=defaultdict(set)
        self.traces=defaultdict(dict)
        self.active=set()
        self.sequence={}
        self.deltas={}
        self.terms=defaultdict(set)
        self.repeats=defaultdict(set)
        for k,g,shape,edits,seq in records:
            sig=freeze(shape)
            e=experiments[k]
            profile=e["artist"],e["model"],len(sig)
            self.local[profile,g,tuple(t[:2] for t in sig)].add(k)
            self.exact[profile,tuple(sorted(sig))].add((k,sig))
            self.traces[k,sig,edits][g]=freeze(seq)
            self.deltas.setdefault((k,g),set()).add(sig)
            self.terms[profile,tuple(t[:2] for t in sig)].add((k,by_word(sig)))
            self.repeats[k].add((sig,edits))
            for t,i,seed,redundant in seq:
                if not redundant:
                    self.active.add(i)
                self.sequence[i]=(t,g,k,seed)

    @lru_cache(maxsize=6000)
    def similar(self,profile,sig):
        changes=by_word(sig)
        # Only an extra literal occurrence may differ. Detailed contextual
        # verification below must demonstrate that it is a repeated word.
        return {k for k,terms in self.terms.get((profile,tuple(t[:2] for t in sig)),())
                if abs(len(changes)-len(terms))<=1 and len(changes^terms)<=2
                and len({w for w,_ in changes^terms})==1}

    def choices(self,item,e,sig):
        profile=e["artist"],e["model"],len(sig)
        local=self.local.get((profile,item["g"],tuple(t[:2] for t in sig)),())
        exact=self.exact.get((profile,tuple(sorted(sig))),())
        targets={(k,order) for k,reference in exact for order in match.alignments(sig,reference)}
        targets.update((k,tuple(range(len(sig)))) for k in set(local)|self.similar(profile,sig))
        return sorted(targets)

    def proof(self,item,k,sig,edits,*,local=False,bracket=False):
        groups=self.traces.get((k,sig,edits))
        if not groups:
            return
        group=item["g"]
        same=groups.get(group,())
        t=secondary.when(item["urls"][0])
        if pair:=secondary.bracket(same,t,item["s"]):
            return pair,True
        if bracket:
            return
        ids=sorted(same,key=lambda x:(x[3],abs(x[0]-t),x[1]))
        if local and not any(seed!=item["s"] for _,_,seed,_ in same):
            return
        others=(x for g,seq in groups.items() if g!=group for x in seq if not x[3])
        seeds={item["s"]}
        proof=[]
        for seq in (ids,others):
            for _,i,seed,_ in seq:
                if seed not in seeds:
                    seeds.add(seed)
                    proof.append(i)
                    if len(proof)==2:
                        return proof,False


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,default=jobs.DEFAULT_OUT)
    p.add_argument("--workers",type=int,default=5)
    args=p.parse_args()
    out=args.out.resolve()
    data=sp.inputs(out)
    extra=inventory(out,data)
    print("Additional direct records",Counter((i[0],x["redundant"]) for i,x in extra["controls"].items()))
    print("Timelines",len(records(out,data,extra,args.workers)))
