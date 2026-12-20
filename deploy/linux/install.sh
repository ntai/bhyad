#!/bin/sh
# Registers vnc:// and bhyad-vnc:// URL handlers that launch TigerVNC.
#
# Usage:  ./install.sh              run as your desktop user (not root);
#         ./install.sh --uninstall  sudo is used only for the AppArmor step
#
# See README.md in this directory for what each step does and why.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
BIN="$HOME/.local/bin/bhyad-vnc-open"
DESK="$HOME/.local/share/applications/bhyad-vnc.desktop"
AA_PROFILE=/etc/apparmor.d/usr.bin.firefox
AA_LOCAL=/etc/apparmor.d/local/usr.bin.firefox
GIO_LAUNCH=$(ls /usr/lib/*/glib-2.0/gio-launch-desktop /usr/lib/glib-2.0/gio-launch-desktop 2>/dev/null | head -1 || true)

[ "$(id -u)" -ne 0 ] || { echo "Run as your normal user, not root." >&2; exit 1; }

if [ "${1:-}" = "--uninstall" ]; then
    rm -f "$BIN" "$DESK"
    update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
    if [ -f "$AA_LOCAL" ] && grep -q "bhyad-vnc-open" "$AA_LOCAL"; then
        sudo sed -i "\#gio-launch-desktop Ux,#d; \#/bhyad-vnc-open Ux,#d" "$AA_LOCAL"
        sudo apparmor_parser -r "$AA_PROFILE"
    fi
    echo "Uninstalled."
    exit 0
fi

command -v vncviewer >/dev/null ||
    { echo "vncviewer not found (apt install tigervnc-viewer)." >&2; exit 1; }

mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications"
install -m 755 "$here/bhyad-vnc-open" "$BIN"

cat > "$DESK" <<DESKTOP
[Desktop Entry]
Type=Application
Name=bhyad VNC (TigerVNC)
Exec=$BIN %u
MimeType=x-scheme-handler/vnc;x-scheme-handler/bhyad-vnc;
NoDisplay=true
DESKTOP

update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
for s in vnc bhyad-vnc; do xdg-mime default bhyad-vnc.desktop "x-scheme-handler/$s"; done
echo "Registered: $(xdg-mime query default x-scheme-handler/vnc)"

# Firefox from the deb package is AppArmor-confined and may not exec
# handler launchers; without these rules clicking a link does nothing.
if [ -f "$AA_PROFILE" ] && command -v apparmor_parser >/dev/null; then
    echo "Firefox AppArmor profile found; adding launch rules (sudo)."
    for rule in "${GIO_LAUNCH:-/usr/lib/x86_64-linux-gnu/glib-2.0/gio-launch-desktop} Ux," "$BIN Ux,"; do
        sudo grep -qxF "$rule" "$AA_LOCAL" 2>/dev/null ||
            echo "$rule" | sudo tee -a "$AA_LOCAL" >/dev/null
    done
    sudo apparmor_parser -r "$AA_PROFILE"
fi

echo "Done. Fully restart your browser, then test: xdg-open vnc://HOST:5900"
