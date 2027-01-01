from __future__ import annotations

import os
import socket
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api import console
from app.main import app
from app.vmbhyve.guest import GuestStatus, VncInfo

from .conftest import make_token

SERIAL = "/api/vms/web/console/serial"
VNC = "/api/vms/web/console/vnc"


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
    master, slave = os.openpty()
    try:
        (tmp_path / "console").write_text(f"com1={os.ttyname(slave)}\n")
        _guest(monkeypatch, tmp_path)
        with TestClient(app).websocket_connect(SERIAL, headers=_headers()) as ws:
            ws.send_bytes(b"ls\r")
            assert os.read(master, 100) == b"ls\r"
            os.write(master, b"ok\r\n")
            assert ws.receive_bytes() == b"ok\r\n"
            # Closing the tab must free the console by itself. Wait for that
            # before leaving the block, which would cancel the app task.
            ws.close()
            deadline = time.monotonic() + 5
            while console._serial_in_use and time.monotonic() < deadline:
                time.sleep(0.01)
            assert console._serial_in_use == set()
    finally:
        os.close(master)
        os.close(slave)


def test_second_serial_viewer_is_refused(monkeypatch, tmp_path):
    (tmp_path / "console").write_text("com1=/dev/null\n")
    _guest(monkeypatch, tmp_path)
    monkeypatch.setattr(console, "_serial_in_use", {"web"})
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
