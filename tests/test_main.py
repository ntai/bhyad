from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app import main as main_module
from app.main import app

client = TestClient(app)

_STATIC_DIR = Path(__file__).resolve().parent.parent / "app" / "static"


def test_root_serves_frontend_index():
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.text == (_STATIC_DIR / "index.html").read_text()


def test_unknown_spa_route_falls_back_to_index():
    resp = client.get("/vms/edit/some-vm")
    assert resp.status_code == 200
    assert resp.text == (_STATIC_DIR / "index.html").read_text()


def test_real_asset_file_is_served_directly():
    asset = next((_STATIC_DIR / "assets").iterdir())
    resp = client.get(f"/assets/{asset.name}")
    assert resp.status_code == 200
    assert resp.content == asset.read_bytes()


def test_unknown_api_path_still_404s_instead_of_falling_back():
    resp = client.get("/api/this-does-not-exist")
    assert resp.status_code == 404


def test_frontend_config_derives_from_keycloak_issuer():
    # tests/conftest.py's test config sets keycloak.issuer to this value.
    resp = client.get("/api/frontend-config")
    assert resp.status_code == 200
    assert resp.json() == {
        "auth_backend": "keycloak",
        "keycloak_url": "https://kc.test",
        "keycloak_realm": "bhyad",
        "keycloak_client_id": "bhyad-frontend",
        "vm_poll_interval_ms": 5000,
    }


def test_path_traversal_falls_back_to_index_instead_of_escaping(tmp_path):
    # The HTTP client itself normalizes "../" segments out of a request
    # URL before it's ever sent, so a TestClient.get() call can't
    # actually exercise this guard end-to-end — call the route function
    # directly with a raw, unnormalized full_path instead, the way a
    # request smuggling a literal ".." past some other layer could.
    secret = tmp_path / "secret.txt"
    secret.write_text("should never be served")
    traversal = "../" * 10 + str(secret).lstrip("/")

    resp = main_module.serve_frontend(traversal)

    assert str(resp.path) == str(_STATIC_DIR / "index.html")
