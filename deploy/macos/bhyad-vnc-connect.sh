#!/bin/sh
# Usage: bhyad-vnc-connect.sh <host> <port> [timeout_seconds]
#
# Polls <host>:<port> until it accepts a TCP connection, then launches
# TigerVNC Viewer pointed at it. Pairs well with bhyad's wait_for_vnc
# start option (bhyve's VNC socket is already listening the instant the
# guest process starts, even though the guest itself won't run until a
# client connects) — run this right as you click Start, or even just
# before, and it picks up the connection the moment it's ready instead
# of failing if it's run a beat too early.
#
# No custom URL scheme or wrapper app needed — "open -a" launches
# TigerVNC Viewer.app directly with the target pre-filled in, same as
# double-clicking it and typing the address yourself.

set -eu

host="${1:?usage: bhyad-vnc-connect.sh <host> <port> [timeout_seconds]}"
port="${2:?usage: bhyad-vnc-connect.sh <host> <port> [timeout_seconds]}"
timeout="${3:-30}"

elapsed=0
while ! nc -z -w1 "$host" "$port" 2>/dev/null; do
    elapsed=$((elapsed + 1))
    if [ "$elapsed" -ge "$timeout" ]; then
        echo "bhyad-vnc-connect: timed out after ${timeout}s waiting for $host:$port" >&2
        exit 1
    fi
    sleep 1
done

open -a "TigerVNC Viewer" --args "${host}::${port}"
