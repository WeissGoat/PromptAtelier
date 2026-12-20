"""Guarded, pinned background submodule update. Call only while consumers are paused."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .background import MANIFEST, parse
from .background_views import STATE, _reconcile, _sync, lock


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(root), "-c", "submodule.recurse=false", *args],
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, timeout=180,
    ).decode("utf-8").rstrip("\n")


def _tree(root: Path, revision: str) -> dict[str, str]:
    rows = _git(root, "ls-tree", "-rz", revision).rstrip("\0").split("\0")
    result = {}
    for row in rows:
        meta, path = row.split("\t", 1)
        mode, kind, blob = meta.split()
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError(f"Unexpected Git entry: {path}")
        result[path] = blob
    if "not_tags_dir_images.txt" not in result:
        raise ValueError("Not a background release")
    if MANIFEST in result:
        allowed = {MANIFEST, ".gitignore", "not_tags_dir_images.txt"}
        if any(p not in allowed and not p.startswith(("nodes/", "collections/", "tools/")) for p in result):
            raise ValueError("Background release contains files in generated view directories")
    elif "tags.txt" not in result:
        raise ValueError("Unknown background layout")
    return result


def _verify_migration(root: Path, old: dict, new: dict, revision: str) -> None:
    data = parse(json.loads(_git(root, "show", f"{revision}:{MANIFEST}")))
    if set(old) != {"tags.txt", "not_tags_dir_images.txt"} | {p + "/tags.txt" for p in data.items}:
        raise ValueError("The candidate does not cover all existing background entries")
    for path, row in data.items.items():
        if old[path + "/tags.txt"] != new.get(row["source"] + "/tags.txt"):
            raise ValueError(f"Content mismatch: {path}")


def switch(root: Path, revision: str, backup: Path, *, rollback: bool = False) -> dict:
    root, backup = root.resolve(), backup.resolve()
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or backup.is_relative_to(root):
        raise ValueError("Expected a pinned SHA and a new backup directory outside the repository")
    if Path(_git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError("The background directory must be a Git worktree")
    if subprocess.run(["git", "-C", str(root), "cat-file", "-e", revision + "^{commit}"],
                      stderr=subprocess.DEVNULL).returncode:
        _git(root, "fetch", "--no-recurse-submodules", "origin", revision)
    old = _git(root, "rev-parse", "HEAD")
    if old == revision:
        from .background_views import sync
        return sync(root)
    first, second = (revision, old) if rollback else (old, revision)
    _git(root, "merge-base", "--is-ancestor", first, second)
    before, after = _tree(root, old), _tree(root, revision)
    if MANIFEST not in before and MANIFEST in after:
        _verify_migration(root, before, after, revision)
    if MANIFEST in before and MANIFEST not in after and not rollback:
        raise ValueError("A legacy target requires explicit rollback")
    if _git(root, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Uncommitted background changes. Commit or preserve them before switching.")
    if MANIFEST not in before and _git(root, "ls-files", "--others", "--ignored", "--exclude-standard"):
        raise ValueError("Review ignored files in the legacy library before switching")
    try:
        with lock(root):
            if old != _git(root, "rev-parse", "HEAD"):
                raise ValueError("Background HEAD changed while preparing the switch")
            if MANIFEST in before:
                _sync(root, "sync")
            backup.mkdir(parents=True, exist_ok=False)
            _git(root, "bundle", "create", str(backup / "before.bundle"), "HEAD")
            for relative in before:
                src = root / relative
                if src.resolve() != src or not src.is_file():
                    raise ValueError(f"Unexpected path during backup: {relative}")
                dest = backup / "files" / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
            record = {"previous": old, "target": revision, "files": len(before)}
            (backup / "release.json").write_text(json.dumps(record, indent=2), "utf-8")
            if _git(root, "status", "--porcelain", "--untracked-files=no"):
                raise ValueError("Background files changed during backup")
            try:
                if MANIFEST in before and MANIFEST not in after:
                    _reconcile(root, None)
                    for relative in after:
                        path = root / relative
                        if path.parent.resolve() != path.parent or (relative not in before and os.path.lexists(path)):
                            raise ValueError(f"Occupied legacy path: {relative}")
                if rollback:
                    _git(root, "reset", "--keep", revision)
                else:
                    _git(root, "merge", "--ff-only", revision)
                if _git(root, "rev-parse", "HEAD") != revision:
                    raise ValueError("Background revision mismatch")
                result = _sync(root, "sync") if MANIFEST in after else {"legacy": True}
                if _git(root, "status", "--porcelain", "--untracked-files=no"):
                    raise ValueError("Unexpected tracking changes after switch")
            except BaseException:
                if _git(root, "rev-parse", "HEAD") == revision:
                    if MANIFEST not in before and (root / STATE).exists():
                        _reconcile(root, None)
                    _git(root, "reset", "--keep", old)
                if MANIFEST in before:
                    _sync(root, "sync")
                raise
            return {**record, **result, "backup": str(backup)}
    finally:
        if not (root / MANIFEST).exists():
            (root / ".background.lock").unlink(missing_ok=True)
