"""Maintenance → Dran!: settings, the AI's list, creating routines and tasks."""

import io
import json
import re
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from wissen import dran
from wissen.app import create_app
from wissen.config import Settings

API = {"Authorization": "Bearer tok"}


class FakeDran:
    """Stands in for urlopen: answers like Dran! and keeps what was sent."""

    def __init__(self):
        self.sent, self.routines, self.fail = [], [], 0

    def __call__(self, req, timeout=None):
        path = req.full_url.split("/api/")[1]
        body = json.loads(req.data) if req.data else None
        self.sent.append((req.get_method(), path, dict(req.header_items()), body))
        if self.fail:
            raise urllib.error.HTTPError(req.full_url, self.fail, "no", {}, None)
        if path == "people":
            out = [{"id": "p1", "name": "Oma", "color": "x"}]
        elif path == "routines" and body is None:
            out = self.routines
        elif path == "routines":
            out = {"id": f"r{len(self.routines)}", **body}
            self.routines.append(out)
        elif path.startswith("routines/"):
            out = next(r for r in self.routines if r["id"] == path.split("/")[1])
            out.update(body)
        else:
            out = {"id": "abc1", **body}
        return io.BytesIO(json.dumps(out).encode())


@pytest.fixture
def client(settings: Settings, monkeypatch) -> TestClient:
    fake = FakeDran()
    monkeypatch.setattr(dran.urllib.request, "urlopen", fake)
    app = create_app(settings, background=False)
    app.state.index.scan()
    app.state.fake = fake
    app.state.ai.update({"enabled": True})
    app.state.ai.complete = lambda *a, **k: SimpleNamespace(
        text='Hier: [{"title": "Police prüfen", "every_days": 365, "note": "Beitrag vergleichen", "page": 1},'
             ' {"title": "Ohne Intervall", "every_days": null}, {"title": ""}]', model="fake")
    return TestClient(app)


def pdf_of(client: TestClient) -> dict:
    return client.get("/api/documents?areas=gemeinsam&recursive=true&q=Rechtsschutz", headers=API).json()["items"][0]


def create(client: TestClient, *tasks: dict) -> dict:
    pdf = pdf_of(client)
    return client.post(f"/api/documents/{pdf['id']}/maintenance/create", headers=API, json={
        "link": "https://wissen.example/#/dokument/" + pdf["id"], "tasks": list(tasks)}).json()


def test_parse_tasks():
    tasks = dran.parse_tasks('[{"title": " A ", "every_days": "30", "page": "x"}, {"note": "ohne Titel"}, 3]')
    assert tasks == [{"title": "A", "every_days": 30, "note": "", "page": None}]
    assert dran.parse_tasks("kein JSON") == []


def test_settings_hide_the_key_and_forget_it_with_a_new_address(client: TestClient, settings: Settings):
    r = client.put("/api/dran", headers=API, json={"url": "https://dran.example/api/", "token": "geheim", "who": "p1"})
    assert r.json() == {"url": "https://dran.example", "who": "p1", "token_set": True, "ready": True}
    assert "geheim" not in json.dumps(client.get("/api/dran", headers=API).json())
    assert oct((settings.data / "dran.json").stat().st_mode & 0o777) == "0o600"
    assert client.get("/api/dran/people", headers=API).json() == [{"id": "p1", "name": "Oma"}]
    assert client.app.state.fake.sent[-1][2]["Authorization"] == "Bearer geheim"
    r = client.put("/api/dran", headers=API, json={"url": "https://anders.example"}).json()
    assert r["token_set"] is False and r["who"] == ""          # the key never goes to a new address
    assert client.put("/api/dran", headers=API, json={"url": "ftp://x"}).status_code == 400
    assert client.get("/api/vikunja", headers=API).status_code == 404


def test_only_administrators_set_it_up(client: TestClient):
    client.post("/api/users", headers=API, json={"name": "erika", "password": "erika-geheim-1", "areas": {"erika": "write"}})
    other = TestClient(client.app)
    assert other.post("/api/login", json={"username": "erika", "password": "erika-geheim-1"}).status_code == 200
    assert other.get("/api/dran").status_code == other.get("/api/dran/people").status_code == 403
    assert other.put("/api/dran", json={"url": "https://x.example"}).status_code == 403


def test_suggest_and_create(client: TestClient):
    assert client.get("/api/status", headers=API).json()["dran"] is False
    client.put("/api/dran", headers=API, json={"url": "https://dran.example", "token": "tk", "who": "p1"})
    assert client.get("/api/status", headers=API).json()["dran"] is True
    pdf = pdf_of(client)
    import functools
    from wissen.textextract import extract
    client.app.state.index.extract_pending(functools.partial(extract, ocr=False))
    tasks = client.post(f"/api/documents/{pdf['id']}/maintenance", headers=API).json()["tasks"]
    assert [t["title"] for t in tasks] == ["Police prüfen", "Ohne Intervall"]
    yearly = {"title": "Police prüfen", "every": 1, "unit": "year", "due": "2027-01-15", "note": "Beitrag vergleichen", "page": 1}
    r = create(client, yearly, {"title": "Einmalig", "page": 2})
    assert r["failed"] == [] and [c["url"] for c in r["created"]] == [
        "https://dran.example/#/routinen", "https://dran.example/#/aufgabe/abc1"]
    routine = client.app.state.fake.routines[0]
    assert (routine["every"], routine["unit"], routine["start"], routine["after_done"], routine["who"]) == (
        1, "year", "2027-01-15", True, "p1")
    link = f"https://wissen.example/#/dokument/{pdf['id']}"
    assert routine["notes"].startswith("Beitrag vergleichen\n\nAus Wissen!: ") and routine["notes"].endswith(f", S. 1\n{link}/1")
    method, path, _, single = client.app.state.fake.sent[-1]
    assert (method, path) == ("POST", "tasks") and "date" not in single
    assert single["source_app"] == "Wissen!" and single["source_ref"] == f"{pdf['id']}/Einmalig"
    assert single["source_url"] == link + "/2" and single["source_label"].endswith(", S. 2")
    # the same again: changed, not doubled
    create(client, {**yearly, "every": 6, "unit": "month"})
    assert len(client.app.state.fake.routines) == 1 and routine["unit"] == "month"


def test_failures(client: TestClient):
    r = create(client, {"title": "x"}, {"title": "y"})
    assert r["created"] == [] and [f["error"] for f in r["failed"]] == ["Dran! is not set up"]        # said once
    client.put("/api/dran", headers=API, json={"url": "https://dran.example", "token": "tk"})
    assert create(client, {"title": "x", "due": "2027-02-31"})["failed"][0]["error"] == "not a date"
    for code, text in ((401, "Dran! refused the key"), (403, "the key for Dran! may only read"), (500, "Dran! answered 500")):
        client.app.state.fake.fail = code
        assert create(client, {"title": "x"})["failed"][0]["error"] == text
        assert client.get("/api/dran/people", headers=API).json()["detail"] == text


def test_texts_in_all_languages():
    static = Path(dran.__file__).parent / "static"
    app, html = ((static / n).read_text(encoding="utf-8") for n in ("app.js", "index.html"))
    used = set(re.findall(r"""(?:t\('|data-i18n=")((?:dr|mt)\.[a-z.]*[a-z])['"]""", app + html))
    assert {"dr.hint", "mt.create", "mt.done.one"} <= used
    for key in used:
        assert app.count(f'"{key}":') == 2, key
        for lang in ("fr", "it"):
            assert f'"{key}":' in (static / f"i18n-{lang}.js").read_text(encoding="utf-8"), key
