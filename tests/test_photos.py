"""Photos lying in the folders: listing, small pictures, rights, trash, many files and broken ones."""

import hashlib
import io
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from wissen import links, photos
from wissen.app import create_app
from wissen.config import Settings

API = {"Authorization": "Bearer tok"}
FOLDER = "oliver/Reise/Fotos"


def picture(path: Path, size=(64, 48), colour=(40, 120, 90), **save) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, colour).save(path, **save)
    return path


@pytest.fixture
def client(settings: Settings) -> TestClient:
    root = settings.archive
    exif = Image.Exif()
    exif[0x0112] = 6                            # lies on its side
    exif[0x0132] = "2026:06:14 09:30:00"
    picture(root / FOLDER / "Bild 10.jpg", exif=exif)
    picture(root / FOLDER / "Bild 9.png")
    picture(root / FOLDER / "Bild 11.webp")
    picture(root / FOLDER / "Bild 12.HEIC", format="HEIF")
    (root / FOLDER / "Bild 13.jpg").write_bytes(b"not a picture")
    whole = picture(root / FOLDER / "Bild 14.jpg", (900, 700)).read_bytes()
    (root / FOLDER / "Bild 14.jpg").write_bytes(whole[:len(whole) // 3])       # torn off while copying
    picture(root / FOLDER / "Nord/eins.jpg")
    picture(root / "erika/Privat/geheim.jpg")
    picture(root / "oliver/Reise/Tagebuch.assets/anhang.jpg")
    picture(root / "oliver/.hidden/x.jpg")
    picture(root / "_Eingang/x.jpg")
    picture(root / "lose.jpg")
    (root / "oliver/Reise/Tagebuch.md").write_text(
        "---\ntitle: Tagebuch\nid: abc123def0\n---\n\n```fotos\nordner: Fotos\nanzahl: 5\n```\n", encoding="utf-8")
    app = create_app(settings, background=False)
    app.state.index.scan()
    app.state.index.sync_photos()
    return TestClient(app)


def listing(client: TestClient, folder="Reise/Fotos", **params) -> dict:
    r = client.get("/api/photos", params={"folder": folder, **params}, headers=API)
    assert r.status_code == 200
    return r.json()


def key_of(client: TestClient, name: str, folder="Reise/Fotos") -> str:
    return next(p["key"] for p in listing(client, folder)["items"] if p["name"] == name)


def member(client: TestClient, areas: dict) -> TestClient:
    r = client.post("/api/users", headers=API, json={"name": "erika", "password": "erika-geheim-1", "areas": areas})
    assert r.status_code == 201, r.text
    other = TestClient(client.app)
    assert other.post("/api/login", json={"username": "erika", "password": "erika-geheim-1"}).status_code == 200
    return other


def test_listing_order_size_and_folders(client: TestClient):
    data = listing(client)
    assert [p["name"] for p in data["items"]] == [
        "Bild 9.png", "Bild 10.jpg", "Bild 11.webp", "Bild 12.HEIC", "Bild 13.jpg", "Bild 14.jpg"]
    turned = data["items"][1]
    assert (turned["width"], turned["height"], turned["taken"]) == (48, 64, "2026-06-14T09:30:00")
    assert [p["broken"] for p in data["items"]] == [False, False, False, False, True, False]
    assert [(f["folder"], f["count"]) for f in data["folders"]] == [("Reise/Fotos/Nord", 1)]


def test_only_real_photo_folders(client: TestClient):
    """Not the pictures of a page, nothing hidden, nothing from the inbox or the archive's root."""
    with client.app.state.index.connect() as con:
        paths = {r[0] for r in con.execute("SELECT path FROM photos")}
    assert not any(".assets" in p or ".hidden" in p or p.startswith("_") or "/" not in p for p in paths)
    assert listing(client, "Reise")["items"] == []
    assert listing(client, "Reise/Tagebuch.assets")["items"] == []


def test_small_pictures_and_original_untouched(client: TestClient, settings: Settings):
    before = {p.name: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
              for p in (settings.archive / FOLDER).glob("*.*")}
    for name in ("Bild 9.png", "Bild 10.jpg", "Bild 11.webp", "Bild 12.HEIC"):
        for kind in ("thumb", "preview"):
            r = client.get(f"/api/photos/{key_of(client, name)}/{kind}", headers=API)
            assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
            assert "immutable" in r.headers["cache-control"]
    turned = client.get(f"/api/photos/{key_of(client, 'Bild 10.jpg')}/thumb", headers=API)
    assert Image.open(io.BytesIO(turned.content)).size == (48, 64)
    file = client.get(f"/api/photos/{key_of(client, 'Bild 10.jpg')}/file?download=true", headers=API)
    assert file.content == (settings.archive / FOLDER / "Bild 10.jpg").read_bytes()
    assert file.headers["content-disposition"].startswith("attachment")
    assert before == {p.name: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
                      for p in (settings.archive / FOLDER).glob("*.*")}


def test_broken_files(client: TestClient):
    for name in ("Bild 13.jpg", "Bild 14.jpg"):
        key = key_of(client, name)
        assert client.get(f"/api/photos/{key}/thumb", headers=API).status_code == 404
        assert client.get(f"/api/photos/{key}/preview", headers=API).status_code == 404
        assert client.get(f"/api/photos/{key}/file", headers=API).status_code == 200      # still to be had
    assert not list(client.app.state.photo_cache.rglob("*.tmp"))


def test_too_large_is_not_opened(client: TestClient, settings: Settings, monkeypatch):
    monkeypatch.setattr(photos, "MAX_PIXELS", 1000)
    picture(settings.archive / FOLDER / "riesig.png")
    client.app.state.index.sync_photos()
    assert next(p for p in listing(client)["items"] if p["name"] == "riesig.png")["broken"]


def test_rights(client: TestClient):
    secret = key_of(client, "geheim.jpg", "Privat")
    mine = key_of(client, "Bild 9.png")
    anonymous = TestClient(client.app)
    assert anonymous.get("/api/photos").status_code == 401
    erika = member(client, {"erika": "read"})
    for kind in ("thumb", "preview", "file"):
        assert anonymous.get(f"/api/photos/{mine}/{kind}").status_code == 401
        assert erika.get(f"/api/photos/{mine}/{kind}").status_code == 404
        assert erika.get(f"/api/photos/{secret}/{kind}").status_code == 200
    assert erika.get("/api/photos", params={"folder": "Reise/Fotos", "areas": "oliver"}).json()["items"] == []
    assert erika.get("/api/photos", params={"folder": ""}).json()["folders"] == [
        {"folder": "Privat", "count": 1, "cover": secret}]
    assert "Reise" not in json.dumps(erika.get("/api/tree").json())
    assert erika.post(f"/api/photos/{secret}/trash").status_code == 403           # may read, not write
    assert erika.post(f"/api/photos/{mine}/trash").status_code == 404


def test_path_tricks(client: TestClient, settings: Settings, tmp_path: Path):
    outside = picture(tmp_path / "draussen.jpg")
    os.symlink(outside, settings.archive / FOLDER / "link.jpg")
    os.symlink(settings.archive / "erika/Privat", settings.archive / FOLDER / "Umweg")
    client.app.state.index.sync_photos()
    assert "link.jpg" not in [p["name"] for p in listing(client)["items"]]
    for folder in ("../erika/Privat", "Reise/../../erika/Privat", "Reise/Fotos/Umweg", "/etc", "%"):
        assert listing(client, folder)["items"] == []
    for key in ("..%2F..%2Fdata", "%2e%2e", "0" * 24, "%25"):
        assert client.get(f"/api/photos/{key}/file", headers=API).status_code == 404
    # swapped for a link after it was read in: not followed out of the area
    key = key_of(client, "Bild 9.png")
    (settings.archive / FOLDER / "Bild 9.png").unlink()
    os.symlink(settings.archive / "erika/Privat/geheim.jpg", settings.archive / FOLDER / "Bild 9.png")
    assert client.get(f"/api/photos/{key}/file", headers=API).status_code == 404


def test_tree_counts_photos(client: TestClient):
    root = client.get("/api/tree", headers=API).json()
    trip = next(c for c in root["children"] if c["name"] == "Reise")
    assert (trip["count"], trip["photos"]) == (1, 7)
    assert trip["children"][0]["photos"] == 7 and trip["children"][0]["children"][0]["photos"] == 1
    assert root["photos"] == 8


def test_trash_and_back(client: TestClient, settings: Settings):
    seq = client.app.state.changes.seq
    key = key_of(client, "Bild 9.png")
    r = client.post(f"/api/photos/{key}/trash", headers=API)
    assert r.status_code == 200
    assert client.app.state.changes.seq == seq + 1                # open pages hear about it
    assert "Bild 9.png" not in [p["name"] for p in listing(client)["items"]]
    item = next(i for i in client.get("/api/trash", headers=API).json()["items"] if i["photo"])
    assert (item["title"], item["folder"], item["trash_path"]) == ("Bild 9.png", "Reise/Fotos", r.json()["trash_path"])
    assert client.get("/api/trash/file", params={"path": item["trash_path"]}, headers=API).headers["content-type"] == "image/png"
    back = client.post("/api/trash/restore", json={"trash_path": item["trash_path"]}, headers=API)
    assert back.status_code == 200 and back.json()["title"] == "Bild 9.png"
    assert key_of(client, "Bild 9.png") == key                    # same file, same small picture
    client.post(f"/api/photos/{key}/trash", headers=API)
    assert client.post("/api/trash/purge", json={"trash_path": item["trash_path"]}, headers=API).status_code == 200
    assert not (settings.archive / item["trash_path"]).exists()


def test_folder_move_takes_photos_and_gallery_block_along(client: TestClient, settings: Settings):
    r = client.post("/api/folders/move", headers=API,
                    json={"area": "oliver", "folder": "Reise/Fotos", "to_folder": "Archiv/Bilder"})
    assert r.status_code == 200, r.text
    assert len(listing(client, "Archiv/Bilder")["items"]) == 6 and listing(client)["items"] == []
    page = (settings.archive / "oliver/Reise/Tagebuch.md").read_text(encoding="utf-8")
    assert "```fotos\nordner: ../Archiv/Bilder\nanzahl: 5\n```" in page
    r = client.post("/api/documents/abc123def0/move", headers=API, json={"folder": "Archiv"})
    assert r.status_code == 200
    assert "ordner: Bilder\n" in (settings.archive / "oliver/Archiv/Tagebuch.md").read_text(encoding="utf-8")


def test_gallery_block_without_folder_and_other_code_blocks():
    own = "```photos\nfolder:\n```\n"
    assert links.rebase(own, "a/x/Seite.md", "a/y/Seite.md") == "```photos\nfolder: ../x\n```\n"
    other = "```yaml\nordner: Fotos\n```\n"
    assert links.rebase(other, "a/x/Seite.md", "a/y/Seite.md") == other


def test_changed_and_removed_files(client: TestClient, settings: Settings):
    index, cache = client.app.state.index, client.app.state.photo_cache
    assert index.sync_photos() == 0
    old = key_of(client, "Bild 9.png")
    client.get(f"/api/photos/{old}/thumb", headers=API)
    picture(settings.archive / FOLDER / "Bild 9.png", (80, 80), (200, 180, 20))
    (settings.archive / FOLDER / "Nord/eins.jpg").unlink()
    assert index.sync_photos() == 2
    assert key_of(client, "Bild 9.png") != old
    assert photos.prune_cache(cache, index.photo_keys()) == 1


def test_two_thousand_photos(client: TestClient, settings: Settings):
    """Read in quickly, listed quickly, and a queue of small pictures leaves the server free."""
    data = picture(settings.archive / "vorlage.jpg", (1200, 900), quality=80).read_bytes()
    folder = settings.archive / "oliver/Viele"
    folder.mkdir()
    for n in range(2000):
        (folder / f"IMG_{n}.jpg").write_bytes(data)
    index = client.app.state.index
    assert index.sync_photos() == 2000
    items = listing(client, "Viele")["items"]
    assert len(items) == 2000 and [p["name"] for p in items[:3]] == ["IMG_0.jpg", "IMG_1.jpg", "IMG_2.jpg"]
    busy = peak = 0
    real = photos.render

    def slow(*args):
        nonlocal busy, peak
        busy += 1
        peak = max(peak, busy)
        time.sleep(0.03)
        busy -= 1
        return real(*args)

    photos.render, waited = slow, []
    try:
        with client, ThreadPoolExecutor(60) as pool:              # one running app, 60 requests at once
            jobs = [pool.submit(client.get, f"/api/photos/{p['key']}/thumb", headers=API) for p in items[:60]]
            time.sleep(0.1)
            start = time.time()
            assert client.get("/api/me", headers=API).status_code == 200
            waited.append(time.time() - start)
            open_jobs = sum(not j.done() for j in jobs)
            assert all(j.result().status_code == 200 for j in jobs)
    finally:
        photos.render = real
    assert open_jobs > 0 and waited[0] < 0.5                       # answered while the queue was still long
    assert peak <= 2


def test_texts_in_all_languages():
    static = Path(photos.__file__).parent / "static"
    app = (static / "app.js").read_text(encoding="utf-8")
    keys = set(re.findall(r'^\s+"(ph\.[a-z]+)":', app, re.M))
    assert keys and set(re.findall(r"t\('(ph\.[a-z]+)'", app)) <= keys
    for key in keys:
        assert app.count(f'"{key}":') == 2
        for lang in ("fr", "it"):
            assert f'"{key}":' in (static / f"i18n-{lang}.js").read_text(encoding="utf-8")
