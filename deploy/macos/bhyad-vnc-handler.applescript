-- bhyad-vnc:// URL handler for macOS — launches TigerVNC Viewer instead
-- of Apple's Screen Sharing, which is the only thing registered for the
-- generic vnc:// scheme on a stock Mac and doesn't negotiate cleanly with
-- bhyve's VNC server (TigerVNC does). See README.md in this directory for
-- how to turn this script into an app that actually claims the
-- "bhyad-vnc" scheme.
--
-- Expects a URL like "bhyad-vnc://some.host:5900" and launches:
--   open -a "TigerVNC Viewer" --args some.host::5900
-- ("::port" is TigerVNC's own syntax for a literal TCP port number,
-- distinct from "host:N" which means display number N, i.e. port 5900+N.)
on open location this_URL
	set AppleScript's text item delimiters to "://"
	set hostPort to text item 2 of this_URL
	set AppleScript's text item delimiters to ":"
	set hostName to text item 1 of hostPort
	set portNumber to text item 2 of hostPort
	set AppleScript's text item delimiters to ""
	set vncTarget to hostName & "::" & portNumber
	do shell script "open -a 'TigerVNC Viewer' --args " & quoted form of vncTarget
end open location
