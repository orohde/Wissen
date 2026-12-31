"""Settings that moved from the environment into the app: background work, home network, first setup."""

import dataclasses
import os
import subprocess
import sys
import time

from fastapi.testclient import TestClient

from wissen.app import create_app
from wissen.config import Settings

HOME = ("10.10.30.5", 50000)
OUTSIDE = ("203.0.113.7", 50000)


def admin(settings: Settings, where=HOME) -> TestClient:
    c = TestClient(create_app(settings, background=False), client=where)
    assert c.post("/api/login", json={"username": "oliver", "password": "geheim123"}).status_code == 200
    return c


def test_system_settings_default_from_env_and_change(settings: Settings):
    c = admin(settings)
    got = c.get("/api/system/settings").json()
    assert (got["ocr"], got["ocr_lang"], got["rescan_minutes"]) == (False, "deu+eng", 0)   # from Settings
    res = c.put("/api/system/settings", json={"ocr": True, "ocr_lang": "deu+fra", "ocr_max_pages": 50,
                                              "rescan_minutes": 15, "text_workers": 2})
    assert res.status_code == 200, res.text
    assert res.json()["ocr_lang"] == "deu+fra" and res.json()["defaults"]["ocr_lang"] == "deu+eng"
    assert c.get("/api/status").json()["ocr"] in (True, False)       # depends on Tesseract being there
    # survives a restart, the environment no longer wins
    again = admin(settings).get("/api/system/settings").json()
    assert (again["ocr"], again["ocr_max_pages"], again["rescan_minutes"], again["text_workers"]) == (True, 50, 15, 2)
    for bad in ({"ocr_lang": "deu; rm -rf"}, {"rescan_minutes": 0}, {"text_workers": 99}, {"ocr_max_pages": 0}):
        assert c.put("/api/system/settings", json=bad).status_code == 400, bad


def test_home_networks_in_settings(settings: Settings):
    c = admin(settings)
    assert c.get("/api/security").json()["client_ip"] == "10.10.30.5"
    assert c.put("/api/security", json={"internal_networks": "kaputt"}).status_code == 400
    # would throw the admin who saves it out of the home network
    res = c.put("/api/security", json={"internal_networks": "192.168.1.0/24"})
    assert res.status_code == 400 and "10.10.30.5" in res.json()["detail"]
    res = c.put("/api/security", json={"internal_networks": "10.10.0.0/16\n203.0.113.0/24"})
    assert res.status_code == 200, res.text
    assert res.json()["internal_networks"] == "10.10.0.0/16, 203.0.113.0/24"
    # takes effect at once: that address counts as home now
    outside = TestClient(c.app, client=OUTSIDE)
    assert outside.post("/api/login", json={"username": "oliver", "password": "geheim123"}).status_code == 200
    assert outside.get("/api/me").json()["external"] is False
    # empty: back to the default ranges
    assert c.put("/api/security", json={"internal_networks": ""}).json()["internal_networks"] == ""
    assert TestClient(c.app, client=OUTSIDE).get("/api/setup").json()["home"] is False


def test_first_setup_page(settings: Settings):
    fresh = dataclasses.replace(settings, admin_password="")      # no account from the environment
    app = create_app(fresh, background=False)
    outside = TestClient(app, client=OUTSIDE)
    assert outside.get("/api/setup").json() == {"needed": True, "home": False, "provider": None}
    assert outside.post("/api/setup", json={"username": "anna", "password": "lang-genug-2026"}).status_code == 403
    home = TestClient(app, client=HOME)
    assert home.post("/api/setup", json={"username": "anna", "password": "kurz"}).status_code == 400
    res = home.post("/api/setup", json={"username": "Anna", "password": "lang-genug-2026", "display_name": "Anna R."})
    assert res.status_code == 201, res.text
    me = home.get("/api/me").json()                                  # signed in right away
    assert (me["name"], me["is_admin"]) == ("anna", True)
    assert home.get("/api/setup").json()["needed"] is False
    other = TestClient(app, client=HOME)
    assert other.post("/api/setup", json={"username": "mallory", "password": "lang-genug-2026"}).status_code == 409


def test_extractor_goes_to_worker_processes(settings: Settings, tmp_path):
    """Text extraction runs in a process pool: the extractor must survive pickling and follow the settings."""
    import pickle
    app = create_app(settings, background=False)
    app.state.system.update({"ocr_lang": "eng", "ocr_max_pages": 5})
    extractor = pickle.loads(pickle.dumps(app.state.make_extractor()))
    assert extractor.keywords == {"ocr": False, "lang": "eng", "max_ocr_pages": 5}
    app.state.index.scan()
    assert app.state.index.extract_pending(app.state.make_extractor(), workers=2) > 0


