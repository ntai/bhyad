# bhyad-vnc:// handler for macOS

bhyad's "Open VNC" links use the standard `vnc://` scheme by default, which
on a stock Mac goes to Apple's built-in Screen Sharing app — the *only*
thing registered for that scheme. Screen Sharing doesn't negotiate
cleanly with bhyve's own VNC server (it sends a non-standard protocol
version string, `RFB 003.889`, that falls back to the oldest/simplest
handshake and then just hangs at "Connecting…"), while TigerVNC Viewer
connects fine — but TigerVNC doesn't register *any* URL scheme itself, so
there's nothing to set as its default handler.

This sets up a tiny wrapper app that claims a scheme nobody else is using
(`bhyad-vnc://`) and launches TigerVNC Viewer when it's opened. Once it's
installed, point bhyad's Settings page ("VNC client" section) at the
`bhyad-vnc` scheme instead of the default `vnc`.

**Simpler alternative, if you don't need the browser link to auto-launch
it:** `bhyad-vnc-connect.sh` (also in this directory) just runs
`open -a "TigerVNC Viewer" --args host::port` from the command line —
no custom scheme, no Gatekeeper prompt, no Info.plist editing. Run it
once (`./bhyad-vnc-connect.sh bhyad.home.cleanwinner.com 5900`) and leave
it running in a terminal: it waits for that port to start accepting
connections, launches TigerVNC Viewer, waits for the VM to go back down,
then re-arms — so it picks up every start/restart from then on, not just
the first one. Ctrl-C to stop. Use this if you're fine triggering VNC
yourself rather than via a link bhyad generates.

## Setup (one-time, on your Mac)

1. Open **Script Editor** (Applications → Utilities), and paste in the
   contents of `bhyad-vnc-handler.applescript` (in this same directory).

2. **File → Export…**, File Format: **Application**, save it as
   `BhyadVNC.app` in `/Applications`.

3. Add the custom URL scheme to its Info.plist (Terminal):

   ```sh
   PLIST=/Applications/BhyadVNC.app/Contents/Info.plist
   /usr/libexec/PlistBuddy -c "Add :CFBundleURLTypes array" "$PLIST"
   /usr/libexec/PlistBuddy -c "Add :CFBundleURLTypes:0 dict" "$PLIST"
   /usr/libexec/PlistBuddy -c "Add :CFBundleURLTypes:0:CFBundleURLName string com.bhyad.vnc" "$PLIST"
   /usr/libexec/PlistBuddy -c "Add :CFBundleURLTypes:0:CFBundleURLSchemes array" "$PLIST"
   /usr/libexec/PlistBuddy -c "Add :CFBundleURLTypes:0:CFBundleURLSchemes:0 string bhyad-vnc" "$PLIST"
   ```

4. Tell Launch Services to notice the new scheme right away, rather than
   waiting for its next periodic rescan:

   ```sh
   /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f /Applications/BhyadVNC.app
   ```

5. Test it directly, without going through bhyad at all:

   ```sh
   open "bhyad-vnc://127.0.0.1:5900"
   ```

   This should launch TigerVNC Viewer pointed at `127.0.0.1::5900`. If
   Gatekeeper blocks it the first time ("can't be opened because it is
   from an unidentified developer"), right-click `BhyadVNC.app` → Open
   once to approve it, then retry.

6. In bhyad, go to **Settings → VNC client**, set the scheme field to
   `bhyad-vnc`, and click Save. "Open VNC" links (including the one that
   fires automatically when you start a VM) will now launch TigerVNC
   Viewer directly.

This is a per-browser preference (stored in that browser's local
storage), so repeat step 6 on each browser/device you use bhyad from —
steps 1–5 only need doing once per Mac.
