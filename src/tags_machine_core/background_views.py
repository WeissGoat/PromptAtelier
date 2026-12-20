"""Compile collections and reconcile only links owned by this background library."""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path

import yaml

from .background import MANIFEST, SCHEMA, catalog, check_source, folder, parse, segment

STATE = ".background-links.json"


@contextmanager
def lock(root: Path):
    """The standalone builder only requires PyYAML. Closing the file releases the OS lock."""
    with (root / ".background.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _write(path: Path, content: bytes) -> None:
    if path.exists() and path.read_bytes() == content:
        return
    tmp = path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(content)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _json(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()


def compile_views(root: Path) -> tuple[dict, list[str]]:
    root = root.resolve()
    if os.path.lexists(root / "tags.txt"):
        raise ValueError("Remove the legacy root node before enabling views")
    for directory in (root / "nodes", root / "collections"):
        if not directory.is_dir() or directory.resolve() != directory:
            raise ValueError(f"Expected a local directory: {directory}")
    sources = {}
    for src in sorted((root / "nodes").iterdir()):
        ref, sep, name = segment(src.name).partition("__")
        if not sep or not name or ref in sources or not re.fullmatch(r"bg_[0-9]{4,}", ref):
            raise ValueError(f"Invalid or duplicate source ID: {src.name}")
        sources[ref] = "nodes/" + src.name
        check_source(root, sources[ref])
    items = []
    for path in sorted((root / "collections").iterdir()):
        if path.suffix != ".yaml" or path.resolve() != path or not path.is_file():
            raise ValueError(f"Unexpected collection file: {path}")
        group = yaml.safe_load(path.read_text("utf-8-sig"))
        if group["schema"] != "background-collection/v1" or group["id"] != path.stem or not group["members"]:
            raise ValueError(f"Invalid collection: {path}")
        parent = folder(group["folder"])
        for member in group["members"]:
            dest = parent + "/" + segment(member["name"])
            ref = member["ref"]
            if ref not in sources:
                raise ValueError(f"Unknown source in {path.name}: {ref}")
            if os.name == "nt" and len(str(root / dest / "tags.txt")) >= 260:
                raise ValueError(f"Background path too long: {dest}")
            items.append(dict(collection=group["id"], node_id=ref, source=sources[ref], dest=dest))
    data = {"schema": SCHEMA, "items": items}
    parse(data)
    return data, sorted(sources.keys() - {row["node_id"] for row in items})


def _target(path: Path) -> Path | None:
    if not os.path.lexists(path):
        return None
    try:
        raw = os.readlink(path)
    except OSError as error:
        raise ValueError(f"Occupied path, refusing to replace: {path}") from error
    if os.name == "nt":
        raw = raw.removeprefix("\\\\?\\")
    return Path(os.path.abspath(path.parent / raw))


def _link(src: Path, dst: Path) -> None:
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(src), str(dst))
    else:
        dst.symlink_to(os.path.relpath(src, dst.parent), target_is_directory=True)


def _detach(dst: Path, expected: Path) -> None:
    if _target(dst) != expected:
        raise ValueError(f"Link changed: {dst}")
    if os.name == "nt" and not dst.is_symlink():
        dst.rmdir()  # Windows removes only the junction itself.
    else:
        dst.unlink()


def _remove_empty(directory: Path) -> None:
    try:
        directory.rmdir()
    except OSError:
        pass  # A user file may coexist with the generated links.


def _reconcile(root: Path, data: dict | None, *, verify: bool = False) -> int:
    """Preflight every change, then undo only our own changes on failure."""
    state = root / STATE
    old = parse(json.loads(state.read_bytes())).items if state.is_file() else {}
    wanted = parse(data).items if data else {}
    changes = []
    checked = set()
    for name in sorted(old.keys() | wanted.keys()):
        dst = root / name
        if dst.parent not in checked:
            if dst.parent.resolve() != dst.parent:
                raise ValueError(f"Redirected view folder: {dst.parent}")
            checked.add(dst.parent)
        before = _target(dst)
        after = root / wanted[name]["source"] if name in wanted else None
        if before == after:
            continue
        if verify or (before is not None and (name not in old or before != root / old[name]["source"])):
            raise ValueError(f"Unexpected background link: {dst}")
        changes.append((dst, before, after))
    if verify:
        return 0
    undo = []
    try:
        for dst, before, after in changes:
            if before:
                _detach(dst, before)
                undo.append((_link, before, dst))
            if after:
                if not dst.parent.exists():
                    dst.parent.mkdir()
                    undo.append((_remove_empty, dst.parent))
                _link(after, dst)
                undo.append((_detach, dst, after))
                if _target(dst) != after or not (dst / "tags.txt").is_file():
                    raise ValueError(f"Failed to create view: {dst}")
        if data:
            _write(state, _json(data))
        else:
            state.unlink(missing_ok=True)
    except BaseException:
        for operation, *args in reversed(undo):
            operation(*args)
        raise
    for group in {p.split("/")[0] for p in old} - {p.split("/")[0] for p in wanted}:
        _remove_empty(root / group)
    return len(changes)


def _sync(root: Path, mode: str) -> dict:
    data, unused = compile_views(root)
    marker = root / MANIFEST
    previous = marker.read_bytes() if marker.is_file() else None
    if mode == "generate":
        _write(marker, _json(data))
    elif not previous or json.loads(previous) != data:
        raise ValueError(f"{MANIFEST} differs from collections. Run generate and review the diff.")
    try:
        changed = _reconcile(root, data, verify=mode == "validate")
    except BaseException:
        if mode == "generate":
            if previous is None:
                marker.unlink(missing_ok=True)
            else:
                _write(marker, previous)
        raise
    view = parse(data)
    return dict(entries=len(view.items), groups=len(view.groups), sources=len({i["node_id"] for i in data["items"]}),
                changed=changed, unused=unused)


def sync(root: Path, mode: str = "sync") -> dict:
    root = root.resolve()
    if mode != "generate" and not catalog(root):
        if mode == "validate" or (root / STATE).exists():
            raise ValueError(f"Missing {MANIFEST}")
        return {"legacy": True}
    with lock(root):
        return _sync(root, mode)


def next_source_id(root: Path) -> str:
    index = 1 + max(int(p.name.split("__", 1)[0][3:]) for p in (root / "nodes").iterdir())
    return f"bg_{index:04d}"


def fork(root: Path, item: dict, text: str) -> None:
    """Caller holds the view lock and has verified the edit preview."""
    _sync(root, "validate")
    src = root / item["source"]
    if {p.name for p in src.iterdir()} != {"tags.txt"}:
        raise ValueError("Only tags.txt sources support single-entry edits")
    ref = next_source_id(root)
    target = src.with_name(ref + "__" + src.name.split("__", 1)[1])
    path = root / "collections" / (item["collection"] + ".yaml")
    original = path.read_bytes()
    group = yaml.safe_load(original)
    member = next(m for m in group["members"] if m["name"] == item["dest"].split("/")[1])
    member["ref"] = ref
    target.mkdir()
    try:
        (target / "tags.txt").write_bytes(text.encode())
        _write(path, yaml.safe_dump(group, allow_unicode=True, sort_keys=False, width=1000).encode())
        _sync(root, "generate")
    except BaseException:
        _write(path, original)
        (target / "tags.txt").unlink(missing_ok=True)
        target.rmdir()
        raise


def export(root: Path, output: Path) -> dict:
    """Standalone read-only legacy tree for machines without link support."""
    with lock(root):
        data, _ = compile_views(root)
        if output.resolve().is_relative_to(root.resolve()) or json.loads((root / MANIFEST).read_bytes()) != data:
            raise ValueError("Use a fresh external directory and an up-to-date manifest")
        output.mkdir(parents=True, exist_ok=False)
        for row in data["items"]:
            file = output / row["dest"] / "tags.txt"
            file.parent.mkdir(parents=True)
            file.write_bytes((root / row["source"] / "tags.txt").read_bytes())
            file.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        marker = root / "not_tags_dir_images.txt"
        if marker.is_file():
            (output / marker.name).write_bytes(marker.read_bytes())
        return {"exported": len(data["items"])}


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=["generate", "sync", "validate", "export", "update", "rollback",
                                        "list", "add", "move", "remove"])
    cli.add_argument("root", type=Path)
    cli.add_argument("--output", type=Path)
    cli.add_argument("--revision")
    cli.add_argument("--group", help="List the members of one collection folder")
    cli.add_argument("--ref", help="Existing background ID, e.g. bg_0263")
    cli.add_argument("--tags-file", type=Path, help="Import a new source from a local .txt file")
    cli.add_argument("--entry", help="Current path relative to the library, e.g. group/name")
    cli.add_argument("--dest", help="New group/name, creates the group if needed")
    cli.add_argument("--apply", action="store_true", help="Apply add/move/remove. Default is preview only")
    args = cli.parse_args()
    root = args.root.resolve(strict=True)
    if args.mode in ("list", "add", "move", "remove"):
        from .background_collections import edit, inventory
        try:
            if args.mode == "list":
                result = inventory(root, group=args.group, ref=args.ref)
            else:
                result = edit(root, args.mode, entry=args.entry, dest=args.dest, ref=args.ref,
                              tags_file=args.tags_file, apply=args.apply)
        except (ValueError, OSError) as exc:
            cli.error(str(exc))
    elif args.mode == "export":
        if not args.output:
            cli.error("export requires --output")
        result = export(root, args.output)
    elif args.mode in ("update", "rollback"):
        from .background_release import switch
        if not args.revision or not args.output:
            cli.error("supply an exact --revision and a new --output directory for backup")
        result = switch(root, args.revision, args.output, rollback=args.mode == "rollback")
    else:
        result = sync(root, args.mode)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
