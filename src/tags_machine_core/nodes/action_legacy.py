"""Keep the original checkout out of implicit action discovery, before following links."""

from __future__ import annotations

import glob
import os
from collections.abc import Iterator
from pathlib import Path

from .character_views import is_storage
from .role_paths import role_dir_names

ACTION_NAMES = frozenset(name.casefold() for name in role_dir_names("action"))
MANIFEST = "legacy_manifest.json"


def is_legacy_source(path: Path) -> bool:
    # Check the logical name, never the resolved target of the junction.
    if path.name.casefold() != "legacy" or path.parent.name.casefold() not in ACTION_NAMES:
        return False
    if (path.parent / MANIFEST).is_file():
        return True
    # A missing manifest must not expose thousands of originals as actions.
    try:
        return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False


def is_internal_source(path: Path) -> bool:
    return is_legacy_source(path) or is_storage(path)


def discovery_dirs(root: Path, recursive: bool) -> Iterator[Path]:
    """Explicit source roots are allowed. Prune only implicit children."""
    if not recursive:
        for child in root.iterdir():
            if not is_internal_source(child) and child.is_dir():
                yield child
        return
    for parent, names, _ in os.walk(root):
        folder = Path(parent)
        names[:] = [name for name in names if not is_internal_source(folder / name)]
        for name in names:
            yield folder / name


def discovery_glob(pattern: str) -> Iterator[str]:
    """Expand wildcard segments separately so ** never enters a source mount.

    A literal prefix ending in legacy is an intentional source request.
    """
    path = Path(pattern)
    parts = path.parts
    first = next((i for i, part in enumerate(parts) if glob.has_magic(part)), len(parts))
    if first == len(parts):
        yield from glob.iglob(pattern)
        return

    def expand(folder: Path, index: int, ancestors: frozenset[tuple[int, int]] = frozenset()) -> Iterator[str]:
        part = parts[index]
        last = index == len(parts) - 1
        if part == "**":
            try:
                info = folder.stat()
            except OSError:
                return
            key = (info.st_dev, info.st_ino)
            if key in ancestors:
                return
            ancestors = ancestors | {key}
            if last:
                yield str(folder)
            else:
                yield from expand(folder, index + 1)
        for name in glob.iglob("*" if part == "**" else part, root_dir=folder):
            child = folder / name
            if is_internal_source(child):
                continue
            if part == "**" and child.is_dir():
                yield from expand(child, index, ancestors)
            elif last:
                if not pattern.endswith((os.sep, "/")) or child.is_dir():
                    yield str(child)
            elif part != "**" and child.is_dir():
                yield from expand(child, index + 1)

    yield from expand(Path(*parts[:first]), first)
