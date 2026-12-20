"""Check the small multi-seed recipes against a frozen set of directly verified plans."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
from itertools import chain
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
import zlib

from tags_machine_core.web.services import compare_history_diff as history
from tools import legacy_compare_quality_decisions as review

q, rec, trial = review.q, review.rec, review.trial
jobs = q.jobs
VERSION = 1
DIRECT = "直接归回"
ANOMALY = "已废弃 · 偶发词差"
AMBIGUOUS = "多个主实验匹配"
DIFFERENT = "主配方不能还原"
UNPROVEN = "正常对照不足"
CHANGED = "实际操作不同"
PROFILE = "列或参数不同"


def dedup(predicted, actual, base):
    """Replay the *first* length pass of ThreeState 34285dc, with all seven tags intact."""
    raw = ",".join(rec.TOKEN(predicted))
    text = raw
    for _ in range(2):
        text = re.sub(r"([a-zA-Z]{2})_([a-zA-Z]{2})", r"\1 \2", text)
    words = rec.TOKEN(text)
    compact = list(dict.fromkeys(words))
    if len(compact) == len(words):
        return
    final = [w.replace("sound effect", "sound_effect") for w in compact]
    if final != rec.TOKEN(actual):
        return
    # Do not accept duplicates introduced by an overly broad recipe.
    before = Counter(rec.words(base))
    extra = Counter(words)-Counter(compact)
    if any(before[w.replace("_", " ")] < count+1 for w, count in extra.items()):
        return
    first = trial.streams.tokens(raw)
    second = trial.streams.tokens(",".join(compact))
    if first >= 225 > second:
        return dict(reason="长度触发去重", word=", ".join(extra), tokens=[first, second])


def correction(original, predicted, target, sample, source, j):
    """No arbitrary overrides. Verify the observed exception before using a history cell."""
    a, b = rec.words(predicted), rec.words(target)
    if a != b:
        if len(a) > len(b) and tuple(dict.fromkeys(a)) == b:
            evidence = dedup(predicted, target, original)
            if evidence:
                return evidence
        if len(a) == len(b) or len(b) > len(a)+1:
            return
    return rec.override_evidence(sample, 0, source, j, original, predicted, target)


def terms(captions):
    """The same added, removed and moved words as the archive, without absolute offsets."""
    result = []
    for texts in captions:
        for other in texts[1:]:
            moves, minus, plus = history.position_edits(texts[0], other)
            result.append(tuple(tuple(item[0] for item in group) for group in (moves, minus, plus)))
    return tuple(result)


def shape(profile, texts):
    return jobs.digest([profile, [tuple((a,b) for a,b,_,_ in trial.review.blocks(channel[0], other))
                                  for channel in texts for other in channel[1:]]])


def aligned(left, right):
    return all(trial.review.aligned(xs[0], x, ys[0], y)
               for xs,ys in zip(left,right,strict=True)
               for x,y in zip(xs[1:],ys[1:],strict=True))


def distinct(ids, rows, n):
    """Two distinct direct seeds, excluding this batch's seed."""
    proof = []
    used = {rows[n][3]}
    for i in ids:
        if rows[i][3] not in used:
            proof.append(i)
            used.add(rows[i][3])
            if len(proof)==2:
                return proof
    return []


