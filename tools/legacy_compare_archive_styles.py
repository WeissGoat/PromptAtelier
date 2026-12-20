"""Recover a missing style label only with two independent local controls and exact replay."""
from collections import Counter,defaultdict
from concurrent.futures import ProcessPoolExecutor,as_completed
from pathlib import Path

from tools import legacy_compare_remaining_review as review

fit,rem,rec,trial,jobs=review.fit,review.rem,review.rec,review.trial,review.jobs
VERSION=1


def infer(meta,artist):
    """Fill one omitted label in memory. Never change or overwrite an existing label."""
    labels=[m["png_text"].get("artist_path") or m["png_text"].get("artist") or "" for m in meta]
    if labels.count("")!=1 or set(labels)!={"",artist}:
        return
    index=labels.index("")
    copy=list(meta)
    m=meta[index]
    copy[index]=dict(m,png_text=dict(m["png_text"],artist=artist))
    return index,copy


def signature(f):
    return f["block"],f["shape"],tuple(f["kept"])


def try_group(job):
    path,artist,slots,entries,proofs,plans=job
    result={}
    for n,entry in entries:
        raw=rem.raw(n)
        fixed=infer(raw,artist)
        if not fixed:
            continue
        index,meta=fixed
        _,_,folder,seed,files=entry
        row=jobs.Row(Path(folder),seed,tuple(Path(folder)/name for name in files))
        r=jobs.inspect_row(None,row,slots,full=True,metadata=meta)
        if rem.q.full.exclusion(r) or r["artists"]!=[artist]:
            continue
        kept=jobs.kept_slots(r)
        positions=[slots.index(x) for x in kept]
        # Only the analysis above sees the proposed label. Validate original payloads.
        values=[rec.image(raw[i],rem.cache) for i in positions]
        profile=jobs.digest(rem.q.key_parts(r))
        f=dict(profile=profile,artist=artist,model=r["model"],kept=kept,logical=jobs.logical_slots(r),
               positions=positions,duplicates=r.get("duplicates",[]),types=r["types"],
               block=rem.q.fingerprint(r),shape=jobs.digest([profile,rem.match.edits(values)]))
        matches=[]
        for k,controls in proofs.get(signature(f),{}).items():
            proof=[i for s,i in controls.items() if s!=seed][:2]
            if len(proof)!=2:
                continue
            src,plan=plans[k]
            if rec.validate(rem.store,values,plan,src):
                continue
            matches.append(dict(target=k,proof=proof,slot=slots[index],feature=f))
        if len(matches)==1:
            result[n]=matches[0]
    rem.audit.write(path,jobs.canonical(result))


def recover(out,data,features,catalog,exps,decisions,stats,workers):
    groups=defaultdict(list)
    artists=defaultdict(set)
    samples=defaultdict(list)
    for n,f in features.items():
        g=data["rows"][n][0]
        if f.get("error")=="画风未记录":
            groups[g].append(n)
        if "artist" not in f:
            continue
        artists[g].add(f["artist"])
        r=decisions[n]
        k=r.get("target")
        if (r["state"] in (fit.KEEP,fit.OLD) and not r.get("note") and not r.get("rule")
                and n not in exps[k]["orders"] and n not in exps[k]["overrides"]):
            samples[g].append(n)
    directory=out/rem.source.BUCKET/"styles"
    directory.mkdir(exist_ok=True)
    paths=[]
    pending=[]
    for g,ids in groups.items():
        if len(artists[g])!=1 or len(samples[g])<2:
            continue
        artist=next(iter(artists[g]))
        proofs={}
        plans={}
        for n in samples[g]:
            k=decisions[n]["target"]
            if k not in plans:
                plans[k]=exps[k]["source"],trial.small.plans(exps[k],out/"recipe_assets")
            proofs.setdefault(signature(features[n]),{}).setdefault(k,{}).setdefault(data["rows"][n][3],n)
        token=jobs.digest([VERSION,rec.VERSION,data["token"],g,artist,plans,
                           [(n,features[n]["stamp"],decisions[n].get("target")) for n in ids+samples[g]]])
        path=directory/(token+".json")
        paths.append(path)
        if not path.exists():
            pending.append((path,artist,data["groups"][g]["slots"],[(n,data["rows"][n]) for n in ids],proofs,plans))
    if pending:
        print("Checking missing styles",len(pending),"groups",flush=True)
        with ProcessPoolExecutor(max_workers=workers,initializer=rem.open_worker,initargs=(out,{})) as pool:
            for task in as_completed([pool.submit(try_group,job) for job in pending]):
                task.result()
    counts=Counter()
    for path in paths:
        for raw,saved in rem.scan.read(path).items():
            n=int(raw)
            k=saved["target"]
            g=data["rows"][n][0]
            proof=saved["proof"]
            if (n not in groups[g] or len(proof)!=2 or any(i not in samples[g] or decisions[i]["target"]!=k for i in proof)
                    or len({data["rows"][i][3] for i in [n,*proof]})!=3):
                raise ValueError(f"Invalid historical style proof {n}")
            features[n].pop("error")
            features[n].update(saved["feature"])
            r=dict(state=fit.KEEP,target=k,rule="artistProof",artistProof=dict(slot=saved["slot"],
                   artist=features[n]["artist"],proof=proof),note="缺失画风按同批其余列与同任务两批直接对照核实")
            if k in catalog and catalog[k]["stage"]=="stable" and catalog[k]["seeds"]>=review.MINIMUM:
                r.update(state=fit.OLD,seeds=catalog[k]["seeds"])
            decisions[n]=r
            counts[r["state"]]+=1
    stats["styles"]=dict(total=sum(map(len,groups.values())),confirmed=sum(counts.values()),states=counts)
    stats["states"]=Counter(r["state"] for r in decisions.values())
    print("Style evidence",stats["styles"],flush=True)
