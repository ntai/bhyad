# vnc:// handler for Linux

bhyad's "Open VNC" links use the standard `vnc://` scheme. Unlike macOS,
a Linux desktop has no competing handler, so no custom scheme is needed:
register TigerVNC for `vnc://` and the default Settings → VNC client
value works as-is. `bhyad-vnc://` is registered too, in case you use the
custom scheme from the macOS setup.

## Setup (one-time, per Linux machine)

```sh
sudo apt install tigervnc-viewer     # provides vncviewer
./install.sh
```

Then **fully quit and reopen the browser** (a running browser caches the
list of registered apps) and test without bhyad:

```sh
xdg-open vnc://bhyad.home.cleanwinner.com:5900
```

`./install.sh --uninstall` reverses everything, including the AppArmor rules.

## What install.sh does

1. Copies `bhyad-vnc-open` to `~/.local/bin/`. It turns `vnc://host:port`
   into `vncviewer host::port` (`::` = literal TCP port; a single `:` means
   display number).
2. Writes `~/.local/share/applications/bhyad-vnc.desktop` and sets it as the
   default for `x-scheme-handler/vnc` and `x-scheme-handler/bhyad-vnc`.
3. **Firefox from the deb package only:** adds two `Ux` rules to
   `/etc/apparmor.d/local/usr.bin.firefox` and reloads the profile.

## Troubleshooting: browser prompts "open link" but nothing starts

Check whether `xdg-open vnc://...` works from a terminal. If it does and the
browser still does nothing, the browser is probably confined. Look for denials:

```sh
sudo journalctl -k | grep 'apparmor="DENIED"' | grep -E 'gio-launch-desktop|bhyad-vnc-open'
```

A denied `exec` of `gio-launch-desktop` means the AppArmor rules from step 3
are missing (step 3 is skipped if the profile didn't exist when install.sh ran).
`Ux` runs the launched program unconfined, which slightly loosens Firefox's
sandbox. This is the same treatment its profile already gives helpers like `ps`.

Chrome/Chromium use `xdg-open` and normally need nothing extra; snap and
flatpak builds have their own sandbox permissions and aren't covered here.
