"""What Wissen! remembers about each person beyond the shared view settings.

In the same entry of ``prefs.json``: how a page opens for editing, the documents pinned to the start page,
the folders shown as a shelf of covers instead of a list, and how far each PDF has been read (page, of how
many, finished) – kept per content, so it survives renaming and moving.
"""

# no "from __future__ import annotations": FastAPI has to see the types of the model

from pydantic import Field

from fundament import prefs

EDITORS = ("source", "rich")      # how a page opens for editing: markdown source or formatted
MAX_PATHS = prefs.MAX_PATHS
MAX_PATH_LEN = prefs.MAX_PATH_LEN
MAX_PINS = 200
MAX_READING = 3000               # PDFs whose reading position is kept per person; the oldest go first


class PrefsChange(prefs.PrefsChange):
    editor: str | None = Field(None, max_length=10)


def _texts(p: dict, key: str) -> list[str]:
    found = p.get(key)
    return [str(x) for x in found] if isinstance(found, list) else []


def _reading(p: dict) -> dict[str, dict]:
    found = p.get("reading")
    return {k: dict(v) for k, v in found.items() if isinstance(v, dict)} if isinstance(found, dict) else {}


class PrefsStore(prefs.PrefsStore):
    def shown(self, p: dict) -> dict:
        return {**super().shown(p), "editor": p.get("editor") if p.get("editor") in EDITORS else "source",
                "shelves": _texts(p, "shelves")}

    def checked(self, key: str, value):
        if key == "editor":
            if value not in EDITORS:
                raise ValueError("unknown editor")
            return value
        return super().checked(key, value)

    def set_shelf(self, user: str, folder: str, on: bool) -> list[str]:
        """Show a folder ("area/sub/folder", "" for everything) as a shelf of covers, or as the list again."""
        folder = str(folder)
        if len(folder) > MAX_PATH_LEN:
            raise ValueError("path too long")
        with self.changing(user) as p:
            shelves = [f for f in _texts(p, "shelves") if f != folder]
            if on:
                shelves.append(folder)
            p["shelves"] = sorted(shelves)[:MAX_PATHS]
        return p["shelves"]

    def reading(self, user: str) -> dict[str, dict]:
        """sha256 of a PDF -> {page, total, done, at}."""
        return _reading(self.raw(user))

    def set_reading(self, user: str, sha: str, page: int | None = None, total: int | None = None,
                    done: bool | None = None, at: str = "") -> dict:
        with self.changing(user) as p:
            reading = p["reading"] = _reading(p)
            entry = dict(reading.get(sha) or {"page": 1, "total": 0, "done": False})
            if total is not None:
                entry["total"] = max(0, int(total))
            if page is not None:
                entry["page"] = max(1, int(page))
                if entry["total"]:
                    entry["page"] = min(entry["page"], entry["total"])
            if done is not None:
                entry["done"] = bool(done)
            entry["at"] = at
            reading[sha] = entry
            if len(reading) > MAX_READING:
                for old in sorted(reading, key=lambda k: reading[k].get("at", ""))[: len(reading) - MAX_READING]:
                    del reading[old]
        return entry

    def pins(self, user: str) -> list[str]:
        """Keys of the pinned documents in their order: page id, or content hash for a PDF."""
        return _texts(self.raw(user), "pins")

    def pin(self, user: str, key: str, on: bool) -> list[str]:
        with self.changing(user) as p:
            pins = [k for k in _texts(p, "pins") if k != key]
            if on:
                if len(pins) >= MAX_PINS:
                    raise ValueError("too many pins")
                pins.append(key)
            p["pins"] = pins
        return pins

    def set_pins(self, user: str, keys: list[str]) -> list[str]:
        """A new order: only keys that are pinned already count, the rest keeps its place at the end."""
        with self.changing(user) as p:
            have = _texts(p, "pins")
            first = [k for k in dict.fromkeys(keys) if k in have]
            p["pins"] = first + [k for k in have if k not in first]
        return p["pins"]

    def repin(self, old: str, new: str) -> None:
        """A document got a new key (a page without id was given one): every pin follows."""
        with self._lock:
            users = self._load()
            hit = False
            for p in users.values():
                pins = _texts(p, "pins")
                if old in pins:
                    p["pins"] = list(dict.fromkeys(new if k == old else k for k in pins))
                    hit = True
            if hit:
                self._save(users)
