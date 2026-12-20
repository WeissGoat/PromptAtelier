"""Review rare signatures, then check every remaining group against same-stream peers."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from difflib import SequenceMatcher
from functools import lru_cache
from html import escape
import json
from pathlib import Path
import sqlite3
import zlib

from tags_machine_core.style_lab.metadata import resolve_actual_prompts
from tools import legacy_compare_audit as audit
from tools import legacy_compare_gallery as gallery
from tools import legacy_compare_tasks as jobs
from tools.legacy_compare_vibes import image_path, images

MERGE = "可归回"
TEMPLATE = "同一变体模板"
KEEP = "独立小任务"
SEPARATE = "实际改动不同"
LIKELY = "疑似误拆"
CHECK = "证据不足"
STATES = (MERGE, TEMPLATE, KEEP, SEPARATE, LIKELY, CHECK)
LIMIT = 5
ACTION_ROOT = Path("D:/AI/design/动作")


def read_data(path):
    text = path.read_text("utf-8")
    return json.loads(text.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0])


def stream(r):
    return r["folder"].rsplit("_", 1)[0]


def when(r):
    return int(r["folder"].rsplit("_", 1)[1])


def words(text):
    # Second reading of the original caption. Keep brackets and weights.
    return tuple(" ".join(x.replace("_", " ").lower().split()) for x in text.split(",") if x.strip())


def channels(p):
    p = resolve_actual_prompts(p)
    result = {}
    for name, key, fallback in (("正面", "v4_prompt", "prompt"), ("负面", "v4_negative_prompt", "uc")):
        caption = (p.get(key) or {}).get("caption") or {}
        result[name] = words(caption.get("base_caption", p.get(fallback, "")) or "")
        for i, box in enumerate(caption.get("char_captions") or [], 1):
            result[f"{name}·角色框{i}"] = words(box.get("char_caption") or "")
    return result


def reader(db):
    @lru_cache(maxsize=12000)
    def load(uri, seed):
        path = str(image_path(uri))
        record = db.execute("SELECT payload FROM samples WHERE path=? AND version=? AND error IS NULL",
                            (path, jobs.VERSION)).fetchone()
        if not record:
            raise ValueError(f"No cached metadata for {path}")
        p = json.loads(zlib.decompress(record[0]))["parameters"]
        if int(p["seed"]) != seed:
            raise ValueError(f"Seed mismatch for {path}")
        return channels(p)

    def read(e, index):
        s = e["samples"][index]
        cols = [load(url, s["seed"]) for url in images(e,index)]
        return {c: tuple(x.get(c, ()) for x in cols) for c in sorted(set().union(*cols))}
    return read


@lru_cache(maxsize=24000)
def blocks(a, b):
    return tuple((a[i:j], b[k:l], i, len(a)-j) for op, i, j, k, l in
                 SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op != "equal")


def aligned(a, b, x, y):
    """Same ordered edit blocks, with nearby context or an identical boundary."""
    left, right = blocks(a, b), blocks(x, y)
    if len(left) != len(right):
        return False
    for (old, new, pos, end), (before, after, start, tail) in zip(left, right):
        if (old, new) != (before, after):
            return False
        if pos == start or end == tail:
            continue
        if pos and start and a[pos-1] == x[start-1]:
            continue
        if end and tail and a[-end] == x[-tail]:
            continue
        return False
    return True


def replay_replace(a, b, x, y):
    """Only use a rule learned on the reference. Verify its full output on both sides."""
    ops = blocks(x, y)
    if not ops or any(not old or (new and (len(old) != 1 or len(new) > 1)) for old, new, _, _ in ops):
        return False

    def apply(prompt):
        text = ",".join(prompt)
        for old, new, _, _ in ops:
            for tag in old:
                text = text.replace(tag, new[0] if new else "")
        return words(text)

    return apply(x) == y and apply(a) == b and a != b


def unique_difference(a, b, x, y):
    # Removing redundant copies may explain an extra deletion, never a new tag or a move.
    delta = Counter(a) + Counter(y)
    delta.subtract(Counter(b) + Counter(x))
    extras = {w:n for w,n in delta.items() if n}
    if not extras or any(n < 0 or b.count(w) != 1 or a.count(w) != n + 1 for w,n in extras.items()):
        return False
    if any(w in old or w in new for old,new,_,_ in blocks(x,y) for w in extras):
        return False
    if any(not any(w in old and not new for old,new,_,_ in blocks(a,b)) for w in extras):
        return False
    return aligned(tuple(w for w in a if w not in extras), tuple(w for w in b if w not in extras),
                   tuple(w for w in x if w not in extras), tuple(w for w in y if w not in extras))


def inserted_once(a, b, x, y):
    # An existing copy is moved into the same insertion block as the reference.
    # The target still needs to contain the entire block, in the same order.
    candidates = {w for w in y if w not in x and a.count(w) == b.count(w) == y.count(w) == 1}
    if not candidates or not all(any(w in new and len(new) > 1 for _,new,_,_ in blocks(x,y))
                                 for w in candidates):
        return False
    return aligned(tuple(w for w in a if w not in candidates), b, x, y)


def compare_captions(small, main):
    if small.keys() != main.keys():
        return None
    reasons = set()
    for channel, row in small.items():
        ref = main[channel]
        a, x = row[0], ref[0]
        if len(row) != len(ref):
            return None
        if all(aligned(a, b, x, y) for b,y in zip(row[1:], ref[1:])):
            if any(b != a for b in row[1:]):
                reasons.add("改动片段和顺序一致")
            continue
        if (channel == "负面" and len(row) >= 3 and len(set(row[1:])) >= 2
                and row[1:] == ref[1:] and all(b != a and b != x for b in row[1:])):
            reasons.add("各编号负面词全文一致，底图负面词不同")
            continue
        for b, y in zip(row[1:], ref[1:]):
            if aligned(a, b, x, y):
                continue
            if replay_replace(a, b, x, y):
                reasons.add("按主组替换规则可逐词还原")
            elif unique_difference(a,b,x,y):
                reasons.add("底图重复词被去重")
            elif inserted_once(a,b,x,y):
                reasons.add("底图已有插入词，变体中仅保留一份")
            else:
                return None
    return reasons or None


def profile(e):
    edits = next(iter(e["edits"].values()))
    return (e["artist"], e["model"], e["slots"], [params for _, params in edits])


def terms(e):
    c = Counter()
    for slot, (changes, _) in zip(e["slots"][1:], next(iter(e["edits"].values()))):
        for channel, d in changes.items():
            for sign in ("+", "-"):
                c.update((slot, channel, sign, w) for w in d.get(sign, []))
            c.update((slot, channel, "移", w) for w, _, _ in d.get("移位", []))
    return c


def peers_for(row, parent):
    peers = [j for j, sample in enumerate(parent["samples"]) if stream(sample) == stream(row)]
    return sorted(peers, key=lambda j: abs(when(parent["samples"][j]) - when(row)))


def evidence(e, parent, read, compare=compare_captions):
    if profile(e) != profile(parent):
        return None
    reasons, links = set(), []
    for i, row in enumerate(e["samples"]):
        results = []
        small = read(e,i)
        for j in peers_for(row, parent)[:12]:
            match = compare(small, read(parent,j))
            if match:
                results.append((j,match))
                if len(results) == 2:
                    break
        if len(results) < 2:
            return None
        for _, match in results:
            reasons.update(match)
        links.append([j for j,_ in results])
    return sorted(reasons), links


def headline(e):
    parts = []
    for slot, (changes, params) in zip(e["slots"][1:], next(iter(e["edits"].values()))):
        text = jobs.describe(changes, params)
        parts.append(f"{slot} 号　{text}")
    return parts


def brief(delta):
    items = [f"{slot} 号 {channel} {op}{jobs.short(w, 55)}" for slot,channel,op,w in delta.elements()]
    if not items:
        return "无"
    return "、".join(items[:4]) + (f" 等 {len(items)} 项" if len(items) > 4 else "")


def classify(e, parent, read):
    if profile(e) != profile(parent):
        return SEPARATE, "模型、画风、图号、参数或参考素材变化不同。", []
    proof = evidence(e, parent, read)
    if proof:
        reasons, links = proof
        state = TEMPLATE if any("负面词全文" in r for r in reasons) else MERGE
        return state, "，".join(reasons) + "。", links

    small, main = terms(e), terms(parent)
    more, less = small - main, main - small
    if small and main and not (small & main):
        return SEPARATE, "两边没有共同的提示词操作，不能沿用主组。", []
    if len(small & main) >= 2 and more and all(op == "-" for _,_,op,_ in more) and not less:
        return LIKELY, "主组操作都在，另外少了底图中的词。无法确定是否特意删词。", []
    if more and less and all(op == "移" and (slot,ch,"-",word) in less
                             for slot,ch,op,word in more) and len(more) == len(less):
        return LIKELY, "主组删除的词在这里仍出现，表现为移位。位置可能是实验变量。", []
    if e["batches"] > 1 and more and all(op == "+" for _,_,op,_ in more) and not less:
        return SEPARATE, "每批都多出相同的增词操作，合并会漏掉这项变化。", []
    if e["batches"] > 1 and less and not more:
        return SEPARATE, "每批都缺少主组中的操作，未能用相同改法还原。", []
    if more and less and all(op == "+" for _,_,op,_ in more + less):
        return SEPARATE, "实际加入的词或括号权重不同。", []
    if small and main and (small & main).total() * 2 < min(small.total(), main.total()):
        return SEPARATE, "大部分提示词操作不同，保留独立记录。", []
    return CHECK, "有共同改动，但余下词差无法从底图或主组替换规则可靠解释。", []


def action_tags(e, i, index, root, *, source=0):
    """Read the original node name from both PNG headers. Never guess from prompt text."""
    urls = images(e, i)
    try:
        names = [jobs.read_png_text_chunks_fast(image_path(urls[k]), before_idat=True).get("action")
                 for k in (source, index)]
        name = names[0]
        if not name or name != names[1] or Path(name).name != name or name in (".", ".."):
            return None, ()
        path = (root / name / "tags.txt").resolve()
        if not path.is_relative_to(root.resolve()):
            return None, ()
        with path.open(encoding="utf-8-sig") as f:
            return name, words(f.readline())
    except (OSError, ValueError):
        return None, ()


def action_anchor(tags, word, base, variant):
    """Match the word with two neighbours from a later action block."""
    if any(seq.count(word) != 1 for seq in (tags, base, variant)):
        return ()
    start, j = base.index(word), variant.index(word)
    # A tag already emitted in the prefix may be suppressed in the action.
    prefix = set(base[:start]) & set(variant[:j])
    for node in (tags, tuple(t for t in tags if t not in prefix)):
        k = node.index(word)
        for left in (1, 0, 2):
            if min(k, j) < left:
                continue
            context = node[k-left:k-left+3]
            if len(context) != 3 or variant[j-left:j-left+3] != context:
                continue
            rest = context[:left] + context[left+1:]
            if any(base[m:m+2] == rest for m in range(start+1, len(base)-1)):
                return context
    return ()


def weighted_insertion(word, x, y):
    """The whole, weighted tag must be new and part of a longer reference insertion."""
    if any(c in word for c in "{}[]") or word in x or word in y:
        return False
    for old, new, _, _ in blocks(x, y):
        if old or len(new) < 2:
            continue
        for token in new:
            if token in x or y.count(token) != 1:
                continue
            raw = token
            while len(raw) >= 2 and raw[0] + raw[-1] in ("{}", "[]"):
                raw = raw[1:-1]
            if raw == word:
                return True
    return False


def same_after_correction(small, main, index, op, word):
    # Allow exactly one explained difference. Check all other edits without relaxing weights.
    if small.keys() != main.keys():
        return False
    for ch, row in small.items():
        ref = main[ch]
        if len(row) != len(ref):
            return False
        for k, (b, y) in enumerate(zip(row[1:], ref[1:]), 1):
            a, x = row[0], ref[0]
            if ch == "正面" and k == index:
                if a.count(word) != 1:
                    return False
                if op == "移":
                    if b.count(word) != 1 or x.count(word) != 1 or word in y:
                        return False
                    b = tuple(t for t in b if t != word)
                else:
                    if word in b or not weighted_insertion(word, x, y):
                        return False
                    a = tuple(t for t in a if t != word)
            if not aligned(a, b, x, y):
                return False
    return True


def fixed_targets(e, parent, read):
    """Require the same complete negative targets across every involved stream."""
    targets = read(e, 0)["负面"][1:]
    if len(set(targets)) < 2 or not all(targets):
        return 0
    peers = set()
    for s in e["samples"]:
        matches = peers_for(s, parent)
        if len(matches) < 2:
            return 0
        peers.update(matches)
    for group, indices in ((e, range(len(e["samples"]))), (parent, peers)):
        for i in indices:
            row = read(group, i)
            neg = row["负面"]
            if neg[1:] != targets or neg[0] in targets:
                return 0
            if any(len(set(values)) != 1 for ch, values in row.items() if ch != "负面"):
                return 0
    return len(peers)


def deletion_reason(extra, e, parent, read):
    peers = {j for row in e["samples"] for j in peers_for(row, parent)}
    edits = [(e["slots"].index(slot), ch, word) for slot, ch, _, word in extra]
    kept = 0
    present = 0
    for j in peers:
        ref = read(parent, j)
        if all(word in ref.get(ch, ((),))[0] for _, ch, word in edits):
            present += 1
            if all(word in ref[ch][index] for index, ch, word in edits):
                kept += 1
    changes = brief(extra)
    if kept:
        return f"{changes}。同源主组有 {kept} 批底图也有这些词，对应变体却保留了它们。"
    if not present:
        return f"{changes}。同源主组 {len(peers)} 批没有含相同词的底图，无法验证是否也会删词。"
    return f"{changes}。没有足够证据把额外删词解释为去重。"


def recheck(item, e, parent, read, root):
    item["initial"] = item["state"]
    if item["state"] == TEMPLATE:
        count = fixed_targets(e, parent, read)
        if count:
            item.update(state=MERGE, rule="固定负面模板", checked=count,
                        reason=f"同源主组 {count} 批与小组的各编号负面词全文一致，其他提示词不变。保留各自对照和差异。")
        return

    small, main = terms(e), terms(parent)
    extra = small - main
    if extra.total() != 1 or not main:
        if all(op == "-" for _, _, op, _ in extra):
            item["reason"] = deletion_reason(extra, e, parent, read)
        return
    slot, channel, op, word = next(iter(extra))
    if channel != "正面" or op not in ("移", "-"):
        return
    expected = Counter({(slot, channel, "-", word): 1}) if op == "移" else Counter()
    if main - small != expected:
        return
    correct_one(item, e, parent, read, root, e["slots"].index(slot), op, word)
    if item["state"] != MERGE and op == "-":
        item["reason"] = deletion_reason(extra, e, parent, read)


def correct_one(item, e, parent, read, root, index, op, word):
    slot = e["slots"][index]
    nodes = []
    if op == "移":
        for i in range(len(e["samples"])):
            name, tags = action_tags(e, i, index, root)
            row = read(e, i)["正面"]
            context = action_anchor(tags, word, row[0], row[index])
            if not context:
                item["reason"] = f"{slot} 号的 {word} 缺少匹配的动作节点上下文，不能排除有意移位。"
                return
            nodes.append(dict(name=name, context=context))

    rule = "动作节点同词" if nodes else "加权词去重"

    def compare(row, ref):
        return {rule} if same_after_correction(row, ref, index, op, word) else None

    proof = evidence(e, parent, read, compare)
    if proof:
        why = ("在动作词中再次出现，前一处删除与主组一致" if nodes else
               "只保留加权写法，主组插入的整段词和权重在小组中完整保留")
        item.update(state=MERGE, rule=rule, links=proof[1], nodes=nodes,
                    reason=f"{slot} 号 {word} {why}。其余操作逐编号一致。")


def review(data, read, action_root=ACTION_ROOT):
    by_id = {e["id"]:e for e in data}
    seen = defaultdict(set)
    for e in data:
        for s in e["samples"]:
            seen[stream(s), tuple(e["slots"])].add(e["id"])
    rows = []
    for e in data:
        if e["batches"] > LIMIT:
            continue
        parent = None
        links = []
        if not e["discovered"]:
            alone = all(len(seen[stream(s),tuple(e["slots"])]) == 1 for s in e["samples"])
            if alone and e["batches"] >= 2:
                state, reason = KEEP, "同任务、并行编号和图号下的已纳入批次均为这套差异，没有同源大组。"
            else:
                state, reason = CHECK, "原任务存在多个操作，无法锁定唯一归属。"
        elif len(e["origins"]) != 1 or e["origins"][0] not in by_id:
            state, reason = CHECK, "无法锁定唯一来源。"
        else:
            parent = by_id[e["origins"][0]]
            if parent["batches"] <= LIMIT:
                state, reason = CHECK, "来源组本身也很小。"
            else:
                state, reason, links = classify(e, parent, read)
        item = dict(id=e["id"], count=e["batches"], artist=e["artist"], types=e["types"],
                    state=state, reason=reason, title=headline(e), links=links,
                    folders=[r["folder"] for r in e["samples"]])
        if parent:
            if state in (TEMPLATE, LIKELY):
                recheck(item, e, parent, read, action_root)
            a, b = terms(e), terms(parent)
            item.update(parent=parent["id"], size=parent["batches"], more=brief(a-b), less=brief(b-a))
            refs = []
            for i,s in enumerate(e["samples"]):
                refs.append(item["links"][i] if item["links"] else peers_for(s,parent)[:2])
            item["references"] = refs
        rows.append(item)
    rows.sort(key=lambda r: (r["count"], STATES.index(r["state"]), r.get("parent",""), r["id"]))
    return rows


def correction_hint(row, ref):
    """A single tag can be hidden inside a compound weighted block in the stored diff."""
    if row.keys() != ref.keys() or "正面" not in row:
        return None
    a, x = row["正面"][0], ref["正面"][0]
    hints = []
    for i, (b, y) in enumerate(zip(row["正面"][1:], ref["正面"][1:]), 1):
        delta = Counter(a) + Counter(y)
        delta.subtract(Counter(b) + Counter(x))
        hints.extend((i, n, w) for w, n in delta.items() if n)
    if len(hints) != 1:
        return None
    index, n, word = hints[0]
    if abs(n) != 1:
        return None
    hint = index, "移" if n < 0 else "-", word
    return hint if same_after_correction(row, ref, *hint) else None


def check_pair(e, parent, read, root):
    state, reason, links = classify(e, parent, read)
    item = dict(state=state, reason=reason, links=links)
    if state == MERGE:
        item["rule"] = ("替换可复现" if "替换" in reason else
                        "重复词去重" if "去重" in reason or "保留一份" in reason else "改动位置偏移")
    elif state == TEMPLATE:
        recheck(item, e, parent, read, root)
        if item["state"] != MERGE:
            item["reason"] = "附近样本的负面模板相同，但全组未通过固定模板核验。"
    else:
        # Any valid correction must explain the first batch with two witnesses too.
        hints = Counter(correction_hint(read(e, 0), read(parent, j))
                        for j in peers_for(e["samples"][0], parent)[:12])
        possible = [hint for hint, n in hints.items() if hint and n >= 2]
        if len(possible) == 1:
            correct_one(item, e, parent, read, root, *possible[0])
    return item


def review_all(data, previous, read, root=ACTION_ROOT):
    """Check direct evidence in both directions. Never use folded batches as witnesses."""
    prior = {r["id"]: r["parent"] for r in previous if r["state"] == MERGE}
    anchors = set(prior.values())
    groups = [e for e in data if e["id"] not in prior]
    groups.sort(key=lambda e: (-e["batches"], e["id"]))
    streams = {e["id"]: Counter(map(stream, e["samples"])) for e in groups}
    profiles = {e["id"]: profile(e) for e in groups}
    proofs, rows = {}, {}
    for e in groups:
        sid = e["id"]
        sources = streams[sid].keys()
        compatible = [a for a in groups if a != e and profiles[a["id"]] == profiles[sid]
                      and sources & streams[a["id"]].keys()]
        peers = [a for a in compatible if all(streams[a["id"]][s] >= 2 for s in sources)]
        row = dict(id=sid, count=e["batches"], artist=e["artist"], types=e["types"],
                   title=headline(e), state="无同源组", candidates=[],
                   reason="没有同任务、并行编号、画风、模型、图号和参数差异都匹配的其他组。")
        rows[sid] = row
        if compatible and not peers:
            row.update(state="参照不足", reason="没有一个候选能为每个来源提供至少两批对照。")
        for a in peers:
            target = a["id"]
            result = check_pair(e, a, read, root)
            row["candidates"].append(dict(id=target, count=a["batches"], state=result["state"],
                                          reason=result["reason"]))
            if result["state"] == MERGE:
                proofs[sid, target] = result
        if peers:
            row.update(state="未通过", reason="未找到能逐批解释全部差异的主组。")

    # A larger group wins reciprocal matches. Multiple independent destinations are ambiguous.
    for e in groups:
        sid = e["id"]
        row = rows[sid]
        targets = [a for a in groups if (sid, a["id"]) in proofs
                   and (a["batches"] > e["batches"] or
                        (a["batches"] == e["batches"] and a["id"] < sid))
                   and rows[a["id"]]["state"] != MERGE]
        if not targets:
            if any(c["state"] == MERGE for c in row["candidates"]):
                row.update(state="保留", reason="仅有较小组或已归回组通过，避免反向或间接合并。")
            continue
        if sid in anchors or len(targets) != 1:
            row.update(state="保留", reason="该组已有归回批次或有多个直接归属，保持原分组。")
            continue
        parent = targets[0]
        target = parent["id"]
        proof = proofs[sid, target]
        row.update(proof, parent=target, size=parent["batches"], expanded=True,
                   more=brief(terms(e)-terms(parent)), less=brief(terms(parent)-terms(e)),
                   references=proof["links"], folders=[s["folder"] for s in e["samples"]])
    for row in rows.values():
        if row["state"] == MERGE:
            parent = rows[row["parent"]]
            parent.update(state="主组", reason="保留为主组，已逐批验证新归回的差异。")
            parent.setdefault("children", []).append(row["id"])
    return sorted(rows.values(), key=lambda r: (r["state"] != MERGE, not r["candidates"], -r["count"]))


def folded_gallery(data, rows):
    # Fold only the presentation. Keep each batch's exact slot content, seed and offsets.
    by_id = {e["id"]:e for e in data}
    merges = {r["id"]:r["parent"] for r in rows if r["state"] == MERGE}
    rules = {r["id"]:r["rule"] for r in rows if r.get("rule")}
    expanded = {r["id"] for r in rows if r.get("expanded")}
    if set(merges) & set(merges.values()):
        raise ValueError("Cannot fold a parent into another parent")
    result = []
    targets = defaultdict(list)
    for child, parent in merges.items():
        targets[parent].append(by_id[child])
    for e in data:
        if e["id"] in merges:
            continue
        if e["id"] not in targets:
            result.append(e)
            continue
        edits = dict(e["edits"])
        samples = list(e["samples"])
        for child in targets[e["id"]]:
            if profile(child) != profile(e):
                raise ValueError("Incompatible signatures")
            for i, r in enumerate(child["samples"]):
                index = child["id"] + "." + r["diff"]
                edits[index] = child["edits"][r["diff"]]
                sample = dict(r, diff=index, original=child["id"], originalIndex=i)
                if child["id"] in rules:
                    sample["rule"] = rules[child["id"]]
                if child["id"] in expanded:
                    sample["expanded"] = True
                samples.append(sample)
        result.append(dict(e, edits=edits, samples=samples, batches=len(samples),
                           offset=len(e["edits"]) > 1, folded=len(targets[e["id"]])))
    return sorted(result, key=lambda e: -e["batches"])



def summary(rows):
    return {str(i): Counter(row["state"] for row in rows if row["count"] == i)
            for i in range(1, LIMIT + 1)}


def report_html(data, rows, folded, *, overall=False):
    by_id = {e["id"]:e for e in data}
    locations = {(r["original"], r["originalIndex"]):(e["id"], i)
                 for e in folded for i, r in enumerate(e["samples"]) if "original" in r}

    def link(sid, i, text, path="gallery.html"):
        return f'<a href="{path}#{sid}/b{i}/1" target="_blank" rel="noopener">{escape(text)} ↗</a>'

    def detail(r):
        sid = r["id"]
        parent = r.get("parent")
        label = r["state"]
        name = escape(r["artist"]) + " · " + " + ".join(r["types"])
        badge = "good" if label == MERGE else ("warn" if label in (CHECK, LIKELY, TEMPLATE) else "")
        target = f' → {parent[:8]}（{r["size"]:,} 批）' if parent else ""
        compare = ""
        if parent:
            compare = (f'<p>待核组独有　{escape(r["more"])}<br>主组独有　{escape(r["less"])}</p>'
                       '<small>这里仅对比各编号的词、方向和移位词。具体位置和完整参数可打开原图对比页查看。</small>')
        example = "".join(f"<li>{escape(text)}</li>" for text in r["title"])
        samples = []
        for i,folder in enumerate(r.get("folders", [])):
            links = [link(sid,i,"原图")]
            if parent:
                for j in r["references"][i]:
                    other = by_id[parent]["samples"][j]
                    links.append(link(parent, j, "主组 "+other["folder"].rsplit("_",1)[1]))
            if (sid,i) in locations:
                links.append(link(*locations[sid,i],"合并后定位","gallery_folded.html"))
            node = ""
            if r.get("nodes"):
                n = r["nodes"][i]
                node = f'<br>动作 {escape(n["name"])}　<code>{escape(", ".join(n["context"]))}</code>'
            samples.append(f'<li>{escape(folder)}{node}<br>{"　".join(links)}</li>')
        checks = ""
        if overall:
            checks = link(sid, 0, "原始分组")
            if not parent:
                checks += "　" + link(sid, 0, "合并预览", "gallery_folded.html")
            for child in r.get("children", []):
                checks += "　" + link(*locations[child, 0], "归自 "+child[:8], "gallery_folded.html")
            if r["candidates"]:
                checks += '<h3>同源候选</h3><ul>' + ''.join(
                    f'<li>{link(c["id"], 0, c["id"][:8])} · {c["count"]} 批 · '
                    f'{"匹配" if c["state"] == MERGE else "保留差异"}　{escape(c["reason"])}</li>'
                    for c in r["candidates"]) + '</ul>'
        initial = r.get("initial", "") if not overall else ""
        rule = " · " + r["rule"] if r.get("rule") else ""
        evidence_list = '<h3>逐批对照</h3><ul>' + ''.join(samples) + '</ul>' if samples else ''
        return f"""<details data-state="{label}" data-count="{r["count"]}" data-initial="{initial}" data-rule="{r.get("rule","")}">
        <summary><b class="{badge}">{label}{rule}</b>　{r["count"]} 批　{name}　<code>{sid[:8]}{target}</code>
        <div>{escape(r["reason"])}</div></summary>
        {checks}<h3>实际改动摘要</h3><ul>{example}</ul>{compare}
        {evidence_list}</details>"""

    counts = summary(rows)
    def count_row(label, c):
        return f'<tr><th>{label}</th>' + ''.join(f'<td>{c[s]}</td>' for s in STATES) + f'<th>{sum(c.values())}</th></tr>'

    table = ''.join(count_row(f'{i} 批', c) for i,c in counts.items())
    table += count_row("合计",sum(counts.values(), Counter()))
    merged = [r for r in rows if r["state"] == MERGE]
    second = [r for r in rows if r.get("initial")]
    added = [r for r in second if r["state"] == MERGE]
    rules = Counter(r.get("rule", "保留原组") for r in second)
    breakdown = "　·　".join(f"{k} {v} 组" for k, v in rules.items())
    title = "全部实验分组复核" if overall else "少批次实验复核"
    header = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>
body{{max-width:1180px;margin:32px auto;padding:0 16px;color:#1b3347;background:#f3f6fa;font:15px/1.65 system-ui}}
h1{{font-size:25px}}h3{{font-size:15px}}a,.good{{color:#00695e}}.warn{{color:#955311}}
section,details{{background:white;padding:12px 16px;margin:7px 0;border-radius:9px;overflow-wrap:anywhere}}
section{{overflow:auto}}table{{border-collapse:collapse;width:100%;white-space:nowrap}}th,td{{padding:7px;text-align:right;border-bottom:1px solid #dee7ed}}
th:first-child{{text-align:left}}summary,button,select{{cursor:pointer}}summary div,small{{color:#566975;font-size:13px}}
summary b{{display:inline-block;min-width:115px}}code{{font-size:13px}}
nav{{position:sticky;top:0;background:#e0edee;border-radius:8px;padding:8px}}input,select,button{{padding:7px;margin:3px;border:1px solid #aabfcd;border-radius:5px;background:white}}
</style><h1>{title}</h1>
<p><a href="gallery_folded.html">打开合并预览 · {len(folded)} 组</a>　<a href="gallery.html">原分组 · {len(data)} 种</a>　<a href="full.html">逐批核对报告</a></p>
"""
    if overall:
        return header + all_results(rows, merged, folded) + '<main>' + ''.join(map(detail, rows)) + '</main></html>'
    return header + f"""<p>本页保留少批次阶段的结论。<a href="review_all.html">查看后续全量复核和最新归属 ↗</a></p>
<section>核对 {len(rows)} 种只有 1～{LIMIT} 批的差异，建议把 <b>{len(merged)}</b> 种、共 {sum(r["count"] for r in merged)} 批归回主组。
合并预览仅改变展示归属，保留实际增删词、位置、参数和原分组链接。
<table><thead><tr><th>原规模</th>{"".join("<th>"+s+"</th>" for s in STATES)}<th>合计</th></tr></thead><tbody>{table}</tbody></table>
<p>只向同一任务、并行编号、图号组合中的原候选主组归回。画风、模型、逐编号参数差异必须一致。
每一批都从时间最近的至多 12 批主组样本中找到至少 2 批支持，并逐编号核对缓存的正负面词和角色框。
允许相同编辑片段因上下文产生不同位置编号，以及能复现的替换、重复词去重。依据是记录中的提示词，不能证明当时的实验意图。</p>
<p>“独立小任务”指该任务分组内没有同源大组可归回。
“实际改动不同”表示会丢失可观察的改动。“疑似误拆”和“证据不足”都保留原条目。除“可归回”外均未折叠。</p></section>
<section><strong>二次复核 {len(second)} 组、{sum(r["count"] for r in second)} 批　·　新归回 {len(added)} 组、{sum(r["count"] for r in added)} 批</strong>
　<a href="#recheck">只看本轮</a><br>{breakdown}
<ul><li>动作节点同词　两图来自同一动作，词与两个邻词能在节点和变体中对上，底图也能找到对应邻词。扣除这一次出现，其余操作必须与主组一致。</li>
<li>加权词去重　底图的普通词消失，变体完整保留主组新插入的加权词块，权重和顺序都要一致。</li>
<li>固定负面模板　同源主组全部批次和小组至少有两种不同的负面目标，按编号核对全文一致，正面和角色框均不变。允许对照不同，各批保留自己的差异。</li></ul>
核对时统一英文大小写、下划线与空白，保留括号、权重和词序。</section>
<nav id="recheck"><select id="round"><option value="">全部复核</option><option value="all">只看本轮</option>
<option value="{LIKELY}">原疑似误拆</option><option value="{TEMPLATE}">原同一变体模板</option></select>
<select id="size"><option value="0">所有批数</option>{"".join(f'<option value="{i}">{i} 批</option>' for i in range(1,LIMIT+1))}</select>
<select id="state"><option value="">全部结论</option>{"".join(f'<option>{s}</option>' for s in STATES)}</select>
<input id="q" placeholder="搜实验编号、任务、画风或词"><button id="collapse">全部折叠</button> <span id="hits"></span></nav>
<main>{"".join(detail(r) for r in rows)}</main>
<script>
const items=[...document.querySelectorAll('details')],el=id=>document.getElementById(id);
function update(){{
 const round=el('round').value;
 let n=0,batches=0;
 for(const item of items){{
   item.hidden=!!((round==='all' ? !item.dataset.initial : round && round!==item.dataset.initial)||
       (+el('size').value && item.dataset.count!==el('size').value)||
       (el('state').value && el('state').value!==item.dataset.state)||
       !item.textContent.toLowerCase().includes(el('q').value.trim().toLowerCase()));
   if(!item.hidden){{n++;batches+=+item.dataset.count}}
 }}
 el('hits').textContent=n+' 组 · '+batches+' 批';
}}
function selectRound(){{el('round').value='all';el('state').value='';el('size').value='0';el('q').value='';update()}}
document.querySelector('a[href="#recheck"]').onclick=selectRound;
if(location.hash==='#recheck') selectRound();
document.querySelector('nav').oninput=update;
el('collapse').onclick=()=>items.forEach(x=>x.open=false);
update();
</script></html>"""


