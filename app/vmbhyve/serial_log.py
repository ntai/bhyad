"""Always-on capture of every running guest's serial (com1/nmdm) output
to a rotating per-guest log file, with a live fan-out so the browser
console (app/api/console.py) is just one more reader of the same
stream rather than opening the device itself -- exactly one thread per
guest ever has the nmdm device open, started alongside bhyve and torn
down when it exits, regardless of whether anyone's watching.

Deliberately dumb about what's actually in the stream: raw bytes,
decoded best-effort straight into the log (invalid sequences get
replaced, not dropped or fixed up) -- VT100/ANSI control codes and
all. Having the actual data during a boot or graphics problem matters
far more than a clean transcript.
"""

from __future__ import annotations

import asyncio
import logging
import logging.handlers
import os
import select
import threading
import tty
from dataclasses import dataclass, field
from pathlib import Path

LOG_DIR = Path("/var/log/bhyad/serial")
_MAX_BYTES = 10 * 1024 * 1024
_BACKUP_COUNT = 5
_READ_CHUNK = 4096

_Subscriber = tuple[asyncio.AbstractEventLoop, "asyncio.Queue[bytes]"]


@dataclass
class _Capture:
    fd: int
    # A closed fd doesn't reliably unblock a read() already in progress
    # on it from another thread (confirmed the hard way -- Linux in
    # particular just leaves it hanging). stop() instead writes a byte
    # here to wake the capture thread's select() immediately; the
    # thread closes its own fds itself once it notices, never from
    # outside its own thread.
    stop_r: int
    stop_w: int
    thread: threading.Thread
    subscribers: set[_Subscriber] = field(default_factory=set)


_lock = threading.Lock()
_loggers: dict[str, logging.Logger] = {}
_captures: dict[str, _Capture] = {}


def _logger_for(name: str) -> logging.Logger:
    logger = _loggers.get(name)
    if logger is not None:
        return logger
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"bhyad.serial.{name}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.handlers.RotatingFileHandler(
        LOG_DIR / f"{name}.log", maxBytes=_MAX_BYTES, backupCount=_BACKUP_COUNT
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    logger.addHandler(handler)
    _loggers[name] = logger
    return logger


def start(name: str, device_path: str) -> None:
    """Opens device_path (the nmdm "B" side bhyve.py wires up for
    com1 -- see guest.serial_device_path) and starts reading it in a
    background thread for as long as the guest runs. Stops any existing
    capture for this name first (joining it before returning): a fresh
    launch always gets a fresh fd, same as taps/vmm cleanup elsewhere
    in this codebase (_ensure_stopped)."""
    stop(name)
    try:
        fd = os.open(device_path, os.O_RDWR | os.O_NOCTTY)
        # Cooked-mode tty settings (local echo, NL<->CRNL translation)
        # would corrupt the actual serial stream rather than just
        # relaying it -- same reason the browser console's old direct-
        # open code did this before it became a reader of this capture.
        tty.setraw(fd)
    except OSError as exc:
        _logger_for(name).info("[bhyad] could not open %s: %s", device_path, exc)
        return
    stop_r, stop_w = os.pipe()
    capture = _Capture(
        fd=fd,
        stop_r=stop_r,
        stop_w=stop_w,
        thread=threading.Thread(target=_read_loop, args=(name, fd, stop_r), daemon=True),
    )
    with _lock:
        _captures[name] = capture
    capture.thread.start()


def start_fd(name: str, fd: int) -> None:
    """Same as start(), but for a caller that already has an open,
    already-raw-mode fd in hand -- a jail shell console's (see
    app/api/jails.py) jexec pty master, rather than a device path
    serial_log should open and raw-mode itself. Deliberately a separate
    function rather than a refactor of start() itself: zero risk of
    changing start()'s own (VM nmdm) behavior, at the cost of a few
    duplicated lines."""
    stop(name)
    stop_r, stop_w = os.pipe()
    capture = _Capture(
        fd=fd,
        stop_r=stop_r,
        stop_w=stop_w,
        thread=threading.Thread(target=_read_loop, args=(name, fd, stop_r), daemon=True),
    )
    with _lock:
        _captures[name] = capture
    capture.thread.start()


def stop(name: str) -> None:
    """Signals the capture thread (if any) to stop and waits for it to
    actually finish -- so by the time this returns, a fresh start() for
    the same name is guaranteed not to race with the old thread's own
    cleanup (which is what removes it from _captures and delivers the
    end-of-stream sentinel to subscribers, see _read_loop)."""
    with _lock:
        capture = _captures.get(name)
    if capture is None:
        return
    try:
        os.write(capture.stop_w, b"x")
    except OSError:
        pass
    capture.thread.join(timeout=5)
    try:
        os.close(capture.stop_w)
    except OSError:
        pass


def write(name: str, data: bytes) -> bool:
    """Injects browser keystrokes into the guest. Returns False if
    there's no active capture for this guest right now (e.g. it just
    stopped) -- the caller decides what that means for its own connection."""
    with _lock:
        capture = _captures.get(name)
    if capture is None:
        return False
    try:
        os.write(capture.fd, data)
    except OSError:
        return False
    return True


def subscribe(name: str) -> _Subscriber | None:
    """A live tee of this guest's captured output, for the browser
    console to await on -- returns None if nothing is being captured
    for it right now (no serial device, or the guest isn't running).
    Must be called from the event loop that should receive delivery."""
    with _lock:
        capture = _captures.get(name)
        if capture is None:
            return None
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=1000)
        capture.subscribers.add((loop, queue))
    return loop, queue


def unsubscribe(name: str, entry: _Subscriber) -> None:
    with _lock:
        capture = _captures.get(name)
        if capture is not None:
            capture.subscribers.discard(entry)


def _read_loop(name: str, fd: int, stop_r: int) -> None:
    logger = _logger_for(name)
    try:
        while True:
            readable, _, _ = select.select([fd, stop_r], [], [])
            if stop_r in readable:
                break
            try:
                chunk = os.read(fd, _READ_CHUNK)
            except OSError:
                break
            if not chunk:
                break
            logger.info(chunk.decode("utf-8", errors="replace"))
            _publish(name, chunk)
    finally:
        os.close(fd)
        os.close(stop_r)
    # An empty-bytes delivery is a sentinel "nothing more is coming" --
    # console.py's _bridge already treats a falsy read() as end-of-stream,
    # so a connected browser session closes cleanly here instead of its
    # queue.get() just hanging forever once this guest's capture ends.
    with _lock:
        capture = _captures.pop(name, None)
    if capture is not None:
        for loop, queue in capture.subscribers:
            loop.call_soon_threadsafe(_deliver, queue, b"")


def _publish(name: str, chunk: bytes) -> None:
    with _lock:
        capture = _captures.get(name)
        subscribers = set(capture.subscribers) if capture is not None else set()
    for loop, queue in subscribers:
        loop.call_soon_threadsafe(_deliver, queue, chunk)


def _deliver(queue: asyncio.Queue[bytes], chunk: bytes) -> None:
    try:
        queue.put_nowait(chunk)
    except asyncio.QueueFull:
        pass  # a slow viewer just misses some live bytes -- the log still has everything
