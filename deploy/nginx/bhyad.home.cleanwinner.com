# Reverse proxy vhost for pharaoh's nginx — fronts the bhyad project at
# bhyad.home.cleanwinner.com. Everything proxies to the FastAPI backend
# on 127.0.0.1:8000 (see Makefile's `run` target — it only binds
# loopback, so this vhost is the only way in from the LAN), including
# the UI itself: app/main.py's own catch-all route already serves the
# built frontend (app/static/, same bundle rsynced there after
# `npm run build`) with SPA-fallback behavior, so there's no separate
# static root to keep in sync here any more.
#
# A previous version of this vhost served the UI directly from
# /zfssd1/bhyad-ui (nginx's own `root`, world-readable workaround for
# /home/ntai being 700 and unreachable by the www user nginx runs as) —
# dropped because it's a second copy of the same build that's easy to
# forget to redeploy (confirmed the hard way: a login flow change landed
# in app/static/ and the real site kept serving an unrelated stale
# build from days earlier). /zfssd1/bhyad-ui itself is left in place,
# just unused now.
#
# Serving UI and API from the same origin means the browser's requests to
# /api/* are same-origin — no CORS involved for this path (CORS is still
# configured on the backend for the separate :5173 Vite dev server origin).
#
# Deployed as /usr/local/etc/nginx/site-available/bhyad.home.cleanwinner.com,
# symlinked into site-enabled/ (same pattern as vault/dashboard there).
#
# Cert: reuses the existing *.home.cleanwinner.com wildcard cert, same as
# every other home.cleanwinner.com vhost on this host — no new cert needed.

server {
	listen 443 ssl;
	listen [::]:443 ssl;
	server_name bhyad.home.cleanwinner.com;

	ssl_certificate     /usr/local/etc/letsencrypt/live/home.cleanwinner.com/fullchain.pem;
	ssl_certificate_key /usr/local/etc/letsencrypt/live/home.cleanwinner.com/privkey.pem;

	ssl_session_cache shared:SSL:1m;
	ssl_session_timeout 5m;
	ssl_protocols TLSv1.2 TLSv1.3;
	ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384;
	ssl_prefer_server_ciphers off;

	# The browser console is a WebSocket; it needs the upgrade headers and a
	# read timeout long enough for an idle terminal.
	location ~ ^/api/vms/[^/]+/console/ {
		proxy_pass http://127.0.0.1:8000;
		proxy_http_version 1.1;
		proxy_set_header Upgrade           $http_upgrade;
		proxy_set_header Connection        "upgrade";
		proxy_set_header Host              $host;
		proxy_set_header X-Real-IP         $remote_addr;
		proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
		proxy_set_header X-Forwarded-Proto $scheme;
		proxy_read_timeout 1d;
		proxy_send_timeout 1d;
	}

	location / {
		proxy_pass http://127.0.0.1:8000;
		proxy_set_header Host              $host;
		proxy_set_header X-Real-IP         $remote_addr;
		proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
		proxy_set_header X-Forwarded-Proto $scheme;
		# The Keycloak OAuth2 callback (app/keycloak_oauth.py) sets four
		# cookies at once (bhyad_session/_refresh/_id_token/_csrf), and
		# Keycloak's real access/refresh/ID tokens are large JWTs (far
		# bigger than the local auth backend's tiny ones) -- combined
		# Set-Cookie headers routinely exceed nginx's default
		# proxy_buffer_size (one memory page, 4k here), which fails as
		# "upstream sent too big header" and 502s even though bhyad's own
		# response succeeded. Confirmed the hard way against the real
		# Keycloak login flow.
		proxy_buffer_size 16k;
		proxy_buffers 4 16k;
	}
}
