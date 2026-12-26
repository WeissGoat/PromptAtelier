"""Resolve the node ranges needed by an experiment, once per source, before planning cells."""
from __future__ import annotations

import hashlib
import json
import re
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from yaml import YAMLError

from tags_machine_core.compose_contracts.sources import node_content_hash
from tags_machine_core.nodes.path_guard import contained_path
from tags_machine_core.nodes.reader import NodeReader
from tags_machine_core.nodes.role_paths import role_roots
from tags_machine_core.prompt_syntax import tokenize
from .compare_positions import matches, section
from .history_index import read_png_text_chunks_fast


def references(chunks):
    core = chunks.get("tags_machine_core")
    if not isinstance(core, dict):
        return {}
    result = {}
    for item in [*(core.get("nodes") or []), *(core.get("random_nodes") or [])]:
        if not isinstance(item, dict):
            continue
        data = item.get("candidate") or item
        if not isinstance(data, dict):
            continue
        role = item.get("role") or data.get("role")
        ref = data.get("ref") or data.get("relative") or data.get("name") or data.get("id")
        if role in ("artist", "character", "action", "background") and ref:
            result.setdefault(role, []).append({"ref": str(ref), "hash": data.get("content_hash")})
    return result


def required(variants):
    keys = set()
    for v in variants:
        for edit in (v.get("promptDiff") or {}).get("positionEdits") or []:
            if isinstance(edit, dict):
                for target in (edit.get("to"), edit.get("from")):
                    if isinstance(target, dict):
                        key = section(target)
                        if isinstance(key, str) and key not in ("prompt", "phrase"):
                            keys.add(key)
    return keys


def normal(word):
    value = re.sub(r"[\s_]+", " ", word.strip().casefold())
    value = re.sub(r"^-?\d+(?:\.\d+)?::|(?<=\w)::$", "", value)
    return value.strip("{}[] ")


def span(seq, line):
    if not line:
        return None
    exact = matches(seq, line)
    if exact:
        return [exact[0], exact[0]+len(line)] if len(exact) == 1 else None
    # Node prefixes and suffixes must both survive trimming. Do not pick
    # the first occurrence of a repeated delimiter such as "::".
    if len(line) < 3:
        return None
    options = []
    for lo in matches(seq, line[:1]):
        for hi in matches(seq, line[-1:], lo+1, min(len(seq), lo+len(line)+4)):
            sample = seq[lo:hi+1]
            score = SequenceMatcher(None, line, sample, autojunk=False).ratio()
            if score >= .7:
                options.append((score, [lo, hi+1]))
    options.sort(reverse=True)
    if options and (len(options) == 1 or options[0][0] > options[1][0]):
        return options[0][1]
    return None


def trait_start(seq, traits, lo, hi):
    # Prefer the longest contiguous surviving run. Some legacy actions
    # suppress all but one attribute. Equal matches are ambiguous.
    candidates = []
    for i in range(lo, hi):
        if seq[i] not in traits:
            continue
        k = traits.index(seq[i])
        count = 1
        while i+count < hi and k+count < len(traits) and seq[i+count] == traits[k+count]:
            count += 1
        candidates.append(((k, -count), i))
    candidates.sort()
    if candidates and (len(candidates) == 1 or candidates[0][0] != candidates[1][0]):
        return candidates[0][1]
    return None


def background_start(seq, blocks, left, end):
    starts = set()
    for block in blocks:
        if not block:
            continue
        cursor = end
        for word in reversed(block):
            if cursor > left and word == seq[cursor-1]:
                cursor -= 1
        if cursor < end and seq[cursor] == block[0] and seq[end-1] == block[-1]:
            starts.add(cursor)
    return min(starts, default=end) if len(starts) <= 1 else None


_NODE_FILES = ("tags.txt", "node.yaml", "meta.yaml")


@lru_cache(maxsize=32)
def _category_folders(root, modified):
    # Do not probe every single legacy node as a potential parent for
    # every missing action. The directory timestamp changes with its children.
    return tuple(p for p in root.iterdir() if p.is_dir()
                 and not any((p / leaf).is_file() for leaf in _NODE_FILES))


