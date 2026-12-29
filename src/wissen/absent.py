"""A folder that is suddenly not there is not the same as a folder somebody deleted.

An archive may hold network shares and other mounts. When one of them is away for a moment, its folder
is empty or cannot be read – and an index that takes that for "everything deleted" throws away all the
text it has read. So the scan keeps what it knows below a folder that

* could not be read,
* was a mount of its own and now is not, with nothing in it, or
* is a whole area that held at least ``KEEP_FROM`` files and now holds none.

Single files and folders deleted outside the app vanish from the index as ever.
"""

from __future__ import annotations

import os
from pathlib import Path

KEEP_FROM = 5       # an area with fewer files is read again in no time, no need to ask


def inside(rel: str, folders) -> bool:
    """Whether the path lies in (or is) one of these folders; "" is the whole archive."""
    return any(not f or rel == f or rel.startswith(f + "/") for f in folders)


def has_files(folder: Path) -> bool:
    """Whether at least one visible file lies below; a folder that is missing or unreadable has none."""
    for _, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        if any(not name.startswith(".") for name in filenames):
            return True
    return False


def _device(folder: Path) -> int | None:
    try:
        return os.stat(folder).st_dev
    except OSError:
        return None


class Watch:
    """Notes from one walk through the archive: which folders are mounts, which could not be read."""

    def __init__(self, root: Path, to_rel):
        self.root = root
        self.to_rel = to_rel                    # path on disk -> path in the index
        self.unreadable: set[str] = set()
        self.mounts: dict[str, tuple[Path, int]] = {}
        self._devices: dict[str, int | None] = {}

    def error(self, exc: OSError) -> None:
        """``onerror`` of ``os.walk``. A folder removed while we were looking is no error."""
        if not isinstance(exc, (FileNotFoundError, NotADirectoryError)):
            self.unreadable.add(self.to_rel(Path(exc.filename)) if exc.filename else "")

    def enter(self, folder: Path) -> None:
        device = self._devices[str(folder)] = _device(folder)
        if folder == self.root:
            return
        parent = str(folder.parent)
        if parent not in self._devices:         # the walk began below the archive's root
            self._devices[parent] = _device(folder.parent)
        if device is not None and device != self._devices[parent]:
            self.mounts[self.to_rel(folder)] = (folder, device)

    def changed(self) -> set[str]:
        """Folders that could not be read, and mounts that went away or came anew during the walk."""
        return self.unreadable | {rel for rel, (path, device) in self.mounts.items() if _device(path) != device}
