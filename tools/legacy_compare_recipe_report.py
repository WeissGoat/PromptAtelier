"""Human-readable descriptions for every historical column and the dry-run results."""
from collections import Counter
from itertools import combinations
import base64
from hashlib import sha256
import json
from pathlib import Path

from tools import legacy_compare_analysis as analysis
from tools import legacy_compare_recipes as recipes
from tools import legacy_compare_audit as audit
from tools import legacy_compare_tasks as jobs
from tools import legacy_compare_pack as pack
from tools import legacy_compare_vibes as vibes
from tools import legacy_compare_review as review

FIELDS = dict(scale="CFG", cfg_rescale="CFG Rescale", skip_cfg_above_sigma="Skip CFG",
              steps="步数", sm_dyn="动态 SMEA", sm="SMEA", noise_schedule="噪声调度", sampler="采样器")
STATES = ["配方通过", "已跳过"]


def value(x):
    if x is None or x is False:
        return "关闭"
    if x is True:
        return "开启"
    return f"{x:g}" if isinstance(x, float) else str(x)


def vibe_labels(left, right, strengths):
    a, b = strengths
    pairs = []
    used = set()
    for i, item in enumerate(left):
        if i < len(right) and right[i] == item:
            pairs.append((i,i))
            used.add(i)
    for i, item in enumerate(left):
        if any(src == i for src,_ in pairs):
            continue
        j = next((k for k,x in enumerate(right) if x == item and k not in used), None)
        if j is not None:
            pairs.append((i,j))
            used.add(j)
    removed = [i for i in range(len(left)) if i not in {p[0] for p in pairs}]
    added = [j for j in range(len(right)) if j not in used]
    output = []
    if len(removed) == len(added):
        for i,j in zip(removed,added):
            target = "" if i == j else f" → {j+1}"
            output.append((f"替换 Vibe {i+1}{target}", f"#{left[i][:6]} → #{right[j][:6]}"))
            pairs.append((i,j))
    else:
        for i in removed:
            output.append((f"移除 Vibe {i+1}", "#"+left[i][:6]))
        for j in added:
            output.append((f"新增 Vibe {j+1}", f"#{right[j][:6]}　强度 {value(b[j])}"))
    for i,j in pairs:
        if i != j and left[i] == right[j]:
            output.append((f"Vibe {i+1} 移至 {j+1}", "#"+left[i][:6]))
        if a[i] != b[j]:
            output.append((f"Vibe {j+1} 强度", f"{value(a[i])} → {value(b[j])}"))
    return output


def prompt_label(name, a, b):
    left,right = map(lambda x: tuple(recipes.TOKEN(x)), (a,b))
    if left == right:
        return None
    kind = analysis.action(left,right)
    ops = review.blocks(left,right)
    if kind == "替换或多项":
        kind = "替换" if all(x and y for x,y,_,_ in ops) else "组合编辑"
    if name == "负面" and sum(len(x)+len(y) for x,y,_,_ in ops) >= 12:
        kind = "模板调整"
    parts = []
    for old,new,i,tail in ops:
        before,after = ", ".join(old),", ".join(new)
        if old and new:
            parts.append(before+" → "+after)
        elif old:
            parts.append("− "+before)
        else:
            where = "末尾" if not tail else "开头" if not i else f"第 {i} 词后"
            parts.append("＋ "+after+"（"+where+"）")
    return name+kind, " · ".join(parts)


def describe(e, row):
    ids = [[vibes.encoding_id(x) for x in r[1].get(vibes.MATERIAL) or []] for r in row]
    power = [r[1].get("reference_strength_multiple") or [] for r in row]
    descriptions, topics = [], []
    for j, (target, (_, params)) in enumerate(zip(row[1:], e["edits"][e["samples"][0]["diff"]]),1):
        parts = [(label, f"{value(params[key][0])} → {value(params[key][1])}")
                 for key,label in FIELDS.items() if key in params]
        if "Vibe" in e["types"]:
            parts.extend(vibe_labels(ids[0],ids[j],(power[0],power[j])))
        for name, attr in (("正面","prompt"),("负面","negative")):
            part = prompt_label(name,row[0][0][attr],target[0][attr])
            if part:
                parts.append(part)
        for key in params.keys() - FIELDS.keys() - recipes.VIBE:
            if any(x not in (None, [], "〈未记录〉") for x in params[key]):
                parts.append((key, jobs.short(params[key],100)))
        descriptions.append(parts)
        topics.extend(label for label,_ in parts if label not in topics)
    heading = " · ".join(dict.fromkeys(topics))
    if e["types"] == ["参数"]:
        heading = " / ".join(" + ".join(f"{label} {text.split(' → ')[-1]}" for label,text in parts)
                             for parts in descriptions)
    elif len(topics)==1:
        details = [jobs.short(parts[0][1],42) for parts in descriptions if parts]
        heading += "　" + " / ".join(dict.fromkeys(details))
    elif "Vibe" not in e["types"]:
        examples = [text for parts in descriptions for label,text in parts if label.startswith("正面")]
        if examples:
            heading += "　" + jobs.short(examples[0],48)
    return heading, descriptions