class Inspector:
    defer_corrections = False

    def __init__(self, out, data, features, exps, decisions, db, store, *, controls=None):
        self.out, self.db, self.store = out, db, store
        self.rows, self.groups = data["rows"], data["groups"]
        self.features, self.exps = features, exps
        self.targets = defaultdict(dict)
        self.peers = defaultdict(lambda:defaultdict(list))
        self.active = defaultdict(set)
        self.small = {}
        self.plans = {}
        self.columns = {}
        for key,e in sorted(exps.items()):
            if controls is not None and key not in controls:
                continue
            if controls is None and e["seeds"] < review.MINIMUM:
                if e["allSeeds"] >= 2:
                    self.small[key] = [n for n in e["ids"] if decisions[n]["state"]==review.KEEP]
                continue
            source = e["source"]
            for n in (e["ids"] if controls is None else controls[key]):
                f = features[n]
                if (n in e["overrides"] or decisions[n].get("note") or n in e["orders"]
                        or not all(c["paired"] for c in f["checks"].values())):
                    continue
                profile = self.profile(n)
                g = self.rows[n][0]
                self.targets[profile][key] = e
                self.active[g].add(key)
                self.peers[key,profile,f["shape"]][g].append(n)
            self.plans[key] = []
            for j,v in enumerate(e["plan"]):
                if j == source:
                    continue
                column = source, j, jobs.digest([v.get("promptDiff"), v.get("negativeDiff")])
                self.columns[column] = v
                self.plans[key].append(column)
        self.short = {n:r["target"] for n,r in decisions.items()
                      if r["state"]==review.SHORT and r["target"] in self.small}
        self.texts = lru_cache(maxsize=3072)(self.read)

    def profile(self, n):
        f = self.features[n]
        return f["profile"], tuple(f["kept"]), tuple(self.groups[self.rows[n][0]]["wanted"])

    def raw(self, n):
        body, = self.db.execute("SELECT body FROM batches WHERE id=?", (n,)).fetchone()
        meta = json.loads(zlib.decompress(body))
        slots = self.groups[self.rows[n][0]]["slots"]
        return [meta[slots.index(slot)] for slot in self.features[n]["kept"]]

    def read(self, n):
        raw = self.raw(n)
        return tuple(tuple(rec.words(m["parameters"].get(k) or "") for m in raw)
                     for k in ("prompt","uc"))

    def witnesses(self, n, key, predicted, *, direct):
        """Use only original, direct, normal controls. No other small group may corroborate a decision."""
        g = self.rows[n][0]
        f = self.features[n]
        profile = self.profile(n)
        sig = shape(f["profile"], predicted)
        by_group = self.peers.get((key,profile,sig), {})
        same = by_group.get(g, [])
        def matches(ids):
            return (i for i in ids if aligned(predicted,self.texts(i)))
        local = distinct(matches(same), self.rows, n)
        if local:
            return local, "有序改动"
        if same or direct:
            others = (i for h,group in by_group.items() if h!=g for i in group)
            proof = distinct(chain(matches(same),matches(others)), self.rows, n)
            if proof and (direct or self.rows[proof[0]][0]==g):
                return proof, "有序改动"
        # Direct Studio replay can use the same moves even if adjacent spans join
        # into a single block. Reject silent no-ops of reverse deletion rules.
        if direct:
            wanted = terms(predicted)
            candidates = (i for i in self.exps[key]["ids"] if self.rows[i][0]==g
                          and self.features[i]["block"]==f["block"] and self.profile(i)==profile
                          and i in self.peers.get((key,profile,self.features[i]["shape"]),{}).get(g,()))
            proof = distinct((i for i in candidates if terms(self.texts(i))==wanted), self.rows, n)
            if proof:
                return proof, "增删和移位词"
        return [], UNPROVEN if by_group else CHANGED

    def choices(self, n):
        return self.targets[self.profile(n)]

    def correct(self, n, *args):
        return correction(*args)

    def inspect(self, n):
        f = self.features[n]
        g,_,folder,_,files = self.rows[n]
        slots = self.groups[g]["slots"]
        choices = self.choices(n)
        if not choices:
            return dict(hold=PROFILE, hits=[])
        raw = self.raw(n)
        row = [rec.image(m,self.out/"recipe_cache") for m in raw]
        urls = [(Path(folder)/files[slots.index(s)]).as_uri() for s in f["kept"]]
        sample = dict(slots=f["kept"],samples=[dict(images=urls)])
        truth = [m[0] for m in row]
        missing = {f["kept"].index(slots[i]) for i in f["missing"]}
        @lru_cache(None)
        def explain(src, j, predicted):
            return self.correct(n,truth[src]["prompt"],predicted,truth[j]["prompt"],sample,src,j)

        @lru_cache(None)
        def check(column):
            src,j,_ = column
            v = self.columns[column]
            base = truth[src]
            if rec.TOKEN(trial.small.apply(base,v,"negative")) != rec.TOKEN(truth[j]["negative"]):
                return
            predicted = trial.small.apply(base,v,"prompt")
            target = truth[j]["prompt"]
            if rec.TOKEN(predicted)==rec.TOKEN(target):
                if j not in missing:
                    return predicted, None
                return
            if j in missing:
                if not q.probe(predicted).get("paired"):
                    return
                expected = tuple(rec.TOKEN(target))
                if review.replay_length(predicted,expected)==expected:
                    return predicted,dict(reason="长度删词")
                return
            if missing:
                return
            if self.defer_corrections:
                return predicted, True
            evidence = explain(src,j,predicted)
            if evidence:
                return predicted,evidence

        hits = []
        flags = set()
        for key,e in choices.items():
            source = e["source"]
            if source in missing:
                continue
            evidence, cells = {}, {}
            prediction = [col["prompt"] for col in truth]
            for column in self.plans[key]:
                pair = check(column)
                if pair is None:
                    break
                _,j,_ = column
                prediction[j],info = pair
                if info:
                    evidence[j] = info
                    cells[e["plan"][j]["id"]] = dict(cellOverride=dict(prompt=truth[j]["prompt"]))
            else:
                if evidence and key not in self.active[g]:
                    flags.add(UNPROVEN)
                    continue
                proposed = (tuple(rec.words(x) for x in prediction), tuple(rec.words(c["negative"]) for c in truth))
                proof, kind = self.witnesses(n,key,proposed,direct=not evidence)
                if not proof:
                    flags.add(kind)
                    continue
                # On mechanical archives, avoid reopening source PNGs for candidates
                # that already lack the two independent corroborating edits.
                if self.defer_corrections and evidence:
                    evidence = {j:explain(source,j,prediction[j]) if info is True else info
                                for j,info in evidence.items()}
                    if not all(evidence.values()):
                        continue
                if rec.validate(self.store,row,e["plan"],source,cells):
                    continue
                hits.append(dict(target=key, proof=proof, check=kind, evidence=evidence))
        if hits:
            # An exact request takes precedence over one needing a history correction.
            return dict(hits=[h for h in hits if not h["evidence"]] or hits)
        return dict(hold=next((s for s in (CHANGED,UNPROVEN) if s in flags),DIFFERENT), hits=[])


