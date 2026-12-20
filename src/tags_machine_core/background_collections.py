"""Manage collection entries without editing YAML or writing through a junction."""
from __future__ import annotations

import os
from pathlib import Path

import yaml

from .background import catalog, folder, segment
from .background_views import _sync, _write, lock, next_source_id


def _groups(root: Path) -> dict[str, dict]:
    groups = {}
    for path in sorted((root / "collections").glob("*.yaml")):
        group = yaml.safe_load(path.read_bytes())
        groups[group["folder"]] = group
    return groups


def inventory(root: Path, *, group: str | None = None, ref: str | None = None) -> dict:
    root = root.resolve(strict=True)
    with lock(root):
        counts = _sync(root, "validate")
        data = catalog(root)
        if group or ref:
            if group and group not in data.groups:
                raise ValueError(f"Unknown group: {group}")
            if ref and ref not in counts["unused"] and not any(r["node_id"] == ref for r in data.items.values()):
                raise ValueError(f"Unknown source: {ref}")
            return {"members": [{"dest": dest, "ref": row["node_id"]} for dest, row in data.items.items()
                                if (not group or dest.startswith(group + "/")) and (not ref or ref == row["node_id"])]}
        groups = _groups(root)
        return {**counts, "collections": [
            {"id": g["id"], "folder": name, "count": len(g["members"])} for name, g in groups.items()
        ]}


def _destination(root: Path, groups: dict[str, dict], dest: str) -> tuple[str, str]:
    if dest.count("/") != 1:
        raise ValueError("Expected a relative group/name destination")
    parent, name = dest.split("/")
    folder(parent)
    segment(name)
    target = root / parent / name
    if parent not in groups:
        if parent.casefold() in {key.casefold() for key in groups} or os.path.lexists(target.parent):
            raise ValueError(f"Group name is already in use: {parent}")
        index = max(int(g["id"].split("_")[1]) for g in groups.values()) + 1
        groups[parent] = dict(schema="background-collection/v1", id=f"bgset_{index:03d}", folder=parent, members=[])
    if (target.parent.resolve() != target.parent or os.path.lexists(target)
            or any(m["name"].casefold() == name.casefold() for m in groups[parent]["members"])):
        raise ValueError(f"Destination is already in use or redirected: {dest}")
    if os.name == "nt" and len(str(target / "tags.txt")) >= 260:
        raise ValueError(f"Background path too long: {dest}")
    return parent, name


def edit(root: Path, mode: str, *, entry: str | None = None, dest: str | None = None,
         ref: str | None = None, tags_file: Path | None = None, apply: bool = False) -> dict:
    """Preview one change by default. Keep unreferenced sources, including the last copy."""
    root = root.resolve(strict=True)
    if mode not in ("add", "move", "remove"):
        raise ValueError(f"Unknown operation: {mode}")
    if (mode != "add") != bool(entry) or (mode != "remove") != bool(dest):
        raise ValueError("add needs --dest, move needs --entry and --dest, remove needs --entry")
    entry = entry.replace("\\", "/") if entry else None
    dest = dest.replace("\\", "/") if dest else None
    if mode == "add" and bool(ref) == bool(tags_file):
        raise ValueError("Use exactly one of --ref or --tags-file")
    if mode != "add" and (ref or tags_file):
        raise ValueError("Only add accepts --ref or --tags-file")
    with lock(root):
        _sync(root, "validate")
        groups = _groups(root)
        affected = set()
        source = None
        if entry:
            row = catalog(root).items.get(entry)
            if not row:
                raise ValueError(f"Unknown entry: {entry}")
            ref = row["node_id"]
            original, old_name = entry.split("/")
            affected.add(original)
        if dest:
            parent, name = _destination(root, groups, dest)
            affected.add(parent)
            if tags_file:
                if not tags_file.is_file() or tags_file.suffix.lower() != ".txt" or not tags_file.stat().st_size:
                    raise ValueError("Use an existing nonempty .txt file")
                ref = next_source_id(root)
                source = root / "nodes" / segment(ref + "__" + name)
                if os.name == "nt" and len(str(source / "tags.txt")) >= 260:
                    raise ValueError("Source path too long")
            elif ref not in {p.name.split("__", 1)[0] for p in (root / "nodes").iterdir()}:
                raise ValueError(f"Unknown source: {ref}")
        if entry:
            members = groups[original]["members"]
            index = next(i for i, m in enumerate(members) if m["name"] == old_name)
            member = members.pop(index)
        else:
            member = {"ref": ref}
        if dest:
            member["name"] = name
            members = groups[parent]["members"]
            if entry and original == parent:
                members.insert(index, member)
            else:
                members.append(member)

        remaining = sum(m["ref"] == ref for group in groups.values() for m in group["members"])
        if not any(group["members"] for group in groups.values()):
            raise ValueError("Cannot remove the last entry of the library")
        report = dict(operation=mode, applied=apply, entry=entry, dest=dest, ref=ref,
                      references=remaining, new_source=source is not None,
                      removed_groups=sorted(key for key in affected if not groups[key]["members"]))
        if not apply:
            return report

        before: dict[Path, bytes | None] = {}
        created = False
        try:
            if source:
                payload = tags_file.read_bytes()
                source.mkdir()
                created = True
                (source / "tags.txt").write_bytes(payload)
            for key in sorted(affected):
                group = groups[key]
                path = root / "collections" / (group["id"] + ".yaml")
                before[path] = path.read_bytes() if path.exists() else None
                if group["members"]:
                    _write(path, yaml.safe_dump(group, allow_unicode=True, sort_keys=False, width=1000).encode())
                else:
                    path.unlink()
            report["library"] = _sync(root, "generate")
        except BaseException:
            for path, content in before.items():
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    _write(path, content)
            if created:
                (source / "tags.txt").unlink(missing_ok=True)
                source.rmdir()
            raise
        return report
