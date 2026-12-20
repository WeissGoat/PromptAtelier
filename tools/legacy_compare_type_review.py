"""Review type-only groups against the curated Studio recipes, offline and by sample."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing
from functools import lru_cache, reduce
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import re
import sqlite3
import time
import zlib

from tags_machine_core.web.services.compare_history_diff import tags
from tools import legacy_compare_audit as audit
from tools import legacy_compare_cleanup as cleanup
from tools import legacy_compare_gallery as gallery
from tools import legacy_compare_recipes as rec
from tools import legacy_compare_review as review
from tools import legacy_compare_small as small
from tools import legacy_compare_streams as streams
from tools import legacy_compare_tasks as jobs


def read(path):
    return json.loads(path.read_text("utf-8"))


def selection(out):
    return [g for g in read(out/"audit_samples.json")["groups"]
            if g["after"] == audit.TYPE_ONLY and not audit.candidate(g)]


def cached_sample(db, r, directory):
    prefix = str(Path(r["path"])) + "\\"
    index = defaultdict(list)
    for path, size, modified in db.execute(
        "SELECT path,size,modified FROM samples WHERE path>=? AND path<? AND version=? AND error IS NULL",
        (prefix, prefix+"\uffff", jobs.VERSION)
    ):
        file = Path(path)
        m = jobs.IMAGE.fullmatch(file.name)
        if m and m["seed"].isdigit() and int(m["seed"]) == r["seed"]:
            index[file.parent, r["seed"], int(m["slot"])].append((m["prefix"].casefold(), file, size, modified))
    files = gallery.resolve(index, r, False)
    check = jobs.inspect_row(db, files, r["slots"], full=True)
    for key in ("content", "strict", "characters", "artists", "duplicates"):
        if check.get(key) != r.get(key):
            raise ValueError(f"Audit mismatch in {files.folder}: {key}")
    urls, provenance = gallery.retained_files(files, check)
    data = []
    for url in urls:
        raw, = db.execute("SELECT payload FROM samples WHERE path=?", (str(review.image_path(url)),)).fetchone()
        meta = json.loads(zlib.decompress(raw))
        for name in rec.pack.HEAVY:
            v = meta["parameters"].get(name)
            if isinstance(v, dict) and "sha256" in v:
                rec.pack.extract(url, name, v["sha256"], directory)
        data.append(meta)
    return dict(images=urls, raw=data, model=check["model"], edits=check["edits"],
                folder=files.folder.name, seed=r["seed"], **provenance)


def prepare(out, groups):
    stamp = rec.pack.snapshot(out)
    directory = out/"recipe_cache"
    directory.mkdir(exist_ok=True)
    cache = out/"type_review_cache"
    cache.mkdir(exist_ok=True)
    files = []
    start = time.monotonic()
    with closing(sqlite3.connect((out/"task_samples.sqlite3").as_uri()+"?mode=ro", uri=True)) as db:
        for n, g in enumerate(groups, 1):
            path = cache/(jobs.digest([1, stamp, g])+".z")
            files.append(path)
            if path.exists():
                continue
            rows = [cached_sample(db, r, directory) for r in g["rows"]]
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(zlib.compress(jobs.canonical(rows).encode(), 1))
            tmp.replace(path)
            if n%100 == 0:
                print("Prepared", n, "/", len(groups), round(time.monotonic()-start, 1), flush=True)
    if stamp != rec.pack.snapshot(out):
        raise ValueError("Scan changed during review")
    return files


def samples(path):
    return json.loads(zlib.decompress(path.read_bytes()))


def catalog(out):
    ready = read(out/"recipes_curated.json")
    data = review.read_data(out/"gallery_curated.html")
    if jobs.digest(data) != ready["gallery"]:
        raise ValueError("Candidate gallery changed")
    checks = read(out/"recipe_checks.json")
    result = {}
    for e, g in zip(data, ready["groups"], strict=True):
        k = e["id"]
        check = checks[k]
        if (k != g["id"] or len(e["samples"]) != g["count"] or check["source"] != g["source"]
                or [{key:v[key] for key in rec.KEYS if key in v} for v in check["plan"]]
                != [c["recipe"] for c in g["columns"]]):
            raise ValueError(f"Candidate and plan disagree: {k}")
        clean = cleanup.clean_indices(e, g)
        result[k] = dict(artist=e["artist"], model=e["model"], slots=e["slots"], params=small.params(e),
                         title=g["title"], count=g["count"], source=g["source"],
                         seeds=len({e["samples"][i]["seed"] for i in clean}),
                         plan=small.plans(check, out/"recipe_assets"))
    return result


def blocked(r):
    if jobs.MISSING in r["artists"] or len(r["artists"]) != 1:
        return "画风记录不全或不一致"
    if len(r["characters"]) > 1:
        return "同批角色不一致"
    if r["slots"][0] != 0:
        return "缺少 0 号图"
    return ""


def profile(r, s):
    return r["artists"][0], s["model"], tuple(jobs.logical_slots(r))


def lookup(artist, model, params):
    # Pre-screen all possible column permutations, without rounding parameters or Vibe hashes.
    return artist, model, tuple(sorted(map(jobs.canonical, params)))


def index_plans(candidates):
    index = defaultdict(list)
    for k, c in candidates.items():
        index[lookup(c["artist"], c["model"], c["params"])].append((k,c))
    return index


def existing(store, r, s, row, index):
    artist, model, slots = profile(r, s)
    params = small.params(dict(artist=artist, model=model, slots=slots, edits={"0":s["edits"]}))
    hits = []
    for k, c in index.get(lookup(artist, model, params), ()):
        order = small.replay(store, [row], params, c["params"], c["source"], c["plan"])
        if order:
            hits.append(dict(id=k, order=order))
    return hits


@lru_cache(maxsize=128)
def edges(artist):
    return rec.style_edges(artist)


def common_recipe(store, tmp, identity, batch, rows):
    """Fit only shared operations. Keep exceptional, evidenced cells separate from exact replays."""
    artist, model, slots = identity
    evidence = dict(artist=artist, model=model, slots=slots, samples=batch)
    best = None
    for source in range(len(slots)):
        plan, _ = rec.propose(rows, slots, source, tmp)
        for j, v in enumerate(plan):
            if j == source:
                continue
            pairs = [(r[source][0]["prompt"], r[j][0]["prompt"]) for r in rows]
            rule = rec.style_rule(pairs, v.get("promptDiff"), edges(artist))
            if rule:
                v["promptDiff"] = rule[0]
        failed, assisted = {}, {}
        for i, row in enumerate(rows):
            errors = rec.validate(store, row, plan, source)
            if not errors:
                continue
            entries = rec.history_cells(evidence, i, row, plan, source, errors)
            if entries and len(entries) == len(errors):
                cells = {str(e["slot"]):{"cellOverride":e["cellOverride"]} for e in entries}
                if not rec.validate(store, row, plan, source, cells):
                    assisted[i] = [e["reason"] for e in entries]
                    continue
            failed[i] = errors
        score = len(failed), len(assisted), sum(map(len, failed.values()))
        if best is None or score < best[0]:
            fit = dict(source=source, failed=failed, assisted=assisted)
            if not failed:
                for v in plan:
                    vibe = v.get("vibeOverride", {})
                    if "paths" in vibe:
                        vibe["paths"] = [Path(p).name for p in vibe["paths"]]
                fit["plan"] = plan
            best = score, fit
        if not any(score):
            break
    return best[1]


def shared_match(matches):
    sets = [{(hit["id"],tuple(hit["order"])) for hit in hits} for hits in matches]
    return sorted(set.intersection(*sets)) if sets else []


def evaluate(g, data, out, index):
    hits = [[] for _ in data]
    compatible = defaultdict(list)
    with TemporaryDirectory(prefix="type_review_") as name:
        store = rec.v2.CompareV2Store(root=name)
        rows = []
        for i, (r, s) in enumerate(zip(g["rows"], data, strict=True)):
            row = [rec.image(m, out/"recipe_cache") for m in s["raw"]]
            rows.append(row)
            if not blocked(r):
                compatible[profile(r,s)].append(i)
                hits[i] = existing(store, r, s, row, index)
        fits = []
        for key, ids in compatible.items():
            if len(ids) < 2 or shared_match([hits[i] for i in ids]):
                continue
            result = common_recipe(store, Path(name), key, [data[i] for i in ids], [rows[i] for i in ids])
            fits.append(dict(indices=ids, **result))
    return dict(hits=hits, fits=fits)


def initialize(out, candidates):
    global worker_out, worker_index
    worker_out, worker_index = out, index_plans(candidates)


def check(g, path, dest):
    result = evaluate(g, samples(path), worker_out, worker_index)
    audit.write(dest, jobs.canonical(result))


def delta(s, *, moves=True):
    # A blocking key only. Order, spelling, weight and placement are tested again by Studio.
    terms = Counter()
    for j, (changes, _) in enumerate(s["edits"], 1):
        for channel, edits in changes.items():
            for sign in ("+", "-"):
                terms.update((j, channel, sign, w) for w in edits.get(sign, []))
            if moves:
                terms.update((j, channel, "移", w) for w, _, _ in edits.get("移位", []))
    return terms


# Explanatory probes only. They must never broaden the Studio matching rules.
# ThreeState 34285dc, tags_machine.py:568 and 1017, nai_const.py:3-4
QUALITY = ["8K", "Ultra Detail", "Best Illustration", "Ultra High Resolution",
           "{{{{{Depth of Field}}}}}", "Realistic Lighting", "Realistic Shadows"]
ANCHOR = "dramatic lighting on characters"
ARTISTS = {"aomoro", "as109", "atdan", "chen bin", "hinosaki", "icecake", "kahlua",
           "kase daiki", "kedama milk", "laserflip", "menthako", "misaka 12003-gou",
           "omone hokoma agm", "qizhu", "xo (xo17800108)", "yd orange maru",
           "tianliang duohe fangdongye"}


def length_probe(tags):
    """Counterfactual only. Restore the missing block at an observed two-sided anchor."""
    if tags.count(ANCHOR) != 1 or any(x in tags for x in QUALITY):
        return
    pos = tags.index(ANCHOR)
    if not pos or tags[pos-1] != "absurdres":
        return
    text = ",".join(tags[:pos]+QUALITY+tags[pos:])
    for _ in range(2):
        text = re.sub(r"([a-zA-Z]{2})_([a-zA-Z]{2})", r"\1 \2", text)
    compact = list(dict.fromkeys(rec.TOKEN(text)))
    length = streams.tokens(",".join(compact))
    reduced = [tag for tag in compact if not any(w in tag for w in QUALITY+["blush"])]
    # The final pass in nai.py:132 restores this spelling after length handling.
    final = [w.replace("sound effect","sound_effect") for w in reduced]
    same = [w.replace("_"," ") for w in final] == [w.replace("_"," ") for w in tags]
    return dict(tokens=length, reproduced=length >= 225 and final == tags,
                spellingOnly=length >= 225 and final != tags and same)


def quality_evidence(g, data, ids):
    if data[ids[0]]["model"] != rec.LEGACY:
        return []
    evidence = []
    for j in range(len(data[ids[0]]["raw"])):
        texts = {i:rec.TOKEN(data[i]["raw"][j]["parameters"]["prompt"]) for i in ids}
        present = [i for i, tags in texts.items() if all(x in tags for x in QUALITY)]
        missing = [i for i in ids if i not in present]
        if not present or not missing:
            continue
        anchor = ["absurdres"] + QUALITY + [ANCHOR]
        paired = any(tags[p:p+len(anchor)] == anchor for tags in texts.values()
                     for p,x in enumerate(tags) if x == "absurdres")
        for i in missing:
            probe = length_probe(texts[i]) if paired else None
            evidence.append(dict(i=i, slot=jobs.kept_slots(g["rows"][i])[j], present=present[0],
                                 anchor=ANCHOR in texts[i], **(probe or {})))
    return evidence


def word_evidence(data, ids, varied):
    """Separate differences in the control prompt from changes on the variant side."""
    @lru_cache(maxsize=None)
    def counts(i, col, channel):
        p = rec.studio.resolve_actual_prompts(data[i]["raw"][col]["parameters"])
        side, _, box = channel.partition("·角色框")
        block, flat = ("v4_prompt","prompt") if side=="正面" else ("v4_negative_prompt","uc")
        caption = (p.get(block) or {}).get("caption") or {}
        if box:
            text = caption["char_captions"][int(box)-1]["char_caption"]
        else:
            text = caption.get("base_caption", p.get(flat, p.get("negative_prompt")))
        return Counter(tags(text or ""))

    result = []
    for j,ch,w in sorted({(j,ch,w) for j,ch,op,w in varied}):
        before = sorted({counts(i,0,ch)[w] for i in ids})
        after = sorted({counts(i,j,ch)[w] for i in ids})
        if len(before)==len(after)==1:
            continue
        side = ("仅底图" if len(after)==1 else "仅变体" if len(before)==1 else "两边")
        result.append(dict(slot=j,channel=ch,word=jobs.short(w,50),before=before,after=after,side=side))
    return result


def diagnosis(g, data):
    rows = g["rows"]
    ids = [i for i,r in enumerate(rows) if not blocked(r)]
    info = dict(quality=[], terms=[], shared=0, words=[])

    def note(reason, text):
        return dict(info, reason=reason, explanation=text)

    if len(ids)<2:
        return note("有效样本不足", "排除画风或角色记录异常、缺少 0 号图的批次后不足两批。")
    if len({profile(rows[i],data[i])[:2] for i in ids}) > 1:
        return note("画风或模型变化", "相同任务里实际使用了不同画风或模型，分开验证。")
    if len({tuple(jobs.logical_slots(rows[i])) for i in ids}) > 1:
        return note("去重后列数变化", "部分批次有生成条件完全相同的列，跳过后对比列不齐。")
    if len({rows[i]["content"] for i in ids}) == 1:
        return note("剔除异常记录后差异一致", "其余样本的改动内容相同，异常批次仍保留。")
    params = [[p for _,p in data[i]["edits"]] for i in ids]
    if len({jobs.digest(p) for p in params}) > 1:
        keys = sorted(set().union(*(v for row in params for v in row)))
        varied = [k for k in keys if len({jobs.digest([v.get(k) for v in row]) for row in params}) > 1]
        if "reference_image_multiple" in varied:
            return note("Vibe 素材组合变化", "各列所用素材或排列不同。"+(
                "强度变化也不同。" if "reference_strength_multiple" in varied else ""))
        return note("参数变化", "、".join(varied))
    changes = [delta(data[i], moves=False) for i in ids]
    shared = reduce(Counter.__and__, changes)
    varied = reduce(Counter.__or__, changes)-shared
    info["shared"] = sum(shared.values())
    if not varied:
        same = all(delta(data[i])==delta(data[ids[0]]) for i in ids)
        if same:
            return note("移位坐标变化", "增删词和移动的词都一样，差异指纹还包含词在序列里的位置。")
        return note("移动的词不同", "增删词相同，移动的词或次数不同。")
    info["words"] = word_evidence(data,ids,varied)
    slots = jobs.kept_slots(rows[ids[0]])
    for item in info["words"]:
        item["slot"] = slots[item["slot"]]
    info["terms"] = [f"{slots[j]} 号{ch} {op} {jobs.short(w,50)}" for j,ch,op,w in sorted(varied)[:12]]
    if all(ch.startswith("负面") for _,ch,_,_ in varied):
        return note("负面词内容变化", "负面模板或底图负面词随批次变化，需核对完整顺序。")
    info["quality"] = obs = quality_evidence(g,data,ids)
    if obs:
        total = sum(bool(o.get("reproduced")) for o in obs)
        spelling = sum(bool(o.get("spellingOnly")) for o in obs)
        return note("七个画质词时有时无", f"同一列有时保留整段，有时缺词。{len(obs)} 个缺词样本中有 {total} 个补词后达到长度阈值，按旧规则可还原该列正面词。"+(
            f"另有 {spelling} 个只差下划线与空格。" if spelling else ""))

    def unweight(counter):
        return sorted((j,ch,op,re.sub(r"[{}\[\]]","",w)) for j,ch,op,w in counter.elements())

    if all(unweight(c)==unweight(changes[0]) for c in changes):
        return note("权重括号变化", "忽略括号后增删词一致。验证时仍要求权重和顺序完全还原。")
    words = {w for _,_,_,w in varied}
    artists = {w.strip("{}[]") for w in words} & ARTISTS
    if len(artists)>=2:
        return note("画师词组合变化", "变化词涉及旧画师词表中的 "+"、".join(sorted(artists)[:6])+"。")
    if words <= cleanup.QUALITY:
        return note("质量标签增减", "增删变化只涉及 "+"、".join(sorted(words))+"。")
    if len(words)<=3:
        return note("少数词增减", "变动涉及 "+"、".join(jobs.short(w) for w in sorted(words))+"。")
    if not shared:
        return note("无共同增删词", f"有 {len(words)} 个词参与变化，各批没有共同的增删项。")
    return note("共同改动外有多处词差", f"各批有 {info['shared']} 项相同的增删，另有 {len(words)} 个不同的词参与变化。")


def check_pool(key, points, dest):
    identity = key[:3]
    batch = [samples(path)[i] for path,i in points]
    rows = [[rec.image(m, worker_out/"recipe_cache") for m in s["raw"]] for s in batch]
    with TemporaryDirectory(prefix="type_pool_") as name:
        store = rec.v2.CompareV2Store(root=name)
        result = common_recipe(store, Path(name), identity, batch, rows)
    audit.write(dest, jobs.canonical(result))


def pools(groups, files, checks, pool, stamp):
    # Only unmatched rows. Do not cherry-pick passing cases out of a failed recipe.
    blocks = defaultdict(list)
    for n, (g, path, check) in enumerate(zip(groups, files, checks, strict=True)):
        for i,(r,s,hits) in enumerate(zip(g["rows"], samples(path), check["hits"], strict=True)):
            if blocked(r) or hits:
                continue
            key = (*profile(r,s), jobs.digest([p for _,p in s["edits"]]), tuple(sorted(delta(s).items())))
            blocks[key].append((n,i))
    result = []
    for split in (False, True):
        pending = []
        for key, points in blocks.items():
            if len({groups[n]["task"] for n,i in points}) < 2:
                continue
            locations = [(files[n],i) for n,i in points]
            token = jobs.digest([stamp, "pool1", [(p.name,i) for p,i in locations]])
            dest = files[0].parent/(token+".pool")
            if not dest.exists():
                pending.append(pool.submit(check_pool, key, locations, dest))
            result.append(dict(id=token, points=points, path=dest, key=key))
        for task in as_completed(pending):
            task.result()
        blocks = {}
        for item in result:
            if "path" not in item:
                continue
            fit = read(item.pop("path"))
            key = item.pop("key")
            if not fit["failed"]:
                item.update(source=fit["source"], assisted=fit["assisted"], plan=fit["plan"])
            elif not split:
                by_content = defaultdict(list)
                for n, i in item["points"]:
                    by_content[groups[n]["rows"][i]["content"]].append((n,i))
                if len(by_content)>1:
                    for content, points in by_content.items():
                        blocks[(*key,content)] = points
        result = [item for item in result if "source" in item]
    return sorted(result, key=lambda p:-len(p["points"]))


def run(out, workers):
    groups = selection(out)
    files = prepare(out, groups)
    candidates = catalog(out)
    stamp = jobs.digest([2, rec.VERSION, candidates])[:16]
    results = [f.with_suffix("."+stamp+".json") for f in files]
    start = time.monotonic()
    with ProcessPoolExecutor(max_workers=workers, initializer=initialize, initargs=(out, candidates)) as pool:
        tasks = [pool.submit(check, g, f, dest) for g, f, dest in zip(groups, files, results, strict=True)
                 if not dest.exists()]
        for i, task in enumerate(as_completed(tasks), 1):
            task.result()
            if i%100 == 0:
                print("Validated", i, "/", len(tasks), round(time.monotonic()-start,1), flush=True)
        print("Checked", len(results), stamp, flush=True)
        checks = [read(f) for f in results]
        cross = pools(groups, files, checks, pool, stamp)
    print("Cross-task pools", len(cross), sum(len(p["points"]) for p in cross), flush=True)
    return groups, files, candidates, checks, cross


def group_state(check, rows, common):
    if common:
        return "同一旧实验" if len(common)==1 else "多个旧实验均可还原"
    for fit in check["fits"]:
        if not fit["failed"] and len(fit["indices"])==len(rows):
            return "需历史单元格修正" if fit["assisted"] else "可共用新配方"
    if any(blocked(r) for r in rows):
        return "存在缺图或异常记录"
    if all(check["hits"]):
        return "分别命中不同旧实验"
    return "部分命中旧实验" if any(check["hits"]) else "暂未找到共同配方"


def decide(r, hits, common, candidates):
    if reason := blocked(r):
        return dict(state="待核对", note=reason)
    if not hits:
        return dict(state="未命中")
    if len(hits)>1 and len(common)!=1:
        return dict(state="多个匹配")
    target = common[0][0] if len(common)==1 else hits[0]["id"]
    hit = next(h for h in hits if h["id"]==target)
    seeds = candidates[target]["seeds"]
    return dict(state="废弃" if seeds>=cleanup.MINIMUM else "旧实验样本少", target=target,
                order=hit["order"], seeds=seeds, note="全组唯一共同匹配" if len(hits)>1 else "逐批唯一匹配")


def source_key(g):
    return {k:g[k] for k in ("task","worker","slots")}


def report(out, groups, files, candidates, checks, cross):
    items, dropped = [], []
    references = {}
    for pool in cross:
        pool["tasks"] = len({groups[n]["task"] for n,i in pool["points"]})
        pool["seeds"] = len({groups[n]["rows"][i]["seed"] for n,i in pool["points"]})
        for n,i in pool["points"]:
            if (n,i) in references:
                raise ValueError("Overlapping pools")
            references[n,i] = pool["id"]
    for n,(g,path,check) in enumerate(zip(groups,files,checks,strict=True)):
        data = samples(path)
        common = shared_match(check["hits"])
        item = dict(**source_key(g), size=g["size"], types=g["rows"][0]["types"],
                    artists=sorted(set(a for r in g["rows"] for a in r["artists"])),
                    state=group_state(check,g["rows"],common), common=common, fits=check["fits"],
                    rows=[], **diagnosis(g,data))
        for i,(r,s,hits) in enumerate(zip(g["rows"],data,check["hits"],strict=True)):
            decision = decide(r,hits,common,candidates)
            point = dict(index=r["index"], seed=r["seed"], path=r["path"], content=r["content"],
                         strict=r["strict"], duplicates=r.get("duplicates",[]))
            record = dict(**point, **decision, images=s["images"], kept=jobs.kept_slots(r),
                          hits=hits, pool=references.get((n,i)), artists=r["artists"], details=r["details"])
            if record["pool"] and record["state"]!="未命中":
                raise ValueError("Conflicting sample decision")
            if decision["state"]=="废弃":
                dropped.append(dict(**source_key(g), **point, **decision, images=s["images"]))
            item["rows"].append(record)
        item["dropped"] = sum(r["state"]=="废弃" for r in item["rows"])
        items.append(item)
    if len({tuple(d["images"]) for d in dropped}) != len(dropped):
        raise ValueError("Duplicate disposal record")
    summary = dict(groups=len(groups), batches=sum(g["size"] for g in groups),
                   samples=sum(len(g["rows"]) for g in groups),
                   states=Counter(g["state"] for g in items), causes=Counter(g["reason"] for g in items),
                   rows=Counter(r["state"] for g in items for r in g["rows"]),
                   targets=len({r["target"] for r in dropped}), discarded=len(dropped),
                   fullDiscard=sum(g["dropped"]==g["size"] for g in items),
                   cross=len(cross), crossRows=len(references))
    scope = dict(scan=rec.pack.snapshot(out), audit=jobs.digest(groups), candidates=jobs.digest(candidates),
                 minimum=cleanup.MINIMUM)
    refs = {k:{p:c[p] for p in ("artist","title","count","seeds","slots","source")} for k,c in candidates.items()}
    return (dict(scope=scope, summary=summary, candidates=refs, groups=items, cross=cross),
            dict(scope=scope, rows=dropped))


def render(out, data, coverage=None):
    template = Path(__file__).with_suffix(".html").read_text("utf-8")
    if coverage is None and (out/"quality"/"coverage.json").exists():
        coverage = read(out/"quality"/"coverage.json")
    if coverage and coverage["audit"]==data["scope"]["audit"]:
        data = dict(data,coverage=coverage)
    archive=out/"remaining"/"coverage.json"
    if archive.exists():
        complete=read(archive)
        if complete["audit"]==data["scope"]["audit"]:
            data=dict(data,archive=complete)
    return template.replace("__DATA__",jobs.canonical(data).replace("<","\\u003c"))


def publish(out, data, ledger):
    content = jobs.canonical(data)
    page = render(out,data)
    audit.write(out/"type_review.json",content)
    audit.write(out/"type_discarded.json",jobs.canonical(ledger))
    audit.write(out/"type_review.html",page)
    print(data["summary"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers", type=int, default=5)
    args = parser.parse_args()
    out = args.out.resolve()
    with closing(sqlite3.connect(out/"scan.lock", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        publish(out, *report(out, *run(out, args.workers)))
