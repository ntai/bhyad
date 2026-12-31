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
_PUBLIC_URL_LINE = 'public_url: "https://bhyad.test"\n'
_KEYCLOAK_BLOCK = "keycloak:\n  issuer: https://kc.test/realms/bhyad\n  audience: bhyad-api\n" + _PUBLIC_URL_LINE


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
    isolated_config(_KEYCLOAK_BLOCK)
    with pytest.raises(RuntimeError, match="database.url"):
        config.get_settings()


def test_get_settings_defaults_roles_and_cors(isolated_config):
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE
    )
    settings = config.get_settings()
    assert settings.auth_backend == "keycloak"
    assert settings.role_operator == "vm-operator"
    assert settings.cors_origins == ["http://localhost:5173", "http://127.0.0.1:5173"]
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000


def test_get_settings_reads_server_host_and_port(isolated_config):
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE + "server:\n"
        "  host: 0.0.0.0\n"
        "  port: 9000\n"
    )
    settings = config.get_settings()
    assert settings.host == "0.0.0.0"
    assert settings.port == 9000


def test_get_settings_cookie_secure_defaults_true(isolated_config):
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE
    )
    assert config.get_settings().cookie_secure is True


def test_get_settings_cookie_secure_can_be_disabled(isolated_config):
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE + "server:\n"
        "  cookie_secure: false\n"
    )
    assert config.get_settings().cookie_secure is False


def test_get_settings_vm_poll_interval_defaults_to_5_seconds(isolated_config):
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE
    )
    assert config.get_settings().vm_poll_interval_seconds == 5


def test_get_settings_vm_poll_interval_can_be_configured(isolated_config):
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE + "server:\n"
        "  vm_poll_interval_seconds: 10\n"
    )
    assert config.get_settings().vm_poll_interval_seconds == 10


def test_get_settings_local_backend_requires_secret(isolated_config):
    isolated_config("auth:\n  backend: local\ndatabase:\n" + _SQLITE_URL_LINE)
    with pytest.raises(RuntimeError, match="auth.secret"):
        config.get_settings()


def test_get_settings_local_backend_defaults(isolated_config):
    isolated_config(
        "auth:\n  backend: local\n  secret: test-secret\ndatabase:\n" + _SQLITE_URL_LINE
    )
    settings = config.get_settings()
    assert settings.auth_backend == "local"
    assert settings.keycloak_issuer is None
    assert settings.local_auth_secret == "test-secret"
    assert settings.local_auth_group == "bhyad"
    assert settings.local_auth_pam_service == "login"


def test_get_settings_local_backend_custom_group_and_service(isolated_config):
    isolated_config(
        "auth:\n"
        "  backend: local\n"
        "  secret: test-secret\n"
        "  group: custom-group\n"
        "  pam_service: custom-service\n"
        "database:\n" + _SQLITE_URL_LINE
    )
    settings = config.get_settings()
    assert settings.local_auth_group == "custom-group"
    assert settings.local_auth_pam_service == "custom-service"


def test_get_settings_rejects_unknown_auth_backend(isolated_config):
    isolated_config("auth:\n  backend: bogus\ndatabase:\n" + _SQLITE_URL_LINE)
    with pytest.raises(RuntimeError, match="auth.backend"):
        config.get_settings()


def test_get_settings_users_portal_defaults_to_unconfigured(isolated_config):
    # keycloak_admin/smtp are optional — absent in a fresh bhyad.yaml, the
    # rest of the app (and the test suite's own config) must still work.
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE
    )
    settings = config.get_settings()
    assert settings.keycloak_admin_username is None
    assert settings.keycloak_admin_password is None
    assert settings.smtp is None


def test_get_settings_pxe_isos_default_to_the_builtins(isolated_config):
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE
    )
    settings = config.get_settings()
    assert settings.pxe_isos == config._BUILTIN_PXE_ISOS


