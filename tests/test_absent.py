"""A share that is away for a moment must not empty the index."""

import errno
import functools
import os
import shutil
import threading

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import make_pdf
from wissen import absent
from wissen.app import _worker, create_app
from wissen.index import Index
from wissen.textextract import extract

AWAY = "ablage/Projekte"


@pytest.fixture
def index(settings) -> Index:
    """An area with one share in it: six PDFs and three photos, plus a folder of its own."""
    share = settings.archive / AWAY / "P1"
    share.mkdir(parents=True)
    for i in range(6):
        (share / f"Gutachten {i}.pdf").write_bytes(make_pdf(f"Spannstahl {i}"))
        if i < 3:
            Image.new("RGB", (40, 30), (i * 40, 90, 90)).save(share / f"Bild {i}.jpg")
    (settings.archive / "ablage/Notizen").mkdir()
    (settings.archive / "ablage/Notizen/Seite.md").write_text("# Seite\n")
    idx = Index(settings.db_path, settings.archive)
    return idx


@pytest.fixture
def mounted(monkeypatch, settings):
    """Let the share be a file system of its own as long as it holds something."""
    share, real = settings.archive / AWAY, absent._device

    def device(path):
        if path == share and any(share.iterdir()):
            return 4711
        return real(path)
    monkeypatch.setattr(absent, "_device", device)


def read(index: Index) -> dict:
    result = index.scan()
    index.sync_photos()
    index.extract_pending(functools.partial(extract, ocr=False))
    with index.connect() as con:        # texts of the same second are always kept, that would prove nothing
        con.execute("UPDATE texts SET extracted_at='2026-01-01T00:00:00'")
    return result


def counts(index: Index) -> tuple[int, int, int]:
    with index.connect() as con:
        return tuple(con.execute(f"SELECT COUNT(*) FROM {t} WHERE {w}").fetchone()[0] for t, w in (
            ("files", "path LIKE 'ablage/Projekte/%'"), ("photos", "1"), ("texts", "body LIKE '%Spannstahl%'")))


def unmount(settings, tmp_path):
    shutil.move(settings.archive / AWAY / "P1", tmp_path / "weg")


def mount(settings, tmp_path):
    shutil.move(tmp_path / "weg", settings.archive / AWAY / "P1")


def test_mount_away_keeps_documents_photos_and_texts(index, mounted, settings, tmp_path):
    read(index)
    assert counts(index) == (6, 3, 6) and index.missing() == []
    unmount(settings, tmp_path)
    result = read(index)
    assert result["removed"] == 0 and result["missing"] == [AWAY]
    assert counts(index) == (6, 3, 6)
    assert index.documents(["ablage"], recursive=True, query="Spannstahl")["total"] == 6
    [item] = index.missing()
    assert (item["path"], item["documents"], item["photos"]) == (AWAY, 6, 3)
    since = item["since"]
    read(index)                                         # still away: nothing changes, not even the time
    assert counts(index) == (6, 3, 6) and index.missing()[0]["since"] == since
    assert not index.returned()
    mount(settings, tmp_path)
    assert index.returned()
    result = read(index)
    assert result["hashed"] == 0 and index.missing() == [] and counts(index) == (6, 3, 6)


def test_folder_deleted_outside_still_vanishes(index, settings):
    """No mount, and the area holds other files: somebody deleted the folder."""
    read(index)
    shutil.rmtree(settings.archive / AWAY)
    result = read(index)
    assert result["removed"] == 6 and index.missing() == [] and counts(index) == (0, 0, 0)


def test_file_deleted_on_a_mount_vanishes(index, mounted, settings):
    read(index)
    (settings.archive / AWAY / "P1/Gutachten 0.pdf").unlink()
    (settings.archive / AWAY / "P1/Bild 0.jpg").unlink()
    read(index)
    assert counts(index)[:2] == (5, 2) and index.missing() == []


def test_unreadable_folder_is_kept(index, settings, monkeypatch):
    read(index)
    share, real = settings.archive / AWAY, os.scandir

    def scandir(path="."):
        if str(path).startswith(str(share)):
            raise OSError(errno.ENOTCONN, "Transport endpoint is not connected", str(path))
        return real(path)
    monkeypatch.setattr(os, "scandir", scandir)
    assert read(index)["missing"] == [AWAY]
    assert counts(index) == (6, 3, 6)
    monkeypatch.setattr(os, "scandir", real)
    read(index)
    assert index.missing() == []


