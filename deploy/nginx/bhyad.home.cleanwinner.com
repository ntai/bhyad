# Reverse proxy + static vhost for pharaoh's nginx — fronts the bhyad
# project at bhyad.home.cleanwinner.com:
#   - / serves the built React admin UI (frontend/, `npm run build`),
#     deployed to /zfssd1/bhyad-ui (same convention as /zfssd1/dashboard
#     — world-readable, since /home/ntai itself is 700 and unreachable by
#     the www user nginx runs as).
#   - /api/, /docs, /openapi.json, /redoc, /healthz proxy to the FastAPI
#     backend on 127.0.0.1:8000 (see Makefile's `run` target — it only
#     binds loopback, so this vhost is the only way in from the LAN).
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
#
# Redeploy the UI after a frontend change:
#   cd frontend && npm run build && rm -rf /zfssd1/bhyad-ui/* && cp -r dist/* /zfssd1/bhyad-ui/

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

	root /zfssd1/bhyad-ui;
	index index.html;

	location ~ ^/(api/|docs|openapi.json|redoc|healthz) {
		proxy_pass http://127.0.0.1:8000;
		proxy_set_header Host              $host;
		proxy_set_header X-Real-IP         $remote_addr;
		proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
		proxy_set_header X-Forwarded-Proto $scheme;
	}

	location / {
		# SPA client-side routing: let react-router handle unknown paths.
		try_files $uri /index.html;
	}
}