@lru_cache(maxsize=2048)
def _node(path, stamp, expected):
    node = NodeReader().read(path)
    if expected and node_content_hash(node) != expected:
        return [], []
    lines = node.positive_texts() or [", ".join(parts) for parts in node.tags.values()]
    if node.kind == "character" and "legacy" not in node.tags and node.tags:
        # Structured character sections have independent names. Treating
        # the second (often copyright) field as the traits would misplace edits.
        sections = (
            {"character", "identity", "copyright", "role"},
            {"hair", "eyes", "face", "ears", "headwear", "body", "skin", "traits"},
            {"upper_clothes", "lower_clothes", "full_body_clothes", "legwear", "feet", "accessories", "clothing"},
        )
        lines = [", ".join(t for k, tags in node.tags.items() if k in keys for t in tags) for keys in sections]
    extra = []
    txt = path/"tags.txt"
    if txt.is_file():
        for line in txt.read_text("utf-8-sig").splitlines():
            if line.strip().startswith("tag_node"):
                fields = tokenize(line).texts()
                if len(fields) > 3 and fields[2] == "node_background":
                    extra.append([normal(t) for t in fields[3:]])
    return [[normal(t) for t in tokenize(line, protect_choices=True).texts()] for line in lines], extra


@lru_cache(maxsize=4096)
def _source_nodes(path, modified, size):
    chunks = read_png_text_chunks_fast(path, before_idat=True)
    params = json.loads(chunks.get("Comment") or "{}")
    if not isinstance(params, dict):
        return None
    v4 = params.get("v4_prompt") or {}
    caption = v4.get("caption") if isinstance(v4, dict) else {}
    prompt = (caption.get("base_caption") if isinstance(caption, dict) else None) or params.get("prompt")
    if not isinstance(prompt, str):
        return None
    names = {k: chunks[k] for k in ("action", "character", "background") if chunks.get(k)}
    return params.get("seed"), prompt, names