def test_mount_lost_during_the_walk(index, settings, monkeypatch):
    read(index)
    share, real, asked = settings.archive / AWAY, absent._device, []

    def device(path):
        if path != share:
            return real(path)
        asked.append(path)
        return 4711 if len(asked) == 1 else 1
    monkeypatch.setattr(absent, "_device", device)
    (share / "P1/Gutachten 1.pdf").unlink()
    assert index.scan()["removed"] == 0


@pytest.mark.parametrize("gone", [True, False])
def test_whole_area_empty_or_missing(index, settings, gone):
    shutil.rmtree(settings.archive / "ablage/Notizen")
    read(index)
    shutil.rmtree(settings.archive / "ablage")
    if not gone:
        (settings.archive / "ablage").mkdir()
    assert read(index)["missing"] == ["ablage"]
    assert counts(index) == (6, 3, 6)


def test_small_area_and_renamed_area_vanish(index, settings):
    read(index)
    shutil.rmtree(settings.archive / "gemeinsam")                        # one document only
    (settings.archive / "ablage").rename(settings.archive / "buero")     # everything is there, under a new name
    read(index)
    assert index.missing() == [] and counts(index)[0] == 0
    assert "gemeinsam" not in {a["name"] for a in index.areas()}
    with index.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM photos WHERE area='buero'").fetchone()[0] == 3


def test_area_with_photos_only(index, settings, tmp_path):
    folder = settings.archive / "bilder/Reise"
    folder.mkdir(parents=True)
    for i in range(6):
        Image.new("RGB", (30 + i, 30)).save(folder / f"{i}.png")
    read(index)
    shutil.move(settings.archive / "bilder", tmp_path / "bilder")
    read(index)
    assert [(m["path"], m["photos"]) for m in index.missing()] == [("bilder", 6)]
    shutil.move(tmp_path / "bilder", settings.archive / "reisen")
    read(index)
    assert index.missing() == []


def test_other_archive_folder_is_no_outage(index, mounted, settings, tmp_path):
    read(index)
    other = tmp_path / "anderes"
    (other / "neu").mkdir(parents=True)
    (other / "neu/a.pdf").write_bytes(make_pdf("Neu"))
    index.archive = other
    read(index)
    assert index.missing() == [] and index.meta()["total"] == 1 and counts(index) == (0, 0, 0)


def test_text_is_not_marked_as_broken_during_an_outage(index, settings, tmp_path):
    index.scan()
    unmount(settings, tmp_path)
    index.extract_pending(functools.partial(extract, ocr=False))
    assert index.text_status()["errors"] == 0
    mount(settings, tmp_path)
    read(index)
    assert counts(index)[2] == 6


def test_api_reports_and_forgets(index, mounted, settings, tmp_path):
    read(index)
    unmount(settings, tmp_path)
    read(index)
    app = create_app(settings, background=False)
    client = TestClient(app)
    assert client.post("/api/login", json={"username": "oliver", "password": "geheim123"}).status_code == 200
    assert [m["path"] for m in client.get("/api/status").json()["missing"]] == [AWAY]
    assert index.missing(["erika"]) == []               # nobody learns of folders they may not see
    doc = client.get("/api/documents", params={"areas": "ablage", "q": "Spannstahl"}).json()["items"][0]
    assert client.get(f"/api/documents/{doc['id']}/file").status_code == 404
    assert client.post("/api/missing/forget", json={"path": "oliver"}).status_code == 404
    assert client.post("/api/missing/forget", json={"path": AWAY}).status_code == 200
    assert client.get("/api/status").json()["missing"] == []
    read(index)
    assert counts(index) == (0, 0, 0) and index.missing() == []


def test_open_pages_hear_of_it(index, mounted, settings, tmp_path, monkeypatch):
    """The bar appears and goes without a reload, although no document changed."""
    read(index)
    app = create_app(settings, background=False)
    told = []
    monkeypatch.setattr(app.state.changes, "notify", lambda *topics: told.append(topics))

    def one_round():
        told.clear()
        app.state.full_scan.set()
        _worker(app, threading.Event())         # rescan_minutes=0: one round, then it returns
        return ("docs", "inbox") in told
    one_round()
    assert not one_round()
    unmount(settings, tmp_path)
    assert one_round() and not one_round()
    mount(settings, tmp_path)
    assert one_round() and not one_round()