def relationships(e, path):
    # Relative to slot zero two insertions can look identical despite a different order.
    edits = next(iter(e["edits"].values()))
    params = [{}] + [p for _,p in edits]
    pairs = [(i,j) for i,j in combinations(range(len(params)),2) if params[i]==params[j]]
    if not pairs:
        return []
    counts = Counter()
    for raw in pack.read_pack(path):
        seq = []
        for meta in raw:
            p = recipes.studio.resolve_actual_prompts(meta["parameters"])
            fields = []
            for key,flat in (("v4_prompt","prompt"), ("v4_negative_prompt","uc")):
                cap = (p.get(key) or {}).get("caption") or {}
                fields.append(tuple(recipes.TOKEN(cap.get("base_caption",p.get(flat)))))
                fields.extend(tuple(recipes.TOKEN(c.get("char_caption"))) for c in cap.get("char_captions") or [])
            seq.append(fields)
        for i,j in pairs:
            if seq[i] == seq[j]:
                counts[i,j,"词序相同"] += 1
            elif len(seq[i])==len(seq[j]) and all(sorted(a)==sorted(b) for a,b in zip(seq[i],seq[j])):
                markers = all(analysis.unweighted(a)==analysis.unweighted(b) for a,b in zip(seq[i],seq[j]))
                counts[i,j,"权重边界变化" if markers else "同词异序"] += 1
    return [f"{e['slots'][i]} 和 {e['slots'][j]} 号参数差异一致，{kind}（{n:,} 批）"
            for (i,j,kind),n in counts.items()]


def insertion_notes(pairs, slot):
    """Explain failed pure insertions without treating reordered words as equal."""
    orders = Counter()
    left, right = set(), set()
    for source, target in pairs:
        a, b = recipes.words(source), recipes.words(target)
        width = len(b) - len(a)
        at = next((i for i,(x,y) in enumerate(zip(a,b)) if x != y), len(a))
        if width <= 0 or a[at:] != b[at+width:]:
            return []
        orders[b[at:at+width]] += 1
        left.add(a[at-1] if at else "开头")
        right.add(a[at] if at < len(a) else "末尾")
    notes = []
    if len(left) > 1 and len(right) > 1:
        notes.append(f"{slot} 号插入点前有 {len(left)} 种词，后有 {len(right)} 种词，没有所有批次共用的相邻词。")
    if len(orders) == 2:
        (main, n), (other, m) = orders.most_common()
        if Counter(main) == Counter(other):
            notes.append(f"{slot} 号新增词相同，顺序不同。{n} 批为「{', '.join(main)}」，"
                         f"另 {m} 批为「{', '.join(other)}」。")
    return notes


