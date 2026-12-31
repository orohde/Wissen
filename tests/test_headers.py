"""Every answer carries the headers that keep the browser from guessing, framing and telling."""
from fastapi.testclient import TestClient

from wissen.app import create_app


def test_security_headers_on_every_answer(settings):
    client = TestClient(create_app(settings, background=False))
    for path in ("/", "/api/version", "/api/documents"):
        res = client.get(path)
        assert res.headers["x-content-type-options"] == "nosniff", path
        assert res.headers["x-frame-options"] == "SAMEORIGIN", path
        assert res.headers["referrer-policy"] == "same-origin", path
        assert "frame-ancestors 'self'" in res.headers["content-security-policy"], path


def test_no_request_body_beyond_the_limit(settings):
    import dataclasses
    client = TestClient(create_app(dataclasses.replace(settings, max_upload_mb=1), background=False))
    assert client.post("/api/login", content=b"{" + b" " * (2 * 1024 * 1024) + b"}",
                       headers={"Content-Type": "application/json"}).status_code == 413

    def chunks():                                      # no length named: counted while it comes
        for _ in range(3):
            yield b" " * (1024 * 1024)
    assert client.post("/api/login", content=chunks(), headers={"Content-Type": "application/json"}).status_code == 413
    assert client.post("/api/login", json={"username": "oliver", "password": "geheim123"}).status_code == 200


def test_maps_only_through_the_shared_file():
    """fundament/maps.js names the address of the app to OpenStreetMap and follows the switch in the settings."""
    from pathlib import Path

    import wissen
    static = Path(wissen.__file__).parent / "static"
    scripts = "".join(p.read_text(encoding="utf-8") for p in static.glob("*.js"))
    assert "L.tileLayer(" not in scripts and "OsmMap.tiles(" in scripts and "'no-referrer'" not in scripts
    assert "fundament/maps.js" in (static / "index.html").read_text(encoding="utf-8")