def test_damaged_settings_are_said_and_kept(settings: Settings):
    """A damaged file is no fresh installation: what was set must not be replaced by the defaults."""
    c = admin(settings)
    for name, address, change in (("system", "/api/system/settings", {"rescan_minutes": 7}),
                                  ("ai", "/api/ai", {"monthly_limit_usd": 3}), ("storage", "/api/storage", {"trash_days": 0}),
                                  ("dran", "/api/dran", {"list": "Haus"}), ("ordnung", "/api/ordnung", {"url": ""})):
        path = settings.data / f"{name}.json"
        assert c.put(address, json=change).status_code == 200, name
        assert path.stat().st_mode & 0o777 == 0o600
        path.write_text('{"mcp": tr')
        for got in (c.get(address), c.put(address, json=change)):
            assert got.status_code == 503 and got.json()["detail"] == {"code": "damaged file", "file": f"{name}.json"}
        if name in ("dran", "ordnung"):          # the list of documents does not depend on these two
            assert c.get("/api/status").json()[name] is False
        assert path.read_text() == '{"mcp": tr'
        path.unlink()


def test_damaged_tags_are_not_overwritten(settings: Settings):
    c = admin(settings)
    c.app.state.index.scan()
    doc = c.get("/api/documents").json()["items"][0]["id"]
    (settings.data / "tags.json").write_text('{"docs": {"abc": ["Ha')
    assert c.put(f"/api/documents/{doc}/tags", json={"tags": ["Neu"]}).status_code == 503
    assert (settings.data / "tags.json").read_text() == '{"docs": {"abc": ["Ha'


def test_a_wrong_field_saves_nothing(settings: Settings):
    c = admin(settings)
    c.put("/api/system/settings", json={"rescan_minutes": 7, "text_workers": 1})
    assert c.put("/api/system/settings", json={"text_workers": 2, "rescan_minutes": 1441}).status_code == 400
    assert c.get("/api/system/settings").json()["text_workers"] == 1
    assert c.put("/api/me/prefs", json={"zoom": 120, "editor": "word"}).status_code == 400
    got = c.get("/api/me/prefs").json()
    assert (got["editor"], got["zoom"]) == ("source", 100)
    assert c.put("/api/me/prefs", json={"editor": "rich"}).json()["editor"] == "rich"


def test_unknown_and_wrong_entries_of_a_person_stay_harmless(settings: Settings):
    import json
    path = settings.data / "prefs.json"
    path.write_text(json.dumps({"version": 1, "users": {
        "oliver": {"shelves": "oliver", "pins": None, "reading": ["x"], "editor": 3, "later": {"a": 1}}}}))
    c = admin(settings)
    assert c.get("/api/me").json()["shelves"] == [] and c.get("/api/me/pins").status_code == 200
    assert c.get("/api/me/reading").json() == {}
    assert c.put("/api/me/shelf", json={"folder": "oliver", "shelf": True}).json() == {"shelves": ["oliver"]}
    assert json.loads(path.read_text())["users"]["oliver"]["later"] == {"a": 1}      # from a newer version: kept


def test_an_impossible_ntfy_address_does_not_stop_a_sign_in(settings: Settings):
    import json
    (settings.data / "security.json").write_text(json.dumps({"ntfy_url": "http://ntfy.example:x/t", "ntfy_token": "tk"}))
    c = TestClient(create_app(settings, background=False), client=OUTSIDE)
    assert c.post("/api/login", json={"username": "oliver", "password": "geheim123"}).status_code == 200


def test_a_second_process_does_not_touch_the_index(tmp_path):
    """Turned away before anything is opened: not one file appears."""
    data, archive = tmp_path / "data", tmp_path / "archiv"
    data.mkdir()
    code = ("import fundament.files as f, sys; f.only_one_process(__import__('pathlib').Path(sys.argv[1]), wait=0); "
            "print('da', flush=True); sys.stdin.read()")
    first = subprocess.Popen([sys.executable, "-c", code, data], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert first.stdout.readline() == "da\n"
        second = subprocess.Popen([sys.executable, "-m", "wissen"], stderr=subprocess.DEVNULL,
                                  env={**os.environ, "WISSEN_DATA": str(data), "WISSEN_ARCHIVE": str(archive), "WISSEN_PORT": "0"})
        time.sleep(4)                    # it waits up to 20 seconds for a predecessor to leave
        assert second.poll() is None and [p.name for p in data.iterdir()] == [".lock"] and not archive.exists()
        second.kill()
        second.wait()
    finally:
        first.kill()
        first.wait()


def test_the_shared_menu_is_served(settings: Settings):
    c = TestClient(create_app(settings, background=False))
    page = c.get("/").text
    assert "data-settings-menu" in page and page.index("fundament/menu.js") < page.index('src="app.js"')
    for name in ("menu.js", "menu.css"):
        assert c.get(f"/fundament/{name}").status_code == 200