def summarize(e, result, directory, stamp):
    path = directory / (pack.token(e,stamp)+".pack")
    raw = next(pack.read_pack(path))
    row = [recipes.image(meta,directory) for meta in raw]
    title, descriptions = describe(e,row)
    notes = relationships(e,path)
    skipped = sum(len(s.get("duplicates", [])) for s in e["samples"])
    if skipped:
        notes.append(f"分组前已跳过 {skipped:,} 张同批生成条件重复的图。历史预览保留原图号和重复关系。")
    if any("同词异序" in note for note in notes):
        title = "含词序对比 · " + title
    legacy = e["model"] == recipes.LEGACY
    passed = result["total"]-len(result["failed"])
    state = STATES[1] if result["failed"] else STATES[0]
    columns = []
    controls = []
    fields = {k for _,p in e["edits"][e["samples"][0]["diff"]] for k in p}
    for key,label in FIELDS.items():
        if key in fields:
            controls.append([label,value(row[0][1].get(key))])
    if "Vibe" in e["types"]:
        p = row[0][1]
        for i,enc in enumerate(p.get("reference_image_multiple") or []):
            controls.append([f"Vibe {i+1}",f"#{vibes.encoding_id(enc)[:6]}　强度 {value(p['reference_strength_multiple'][i])}"])
        if not p.get("reference_image_multiple"):
            controls.append(["Vibe","无"])
    for j, slot in enumerate(e["slots"]):
        var = result["plan"][j]
        errors = [dict(message=message, count=count, sample=result["examples"][f"{j}:{message}"])
                  for message,count in result["counts"][j].items()]
        columns.append(dict(slot=slot, description=descriptions[j-1] if j else controls or [("原始底图","沿用该批正负面提示词")],
                            errors=errors, recipe={k:var[k] for k in recipes.KEYS if k in var}))
    messages = {msg for col in result["counts"] for msg in col}
    issues = []
    if any("skip_cfg_above_sigma" in msg for msg in messages):
        issues.append("Skip CFG 不符")
    if "与其他列重复" in messages:
        issues.append("重复变体")
        notes.append("同一批内有多列生成条件相同，Studio 只会执行第一列。历史图片仍保留。")
    if any("input" in msg for msg in messages):
        issues.append("正面提示词不符")
        prompts = [[recipes.image(m, directory)[0]["prompt"] for m in batch] for batch in pack.read_pack(path)]
        details = []
        for j, counts in enumerate(result["counts"]):
            if any("input" in msg for msg in counts):
                details.extend(insertion_notes([(p[result["source"]],p[j]) for p in prompts], e["slots"][j]))
        notes.extend(details or ["配方生成的正面提示词与历史记录不同。请核对插入位置、重复词和权重边界。"])
    return dict(id=e["id"], title=title, state=state, artist=e["artist"], model=e["model"],
                effectiveModel=row[0][0]["model"], legacy=legacy, types=e["types"],
                count=e["batches"], passed=passed, columns=columns, tasks=e["tasks"], skipped=skipped,
                historyOverrides=result.get("historyOverrides", []),
                styleAnchors=result.get("styleAnchors", []),
                source=result["source"], failed=result["failed"], failedCells=result["cells"], notes=notes, issues=issues,
                regex=any(v.get(k,{}).get("regexReplaces") for v in result["plan"] for k in recipes.KEYS[:2]))


def ready_only(snapshot):
    """A partially matching group must never contribute even a single batch."""
    groups = [g for g in snapshot["groups"] if not g["failed"] and g["count"] == g["passed"] > 0]
    return dict(snapshot, groups=groups)


def publish(out):
    data = review.read_data(out / "gallery_folded.html")
    directory = out/"recipe_cache"
    checks = json.loads((out/"recipe_checks.json").read_text("utf-8"))
    stamp = pack.snapshot(out)
    records = []
    needed = set()
    for e in data:
        result = checks[e["id"]]
        if result["total"] != e["batches"] or len(e["slots"]) != len(result["plan"]):
            raise ValueError("Gallery and validation snapshot differ")
        for cell in result.get("historyOverrides", []):
            i = cell["batch"]
            urls = vibes.images(e, i)
            if (cell["sourceImage"] != urls[result["source"]]
                    or cell["targetImage"] != urls[e["slots"].index(cell["slot"])]
                    or cell["seed"] != e["samples"][i]["seed"]):
                raise ValueError("Historical override does not match the gallery batch")
        records.append(summarize(e, result, directory, stamp))
        for v in result["plan"]:
            needed.update(v.get("vibeOverride",{}).get("paths",[]))
    assets = out/"recipe_assets"
    assets.mkdir(exist_ok=True)
    ids = {}
    for f in directory.glob("*.json"):
        refs = recipes.reference(directory,f.stem)
        for enc in refs if isinstance(refs,list) else [refs]:
            raw = base64.b64decode(enc,validate=True)
            filename = sha256(raw).hexdigest()+".bin"
            if filename in needed:
                ids[filename] = vibes.encoding_id(enc)
                (assets/filename).write_bytes(raw)
    if ids.keys()!=needed:
        raise ValueError("Recipe references missing")
    snapshot = dict(states=STATES, groups=records, assetDirectory=assets.name, assets=ids,
                    gallery=jobs.digest(data))
    if (out/"discarded.json").exists():
        from tools import legacy_compare_curated
        return legacy_compare_curated.publish(out,30,data=data,raw=snapshot)
    body = json.dumps(snapshot,ensure_ascii=False,separators=(",",":"))
    audit.write(out/"recipes.json",body)
    audit.write(out/"recipes_ready.json",jobs.canonical(ready_only(snapshot)))
    template = Path(__file__).with_suffix(".html").read_text("utf-8")
    audit.write(out/"recipes.html",template.replace("__REPORT__",body.replace("<","\\u003c")))
    total = json.loads((out/"review_all.json").read_text("utf-8"))["total"]
    audit.write(out/"gallery_folded.html",review.gallery.render(data,full=total,out=out))
    print(Counter(r["state"] for r in records), len(ids), "assets")


if __name__ == "__main__":
    publish(jobs.DEFAULT_OUT)