def choose(records, ids):
    """As in the type review, allow only an unambiguous hit or a unique whole-group intersection."""
    common = set.intersection(*({h["target"] for h in records[n]["hits"]} for n in ids)) if ids else set()
    for n in ids:
        r = records[n]
        hits = r["hits"]
        if not hits:
            yield n, dict(hold=r["hold"])
        elif len(hits)==1:
            yield n, hits[0]
        elif len(common)==1:
            yield n, dict(next(h for h in hits if h["target"] in common), common=True)
        else:
            yield n, dict(hold=AMBIGUOUS, matches=[h["target"] for h in hits])


def checkpoints(directory,engine,ids,*,size=64,label="Small recipes"):
    directory.mkdir(parents=True,exist_ok=True)
    start = time.monotonic()
    records = {}
    for i in range(0,len(ids),size):
        part = ids[i:i+size]
        path = directory/f"{i}.json"
        if not path.exists():
            result = {n:engine.inspect(n) for n in part}
            rec.audit.write(path,jobs.canonical(result))
            if i%(size*10)==0 or i+size>=len(ids):
                print(label,i+len(part),"/",len(ids),round(time.monotonic()-start,1),flush=True)
        saved = {int(k):v for k,v in q.scan.read(path).items()}
        if set(saved)!=set(part):
            raise ValueError("Incomplete recipe checkpoint")
        records.update(saved)
    return records


