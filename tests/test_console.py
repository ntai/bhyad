from __future__ import annotations

import os
import socket
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api import console
from app.main import app
from app.vmbhyve import serial_log
from app.vmbhyve.guest import GuestStatus, VncInfo

from .conftest import make_token

SERIAL = "/api/vms/web/console/serial"
VNC = "/api/vms/web/console/vnc"


@pytest.fixture(autouse=True)
def _isolated_serial_log_state(tmp_path, monkeypatch):
    """These tests start real serial_log captures -- never point them at
    the real /var/log/bhyad/serial, and never let a cached logger from
    one test keep pointing at a previous test's tmp_path."""
    monkeypatch.setattr(serial_log, "LOG_DIR", tmp_path / "serial")
    monkeypatch.setattr(serial_log, "_loggers", {})
    monkeypatch.setattr(serial_log, "_captures", {})


def _headers() -> dict[str, str]:
    return {"authorization": f"Bearer {make_token(['vm-operator'])}"}


def _guest(monkeypatch, tmp_path, *, status=GuestStatus.RUNNING, vnc=None):
    guest = SimpleNamespace(status=status, vnc=vnc, path=tmp_path)
    monkeypatch.setattr(console, "load_guest", lambda session, name: guest)


def _close_code(client, url, **kwargs) -> int:
    with pytest.raises(WebSocketDisconnect) as info:
        with client.websocket_connect(url, **kwargs) as ws:
            ws.receive_bytes()
    return info.value.code


def test_rejects_anonymous(monkeypatch, tmp_path):
    _guest(monkeypatch, tmp_path)
    assert _close_code(TestClient(app), SERIAL) == 1008


def test_rejects_token_without_role(monkeypatch, tmp_path):
    _guest(monkeypatch, tmp_path)
    headers = {"authorization": f"Bearer {make_token([])}"}
    assert _close_code(TestClient(app), SERIAL, headers=headers) == 1008


@pytest.mark.parametrize("origin", ["https://evil.example", "null", ""])
def test_rejects_cookie_from_another_origin(monkeypatch, tmp_path, origin):
    _guest(monkeypatch, tmp_path)
    headers = {"origin": origin, "cookie": f"bhyad_session={make_token(['vm-operator'])}"}
    assert _close_code(TestClient(app), SERIAL, headers=headers) == 1008


def test_accepts_cookie_from_own_origin(monkeypatch, tmp_path):
    _guest(monkeypatch, tmp_path, status=GuestStatus.STOPPED)
    headers = {"origin": "http://testserver", "cookie": f"bhyad_session={make_token(['vm-operator'])}"}
    assert _close_code(TestClient(app), SERIAL, headers=headers) == 4409


def test_serial_bridges_both_ways(monkeypatch, tmp_path):
    """The websocket is a downstream reader of serial_log's own capture
    now, not something that opens the device itself -- so this starts
    that capture directly (same as actions.start_guest would) rather
    than just writing a console file."""
    master, slave = os.openpty()
    try:
        serial_log.start("web", os.ttyname(slave))
        _guest(monkeypatch, tmp_path)
        with TestClient(app).websocket_connect(SERIAL, headers=_headers()) as ws:
            ws.send_bytes(b"ls\r")
            assert os.read(master, 100) == b"ls\r"
            os.write(master, b"ok\r\n")
            assert ws.receive_bytes() == b"ok\r\n"
    finally:
        serial_log.stop("web")
        os.close(master)
        os.close(slave)


def test_multiple_serial_viewers_get_the_same_broadcast(monkeypatch, tmp_path):
    """A nmdm device only ever hands bytes to one reader -- but that
    reader is now always serial_log's own capture thread, so any number
    of browser tabs can watch the same guest at once, each getting a
    fanned-out copy (unlike the old direct-open design, which refused
    a second simultaneous viewer outright)."""
    master, slave = os.openpty()
    try:
        serial_log.start("web", os.ttyname(slave))
        _guest(monkeypatch, tmp_path)
        client = TestClient(app)
        with client.websocket_connect(SERIAL, headers=_headers()) as ws1:
            with client.websocket_connect(SERIAL, headers=_headers()) as ws2:
                os.write(master, b"hello\r\n")
                assert ws1.receive_bytes() == b"hello\r\n"
                assert ws2.receive_bytes() == b"hello\r\n"
    finally:
        serial_log.stop("web")
        os.close(master)
        os.close(slave)


def test_serial_console_unavailable_with_no_capture_running(monkeypatch, tmp_path):
    (tmp_path / "console").write_text("com1=/dev/null\n")
    _guest(monkeypatch, tmp_path)
    assert _close_code(TestClient(app), SERIAL, headers=_headers()) == 4409


def test_vnc_bridges_both_ways(monkeypatch, tmp_path):
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.sendall(b"RFB 003.008\n")
            conn.sendall(conn.recv(100))

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    _guest(monkeypatch, tmp_path, vnc=VncInfo("0.0.0.0", server.getsockname()[1], None))
    with TestClient(app).websocket_connect(VNC, headers=_headers()) as ws:
        assert ws.receive_bytes() == b"RFB 003.008\n"
        ws.send_bytes(b"hello")
        assert ws.receive_bytes() == b"hello"
    thread.join(timeout=5)
    server.close()
