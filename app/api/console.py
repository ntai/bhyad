"""Browser console: WebSocket bridges to a running guest's serial port
and graphical display (bhyve's fbuf VNC server).

The serial side doesn't open the nmdm device itself any more -- it's a
downstream reader of app/vmbhyve/serial_log.py's always-on capture
(started alongside bhyve, see actions.start_guest), which is the one
and only thing that ever has the device open. That also means several
browser tabs can watch the same guest's serial console at once now --
each gets its own fanned-out copy -- where only one used to be allowed
at a time."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, status

from .. import auth
from ..config import get_settings
from ..db import get_session_factory
from ..vmbhyve import serial_log
from ..vmbhyve.guest import Guest, GuestStatus, load_guest

router = APIRouter(prefix="/api/vms", tags=["console"])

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


@router.websocket("/{name}/console/serial")
async def serial_console(websocket: WebSocket, name: str) -> None:
    guest = await _open(websocket, name)
    if guest is None:
        return
    entry = serial_log.subscribe(name)
    if entry is None:
        await websocket.close(code=_UNAVAILABLE, reason="this VM has no serial device")
        return
    _, queue = entry

    async def read() -> bytes:
        return await queue.get()

    async def write(data: bytes) -> None:
        serial_log.write(name, data)

    try:
        await _bridge(websocket, read, write)
    finally:
        serial_log.unsubscribe(name, entry)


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
