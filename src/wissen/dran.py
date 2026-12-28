"""Dran!: maintenance from a manual becomes routines and tasks in the family's task app.

Address, key and the person who gets the work are kept in ``dran.json`` in the data folder (0600).
The key goes only to that address (see outbound.py). The AI reads the maintenance points of
a manual or cheat sheet; the person picks, adjusts and confirms them before anything is created.
What comes back regularly becomes a routine that counts from the day it was done, the rest a task.
"""

from __future__ import annotations

import json
import os
import re
import threading
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

TIMEOUT = 15
MAX_TASKS = 30
TEXT_CHARS = 40_000
SOURCE = "Wissen!"

SYSTEM = (
    "Du liest eine Anleitung oder einen Spickzettel und schreibst die regelmäßigen Wartungs- und Pflegearbeiten "
    "heraus, als JSON-Liste: [{\"title\": \"…\", \"every_days\": 90, \"note\": \"…\", \"page\": 12}].\n"
    "- title: kurz und eindeutig mit Gerät, z. B. \"Dampfgarer entkalken\".\n"
    "- every_days: Intervall in Tagen, wie im Text (monatlich = 30, vierteljährlich = 91, jährlich = 365). "
    "Ohne festes Intervall im Text: null. Nichts erfinden.\n"
    "- note: ein Satz, wie es geht oder was man braucht (Mittel, Menge), sonst leer.\n"
    "- page: Seite in der Anleitung, falls bekannt, sonst null.\n"
    "- Nur echte wiederkehrende Arbeiten (reinigen, entkalken, Filter wechseln, schmieren, prüfen), keine "
    "einmaligen Schritte wie Aufbau oder Erstinbetriebnahme. Höchstens 12 Einträge. Nur das JSON, sonst nichts."
)


class DranError(ValueError):
    def __init__(self, message: str, fatal: bool = False):
        super().__init__(message)
        self.fatal = fatal          # the next task would fail for the same reason


@dataclass
class DranConfig:
    url: str = ""
    token: str = ""
    who: str = ""           # person id in Dran!, "*" = everybody, "" = whoever wants it

    def public(self) -> dict:
        data = asdict(self)
        data.pop("token")
        data["token_set"] = bool(self.token)
        data["ready"] = bool(self.url and self.token)
        return data


class DranService:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def load(self) -> DranConfig:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return DranConfig()
        known = DranConfig.__dataclass_fields__.keys()
        return DranConfig(**{k: v for k, v in raw.items() if k in known})

    def _save(self, config: DranConfig) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(config), indent=1, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def update(self, url: str | None = None, token: str | None = None, who: str | None = None,
               clear_token: bool = False) -> DranConfig:
        with self._lock:
            config = self.load()
            if url is not None:
                url = url.strip().rstrip("/").removesuffix("/api")
                if url and not re.match(r"^https?://[^/\s]+", url):
                    raise DranError("address must start with https://")
                if url != config.url:
                    config.token = config.who = ""      # a key belongs to the address it was given for
                config.url = url
            if clear_token:
                config.token = ""
            elif token:
                config.token = token.strip()
            if who is not None:
                config.who = who.strip()
            self._save(config)
            return config

    # --------------------------------------------------------------- calls

    def _call(self, method: str, path: str, body: dict | None = None):
        config = self.load()
        if not (config.url and config.token):
            raise DranError("Dran! is not set up", fatal=True)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(config.url + "/api/" + path, data=data, method=method,
                                     headers={"Authorization": "Bearer " + config.token,
                                              "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as res:   # noqa: S310 - address set by an admin
                return json.loads(res.read() or b"null")
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise DranError("Dran! refused the key", fatal=True) from exc
            if exc.code == 403:
                raise DranError("the key for Dran! may only read", fatal=True) from exc
            raise DranError(f"Dran! answered {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise DranError("Dran! cannot be reached", fatal=True) from exc

    def people(self) -> list[dict]:
        return [{"id": p["id"], "name": p["name"]} for p in self._call("GET", "people") or []]

    def create(self, title: str, note: str = "", start: str | None = None, every: int | None = None,
               unit: str = "month", link: str = "", label: str = "", ref: str = "") -> dict:
        """A routine (with ``every``) or a single task. Handed in again for the same document, the
        existing one is changed instead of a second one made."""
        config, title = self.load(), " ".join(title.split())
        if not every:
            body = {"title": title, "notes": note, "who": config.who, "source_app": SOURCE,
                    "source_ref": f"{ref}/{title}"[:300], "source_url": link, "source_label": label}
            if start:
                body["date"] = start
            task = self._call("POST", "tasks", body)
            return {"title": task["title"], "url": f"{config.url}/#/aufgabe/{task['id']}"}
        # a routine keeps no source of its own, so the way back stands in its note
        origin = "\n".join(filter(None, (f"Aus {SOURCE}: {label}" if label else "", link)))
        body = {"title": title, "notes": "\n\n".join(filter(None, (note, origin))), "who": config.who,
                "every": every, "unit": unit, "after_done": True}
        if start:
            body["start"] = start
        same = next((r for r in self._call("GET", "routines") or []
                     if origin and r["title"] == title and origin in r["notes"]), None)
        made = self._call("PATCH", f"routines/{same['id']}", body) if same else self._call("POST", "routines", body)
        return {"title": made["title"], "url": f"{config.url}/#/routinen"}


def parse_tasks(text: str) -> list[dict]:
    """The AI's JSON list, cleaned: title, every_days (int or None), note, page."""
    match = re.search(r"\[.*\]", text or "", re.S)
    if not match:
        return []
    try:
        raw = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    tasks = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not str(item.get("title") or "").strip():
            continue
        every = item.get("every_days")
        try:
            every = int(every) if every not in (None, "", 0) else None
        except (TypeError, ValueError):
            every = None
        page = item.get("page")
        try:
            page = int(page) if page not in (None, "") else None
        except (TypeError, ValueError):
            page = None
        tasks.append({"title": str(item["title"]).strip()[:200], "every_days": every if every and every > 0 else None,
                      "note": str(item.get("note") or "").strip()[:500], "page": page})
    return tasks[:MAX_TASKS]
