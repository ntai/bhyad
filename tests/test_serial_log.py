from __future__ import annotations

import asyncio
import os
import time

import pytest

from app.vmbhyve import serial_log


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    """serial_log keeps module-level state (loggers, active captures) so
    every running guest's capture thread can be found by name from
    anywhere -- tests need their own log directory (never the real
    /var/log/bhyad/serial) and a clean slate each time, since a cached
    logger from a previous test would otherwise keep pointing at a
    stale path."""
    monkeypatch.setattr(serial_log, "LOG_DIR", tmp_path / "serial")
    monkeypatch.setattr(serial_log, "_loggers", {})
    monkeypatch.setattr(serial_log, "_captures", {})
    yield
    for name in list(serial_log._captures):
        serial_log.stop(name)


def _wait_until(predicate, timeout: float = 5) -> None:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert predicate()


def test_start_captures_to_a_rotating_log_file(tmp_path):
    master, slave = os.openpty()
    try:
        serial_log.start("web", os.ttyname(slave))
        os.write(master, b"hello\xff\xfeworld\n")  # invalid utf-8 bytes included on purpose

        log_path = tmp_path / "serial" / "web.log"
        _wait_until(lambda: log_path.exists() and log_path.stat().st_size > 0)
        contents = log_path.read_text(errors="replace")
        assert "hello" in contents
        assert "world" in contents
    finally:
        serial_log.stop("web")
        os.close(master)
        os.close(slave)


def test_start_replaces_any_existing_capture(tmp_path):
    master1, slave1 = os.openpty()
    master2, slave2 = os.openpty()
    try:
        serial_log.start("web", os.ttyname(slave1))
        serial_log.start("web", os.ttyname(slave2))
        # The old capture is really stopped, not leaked -- writing to its
        # tty pair's other end no longer reaches anything bhyad reads
        # (fd *numbers* may coincidentally repeat once freed, so this
        # checks behavior, not the raw fd value).
        os.write(master1, b"stale\n")
        os.write(master2, b"fresh\n")
        log_path = tmp_path / "serial" / "web.log"
        _wait_until(lambda: "fresh" in log_path.read_text(errors="replace"))
        assert "stale" not in log_path.read_text(errors="replace")
    finally:
        serial_log.stop("web")
        os.close(master1)
        os.close(slave1)
        os.close(master2)
        os.close(slave2)


def test_write_injects_bytes_into_the_guest():
    master, slave = os.openpty()
    try:
        serial_log.start("web", os.ttyname(slave))
        assert serial_log.write("web", b"typed\n") is True
        assert os.read(master, 100) == b"typed\n"
    finally:
        serial_log.stop("web")
        os.close(master)
        os.close(slave)


def test_write_to_an_unknown_guest_returns_false():
    assert serial_log.write("ghost", b"x") is False


def test_subscribe_returns_none_when_nothing_is_captured():
    assert serial_log.subscribe("ghost") is None


def test_subscribe_receives_live_output():
    async def run() -> bytes:
        entry = serial_log.subscribe("web")
        assert entry is not None
        _, queue = entry
        try:
            return await asyncio.wait_for(queue.get(), timeout=5)
        finally:
            # Otherwise the capture thread's later stop() (after this
            # short-lived loop is long gone) tries to deliver the
            # sentinel to a now-closed loop -- harmless in production
            # (the real uvicorn loop outlives every capture), but this
            # test's asyncio.run() tears its own loop down immediately.
            serial_log.unsubscribe("web", entry)

    master, slave = os.openpty()
    try:
        serial_log.start("web", os.ttyname(slave))
        os.write(master, b"live\n")
        assert asyncio.run(run()) == b"live\n"
    finally:
        serial_log.stop("web")
        os.close(master)
        os.close(slave)


def test_unsubscribe_stops_delivery():
    async def run() -> asyncio.Queue[bytes]:
        entry = serial_log.subscribe("web")
        assert entry is not None
        serial_log.unsubscribe("web", entry)
        return entry[1]

    master, slave = os.openpty()
    try:
        serial_log.start("web", os.ttyname(slave))
        queue = asyncio.run(run())
        os.write(master, b"after unsubscribe\n")
        time.sleep(0.1)
        assert queue.empty()
    finally:
        serial_log.stop("web")
        os.close(master)
        os.close(slave)


def test_subscriber_gets_a_sentinel_when_capture_stops():
    async def run() -> bytes:
        entry = serial_log.subscribe("web")
        assert entry is not None
        _, queue = entry
        await asyncio.to_thread(serial_log.stop, "web")
        return await asyncio.wait_for(queue.get(), timeout=5)

    master, slave = os.openpty()
    try:
        serial_log.start("web", os.ttyname(slave))
        assert asyncio.run(run()) == b""
    finally:
        os.close(master)
        os.close(slave)


def test_stop_is_a_noop_for_an_unknown_guest():
    serial_log.stop("ghost")  # must not raise
