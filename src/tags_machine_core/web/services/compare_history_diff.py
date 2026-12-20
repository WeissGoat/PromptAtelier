"""Pair historical Custom Compare images and group their prompt and parameter differences."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from yaml import YAMLError

from tags_machine_core.compose_contracts.sources import node_content_hash
from tags_machine_core.nodes.reader import NodeReader
from tags_machine_core.style_lab.metadata import resolve_actual_prompts
from tags_machine_core.style_lab.tokens import tokenize
from tags_machine_core.verification.image_params import read_image_parameters


# Sample identity, provenance, and duplicated prompt representations.
OMIT = {
    "seed", "signed_hash", "prompt", "uc", "negative_prompt", "v4_prompt",
    "v4_negative_prompt", "actual_prompts", "n_samples", "stream", "target",
    "comfyui_prompt", "comfyui_negative_prompt",
}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def tags(text):
    return [" ".join(word.replace("_", " ").casefold().split()) for word in tokenize(text).texts()]


def unweighted(word):
    """Strip whole-token emphasis only. A mixed weighted group stays a single token."""
    weighted = re.fullmatch(r"-?\d+(?:\.\d+)?::(.+)::", word)
    if weighted:
        word = weighted.group(1).strip()
    while len(word) > 2 and (word[0], word[-1]) in {("{", "}"), ("[", "]")}:
        word = word[1:-1].strip()
    return word


@lru_cache(maxsize=512)
def node_words(ref, expected_hash):
    try:
        node = NodeReader().read(ref)
    except (OSError, ValueError, YAMLError) as exc:
        return (), str(exc)
    if expected_hash and node_content_hash(node) != expected_hash:
        return (), "当前角色节点与历史版本不符"
    positive = [line for section in node.tags.values() for line in section]
    positive.extend(fragment.text for fragment in node.prompt.positive)
    negative = list(node.negative_prompt) + [fragment.text for fragment in node.prompt.negative]
    return [{unweighted(word) for line in lines for word in tags(line)} for lines in (positive, negative)], None


@dataclass
class Sample:
    path: Path
    artist: str
    backend: str
    seed: int
    prompts: dict
    params: dict
    words: list
    nodes: list
    warnings: list


def compact(value):
    # Keep reference images and large workflow payloads out of reports.
    if len(canonical(value)) > 1200:
        return {"sha256": digest(value)}
    return value


def read_sample(path):
    return sample_from_metadata(path, read_image_parameters(path))


def sample_from_metadata(path, meta):
    chunks = meta["png_text"]
    core = chunks.get("tags_machine_core") or {}
    p = resolve_actual_prompts(meta["parameters"])
    refs = core.get("nodes") or []
    artist = next((n.get("ref") or n.get("id") for n in refs if n.get("role") == "artist"), None)
    artist = artist or chunks.get("artist_path") or chunks.get("artist")
    if not artist or p.get("seed") is None:
        raise ValueError("缺少画风或实际 seed")
    params = {k: compact(v) for k, v in p.items() if k not in OMIT}
    backend = core.get("backend") or p.get("backend") or ("novelai" if "Comment" in chunks else "unknown")
    model = core.get("model") or p.get("model_name") or chunks.get("Source")
    if model:
        params["model"] = model
    prompts = {}
    for key, block_key, flat in [("正面", "v4_prompt", "prompt"), ("负面", "v4_negative_prompt", "uc")]:
        block = p.get(block_key) or {}
        caption = block.get("caption") or {}
        text = caption.get("base_caption", p.get(flat))
        if backend == "comfyui":
            actual_key = "comfyui_prompt" if key == "正面" else "comfyui_negative_prompt"
            text = p.get(actual_key, p.get("negative_prompt") if key == "负面" else text)
        elif key == "负面" and text is None:
            text = p.get("negative_prompt")
        if isinstance(text, str):
            prompts[key] = tags(text)
        captions = caption.get("char_captions") or []
        if block:
            params[block_key + ".角色框数"] = len(captions)
        for index, item in enumerate(captions, 1):
            channel = f"{key}·角色框{index}"
            prompts[channel] = tags(item.get("char_caption") or "")
            if "centers" in item:
                params[channel + ".位置"] = item["centers"]
        params.update({f"{block_key}.{k}": compact(v) for k, v in block.items() if k != "caption"})
    if "正面" not in prompts:
        raise ValueError("缺少实际正面提示词")

    words = [set(), set()]
    nodes, warnings = [], []
    for ref in refs:
        if ref.get("role") != "character":
            continue
        location = ref.get("ref")
        if not location:
            warnings.append("角色节点缺少路径")
            continue
        nodes.append(location)
        vocabulary, error = node_words(location, ref.get("content_hash"))
        if error:
            warnings.append(f"保留该节点词差：{location} ({error})")
            continue
        for target, vocab in zip(words, vocabulary):
            target.update(vocab)
        if not ref.get("content_hash"):
            warnings.append(f"无历史哈希，按当前节点匹配：{location}")
    if not nodes:
        warnings.append("没有可读取的角色节点引用")
    return Sample(path, str(artist), backend, int(p["seed"]), prompts, params, words, nodes, warnings)


def prompt_diff(left, right):
    added = sorted((Counter(right) - Counter(left)).elements())
    removed = sorted((Counter(left) - Counter(right)).elements())
    result = {}
    if added:
        result["+"] = added
    if removed:
        result["-"] = removed
    if not result and left != right:
        result["顺序"] = [left, right]
    return result


def position(index, length):
    """One-based offset from the nearer end, so unrelated middle text can vary."""
    return index + 1 if index + 1 <= length - index else index - length


def position_edits(left, right):
    # Fix the comparison direction for deterministic tie-breaking on repeated tags.
    reverse = left > right
    a, b = (right, left) if reverse else (left, right)
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    unmatched = [defaultdict(list), defaultdict(list)]
    for op, i, j, k, end in matcher.get_opcodes():
        if op != "equal":
            for idx in range(i, j):
                unmatched[0][a[idx]].append(idx)
            for idx in range(k, end):
                unmatched[1][b[idx]].append(idx)
    old, new = reversed(unmatched) if reverse else unmatched
    moves, removed, added = [], [], []
    for word in old.keys() | new.keys():
        before, after = old[word], new[word]
        for i, j in zip(before, after):
            moves.append([word, position(i, len(left)), position(j, len(right))])
        removed.extend([word, position(i, len(left))] for i in before[len(after):])
        added.extend([word, position(j, len(right))] for j in after[len(before):])
    return sorted(moves), sorted(removed), sorted(added)


def compare(left, right):
    raw, filtered, excluded = {}, {}, {}
    for channel in sorted(left.prompts.keys() | right.prompts.keys()):
        a = left.prompts.get(channel, [])
        b = right.prompts.get(channel, [])
        diff = prompt_diff(a, b)
        if not diff:
            continue
        raw[channel] = diff
        polarity = int(channel.startswith("负面"))
        retained, hidden = {}, {}
        # When a character tag occurs on both sides with different emphasis, the
        # weight change itself is evidence. Keep it, while hiding the name.
        reweighted = {unweighted(w) for w in diff.get("+", [])} & {unweighted(w) for w in diff.get("-", [])}
        moves, removed, added = position_edits(a, b)
        if moves:
            raw[channel]["移位"] = retained["移位"] = moves
        for sign, label, edits, vocabulary in (
            ("-", "删除位置", removed, left.words[polarity]),
            ("+", "插入位置", added, right.words[polarity]),
        ):
            if edits:
                raw[channel][label] = edits
            visible = []
            for word, pos in edits:
                body = unweighted(word)
                if body in vocabulary:
                    hidden.setdefault(sign, []).append(word)
                    if body not in reweighted:
                        continue
                    word = word.replace(body, "〈角色节点词〉")
                visible.append([word, pos])
            if visible:
                retained[label] = sorted(visible)
                retained[sign] = sorted(word for word, _ in visible)
        if retained:
            filtered[channel] = retained
        if hidden:
            excluded[channel] = hidden
    params = {}
    for key in sorted(left.params.keys() | right.params.keys()):
        before = left.params.get(key, "〈未记录〉")
        after = right.params.get(key, "〈未记录〉")
        if before != after:
            params[key] = [before, after]
    return raw, filtered, excluded, params


def prompt_side(changes, side):
    label = ("删除位置", "插入位置")[side]
    tokens = {}
    for channel, edits in changes.items():
        moved = sorted([word, positions[side]] for word, *positions in edits.get("移位", []))
        tokens[channel] = [edits.get(label, []), moved]
    return tokens


def side_key(sample, changes, params, side):
    """Describe this side of the comparison using only the values under test."""
    values = {key: ends[side] for key, ends in params.items()}
    return digest([sample.backend, sample.params.get("model"), prompt_side(changes, side), values])


def job_records(output):
    records = {}
    for path in sorted((output / ".web" / "jobs").glob("*.json")):
        if path.name.endswith(".request.json"):
            continue
        try:
            result = json.loads(path.read_text("utf-8")).get("result") or {}
        except (OSError, ValueError):
            continue
        if result.get("kind") == "compare" and result.get("output_dir"):
            path = Path(result["output_dir"])
            run_id = f"compares/{path.name}" if path.parent.name == "compares" else path.name
            records[run_id] = result
    return records


def analyse(output, run_name=None, *, jobs=None, run_dirs=None):
    jobs = job_records(output) if jobs is None else jobs
    report = {"runs": [], "experiments": {}}
    runs = run_dirs if run_dirs is not None else sorted(p for parent in (output, output / "compares")
                  for p in parent.glob("compare_*") if p.is_dir())
    for run in runs:
        run_id = run.relative_to(output).as_posix()
        if run_name and run_name not in (run.name, run_id):
            continue
        job = jobs.get(run_id, {})
        order = {}
        for item in job.get("items", []):
            for image in item.get("images", []):
                path = Path(image["path"])
                order[(path.parent.name, path.name)] = item["index"]
        info = {"run": run_id, "images": 0, "pairs": 0, "single": 0, "styleOnly": 0, "unreadable": 0,
                "failed": job.get("counts", {}).get("failed"), "issues": []}
        report["runs"].append(info)
        samples = defaultdict(list)
        for path in sorted(run.rglob("*.png")):
            info["images"] += 1
            try:
                sample = read_sample(path)
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                info["unreadable"] += 1
                info["issues"].append(f"{path.name}: {exc}")
                continue
            info["issues"].extend(sample.warnings)
            samples[(path.parent.relative_to(run).as_posix(), sample.seed)].append(sample)
        for (group, seed), group_samples in samples.items():
            by_artist = defaultdict(list)
            for sample in group_samples:
                by_artist[sample.artist].append(sample)
            if len(by_artist) > 1 and all(len(batch) == 1 for batch in by_artist.values()):
                info["styleOnly"] += 1
                continue
            for artist, batch in by_artist.items():
                if len(batch) < 2:
                    info["single"] += 1
                    continue
                def rank(sample):
                    return order.get((sample.path.parent.name, sample.path.name), sys.maxsize)
                ordered = sorted(batch, key=lambda s: (rank(s), s.path.name))
                first = ordered[0]
                basis = "任务中首个成功项" if all(rank(s) < sys.maxsize for s in batch) else "按文件名取首张（推定）"
                if basis.startswith("按文件名"):
                    first, *rest = sorted(batch, key=lambda s: s.path.name)
                else:
                    rest = ordered[1:]
                for other in rest:
                    info["pairs"] += 1
                    raw, filtered, excluded, params = compare(first, other)
                    left_key = side_key(first, filtered, params, 0)
                    right_key = side_key(other, filtered, params, 1)
                    key = digest([2, artist, sorted([left_key, right_key])])
                    baseline_side = "A" if left_key <= right_key else "B"
                    if key not in report["experiments"]:
                        if baseline_side == "B":
                            _, filtered, _, params = compare(other, first)
                        report["experiments"][key] = {
                            "artist": artist, "prompts": filtered, "params": params, "pairs": []}
                    exp = report["experiments"][key]
                    exp["pairs"].append({
                        "run": run_id, "group": group, "seed": seed, "basis": basis,
                        "left": str(first.path.absolute()), "right": str(other.path.absolute()),
                        "baselineSide": baseline_side,
                        "nodes": sorted(set(first.nodes + other.nodes)), "raw": raw, "excluded": excluded,
                    })
        info["issues"] = sorted(set(info["issues"]))
    return report