def scan(out,data,features,exps,decisions):
    with closing(q.metadata(out,data)) as db, TemporaryDirectory(prefix="quality_split_") as tmp:
        engine = Inspector(out,data,features,exps,decisions,db,rec.v2.CompareV2Store(root=tmp))
        token = jobs.digest([VERSION, data["key"], review.MINIMUM, rec.VERSION, trial.QUALITY,
                             [(n,f.get("stamp")) for n,f in features.items()],
                             [(k,e["source"],e["plan"],e["ids"],sorted(e["overrides"]),e["orders"],e["seeds"])
                              for k,e in sorted(exps.items())], engine.small, engine.short])
        directory = out/"quality"/"splits"/token
        normal = [n for ids in engine.small.values() for n in ids]
        ids = sorted(normal+list(engine.short))
        records = checkpoints(directory,engine,ids)
        picked = {n:r for group in engine.small.values() for n,r in choose(records,group)}
        # Never infer the ownership of a length failure from a merged recipe.
        for n in engine.short:
            picked.update(choose(records,[n]))
        if len(picked)!=len(ids):
            raise ValueError("Inconsistent small-group coverage")
        return engine.small,engine.short,picked


def outcome(record):
    if "hold" in record:
        return record["hold"]
    return "、".join(sorted({x["reason"] for x in record["evidence"].values()})) or DIRECT


def classify(ids, picked):
    targets = Counter(picked[n]["target"] for n in ids if "target" in picked[n])
    total = sum(targets.values())
    if not total:
        return "暂留"
    if total < len(ids):
        return "部分确认"
    return "整组同一归属" if len(targets)==1 else "分属多个实验"


def comparisons(data, features, exps, decisions, checked, db, *, controls=None):
    """Illustrate unresolved groups with actual edits. This never decides a merge."""
    @lru_cache(None)
    def operations(n):
        blob, = db.execute("SELECT body FROM batches WHERE id=?", (n,)).fetchone()
        slots = data["groups"][data["rows"][n][0]]["slots"]
        raw = json.loads(zlib.decompress(blob))
        kept = features[n]["kept"]
        result = Counter()
        for field,side in (("prompt","正面"),("uc","负面")):
            texts = [rec.words(raw[slots.index(slot)]["parameters"].get(field) or "") for slot in kept]
            for slot,other in zip(kept[1:],texts[1:]):
                if texts[0]==other:
                    continue
                for op,values in zip(("移动","删除","添加"),history.position_edits(texts[0],other)):
                    result.update(f"{slot} 号{side}{op} {v[0]}" for v in values)
        return result

    def profile(n):
        return features[n]["profile"],tuple(data["groups"][data["rows"][n][0]]["wanted"])

    refs = defaultdict(dict)
    peers = controls if controls is not None else {
        k:e["ids"] for k,e in exps.items() if e["seeds"]>=review.MINIMUM}
    for k,group in peers.items():
        for n in group:
            if n not in exps[k]["overrides"] and not decisions[n].get("note"):
                refs[profile(n)].setdefault((k,features[n]["shape"]), n)
    for k,ids in checked.items():
        if controls is not None:
            n = next((i for i in ids if "target" not in decisions[i]["single"]
                      and "matches" not in decisions[i]["single"]),None)
        else:
            n = next((i for i in ids if not decisions[i]["split"].get("check")),None)
        if n is None or not refs[profile(n)]:
            continue
        a = operations(n)
        def rank(i):
            common = (a & operations(i)).total()
            return (a.total()+operations(i).total()-2*common, -common, i)
        best = min(refs[profile(n)].values(),key=rank)
        b = operations(best)
        yield k,dict(sample=n, reference=best, extra=list((a-b).elements()), absent=list((b-a).elements()))


