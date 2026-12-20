#!/bin/sh
# Usage: bhyad-vnc-connect.sh <host> <port>
#
# Runs forever (Ctrl-C to stop): waits for <host>:<port> to start
# accepting TCP connections, launches TigerVNC Viewer pointed at it, then
# waits for the port to go down again before re-arming — so one
# long-running invocation picks up every subsequent VM start/restart,
# not just the first one, without popping a new viewer window every
# couple seconds while the VM's still just sitting there running.
#
# Pairs well with bhyad's wait_for_vnc start option (bhyve's VNC socket
# is already listening the instant the guest process starts, even though
# the guest itself won't run until a client connects) — leave this
# running and it'll catch the BIOS screen on every start from here on,
# no clicking required.
#
# No custom URL scheme or wrapper app needed — "open -a" launches
# TigerVNC Viewer.app directly with the target pre-filled in, same as
# double-clicking it and typing the address yourself.

set -eu

host="${1:?usage: bhyad-vnc-connect.sh <host> <port>}"
port="${2:?usage: bhyad-vnc-connect.sh <host> <port>}"

port_open() {
    nc -z -w1 "$host" "$port" 2>/dev/null
}

echo "bhyad-vnc-connect: watching $host:$port ..."
while true; do
    until port_open; do
        sleep 1
    done

    echo "bhyad-vnc-connect: $host:$port is up, launching TigerVNC Viewer"
    open -a "TigerVNC Viewer" --args "${host}::${port}"

    # Hold off re-arming until this VM has actually gone away — otherwise
    # we'd launch a new viewer window on every poll while it's still just
    # sitting there running from the last start.
    while port_open; do
        sleep 2
    done
    echo "bhyad-vnc-connect: $host:$port went down, waiting for it to come back..."
done