def test_get_settings_reads_keycloak_admin_and_smtp(isolated_config):
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE + "keycloak_admin:\n"
        "  username: bhyad-admin\n"
        "  password: s3cret\n"
        "smtp:\n"
        "  host: localhost\n"
        "  from: bhyad@example.com\n"
        "  auth_username: smtpuser\n"
        "  auth_password: smtppass\n"
        "  starttls: true\n"
    )
    settings = config.get_settings()
    assert settings.keycloak_admin_username == "bhyad-admin"
    assert settings.keycloak_admin_password == "s3cret"
    assert settings.smtp.host == "localhost"
    assert settings.smtp.port == 25
    assert settings.smtp.from_addr == "bhyad@example.com"
    assert settings.smtp.auth_username == "smtpuser"
    assert settings.smtp.auth_password == "smtppass"
    assert settings.smtp.starttls is True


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
        "  - https://example.com\n" + _PUBLIC_URL_LINE
    )
    settings = config.get_settings()
    assert settings.keycloak_jwks_url == "https://kc.test/custom-jwks"
    assert settings.role_operator == "custom-operator"
    assert settings.cors_origins == ["https://example.com"]


def test_get_settings_always_includes_builtin_templates_dir(isolated_config):
    # No template_dirs: key at all — a fresh install's config, per the
    # deploy/etc/bhyad.yaml.example sample.
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE
    )
    settings = config.get_settings()
    assert settings.template_dirs == [config._BUILTIN_TEMPLATES_DIR]


def test_get_settings_appends_configured_template_dirs_after_builtin(isolated_config, tmp_path):
    extra = tmp_path / "extra-templates"
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE + "template_dirs:\n"
        f"  - {extra}\n"
    )
    settings = config.get_settings()
    assert settings.template_dirs == [config._BUILTIN_TEMPLATES_DIR, extra]


def test_get_settings_reads_pxe_isos(isolated_config):
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE + "pxe_isos:\n"
        "  - label: netboot.xyz (menu)\n"
        "    url: https://boot.netboot.xyz/ipxe/netboot.xyz.iso\n"
        "    filename: netboot.xyz.iso\n"
        "  - label: iPXE (plain PXE)\n"
        "    url: https://boot.ipxe.org/ipxe.iso\n"
        "    filename: ipxe.iso\n"
    )
    settings = config.get_settings()
    assert [p.label for p in settings.pxe_isos] == ["netboot.xyz (menu)", "iPXE (plain PXE)"]
    assert settings.pxe_isos[0].url == "https://boot.netboot.xyz/ipxe/netboot.xyz.iso"
    assert settings.pxe_isos[0].filename == "netboot.xyz.iso"
    assert settings.pxe_isos[1].url == "https://boot.ipxe.org/ipxe.iso"
    assert settings.pxe_isos[1].filename == "ipxe.iso"


def test_get_settings_appends_a_distinct_configured_pxe_iso_to_the_builtins(isolated_config):
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE + "pxe_isos:\n"
        "  - label: custom\n"
        "    url: https://example.com/custom.iso\n"
        "    filename: custom.iso\n"
    )
    settings = config.get_settings()
    assert [p.label for p in settings.pxe_isos] == ["netboot.xyz (menu)", "iPXE (plain PXE)", "custom"]


def test_get_settings_skips_malformed_pxe_iso_entries(isolated_config):
    isolated_config(
        _KEYCLOAK_BLOCK +
        "database:\n" + _SQLITE_URL_LINE + "pxe_isos:\n"
        "  - label: missing filename\n"
        "    url: https://example.com/no-filename.iso\n"
        "  - label: good\n"
        "    url: https://boot.ipxe.org/ipxe.iso\n"
        "    filename: ipxe.iso\n"
    )
    settings = config.get_settings()
    # The malformed entry is dropped; "good" overrides the ipxe.iso builtin
    # (same filename) but the netboot.xyz.iso builtin is untouched.
    assert [p.label for p in settings.pxe_isos] == ["netboot.xyz (menu)", "good"]