def refine(out,data,features,prior,exps,decisions,summary):
    """Overlay decisions without modifying any training group, baseline proof or scan checkpoint."""
    small,short,picked = scan(out,data,features,exps,decisions)
    normal = {n:key for key,ids in small.items() for n in ids}
    original = {**normal,**short}
    if set(original)!=set(picked) or len(normal)+len(short)!=len(original):
        raise ValueError("Small-group coverage mismatch")
    updated = decisions.copy()
    for n,r in picked.items():
        old = decisions[n]
        origin = original[n]
        if old["target"]!=origin or old["state"]!=(review.SHORT if n in short else review.KEEP):
            raise ValueError("Would overwrite an earlier disposal")
        split = dict(original=origin,reason=outcome(r),length=n in short)
        if "hold" in r:
            if r.get("matches"):
                split["matches"] = r["matches"]
            updated[n] = dict(old,split=split)
            continue
        k,proof = r["target"],r["proof"]
        if (k==origin or exps[k]["seeds"]<review.MINIMUM or len(proof)!=2
                or len({data["rows"][a][3] for a in [n,*proof]})!=3
                or any(decisions[a].get("target")!=k or features[a]["status"]!=q.NORMAL
                       or decisions[a].get("note") or a in exps[k]["overrides"]
                       or features[a]["profile"]!=features[n]["profile"] for a in proof)
                or (r["evidence"] and data["rows"][proof[0]][0]!=data["rows"][n][0])):
            raise ValueError(f"Missing original controls for {n}")
        split.update(check=r["check"],evidence=r["evidence"],common=r.get("common",False))
        if n in short:
            if not r["evidence"] or features[n]["status"]!=q.LENGTH:
                raise ValueError("Missing independent length evidence")
            state,rule = review.LENGTH,"splitLength"
        elif r["evidence"]:
            state,rule = ANOMALY,"splitCorrection"
        else:
            state,rule = review.KEEP,"splitDirect"
        updated[n] = dict(state=state,target=k,proof=proof,rule=rule,split=split)

    # A historical proof can refer to a small-group batch that has just been
    # reassigned or retired. Keep that trail without claiming it is still valid.
    released = 0
    for n,origin in short.items():
        r = updated[n]
        if r["state"]!=review.SHORT:
            continue
        if any(updated[i]["target"]!=origin or updated[i]["state"]!=review.KEEP for i in r["proof"]):
            split = dict(r["split"],priorProof=r["proof"],priorRule=r["rule"])
            updated[n] = dict(state=review.UNRESOLVED,split=split,
                              note="原小组的参照已有归回或废弃，无法独立确认归属，继续暂留。")
            released += 1
    outcomes = Counter(classify(ids,picked) for ids in small.values())
    types = Counter(outcome(picked[n]) for n in normal)
    counts = Counter(r["state"] for r in updated.values())
    destinations = {picked[n]["target"] for n in normal if "target" in picked[n]}
    moved = sum(updated[n].get("rule")=="splitDirect" for n in normal)
    dropped = counts[ANOMALY]
    length = sum(updated[n]["state"]==review.LENGTH for n in short)
    retained = defaultdict(set)
    for n,r in updated.items():
        if r["state"]==review.KEEP:
            retained[r["target"]].add(data["rows"][n][3])
    splits = dict(groups=len(small),batches=len(normal),outcomes=outcomes,reasons=types,
                  moved=moved,dropped=dropped,remaining=len(normal)-moved-dropped,
                  targets=len(destinations),short=len(short),length=length,released=released,
                  previous=summary["discarded"],remainingGroups=sum(bool(retained[k]) for k in small),
                  remainingMulti=sum(len(retained[k])>=2 for k in small))
    totals = dict(summary,states=counts,splits=splits,active=sum(map(bool,retained.values())),
                  discarded=summary["discarded"]+dropped+length,
                  lengthTargets=len({r["target"] for r in updated.values() if r["state"]==review.LENGTH}))
    if (counts[review.KEEP]!=summary["states"][review.KEEP]-dropped or
            counts[review.SHORT]!=summary["states"][review.SHORT]-length-released or
            len(small)-splits["remainingGroups"]!=outcomes["整组同一归属"]+outcomes["分属多个实验"]):
        raise ValueError("Small-group decisions do not reconcile")
    print("Small-group decisions",splits,flush=True)
    return data,features,prior,exps,updated,totals
