from __future__ import annotations

import os

import pytest

from app import config

# _vm_dirs_from_db deliberately opens its own engine (see the function's
# docstring — it can't go through db.get_session_factory() without
# recursing into get_settings()). Under sqlite, a second engine against
# "sqlite:///:memory:" is a *different*, empty database — each :memory:
# connection is its own isolated database by design — so the "reads an
# existing row" path can't be unit-tested here the way it can against a
# real Postgres (verified live instead); these two only exercise the
# "DB/table not ready yet" fallback, which matters just as much in
# practice (it's exactly what happens on a box's very first boot, before
# init_db() has run).

_SQLITE_URL_LINE = '  url: "sqlite:///:memory:"\n'


def test_vm_dirs_from_db_returns_none_when_unset():
    assert config._vm_dirs_from_db(config.get_settings().database_url) is None


def test_vm_dirs_from_db_returns_none_on_bad_url():
    assert config._vm_dirs_from_db("postgresql+psycopg://nope:nope@127.0.0.1:1/nope") is None


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    """Points BHYAD_CONFIG at a throwaway file and clears get_settings()'s
    cache so a test can exercise a specific config shape, then restores
    the real (conftest-provided) config afterward so later tests aren't
    affected by whatever this test left cached.

    Restores the env var directly rather than relying on monkeypatch's
    own revert-on-teardown: fixture teardown order is reverse-of-setup,
    so this fixture's post-yield code runs *before* monkeypatch's own
    teardown, while the env var is still pointed at the throwaway file."""
    real_config = os.environ["BHYAD_CONFIG"]

    def _write(yaml_text: str) -> None:
        path = tmp_path / "bhyad.yaml"
        path.write_text(yaml_text)
        monkeypatch.setenv("BHYAD_CONFIG", str(path))
        config.get_settings.cache_clear()

    yield _write
    os.environ["BHYAD_CONFIG"] = real_config
    config.get_settings.cache_clear()
    config.get_settings()


def test_get_settings_missing_file_raises(tmp_path, monkeypatch):
    real_config = os.environ["BHYAD_CONFIG"]
    monkeypatch.setenv("BHYAD_CONFIG", str(tmp_path / "nope.yaml"))
    config.get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="config file not found"):
            config.get_settings()
    finally:
        os.environ["BHYAD_CONFIG"] = real_config
        config.get_settings.cache_clear()
        config.get_settings()


def test_get_settings_requires_keycloak_fields(isolated_config):
    isolated_config("database:\n" + _SQLITE_URL_LINE)
    with pytest.raises(RuntimeError, match="keycloak.issuer"):
        config.get_settings()


def test_get_settings_requires_database_url(isolated_config):
    isolated_config("keycloak:\n  issuer: https://kc.test/realms/bhyad\n  audience: bhyad-api\n")
    with pytest.raises(RuntimeError, match="database.url"):
        config.get_settings()


def test_get_settings_defaults_roles_and_cors(isolated_config):
    isolated_config(
        "keycloak:\n  issuer: https://kc.test/realms/bhyad\n  audience: bhyad-api\n"
        "database:\n" + _SQLITE_URL_LINE
    )
    settings = config.get_settings()
    assert settings.role_viewer == "vm-viewer"
    assert settings.role_operator == "vm-operator"
    assert settings.cors_origins == ["http://localhost:5173", "http://127.0.0.1:5173"]


def test_get_settings_reads_full_config(isolated_config):
    isolated_config(
        "keycloak:\n"
        "  issuer: https://kc.test/realms/bhyad\n"
        "  audience: bhyad-api\n"
        "  jwks_url: https://kc.test/custom-jwks\n"
        "database:\n" + _SQLITE_URL_LINE + "roles:\n"
        "  viewer: custom-viewer\n"
        "  operator: custom-operator\n"
        "cors_origins:\n"
        "  - https://example.com\n"
    )
    settings = config.get_settings()
    assert settings.keycloak_jwks_url == "https://kc.test/custom-jwks"
    assert settings.role_viewer == "custom-viewer"
    assert settings.role_operator == "custom-operator"
    assert settings.cors_origins == ["https://example.com"]
