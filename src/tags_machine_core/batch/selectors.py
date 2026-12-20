from __future__ import annotations

from tags_machine_core import background

import csv
import glob
import json
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from .models import PromptItem, SelectorSpec
from .spec_reader import resolve_path


class CharacterSelection(str):
    clothing: str | None = None

    def __new__(cls, ref: str, clothing: str | None = None):
        obj = super().__new__(cls, ref)
        obj.clothing = clothing
        return obj

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, CharacterSelection):
            return super().__eq__(other) and self.clothing == other.clothing
        if self.clothing is not None:
            return False
        return super().__eq__(other)

    def __hash__(self) -> int:
        return hash((super().__hash__(), self.clothing))

    def __repr__(self) -> str:
        if self.clothing:
            return f"CharacterSelection({super().__repr__()}, clothing={self.clothing!r})"
        return super().__repr__()


@dataclass(frozen=True)
class SelectorContext:
    base_dir: Path
    collections: dict[str, dict[str, list[Any]]]


def expand_selector(
    *,
    role: str,
    spec: SelectorSpec,
    context: SelectorContext,
    collection_stack: tuple[str, ...] = (),
) -> list[Any]:
    selector = spec.selector.strip()
    if selector == "explicit":
        if role == "artist":
            return [str(ref) for ref in spec.refs]
        if role == "character":
            items: list[Any] = []
            for ref in spec.refs:
                if isinstance(ref, (dict, Mapping)):
                    ref_str = str(resolve_ref(ref["ref"], context.base_dir))
                    clothing_val = ref.get("clothing") or ref.get("clothing_ref")
                    clothing_str = str(resolve_ref(clothing_val, context.base_dir)) if clothing_val else None
                    items.append(CharacterSelection(ref_str, clothing=clothing_str))
                else:
                    ref_str = str(resolve_ref(ref, context.base_dir))
                    if spec.clothing_map:
                        for clothing_item in spec.clothing_map:
                            clothing_str = str(resolve_ref(clothing_item, context.base_dir))
                            items.append(CharacterSelection(ref_str, clothing=clothing_str))
                    else:
                        items.append(ref_str)
            return items
        refs = [resolve_ref(ref, context.base_dir) for ref in spec.refs]
        if role == "background":
            for path in refs:
                background.entry(path.parent if path.is_file() else path)
        values = [str(path) for path in refs]
        return background.unique_refs(values) if spec.unique_backgrounds else values
    if selector == "folder":
        if not spec.root:
            raise ValueError("folder selector requires root")
        results = _discover_nodes(resolve_ref(spec.root, context.base_dir), spec)
        if role == "character" and spec.clothing_map:
            mapped: list[Any] = []
            for r in results:
                for c in spec.clothing_map:
                    mapped.append(CharacterSelection(r, clothing=str(resolve_ref(c, context.base_dir))))
            return mapped
        return results
    if selector == "collection":
        results = _expand_collection(role=role, spec=spec, context=context, collection_stack=collection_stack)
        if role == "background" and spec.unique_backgrounds:
            results = background.unique_refs(results)
        if role == "character" and spec.clothing_map:
            mapped: list[Any] = []
            for r in results:
                for c in spec.clothing_map:
                    mapped.append(CharacterSelection(r, clothing=str(resolve_ref(c, context.base_dir))))
            return mapped
        return results
    if selector == "glob":
        if not spec.pattern:
            raise ValueError("glob selector requires pattern")
        results = _glob_nodes(spec.pattern, context.base_dir, spec)
        if role == "character" and spec.clothing_map:
            mapped: list[Any] = []
            for r in results:
                for c in spec.clothing_map:
                    mapped.append(CharacterSelection(r, clothing=str(resolve_ref(c, context.base_dir))))
            return mapped
        return results
    if selector == "prompt_list":
        return [PromptItem.model_validate(item) for item in spec.items]
    if selector == "prompt_file":
        if not spec.path:
            raise ValueError("prompt_file selector requires path")
        return _read_prompt_file(resolve_path(spec.path, base_dir=context.base_dir), spec.format)
    raise ValueError(f"Unsupported selector: {selector}")