def all_results(rows, merged, folded):
    eligible = sum(bool(r["candidates"]) for r in rows)
    pairs = sum(len(r["candidates"]) for r in rows)
    rules = Counter(r["rule"] for r in merged)
    states = Counter(r["state"] for r in rows)
    batches = sum(r["count"] for r in merged)
    large = [r for r in merged if r["count"] > LIMIT]
    return f"""
<section><strong>{len(rows)} 组 → {len(folded)} 组　·　新归回 {len(merged)} 组、{batches} 批，涉及 {states["主组"]} 个主组</strong>
<p>超过 {LIMIT} 批的有 {len(large)} 组、{sum(r["count"] for r in large)} 批。
各组批数按原始分组计算，上轮已归回的批次保留在原主组，不重复计数。<a href="rare.html">上轮少批次复核 ↗</a></p>
<table><thead><tr><th>归回依据</th><th>组数</th><th>批数</th></tr></thead><tbody>
{''.join(f'<tr><th>{k}</th><td>{n}</td><td>{sum(r["count"] for r in merged if r["rule"]==k)}</td></tr>' for k,n in rules.items())}
</tbody></table>
<p>逐组检查任务、并行编号、画风、模型、图号和参数差异。{states["无同源组"]} 组没有同源匹配，
{len(rows)-eligible-states["无同源组"]} 组缺少足够参照向外归回，仍可作为其他组的主组。
余下 {eligible} 组共核验 {pairs} 个有方向的候选关系。同一对组可双向核验，优先保留批次较多的组。</p>
<p>每批须在时间最近的 12 批同源主组中找到至少 2 批，逐编号核对提示词、角色框和权重。
位置偏移要求编辑片段、顺序一致且边界或邻词对齐。动作节点同词要求原图和变体的节点一致且邻词匹配。
只折叠展示，保留原始差异。分组依据是元数据，无法确定当年的实验意图。</p></section>
<nav><select id="state"><option value="">全部结论</option>{''.join(f'<option value="{s}">{s} · {n} 组</option>' for s,n in states.items())}</select>
<select id="rule"><option value="">全部依据</option>{''.join(f'<option>{k}</option>' for k in rules)}</select>
<select id="size"><option value="">全部批数</option><option value="large">超过 {LIMIT} 批</option><option value="small">至多 {LIMIT} 批</option></select>
<input id="q" placeholder="搜实验编号、画风或词"><button id="collapse">全部折叠</button> <span id="hits"></span></nav>
<script>
addEventListener('DOMContentLoaded',()=>{{
 const el=id=>document.getElementById(id),items=[...document.querySelectorAll('details')];
 function update(){{
   let n=0,b=0;
   for(const item of items){{
     const d=item.dataset;
     item.hidden=!!((el('state').value && el('state').value!==d.state) ||
       (el('rule').value && el('rule').value!==d.rule) ||
       (el('size').value && (el('size').value==='large')!==(Number(d.count)>{LIMIT})) ||
       !item.textContent.toLowerCase().includes(el('q').value.trim().toLowerCase()));
     if(!item.hidden){{n++;b+=Number(d.count)}}
   }}
   el('hits').textContent=n+' 组 · '+b+' 批';
 }}
 if(location.hash==='#merged')el('state').value='{MERGE}';
 document.querySelector('nav').oninput=update;
 el('collapse').onclick=()=>items.forEach(x=>x.open=false);
 update();
}});
</script>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=jobs.DEFAULT_OUT)
    parser.add_argument("--action-root", type=Path, default=ACTION_ROOT)
    args = parser.parse_args()
    out = args.out.resolve()
    with closing(sqlite3.connect(out / "scan.lock", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        data = read_data(out / "gallery.html")
        uri = (out / "task_samples.sqlite3").as_uri()+"?mode=ro"
        with closing(sqlite3.connect(uri,uri=True)) as db:
            read = reader(db)
            rows = review(data, read, args.action_root)
            overall = review_all(data, rows, read, args.action_root)
        folded = folded_gallery(data, rows + overall)
        total = json.loads((out / "full.json").read_text("utf-8"))["total"]
        if sum(len(e["samples"]) for e in folded) != total["included"]:
            raise ValueError("Gallery batch count mismatch")
        total["folded"] = len(data)-len(folded)
        total["expanded"] = len(overall)-len(folded)
        audit.write(out / "gallery_folded.html", gallery.render(folded,full=total, out=out))
        audit.write(out / "rare.html", report_html(data, rows, folded))
        audit.write(out / "rare.json", json.dumps(dict(counts=summary(rows),items=rows),ensure_ascii=False,indent=2))
        audit.write(out / "review_all.html", report_html(data, overall, folded, overall=True))
        audit.write(out / "review_all.json", json.dumps(dict(total=total,items=overall),ensure_ascii=False,indent=2))
        print(len(overall), "reviewed", len(folded), "remaining", Counter(r["state"] for r in overall))


if __name__ == "__main__":
    main()
