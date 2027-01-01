"""Browser console: WebSocket bridges to a running guest's serial port
(nmdm) and graphical display (bhyve's fbuf VNC server)."""

from __future__ import annotations

import asyncio
import os
import tty
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, status

from .. import auth
from ..config import get_settings
from ..db import get_session_factory
from ..vmbhyve.guest import Guest, GuestStatus, load_guest

router = APIRouter(prefix="/api/vms", tags=["console"])

# A nmdm device hands each byte to just one reader, so two viewers would each
# see part of the output.
_serial_in_use: set[str] = set()

_NOT_FOUND = 4404
_UNAVAILABLE = 4409


def _authorized(websocket: WebSocket) -> bool:
    """Same tokens as the HTTP API, via the same public auth.get_current_user
    used everywhere else -- it duck-types fine against a WebSocket since
    both it and Request are Starlette HTTPConnection subclasses sharing the
    same .headers/.cookies. A browser sends the session cookie on a
    WebSocket from any site and CORS doesn't apply, so a cookie-
    authenticated connection must also come from our own origin."""
    header = websocket.headers.get("authorization")
    scheme, _, token = (header or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        origin = websocket.headers.get("origin", "")
        if urlsplit(origin).netloc != websocket.headers.get("host") and origin not in get_settings().cors_origins:
            return False
    try:
        user = auth.get_current_user(websocket)  # type: ignore[arg-type]
        auth.require_operator(user)
    except HTTPException:
        return False
    return True


async def _open(websocket: WebSocket, name: str) -> Guest | None:
    """Authorize and accept, returning the guest if it's running."""
    if not _authorized(websocket):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return None
    await websocket.accept()

    def load() -> Guest | None:
        with get_session_factory()() as session:
            return load_guest(session, name)

    guest = await asyncio.to_thread(load)
    if guest is None:
        await websocket.close(code=_NOT_FOUND, reason="no such VM")
    elif guest.status != GuestStatus.RUNNING:
        await websocket.close(code=_UNAVAILABLE, reason="VM is not running")
    else:
        return guest
    return None


def _serial_device(guest: Guest) -> str | None:
    try:
        lines = (guest.path / "console").read_text().splitlines()
    except FileNotFoundError:
        return None
    for line in lines:
        key, _, value = line.partition("=")
        if key.startswith("com"):
            return value
    return None


async def _bridge(
    websocket: WebSocket,
    read: Callable[[], Awaitable[bytes]],
    write: Callable[[bytes], Awaitable[None]],
) -> None:
    """Copy bytes both ways until either side closes."""

    async def to_browser() -> None:
        while data := await read():
            await websocket.send_bytes(data)

    async def from_browser() -> None:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            data = message.get("bytes") or (message.get("text") or "").encode()
            if data:
                await write(data)

    tasks = [asyncio.create_task(to_browser()), asyncio.create_task(from_browser())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        # Also on outer cancellation (server shutdown): a task left behind
        # would keep watching a descriptor we're about to close.
        for task in tasks:
            task.cancel()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for result in results:
        if isinstance(result, Exception) and not isinstance(result, (OSError, WebSocketDisconnect, RuntimeError)):
            raise result
    try:
        await websocket.close()
    except (RuntimeError, WebSocketDisconnect):
        pass  # the browser already went away


async def _ready(fd: int, *, writing: bool = False) -> None:
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    add, remove = (loop.add_writer, loop.remove_writer) if writing else (loop.add_reader, loop.remove_reader)
    add(fd, lambda: future.done() or future.set_result(None))
    try:
        await future
    finally:
        remove(fd)


async def _bridge_tty(websocket: WebSocket, path: str) -> None:
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        tty.setraw(fd)

        async def read() -> bytes:
            while True:
                await _ready(fd)
                try:
                    return os.read(fd, 4096)
                except BlockingIOError:
                    continue

        async def write(data: bytes) -> None:
            while data:
                try:
                    data = data[os.write(fd, data) :]
                except BlockingIOError:
                    await _ready(fd, writing=True)

        await _bridge(websocket, read, write)
    finally:
        os.close(fd)


@router.websocket("/{name}/console/serial")
async def serial_console(websocket: WebSocket, name: str) -> None:
    guest = await _open(websocket, name)
    if guest is None:
        return
    device = _serial_device(guest)
    if device is None or not Path(device).exists():
        await websocket.close(code=_UNAVAILABLE, reason="this VM has no serial device")
        return
    if name in _serial_in_use:
        await websocket.close(code=_UNAVAILABLE, reason="serial console is already open elsewhere")
        return
    _serial_in_use.add(name)
    try:
        await _bridge_tty(websocket, device)
    except OSError as exc:
        await websocket.close(code=_UNAVAILABLE, reason=f"serial device: {exc.strerror}"[:120])
    finally:
        _serial_in_use.discard(name)


@router.websocket("/{name}/console/vnc")
async def vnc_console(websocket: WebSocket, name: str) -> None:
    guest = await _open(websocket, name)
    if guest is None:
        return
    if guest.vnc is None:
        await websocket.close(code=_UNAVAILABLE, reason="this VM has no graphical display")
        return
    host = "127.0.0.1" if guest.vnc.listen in ("", "0.0.0.0") else guest.vnc.listen
    try:
        reader, writer = await asyncio.open_connection(host, guest.vnc.port)
    except OSError:
        await websocket.close(code=_UNAVAILABLE, reason="could not connect to the VM's display")
        return

    async def write(data: bytes) -> None:
        writer.write(data)
        await writer.drain()

    try:
        await _bridge(websocket, lambda: reader.read(65536), write)
    finally:
        writer.close()