class Resolver:
    def __init__(self, design_root, artist=None, legacy_design_root=None, resolve_image=None):
        self.resolve_image = resolve_image
        self.legacy = Resolver(legacy_design_root) if legacy_design_root else None
        self.root = Path(design_root).resolve() if design_root else None
        self.artist = artist or {}
        self.paths = {}
        self.parents = {}

    def find(self, role, name):
        if not self.root or not name or not isinstance(name, str):
            return None
        raw = Path(name)
        if ".." in raw.parts or raw.name in ("", "."):
            return None
        roots = role_roots(self.root, role)
        # CompareArtist.nodeRef also stores absolute paths. Check them
        # against the configured role roots before touching the filesystem.
        if raw.anchor and not any(raw.is_relative_to(root) for root in roots):
            return None
        if raw.name in ("tags.txt", "node.yaml", "meta.yaml"):
            raw = raw.parent
        paths = [raw] if raw.anchor else [self.root/raw] + [base/raw for base in roots]
        if len(raw.parts) == 1 and not any(p.is_dir() for p in paths):
            if role not in self.parents:
                self.parents[role] = [p for root in roots if root.is_dir()
                                      for p in _category_folders(root, root.stat().st_mtime_ns)]
            paths = [p/raw for p in self.parents[role]]
        found = set()
        for p in paths:
            if not p.is_dir():
                continue
            # The workspace action category tree uses managed directory
            # junctions. Honor its logical role path, just as NodeWorkspace does.
            if not any(p.is_relative_to(root) and p != root and contained_path(root, p) for root in roots):
                continue
            path = p.resolve()
            if any((path / leaf).is_file() and (path / leaf).resolve().is_relative_to(path)
                   for leaf in _NODE_FILES):
                found.add(path)
        return next(iter(found)) if len(found) == 1 else None

    def read(self, case, role):
        node_refs = case.get("nodeRefs") or case.get("template", {}).get("nodeRefs") or {}
        if self.legacy and role != "artist" and not node_refs:
            lines, backgrounds = self.legacy.read(case, role)
            if lines:
                return lines, backgrounds
        refs = node_refs.get(role, [])
        if len(refs) > 1:
            return [], []
        ref = refs[0] if refs else {}
        name = ref.get("ref") or case.get(role)
        if role == "artist":
            name = self.artist.get("nodeRef") or self.artist.get("name") or name
        if not isinstance(name, str) or not name:
            return [], []
        key = (role, name, ref.get("hash"))
        if key not in self.paths:
            try:
                path = self.find(role, name)
                if not path and role == "artist" and Path(name).name == self.artist.get("name") and name != self.artist.get("name"):
                    path = self.find(role, self.artist["name"])
                if path:
                    stamp = tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in
                                  (path/"tags.txt", path/"node.yaml", path/"meta.yaml") if p.is_file())
                    self.paths[key] = _node(path, stamp, ref.get("hash"))
            except (OSError, ValueError, RuntimeError, YAMLError):
                pass
            self.paths.setdefault(key, ([], []))
        return self.paths[key]

    def _recover_names(self, case, keys):
        # Older migrations kept the path and final request, sometimes omitting
        # the action name. Only consult a registered source for a requested role.
        template = case.get("template") or {}
        if not self.resolve_image or case.get("nodeRefs") or template.get("nodeRefs"):
            return
        needed = {key.split(".")[0] for key in keys} - {"artist"}
        path = (template.get("sourceImage") or {}).get("sourcePath")
        if not isinstance(path, str) or not path or not any(not case.get(k) for k in needed):
            return
        try:
            target = self.resolve_image(path)
            if target.suffix.lower() != ".png":
                return
            stat = target.stat()
            info = _source_nodes(target, stat.st_mtime_ns, stat.st_size)
        except (OSError, ValueError, RuntimeError):
            return
        if not info or info[0] is None or info[:2] != (template.get("seed"), template.get("prompt")):
            return
        for role in needed:
            if not case.get(role) and info[2].get(role):
                case[role] = info[2][role]

    def prepare(self, case, keys, moves=()):
        self._recover_names(case, keys)
        template = case.get("template") or {}
        prompt = template.get("prompt") or ""
        signature = json.dumps([
            prompt, self.artist.get("name"), self.artist.get("nodeRef"), sorted(keys), sorted(moves),
            str(self.root), str(self.legacy.root) if self.legacy else None,
            case.get("nodeRefs") or template.get("nodeRefs"),
            *(case.get(role) for role in ("artist", "action", "character", "background")),
        ], ensure_ascii=False, sort_keys=True)
        version = hashlib.sha256(signature.encode()).hexdigest()
        if version == case.get("positionLayoutKey") and "positionLayout" in case:
            return
        tokens = tokenize(prompt, protect_choices=True).texts()
        seq = [normal(w) for w in tokens]
        self._align(case, seq, keys)
        case["positionLayoutKey"] = version
        case.pop("positionMoveLayouts", None)
        # A moved block can interrupt a node or look like its suffix. Verify
        # the source and destination against the remaining text in that case.
        for block in moves:
            hits = matches(tokens, list(block))
            if len(hits) != 1:
                continue
            start = hits[0]
            sample = dict(case)
            self._align(sample, seq[:start] + seq[start+len(block):], keys)
            case.setdefault("positionMoveLayouts", {})[f"{start}:{len(block)}"] = sample["positionLayout"]

    def _align(self, case, seq, keys):
        layout = {}
        case["positionLayout"] = layout
        artist, _ = self.read(case, "artist")
        for i, line in enumerate(artist[:3], 1):
            if hit := span(seq, line):
                layout[f"artist.{i}"] = hit
        if not keys - {"artist.1", "artist.2", "artist.3"}:
            return
        left = layout.get("artist.2", layout.get("artist.1", [0, 0]))[1]
        right = layout.get("artist.3", [len(seq)])[0]
        action, backgrounds = [], []
        if keys & {"action.main", "background"}:
            action, backgrounds = self.read(case, "action")
            if action and (hit := span(seq, action[0])):
                layout["action.main"] = hit
            if case.get("background") or (case.get("nodeRefs") or case["template"].get("nodeRefs") or {}).get("background"):
                blocks, _ = self.read(case, "background")
                backgrounds = backgrounds + blocks
            if not keys.intersection({"background", "character.name", "character.traits", "character.outfit"}) and "action.main" in layout:
                return
        chars, _ = self.read(case, "character")
        for key, line in zip(("character.name", "character.traits", "character.outfit"), chars):
            if hit := span(seq, line):
                layout[key] = hit
        if len(chars) < 2:
            return
        start = trait_start(seq, chars[1], left, right)
        if start is None:
            return
        if "character.traits" not in layout:
            layout["character.traits.before"] = [start, start]
        stop = background_start(seq, backgrounds, left, start)
        if stop is None:
            return
        if stop < start:
            layout["background"] = [stop, start]
        if action and "action.main" not in layout and "artist.2" in layout and left < stop:
            # A cropped action may end before the background/character.
            # Require independent ordered evidence for the action itself.
            segment = seq[left:stop]
            matched = sum(m.size for m in SequenceMatcher(None, action[0], segment, autojunk=False).get_matching_blocks())
            if matched >= min(3, len(action[0])) and matched >= len(segment) * .5:
                layout["action.main"] = [left, stop]
