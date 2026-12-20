"""Offline Compare Studio dry run. No Web writes, jobs or generation calls."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing
from difflib import SequenceMatcher
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
import time

from tags_machine_core.web.services import history_compare_import as studio
from tags_machine_core.web.services import compare_v2 as v2
from tags_machine_core.web.services.compare_history_support import VIBE
from tools import legacy_compare_pack as pack
from tools import legacy_compare_review as review
from tools import legacy_compare_tasks as jobs
from tools import legacy_compare_audit as audit

VERSION = 5  # Retry incomplete recipes using Studio's existing text operations.
LEGACY = "Stable Diffusion XL 7BCCAA2C"
KEYS = ("promptDiff", "negativeDiff", "paramOverrides", "vibeOverride")
TOKEN = v2.tokenize_prompt


@lru_cache(maxsize=512)
def reference(directory, digest):
    refs = json.loads((directory / (digest+".json")).read_text("utf-8"))
    if jobs.digest(refs) != digest:
        raise ValueError("素材校验失败")
    return refs


def image(meta, directory):
    """Use cached dimensions and hydrate the original references by exact digest."""
    chunks = meta["png_text"]
    core = chunks.get("tags_machine_core") or {}
    p = dict(studio.resolve_actual_prompts(meta["parameters"]))
    for k in pack.HEAVY:
        if isinstance(p.get(k), dict) and "sha256" in p[k]:
            p[k] = reference(directory, p[k]["sha256"])
    for k, flat in (("v4_prompt", "prompt"), ("v4_negative_prompt", "uc")):
        cap = (p.get(k) or {}).get("caption") or {}
        if "base_caption" in cap:
            p[flat] = cap["base_caption"]
    raw = core.get("model") or p.get("model_name") or chunks.get("Source")
    model = studio.normalize_novelai_model(raw, default="")
    if raw == LEGACY:
        model = "nai-diffusion-3"  # Confirmed for this historical archive.
    if not model or core.get("backend", "novelai") != "novelai":
        raise ValueError(f"无法确定模型 {raw}")
    extra = v2.extract_artist_metadata(p, chunks)
    vibe = extra["vibe_summary"]
    tpl = dict(prompt=p["prompt"], negative=p.get("uc", p.get("negative_prompt", "")),
               model=model, seed=p["seed"], width=p["width"], height=p["height"],
               steps=p.get("steps") or 28, scale=p.get("scale", 5), cfg_rescale=p.get("cfg_rescale"),
               sampler=p.get("sampler") or "k_euler", noise_schedule=p.get("noise_schedule"),
               raw_parameters=p, vibeSummary=dict(count=vibe["count"], hashes=vibe["hashes"],
               strengths=vibe["strengths"], infoExtracted=vibe["info_extracted"], label=vibe["label"]))
    return tpl, p, extra


def words(text):
    return tuple(t.replace("_", " ") for t in TOKEN(text))


def style_edges(artist, root=review.ACTION_ROOT.parent / "画风"):
    """Old formulas place up to three artist lines around variable prompt sections."""
    if not artist or Path(artist).name != artist or artist in (".", ".."):
        return {}
    edges = {}
    try:
        path = (root / artist / "tags.txt").resolve()
        if not path.is_relative_to(root.resolve()):
            return {}
        with path.open(encoding="utf-8-sig") as f:
            segment = 0
            for line in f:
                if line.lstrip().startswith("=") or segment == 3:
                    break
                block = words(line)
                if block:
                    segment += 1
                    edges["right", block[0]] = segment
                    edges["left", block[-1]] = segment
    except (OSError, ValueError):
        return {}
    return edges


def anchored(source, target, side, *, context=False, edges=None, used=None):
    """Studio regexReplaces: edit exact tag blocks at a unique adjacent tag."""
    a, b = TOKEN(source), TOKEN(target)
    sep = r"\s*[,，\n]\s*"
    boundary = r"(?:^|(?<=[,，\n]))\s*"
    end = r"(?=\s*(?:[,，\n]|$))"
    operations, deletions = [], []
    for op, i, j, m, n in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        old, new = a[i:j], b[m:n]
        direction = side
        if edges and used is not None and not old:
            for anchor, index in (("right", i), ("left", i-1)):
                if not 0 <= index < len(a):
                    continue
                word = a[index].replace("_", " ")
                segment = edges.get((anchor, word))
                if segment and words(source).count(word) == 1:
                    direction = anchor
                    used.append(dict(segment=segment, edge="前" if anchor == "right" else "后",
                                     word=word, inserted=new))
                    break
        # Repeated anchors such as the closing :: need more than one adjacent token.
        for width in range(0 if old and not context else 1, 4):
            left = min(width,i) if direction == "left" or j == len(a) else 0
            right = min(width-left,len(a)-j)
            before, after = a[i-left:i], a[j:j+right]
            window = before + old + after
            if not window:
                continue
            pattern = boundary + sep.join(re.escape(x) for x in window) + end
            if len(re.findall(pattern, source)) == 1:
                new = before + new + after
                break
        else:
            return None
        operation = {"pattern": pattern, "replacement": ", ".join(new).replace("\\", "\\\\")}
        operations.append(operation)
        if m == n:
            deletions.append(operation)
    # A move can insert a copy of a token that a later global deletion would also remove.
    for order in (operations, deletions + [op for op in operations if op not in deletions]):
        rule = {"regexReplaces": order}
        if TOKEN(v2.apply_tag_diff(source, rule)) == b:
            return rule
    return None


def matches_edge(edge, before, after):
    word = edge["word"]
    if before.count(word) != 1 or after.count(word) != 1:
        return False
    block = tuple(w.replace("_", " ") for w in edge["inserted"])
    start = after.index(word) + (1 if edge["edge"] == "后" else -len(block))
    return start >= 0 and after[start:start+len(block)] == block


def style_rule(pairs, current, edges):
    """Retry only if the same style edge and edit work across the entire group."""
    if not edges or not pairs:
        return
    previous = [TOKEN(v2.apply_tag_diff(a, current)) == TOKEN(b) for a,b in pairs]
    if all(previous):
        return
    source, target = pairs[0]
    # Legacy captions sometimes spell alphabetic word separators as spaces.
    # Never convert numeric/weight separators or accept a normalized request.
    spelling = dict(pattern=r"(?<=[A-Za-z])_(?=[A-Za-z])", replacement=" ")
    best = sum(previous)
    result = None
    for prefix in ([], [spelling]):
        start = v2.apply_tag_diff(source, {"regexReplaces":prefix})
        if prefix and start == source:
            continue
        for side in ("left", "right"):
            used = []
            rule = anchored(start, target, side, edges=edges, used=used)
            if not rule or not used:
                continue
            rule["regexReplaces"] = prefix + rule["regexReplaces"]
            exact = 0
            for (a,b), passed in zip(pairs, previous):
                before, after = words(a), words(b)
                if not all(matches_edge(edge, before, after) for edge in used):
                    break
                predicted = v2.apply_tag_diff(a, rule)
                if TOKEN(predicted) == TOKEN(b):
                    exact += 1
                elif passed or words(predicted) != after:
                    break
            else:
                if exact > best:
                    best, result = exact, (rule, used)
    return result


def literal_rules(source, target):
    """Try a repeated word edit inside a weighted tag or phrase, without touching longer words."""
    a, b = TOKEN(source), TOKEN(target)
    edits = {}
    for op, i, j, m, n in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if not (j-i == n-m or n == m):
            return
        for k, word in enumerate(a[i:j]):
            replacement = b[m+k] if n > m else ""
            if not any(c.isalnum() for c in word) or edits.setdefault(word, replacement) != replacement:
                return
    if not edits:
        return
    operations = []
    for word, replacement in edits.items():
        pattern = r"(?<![a-zA-Z0-9_])" + re.escape(word) + r"(?![a-zA-Z0-9_])"
        operations.append(dict(pattern=pattern, replacement=replacement.replace("\\", "\\\\")))
    yield {"regexReplaces": operations}
    if any(not value for value in edits.values()):
        # Drop one adjoining space only when removing a word between two spaces.
        clean = [dict(pattern=r"(?<= )" + re.escape(word) + " ", replacement="")
                 for word, value in edits.items() if not value]
        yield {"regexReplaces": clean + operations}


def spelling_rule(pairs):
    """Keep both spellings of the same edited tag block, e.g. 'blue_sky' and 'blue sky'."""
    rules = {}
    shape = None
    for source, target in pairs:
        a, b = TOKEN(source), TOKEN(target)
        edits = [(a[i:j], b[m:n]) for op,i,j,m,n in
                 SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op != "equal"]
        if len(edits) != 1 or not all(edits[0]):
            return None
        before, after = edits[0]
        normalized = [[v2.normalize_tag(word) for word in block] for block in (before, after)]
        if shape is not None and shape != normalized:
            return None
        shape = normalized
        key = tuple(before)
        if key not in rules:
            rule = anchored(source, target, "left")
            if not rule or len(rules) >= 2:
                return None
            rules[key] = rule["regexReplaces"][0]
    if len(rules) == 2:
        return {"regexReplaces": list(rules.values())}


def unique_insertions(pairs):
    """Move existing copies of inserted tags instead of adding a second copy."""
    source, target = pairs[0]
    a, b = TOKEN(source), TOKEN(target)
    if len(a) >= len(b):
        return
    inserted = set(b) - set(a)
    existing = set()
    for left, right in pairs:
        shared = inserted.intersection(TOKEN(left))
        if shared:
            counts = Counter(TOKEN(right))
            existing.update(word for word in shared if counts[word] == 1)
    if not existing:
        return
    remove = [dict(pattern=r"(?:^|(?<=[,，\n]))\s*" + re.escape(word) + r"(?=\s*(?:[,，\n]|$))",
                   replacement="") for word in sorted(existing)]
    for side in ("left", "right"):
        rule = anchored(source, target, side)
        if rule:
            yield {"regexReplaces": remove + rule["regexReplaces"]}


def block_rule(pairs, negative=False):
    """Keep the variable suffix. Match complete negative presets or a local edit span."""
    sep = r"[ \t]*[,，\n][ \t]*"
    replacements = {}
    for source,target in pairs:
        a,b = TOKEN(source), TOKEN(target)
        if a == b:
            continue
        tail = 0
        while tail < min(len(a),len(b)) and a[-tail-1] == b[-tail-1]:
            tail += 1
        i = 0
        if not negative:
            while i < min(len(a),len(b))-tail and a[i] == b[i]:
                i += 1
        old, new = a[i:len(a)-tail], b[i:len(b)-tail]
        if not old or (not negative and max(len(old),len(new)) > 24):
            return None
        prefix = r"^[ \t]*" if not i else r"(?<=[,，\n])[ \t]*"
        key = prefix + sep.join(re.escape(x) for x in old) + r"(?=[ \t]*(?:[,，\n]|$))"
        text = ", ".join(new).replace("\\", "\\\\")
        if key in replacements and replacements[key] != text:
            return None
        replacements[key] = text
    if not replacements or (not negative and len(replacements)>1):
        return None
    if negative and len(set(replacements.values())) != 1:
        return None
    pattern = "|".join(sorted(replacements,key=len,reverse=True))
    return {"regexReplaces":[dict(pattern=pattern,replacement=next(iter(replacements.values())))]}


def prompt_rule(pairs, negative=False):
    """Fit a single reusable rule, never a different override for each row."""
    if all(TOKEN(a) == TOKEN(b) for a,b in pairs):
        return {}, 0
    choices = []
    for a,b in pairs:
        if TOKEN(a) == TOKEN(b):
            continue
        plain = studio.plain_recipe(a, b)
        if plain and plain not in choices:
            choices.append(plain)
        if len(choices) >= 3:
            break
    for a,b in pairs[:2]:
        for side in ("left", "right"):
            rule = anchored(a,b,side)
            if rule and rule not in choices:
                choices.append(rule)
    span = block_rule(pairs,negative)
    if span:
        choices.append(span)
    def misses(rule):
        return sum(TOKEN(v2.apply_tag_diff(a,rule)) != TOKEN(b) for a,b in pairs)
    def candidates():
        yield from choices
        if not negative:
            for a,b in pairs[:2]:
                yield from literal_rules(a,b)
                for side in ("left","right"):
                    yield anchored(a,b,side,context=True)
            yield spelling_rule(pairs)
            yield from unique_insertions(pairs)
    best, count = {}, len(pairs) + 1
    for rule in candidates():
        if not rule:
            continue
        errors = misses(rule)
        if errors < count:
            best, count = rule, errors
        if not count:
            return best, 0
    return best, min(count, len(pairs))


def propose(rows, slots, source, tmp):
    plan = []
    errors = 0
    for k, slot in enumerate(slots):
        if k == source:
            plan.append(dict(studio.BASE, id=str(slot)))
            continue
        src, dst = rows[0][source], rows[0][k]
        params = {key: True for key in studio.SCALAR | VIBE
                  if src[1].get(key) != dst[1].get(key)}
        # Derive scalar and Vibe overrides with the exact importer; prompts are fitted below.
        variant = studio.make_variant({"params": params}, src, (src[0],dst[1],dst[2]), tmp)
        variant.update(id=str(slot), order=k+1, name=f"{slot} 号")
        for attr, key in (("prompt", "promptDiff"), ("negative", "negativeDiff")):
            rule, misses = prompt_rule([(row[source][0][attr],row[k][0][attr]) for row in rows], attr=="negative")
            if rule:
                variant[key] = rule
            errors += misses
        plan.append(variant)
    return plan, errors


def validate(store, row, plan, source, cells=None):
    case = dict(id="dry", template=row[source][0])
    ordered = [plan[source]] + [v for j,v in enumerate(plan) if j != source]
    cells = cells or {}
    run = store._plan_run_cells({"cases":[case],"variants":ordered,"cells":{"dry":cells}}, skip_completed=False)
    failures = {}
    by_id = {v["variantId"]:v for v in run["byVariant"]}
    for j, var in enumerate(plan):
        info = by_id[var["id"]]
        try:
            studio.validate_request(store, case, var, row[j], cells.get(var["id"], {}))
        except (ValueError, OSError, TypeError, KeyError) as exc:
            failures[j] = str(exc)[:180]
        else:
            if not info["runnable"]:
                failures[j] = "无有效变化" if info["skippedNoOp"] else "与其他列重复"
    return failures


def override_evidence(e, i, source, j, original, predicted, target):
    """Only explain discrepancies here. The final request comparison remains exact."""
    actual, expected = words(predicted), words(target)
    if TOKEN(predicted) == TOKEN(target):
        return None
    if actual == expected:
        return dict(reason="下划线与空格")
    base = words(original)
    if len(actual) > len(expected):
        # Only a single contiguous omission, with every other tag in order.
        at = next((k for k,(a,b) in enumerate(zip(actual,expected)) if a != b), len(expected))
        end = at + len(actual) - len(expected)
        if actual[end:] != expected[at:]:
            return None
        block = actual[at:end]
        width = len(block)
        if (any(actual[k:k+width] == block for k in range(at-width+1))
                and sum(base[k:k+width] == block for k in range(len(base)-width+1)) == 2
                and all(base.count(w) == actual.count(w) == 2 and expected.count(w) == 1 for w in block)):
            return dict(reason="底图重复词去重", word=", ".join(block))
        # A plain action word can be suppressed by a newly added case/weight variant.
        word = block[0]
        if (width != 1 or base.count(word) != 1 or actual.count(word) != 1
                or not word.strip() or any(c in word for c in "{}[]:")):
            return None
        kept = [w for w in expected if w.strip("{[").rstrip("}]").casefold() == word.casefold()]
        if len(kept) != 1 or kept[0] in base:
            return None
        inner = kept[0]
        while len(inner) >= 2 and (inner[0], inner[-1]) in (("{","}"), ("[","]")):
            inner = inner[1:-1]
        if inner.casefold() != word.casefold():
            return None
        name, tags = review.action_tags(e, i, j, review.ACTION_ROOT, source=source)
        if tags.count(word.lower()) == 1:
            return dict(reason="加权词去重" if inner != kept[0] else "大小写去重",
                        word=word, retained=kept[0], action=name)
        return None
    # A removed prefix tag may survive at a later position in the action node.
    # Require exactly one extra tag and the same remaining sequence, including weights.
    if len(expected) != len(actual) + 1:
        return None
    at = next((k for k,(a,b) in enumerate(zip(actual,expected)) if a != b), len(actual))
    word = expected[at]
    if (expected[:at] + expected[at+1:] != actual
            or base.count(word) != 1 or not word.strip() or any(c in word for c in "{}[]:")):
        return None
    name, tags = review.action_tags(e, i, j, review.ACTION_ROOT, source=source)
    if word in actual:
        # Both occurrences must align with the same action node and neighbours.
        positions = [k for k,w in enumerate(expected) if w == word]
        offsets = [k for k,w in enumerate(tags) if w == word.lower()]
        if len(positions) != 2 or len(offsets) != 2:
            return None
        a,b = positions
        x,y = offsets
        if (min(a,x) > 0 and b+1 < len(expected) and y+1 < len(tags)
                and tuple(t.lower() for t in expected[a-1:b+2]) == tags[x-1:y+2]):
            return dict(reason="动作节点重复词", action=name, word=word, context=tags[y-1:y+2])
        return None
    context = review.action_anchor(tags, word.lower(), review.words(original), review.words(target))
    if not context:
        return None
    return dict(reason="动作节点同词", action=name, word=word, context=context,
                fromPosition=base.index(word)+1, toPosition=at+1,
                spelling=TOKEN(predicted) != TOKEN(target)[:at] + TOKEN(target)[at+1:])


def history_cells(e, i, row, plan, source, failures):
    original = row[source][0]["prompt"]
    entries = []
    for j in failures:
        if j == source or not plan[j].get("promptDiff"):
            continue
        predicted = v2.apply_tag_diff(original, plan[j]["promptDiff"])
        target = row[j][0]["prompt"]
        evidence = override_evidence(e, i, source, j, original, predicted, target)
        if evidence:
            urls = review.images(e, i)
            entries.append(dict(batch=i, seed=row[source][0]["seed"], slot=e["slots"][j],
                                sourceImage=urls[source], targetImage=urls[j],
                                cellOverride={"prompt":target}, **evidence))
    return entries


def choose(store, rows, slots, tmp):
    candidates = []
    for source in range(len(slots)):
        plan, misses = propose(rows, slots, source, tmp)
        issues = [validate(store,row,plan,source) for row in rows]
        custom = sum(bool(v.get(k,{}).get("regexReplaces")) for v in plan for k in KEYS[:2])
        score = (sum(map(bool, issues)), sum(map(len, issues)), misses, custom, source)
        candidates.append((score, plan))
        if not any(score[:-1]):
            break
    score, plan = min(candidates, key=lambda c:c[0])
    return score[-1], plan


def check_group(directory, key, slots, size, sample_indices, save):
    path = directory / (key+".pack")
    with TemporaryDirectory(prefix="compare_dry_") as name:
        store = v2.CompareV2Store(root=name)
        tmp = Path(name)
        def load(raw):
            return [image(meta,directory) for meta in raw]
        training = []
        def train(points):
            last = max(points)
            for i, raw in enumerate(pack.read_pack(path)):
                if i in points:
                    training.append(load(raw))
                if i == last:
                    break
            return choose(store, training, slots, tmp)
        train_points = set(sample_indices)
        source, plan = train(train_points)
        best = evaluate(directory, path, slots, source, plan, store, size)
        # Retry only failing recipes. Include counterexamples and recheck the whole group.
        for _ in range(2):
            failed = best["failed"]
            if not failed:
                break
            points = {failed[i] for i in jobs.sample_indices(len(failed), 5)} - train_points
            if not points:
                break
            train_points.update(points)
            source, plan = train(points)
            if source == best["source"] and plan == best["plan"]:
                break
            result = evaluate(directory, path, slots, source, plan, store, size)
            if (len(result["failed"]),result["cells"]) < (len(failed),best["cells"]):
                best = result
            else:
                break
        if best["failed"] and any("input" in k for col in best["counts"] for k in col):
            for alt in range(len(slots)):
                if alt == best["source"]:
                    continue
                other, _ = propose(training, slots, alt, tmp)
                attempt = evaluate(directory, path, slots, alt, other, store, size)
                if (len(attempt["failed"]),attempt["cells"]) < (len(best["failed"]),best["cells"]):
                    best = attempt
                if not best["failed"]:
                    break
        audit.write(save, jobs.canonical(best))
        return len(best["failed"])


def evaluate(directory, path, slots, source, plan, store, size, *, history=None):
    def load(raw):
        return [image(meta,directory) for meta in raw]
    counts = [Counter() for _ in slots]
    failures = []
    examples = {}
    overrides = []
    total = 0
    for i, raw in enumerate(pack.read_pack(path)):
        row = load(raw)
        errors = validate(store, row, plan, source)
        if errors and history is not None:
            entries = history_cells(history, i, row, plan, source, errors)
            if entries and len(entries) == len(errors):
                cells = {str(x["slot"]): {"cellOverride": x["cellOverride"]} for x in entries}
                # Re-plan the entire batch, including duplicate and no-op checks.
                errors = validate(store, row, plan, source, cells)
                if not errors:
                    overrides.extend(entries)
        total += 1
        if errors:
            failures.append(i)
        for j, error in errors.items():
            counts[j][error] += 1
            examples.setdefault(f"{j}:{error}", i)
    if total != size:
        raise ValueError("批数不一致")
    plan = json.loads(json.dumps(plan))
    for v in plan:
        vibe = v.get("vibeOverride", {})
        if vibe.get("paths"):
            vibe["paths"] = [Path(p).name for p in vibe["paths"]]
    result = dict(source=source, plan=plan, counts=counts, failed=failures, examples=examples,
                  total=total, cells=sum(sum(c.values()) for c in counts))
    if overrides:
        result["historyOverrides"] = overrides
    return result


def retry_history(directory, key, e, result):
    # Keep generic checkpoints independent of external action nodes. Recheck evidence
    # on each run and never put a historical prompt into the shared variant.
    if not result["failed"]:
        return result
    path = directory / (key+".pack")
    plan = [dict(v) for v in result["plan"]]
    source = result["source"]
    anchors = []
    edges = style_edges(e.get("artist"))
    if edges and any("input" in msg for col in result["counts"] for msg in col):
        prompts = [[image(m, directory)[0]["prompt"] for m in raw] for raw in pack.read_pack(path)]
        for j, var in enumerate(plan):
            if j == source or not any("input" in msg for msg in result["counts"][j]):
                continue
            attempt = style_rule([(row[source], row[j]) for row in prompts], var.get("promptDiff"), edges)
            if attempt:
                var["promptDiff"], used = attempt
                anchors.extend(dict(slot=e["slots"][j], **edge) for edge in used)
    if not anchors and len(result["failed"]) == result["total"]:
        return result
    with TemporaryDirectory(prefix="compare_history_") as name:
        tmp = Path(name)
        if any(v.get("vibeOverride", {}).get("paths") for v in plan):
            first = [image(m, directory) for m in next(pack.read_pack(path))]
            restored, _ = propose([first], e["slots"], source, tmp)
            for var, fresh in zip(plan, restored, strict=True):
                paths = fresh.get("vibeOverride", {}).get("paths", [])
                if [Path(p).name for p in paths] != var.get("vibeOverride", {}).get("paths", []):
                    raise ValueError("Historical reference mismatch")
                if paths:
                    var["vibeOverride"]["paths"] = paths
        checked = evaluate(directory, path, e["slots"], source, plan, v2.CompareV2Store(root=tmp),
                           e["batches"], history=e)
        if anchors:
            if len(checked["failed"]) + len({x["batch"] for x in checked.get("historyOverrides", [])}) >= checked["total"]:
                return result
            checked["styleAnchors"] = anchors
        return checked


def training_set(e):
    points = set(jobs.sample_indices(e["batches"],5))
    seen = set()
    for i,s in enumerate(e["samples"]):
        origin = s.get("original")
        if origin and origin not in seen:
            points.add(i)
            seen.add(origin)
    return points


def run(out, workers):
    data = review.read_data(out/"gallery_folded.html")
    stamp = pack.pack(out,data)
    directory = out / "recipe_cache"
    started = time.monotonic()
    pending = {}
    files = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for e in data:
            key = pack.token(e, stamp)
            save = directory / f"{key}.v{VERSION}.result"
            prior = directory / f"{key}.v4.result"
            if VERSION == 5 and not save.exists() and prior.exists():
                previous = prior.read_text("utf-8")
                if not json.loads(previous)["failed"]:
                    audit.write(save, previous)
            files[e["id"]] = save
            if not save.exists():
                future = pool.submit(check_group,directory,key,e["slots"],e["batches"],training_set(e),save)
                pending[future] = e
        for n, future in enumerate(as_completed(pending),1):
            e = pending[future]
            failed = future.result()
            if n%20 == 0 or e["batches"]>1000:
                print(n, "/", len(pending), e["id"][:8],failed,"/",e["batches"],"failed",round(time.monotonic()-started,1),flush=True)
    results = {}
    for e in data:
        raw = json.loads(files[e["id"]].read_text("utf-8"))
        results[e["id"]] = retry_history(directory, pack.token(e, stamp), e, raw)
    audit.write(out/"recipe_checks.json",jobs.canonical(results))
    print(len(results),sum(r["total"] for r in results.values()),sum(not r["failed"] for r in results.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=jobs.DEFAULT_OUT)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    out = args.out.resolve()
    with closing(sqlite3.connect(out/"scan.lock",timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        run(out,args.workers)