def resolve_ref(value: str | Path, base_dir: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else base_dir / path


def matching_directories(root: Path, spec: SelectorSpec) -> list[Path]:
    if not root.exists():
        raise FileNotFoundError(f"Selector root not found: {root}")
    if not root.is_dir():
        return []
    candidates = sorted((path for path in root.iterdir() if path.is_dir()), key=_natural_sort_key)
    return [path for path in candidates if background.visible(path) and not _excluded(path, spec) and _included(path, spec)]


def discover_nodes(root: Path, spec: SelectorSpec) -> list[str]:
    return _discover_nodes(root, spec)


def _expand_collection(
    *,
    role: str,
    spec: SelectorSpec,
    context: SelectorContext,
    collection_stack: tuple[str, ...],
) -> list[str]:
    if not spec.name:
        raise ValueError("collection selector requires name")
    collection_name = f"{role}s"
    collection_key = f"{collection_name}.{spec.name}"
    if collection_key in collection_stack:
        chain = " -> ".join([*collection_stack, collection_key])
        raise ValueError(f"Circular collection reference detected: {chain}")

    items = context.collections.get(collection_name, {}).get(spec.name, [])
    if not items:
        raise ValueError(f"Unknown {role} collection: {spec.name}")
    if role == "artist":
        return _dedupe(_expand_artist_collection_items(items))
    result: list[str] = []
    next_stack = (*collection_stack, collection_key)
    for item in items:
        result.extend(_expand_collection_item(role=role, item=item, base_spec=spec, context=context, stack=next_stack))
    return _dedupe(result)


def _expand_artist_collection_items(items: list[Any]) -> list[str]:
    result: list[str] = []
    for item in items:
        if isinstance(item, dict):
            raise ValueError("artist collections only support raw artist refs")
        result.append(str(item))
    return result


def _expand_collection_item(
    *,
    role: str,
    item: Any,
    base_spec: SelectorSpec,
    context: SelectorContext,
    stack: tuple[str, ...],
) -> list[str]:
    if isinstance(item, dict):
        if "collection" in item:
            ref = str(item["collection"]).strip()
            if not ref:
                raise ValueError("collection reference item requires collection")
            selector = SelectorSpec(selector="collection", name=ref)
            return [str(value) for value in expand_selector(role=role, spec=selector, context=context, collection_stack=stack)]
        if "selector" in item:
            selector = SelectorSpec.model_validate(item)
            return [str(value) for value in expand_selector(role=role, spec=selector, context=context, collection_stack=stack)]
        raise ValueError("collection item mapping requires selector or collection")
    return _discover_nodes(resolve_ref(str(item), context.base_dir), base_spec)


def _discover_nodes(root: Path, spec: SelectorSpec) -> list[str]:
    if not root.exists():
        raise FileNotFoundError(f"Selector root not found: {root}")
    if root.is_file():
        return [str(root)] if background.visible(root.parent) else []

    scan = background.ViewScan()
    views = scan.candidates(root, spec.recursive)
    candidates = views
    if candidates is None:
        candidates = [root]
        paths = root.rglob("*") if spec.recursive else root.iterdir()
        candidates.extend(path for path in paths if path.is_dir())

    result: list[str] = []
    for candidate in sorted(candidates, key=_natural_sort_key):
        if views is None and not background.visible(candidate):
            continue
        if _excluded(candidate, spec):
            continue
        if not _included(candidate, spec):
            continue
        if candidate != root and spec.include:
            result.extend(_discover_nodes(candidate, _child_discovery_spec(spec)))
            continue
        if views is not None:
            if not scan.is_member(candidate):
                continue
            scan.entry(candidate)
        if (views is not None and "tags.txt" in spec.node_files) or _has_node_file(candidate, spec.node_files):
            result.append(str(candidate))

    if spec.unique_backgrounds:
        result = background.unique_refs(result)
    if spec.shuffle:
        random.shuffle(result)
    if spec.limit is not None:
        result = result[: spec.limit]
    return _dedupe(result)


def _child_discovery_spec(spec: SelectorSpec) -> SelectorSpec:
    return spec.model_copy(update={"include": {}, "limit": None, "shuffle": False})


def _glob_nodes(pattern: str, base_dir: Path, spec: SelectorSpec) -> list[str]:
    resolved_pattern = pattern if Path(pattern).is_absolute() else str(base_dir / pattern)
    matches = sorted(glob.glob(resolved_pattern, recursive=True), key=_natural_sort_key)
    result: list[str] = []
    scan = background.ViewScan()
    for value in matches:
        path = Path(value)
        candidate = path.parent if path.is_file() else path
        found = scan.locate(candidate)
        if found:
            if found[1] not in found[2].items:
                continue
            scan.entry(candidate)
        result.append(str(candidate))
    result = background.unique_refs(result) if spec.unique_backgrounds else _dedupe(result)
    if spec.limit is not None:
        result = result[: spec.limit]
    return result


def _read_prompt_file(path: Path, format_name: str) -> list[PromptItem]:
    format_name = format_name.strip().lower()
    if format_name == "lines":
        items = []
        for line in path.read_text(encoding="utf-8").splitlines():
            prompt = line.strip()
            if not prompt or prompt.startswith("#"):
                continue
            items.append(PromptItem(id=f"{path.stem}_{len(items) + 1:04d}", prompt=prompt))
        return items
    if format_name == "jsonl":
        return [
            PromptItem.model_validate(json.loads(line))
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    if format_name == "json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError(f"prompt_file json must be a list: {path}")
        return [PromptItem.model_validate(item) for item in data]
    if format_name == "yaml":
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        if not isinstance(data, list):
            raise ValueError(f"prompt_file yaml must be a list: {path}")
        return [PromptItem.model_validate(item) for item in data]
    if format_name == "csv":
        with path.open("r", encoding="utf-8", newline="") as f:
            return [PromptItem.model_validate(row) for row in csv.DictReader(f)]
    raise ValueError(f"Unsupported prompt_file format: {format_name}")


def _has_node_file(path: Path, node_files: list[str]) -> bool:
    return any((path / name).exists() for name in node_files)


def _excluded(path: Path, spec: SelectorSpec) -> bool:
    names = set(spec.exclude.get("names") or [])
    if names and any(_name_matches(path.name, pattern) for pattern in names):
        return True
    patterns = [str(item) for item in spec.exclude.get("paths") or []]
    return any(path.match(pattern) for pattern in patterns)


def _included(path: Path, spec: SelectorSpec) -> bool:
    if not spec.include:
        return True
    names = set(spec.include.get("names") or [])
    if names and not any(_name_matches(path.name, pattern) for pattern in names):
        return False
    patterns = [str(item) for item in spec.include.get("paths") or []]
    if patterns and not any(path.match(pattern) for pattern in patterns):
        return False
    return True


def _name_matches(name: str, pattern: str) -> bool:
    pattern = str(pattern)
    return name == pattern or Path(name).match(pattern)


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _natural_sort_key(value: str | Path) -> list[int | str]:
    text = str(value)
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", text)]
