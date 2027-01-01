# bhyad

<img width="1121" height="471" alt="image" src="https://github.com/user-attachments/assets/7f79eaaa-9c25-4cee-9eb5-ec9897bbe084" />


A FastAPI service for managing `bhyve` VMs on FreeBSD. It drives `bhyve`
directly (boot firmware, disks, network taps/bridges, process lifecycle)
instead of shelling out to the `vm` command — a guest's config is a row in
bhyad's own database, not a `.conf` file. Access is controlled with bearer
tokens from either of two selectable backends: this host's own FreeBSD
accounts (PAM) plus a Unix group, or an external Keycloak realm — see
[Authentication](#authentication) below.

[vm-bhyve](https://github.com/churchers/vm-bhyve) only comes in as a
**transition path**, not an ongoing compatibility target: point bhyad at an
existing `vm-bhyve` datastore and it auto-imports any guest it finds a
`.conf` for into the database on startup (see
[Migrating from vm-bhyve](#migrating-from-vm-bhyve) below), after which that
guest is managed through bhyad like any other — there's no attempt to keep
behavior or `.conf` semantics in lockstep with upstream `vm-bhyve` going
forward.

## Requirements

- FreeBSD. A plain directory or `zfs:pool/dataset` works as a datastore —
  bhyad can create its own switches (`/api/switches`), so there's no need
  for one to already exist; it only needs to already be `vm-bhyve`-shaped
  if you're migrating existing guests off of it (see below).
- Python >= 3.12 on `PATH` (e.g. `pkg install python312`), plus `poetry`.
- A reachable Postgres database — this is where every guest's config
  actually lives (see [Configuration](#configuration) below for the
  connection string).
- Either a Unix group on this host for the local auth backend (just
  `pw groupadd bhyad`, see [Authentication](#authentication)), or a
  reachable Keycloak instance (see [Keycloak setup](#keycloak-setup) below
  if you need to stand one up).

## Setup

```sh
make bootstrap   # poetry install, venv at .venv/
make test        # run the test suite
make run         # start the API on :8000
```

`make run` needs a config file in place first (see below) — it will fail
fast at startup if one isn't found.

## Configuration

Unlike most FreeBSD ports/packages (which keep a flat `.conf`), bhyad reads
a single YAML file — a mapping holds the database connection, Keycloak
settings, roles, and CORS origins more legibly than `key=value` lines. By
default it's `/usr/local/etc/bhyad/bhyad.yaml`; override the path with the
`BHYAD_CONFIG` environment variable (mainly useful for local dev/tests, so
you're not writing into that root-owned production path).

```yaml
database:
  url: "postgresql+psycopg://bhyad:<password>@localhost/bhyad"

# server: optional — these are the defaults. host: 0.0.0.0 makes the API
# reachable without a reverse proxy in front.
# server:
#   host: "127.0.0.1"
#   port: 8000

# auth.backend: optional, defaults to "keycloak" (the block below). The
# other option is "local" — see Authentication below.
# auth:
#   backend: local
#   group: bhyad             # optional — this is the default
#   pam_service: login       # optional — this is the default
#   secret: "<openssl rand -hex 32>"   # required when backend: local

keycloak:
  issuer: "https://kc.example.com/realms/bhyad"
  audience: "bhyad-api"
  # jwks_url: "https://kc.example.com/custom-jwks"   # optional override

# roles:                # optional — this is the default
#   operator: vm-operator

# cors_origins:          # optional — these are the defaults
#   - http://localhost:5173
#   - http://127.0.0.1:5173

# Optional — only needed for the in-app Users portal (see "Users portal"
# under Keycloak setup below). Without these, the rest of bhyad works
# fine; the Users page itself returns 503.
# keycloak_admin:
#   username: "bhyad-admin"
#   password: "<password for the master-realm bhyad-admin user>"
# smtp:
#   host: "localhost"
#   port: 25
#   from: "bhyad@example.com"
```

| Key | Required | Default | Purpose |
|---|---|---|---|
| `database.url` | yes | — | Postgres connection string |
| `server.host` | no | `127.0.0.1` | What uvicorn binds — `0.0.0.0` to reach it without a reverse proxy in front (no TLS/auth at this layer either way) |
| `server.port` | no | `8000` | — |
| `server.cookie_secure` | no | `true` | `Secure` attribute on the session/CSRF cookies — **must** be `false` if this deployment has no TLS in front of it (browsers silently drop a `Secure` cookie over plain HTTP) |
| `server.vm_poll_interval_seconds` | no | `5` | How often the VM list/detail pages re-fetch (status, live `%cpu`, ...) |
| `auth.backend` | no | `keycloak` | `keycloak` or `local` — see [Authentication](#authentication) |
| `auth.group` | no | `bhyad` | (local backend only) Unix group that gates access |
| `auth.pam_service` | no | `login` | (local backend only) PAM service name to authenticate against |
| `auth.secret` | yes, if `backend: local` | — | HMAC key signing locally-issued tokens, e.g. `openssl rand -hex 32` |
| `keycloak.issuer` | yes, if `backend: keycloak` | — | Realm issuer URL, e.g. `https://kc.example.com/realms/bhyad` |
| `keycloak.audience` | yes, if `backend: keycloak` | — | The Keycloak client ID access tokens must carry in `aud` |
| `keycloak.jwks_url` | no | `{issuer}/protocol/openid-connect/certs` | Override if your JWKS endpoint isn't the standard Keycloak path |
| `roles.operator` | no | `vm-operator` | (keycloak backend only) Realm/client role required for access |
| `public_url` | yes, if `backend: keycloak` | — | This deployment's externally-reachable base URL, e.g. `https://bhyad.example.com` — required as Keycloak's `redirect_uri`/`post_logout_redirect_uri` target; also what a preset-deployed guest's cloud-init seed ISO "calls home" to, if set, regardless of auth backend |
| `cors_origins` | no | `[http://localhost:5173, http://127.0.0.1:5173]` | Allowed origins for the separate Vite dev server |
| `keycloak_admin.username`/`password` | no | — | Real Keycloak user (master realm, password grant) the Users portal authenticates as to call Keycloak's Admin API |
| `smtp.host`/`port`/`from` | no | — | Pushed into the realm's SMTP settings at startup, so Keycloak can send password-reset emails the Users portal triggers |
| `smtp.auth_username`/`auth_password`/`starttls` | no | unset / unset / `false` | Only needed if your mail relay requires auth or STARTTLS |

Since bhyad runs as root on FreeBSD (see [Running](#running) below) and
reads this file directly rather than through a shell-exported env var,
there's no equivalent of `sudo -E` needed to get secrets into the process
— keep the file itself root-owned and `chmod 600` instead (it holds the
database password in plaintext, same sensitivity as the old `.env`).

In Keycloak, the access token's `aud` claim only includes a client's ID if
that client has an **audience mapper** configured (built-in protocol mapper
type `oidc-audience-mapper`, "Included Client Audience" = your client ID).
Without it, every request will 401 with an audience mismatch.

## Snapshots

A VM can be snapshotted when its directory is its own ZFS dataset. New VMs
get one automatically when the datastore is a dataset, and VMs created by
`vm-bhyve` on a `zfs:` datastore already have one. A VM that is a plain
directory keeps working, without snapshots.

- A snapshot of a running VM is only crash-consistent.
- Rollback needs the VM stopped. It restores files, not the VM's settings in
  the database. Rolling back past newer snapshots deletes them.
- Disks outside the VM's dataset aren't included.
- A VM with snapshots can't be deleted until they are deleted.

## Console

The VM page's **Console** button opens the graphical display and the first
serial port in the browser. The guest must be set up to use `com1` (for
example `console=ttyS0` on Linux) to show anything on the serial tab.

Every running guest's serial output is captured continuously to
`/var/log/bhyad/serial/<name>.log` (a Python `RotatingFileHandler`, 10MB x
5 files by default) from the moment it starts, whether or not anyone's
watching — useful for a boot or graphics problem you only notice after the
fact. The browser console is just a live tee of that same capture, so any
number of tabs can watch a guest's serial output at once now. Raw bytes are
decoded best-effort straight into the log (invalid sequences get replaced,
not dropped or cleaned up) — VT100/ANSI control codes and all, since having
the actual data matters more than a tidy transcript. Don't also run a manual
`cu -l /dev/nmdm-<name>.1B` session against the same guest — bhyad already
holds that side open for as long as the guest runs.

Behind a reverse proxy, WebSocket upgrades must be passed through (see
`deploy/nginx/`).

## Migrating from vm-bhyve

Everything described here is a one-way or best-effort transition step, not
a maintained compatibility layer — once a guest (or the host's settings)
has moved into bhyad's database, nothing here keeps it in sync with
`vm-bhyve`/`/etc/rc.conf` going forward.

**Guests**: on every startup, bhyad scans each configured datastore for a
`<name>/<name>.conf` it doesn't already have a database row for and imports
it (`app/vmbhyve/migration.py:sweep_import_untracked_guests`) — disks,
networks, CPU/memory, and any `.conf` key it doesn't otherwise model (e.g.
`vnc_password`) are kept verbatim in an `extra_conf` field rather than
dropped. This is automatic and safe to leave running indefinitely (already-
imported guests are just skipped), but it's meant to get existing `vm`-
managed guests onto bhyad once, not to keep reading `.conf` files as a
matter of course. The inverse, `export_guest_conf`, writes a guest's
current database row back out as a plain `.conf` — useful if you want to
drop back to `vm` itself — but isn't wired up to an API route yet; call it
directly (`python -c "..."`) if you need it today.

**Settings** (`vm_dir`/`vm_list` — the datastore path and boot-time
autostart list, read from `/etc/rc.conf` by `vm-bhyve` itself): these live
in bhyad's database instead, so it can run as its own daemon without
editing `rc.conf` on every change. On a fresh database they fall back to
`sysrc -n vm_dir`/`/vm` so the app still works pre-migration. To move an
existing `vm`-managed host's settings onto bhyad:

```sh
curl -X POST -H "Authorization: Bearer $TOKEN" https://.../api/settings/import
```

This pulls the current `vm_dir`/`vm_list` out of `/etc/rc.conf` into the
database (`POST /api/settings/export` is the inverse — writes the
database's current values back out via `sysrc`, e.g. to fall back to plain
`vm` if bhyad is ever removed). `vm_dir` is resolved once at startup and
cached for the process lifetime, same as the config file above — changing
it via `PUT /api/settings/vm_dir` needs a restart to take effect.

## Running

```sh
make run
```

This runs `uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload`,
reading config from `/usr/local/etc/bhyad/bhyad.yaml` (or wherever
`BHYAD_CONFIG` points).
Interactive API docs (with a working OAuth2 "Authorize" button wired to your
Keycloak's authorization/token endpoints) are at `/docs`.

bhyad also serves the frontend itself, directly — `app/main.py` has a catch-all route that
serves whatever's in `app/static/` (falling back to `index.html` for client-side SPA routes),
gated on that directory actually existing. It's a pre-built copy of `frontend/dist/`, committed
to the repo rather than built at install time, since there's no Node/npm build step available in
a FreeBSD port build (see `deploy/freebsd/README.md`); `pyproject.toml`'s `include` bundles it
into the installed package automatically either way. A bare install with nothing in front of it
(e.g. a fresh FreeBSD port install with no nginx set up) works out of the box on `:8000` alone.

If something *does* front it (production on `bhyad.home.cleanwinner.com` uses nginx — see
`deploy/nginx/bhyad.home.cleanwinner.com`), proxy **everything** to bhyad rather than trying to
serve the UI separately from its own static root — a previous version of that vhost did exactly
that (a second, independently-deployed copy of the frontend build) and it's an easy way to end up
silently serving a stale build days after the real one moved on. Whatever's in front also needs a
large enough response-header buffer: under the `keycloak` auth backend, `/api/auth/keycloak/callback`
sets four cookies at once (`bhyad_session`/`_refresh`/`_id_token`/`_csrf`) carrying real Keycloak
JWTs, and nginx's own default `proxy_buffer_size` (one memory page, 4k) isn't enough — it fails
with "upstream sent too big header" and 502s the request even though bhyad's own response already
succeeded. The deployed vhost sets `proxy_buffer_size 16k; proxy_buffers 4 16k;` to cover this;
any other reverse proxy in front of a `keycloak`-backend deployment needs the equivalent.

## Running as a daemon

In production bhyad runs under its own rc.d service. The source of truth
for every deployment artifact below lives in this repo's `deploy/`
directory (not installed by `make` — each needs root to put in place):

| Repo file | Installed as |
|---|---|
| `deploy/rc.d/bhyad` | `/usr/local/etc/rc.d/bhyad` |
| `deploy/rc.conf.d/bhyad` | `/etc/rc.conf.d/bhyad` |
| `deploy/nginx/bhyad.home.cleanwinner.com` | `/usr/local/etc/nginx/site-available/...`, symlinked into `site-enabled/` |
| `deploy/etc/bhyad.yaml.example` | copy to `/usr/local/etc/bhyad/bhyad.yaml`, fill in real values, `chmod 600` (see [Configuration](#configuration)) |

```sh
sudo install -o root -g wheel -m 555 deploy/rc.d/bhyad /usr/local/etc/rc.d/bhyad
sudo install -o root -g wheel -m 644 deploy/rc.conf.d/bhyad /etc/rc.conf.d/bhyad
sudo service bhyad start   # stop / restart / status work too
```

`bhyad`'s rc.conf variables (`bhyad_enable`, `bhyad_dir`, ...) live in
their own `/etc/rc.conf.d/bhyad` file rather than inline in the
monolithic `/etc/rc.conf` — `rc.subr` sources both automatically, same
convention this host already uses for its other services.

The rc.d script daemonizes `.venv/bin/uvicorn` via `daemon(8)`
(auto-restarting it if it crashes) — no env vars to load, since it reads
`/usr/local/etc/bhyad/bhyad.yaml` directly. On start it runs
`python -m app.cli autostart` in the background (starts every guest in the
`vm_list` setting that isn't already running — the bhyad equivalent of
`vm startall`); on stop it runs `python -m app.cli stopall` (gracefully
powers off every currently-running guest, equivalent to `vm stopall`).

If any of these ever drift from what's actually installed on the host
(e.g. a quick live fix that didn't make it back into the repo), re-sync
by diffing the installed file against its `deploy/` counterpart — don't
assume the repo copy is current without checking.

If this host's `vm_enable` is still `YES`, vm-bhyve's own rc.d script will
*also* try to autostart the same guests at boot — redundant once bhyad
has taken over (each side's own already-running check keeps it from double
starting anything, but it's worth `sysrc vm_enable=NO` once you're sure
bhyad is handling it).

`make run` (plain `uvicorn --reload`, no daemonizing) is for local
development only — it binds the same port, so stop the service first
(`service bhyad stop`) if you want to run both.

## API

All `/api/vms*` routes require a `Authorization: Bearer <token>` header with
a token from whichever backend is configured (see
[Authentication](#authentication)). There's a single access tier now — any
valid token can do anything a valid token can do; there's no separate
read-only role.

| Method | Path | Auth required | Description |
|---|---|---|---|
| GET | `/healthz` | none | Liveness check |
| GET | `/api/vms` | yes | List all guests in the datastore |
| GET | `/api/vms/{name}` | yes | Guest detail (config, VNC endpoint, UUID) |
| POST | `/api/vms/{name}/start` | yes | Build the `bhyve` command line and launch it |
| POST | `/api/vms/{name}/stop` | yes | Send ACPI poweroff (`SIGTERM`) to the running guest |

Getting a token to call the API with (the browser frontend doesn't use this at all — it
authenticates via an `httpOnly` session cookie instead, see below; this is for scripting):

```sh
# local backend
curl -X POST http://localhost:8000/api/auth/login \
  -H 'Content-Type: application/json' -d '{"username":"<user>","password":"<password>"}'

# keycloak backend (resource-owner password grant, handy for scripting/
# testing — a real client would use the Authorization Code flow)
curl -X POST "$KEYCLOAK_ISSUER/protocol/openid-connect/token" \
  -d grant_type=password \
  -d client_id=bhyad-api \
  -d client_secret=<client secret> \
  -d username=<user> -d password=<password>
```

Then:

```sh
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/vms
```

A request carrying its own `Authorization` header like this always bypasses the session-cookie
path (and the CSRF check that applies to it — see below) entirely, regardless of backend.

## Authentication

bhyad supports two auth backends, chosen with `auth.backend` in
`bhyad.yaml` (see [Configuration](#configuration) above):

- **`local`** (recommended for a plain, non-dedicated FreeBSD box): logs in
  against this host's own `/etc/passwd`/PAM accounts, via
  [`py312-python-pam`](https://www.freshports.org/security/py-python-pam/).
  Access is gated by membership in a single Unix group (`auth.group`,
  default `bhyad`) — there's no viewer/operator split, just "in the group"
  or not. Set it up with:

  ```sh
  pw groupadd bhyad
  pw groupmod bhyad -m <your-username>
  ```

  `POST /api/auth/login` (username + password) issues a self-issued,
  HMAC-signed token (`auth.secret`) good for ~24h. `POST /api/auth/refresh`
  renews a still-valid one without re-entering a password. There's no
  refresh-token rotation beyond that — once a session actually expires,
  the browser gets redirected back to `/login`. The in-app "Users" page
  is Keycloak-specific and hidden under this backend; manage
  accounts/passwords and group membership with the usual `pw`/`passwd`
  the normal FreeBSD way.

- **`keycloak`** (the default, for an existing Keycloak install, or
  multiple bhyad hosts sharing one identity provider) — see
  [Keycloak setup](#keycloak-setup) below. The browser never talks to
  Keycloak directly: bhyad's own backend performs the whole
  Authorization Code + PKCE exchange itself (`app/keycloak_oauth.py`,
  `GET /api/auth/keycloak/login`/`callback`) and hands the browser the
  same kind of `httpOnly` session cookie the local backend does — a
  "backend for frontend" pattern, same idea as Proxmox's own ticket
  cookie. This needs `public_url` set in `bhyad.yaml` (see
  [Configuration](#configuration)) — it's what gets registered as
  Keycloak's `redirect_uri`/`post_logout_redirect_uri`.

### Browser sessions: httpOnly cookies, not bearer tokens in storage

The frontend never sees the actual session token — on login, bhyad sets it as an `httpOnly`,
`SameSite=Lax` cookie (`bhyad_session`), so it's invisible to JS (including any XSS on bhyad's
own frontend), unlike a token kept in `localStorage`/`sessionStorage`. `server.cookie_secure`
(default `true`) additionally marks it `Secure` — **this must be set to `false` for any
deployment with no TLS in front of it**, since browsers silently refuse to send a `Secure` cookie
back over plain HTTP (a deployment that forgets this will see every login appear to succeed but
every subsequent request 401, since the cookie never actually reaches the server).

Because the cookie is sent automatically by the browser on every request to bhyad's origin, a
second cookie, `bhyad_csrf`, is set alongside it — deliberately **not** `httpOnly`, so the
frontend's own JS can read it and echo it back as an `X-CSRF-Token` header on any mutating
request (the same "double-submit cookie" pattern Proxmox VE's own `CSRFPreventionToken` uses). A
request authenticated via `Authorization: Bearer` instead (the scripting path above) skips this
check entirely — forging that header is exactly what a cross-site attacker page *can't* do,
which is the whole reason cookie-authenticated requests need the check and bearer-authenticated
ones don't.

## Keycloak setup

Any realm/client that issues JWTs with the right `iss`/`aud`/role claims
works. A minimal setup via `kcadm.sh`:

```sh
kcadm.sh create realms -s realm=bhyad -s enabled=true

CID=$(kcadm.sh create clients -r bhyad -s clientId=bhyad-api \
  -s publicClient=false -s secret=<pick a secret> \
  -s directAccessGrantsEnabled=true -s enabled=true -i)

kcadm.sh create clients/$CID/protocol-mappers/models -r bhyad \
  -s name=audience-mapper -s protocol=openid-connect \
  -s protocolMapper=oidc-audience-mapper \
  -s 'config."included.client.audience"=bhyad-api' \
  -s 'config."id.token.claim"=false' -s 'config."access.token.claim"=true'

kcadm.sh create roles -r bhyad -s name=vm-operator

kcadm.sh create users -r bhyad -s username=alice -s enabled=true \
  -s email=alice@example.com -s firstName=Alice -s lastName=Operator -s emailVerified=true
kcadm.sh set-password -r bhyad --username alice --new-password <password>
kcadm.sh add-roles -r bhyad --uusername alice --rolename vm-operator
```

bhyad's own backend needs its **own** public client (`bhyad-frontend`, Authorization
Code + PKCE, no client secret) — and critically, its **own copy of the
audience mapper**. A client's protocol mappers only shape tokens issued
*through that client*; `bhyad-api`'s mapper above only affects tokens from
direct grants against `bhyad-api` itself (handy for the curl example
below), not the ones real users get by logging in through the browser.
Forgetting this mapper on the frontend client is an easy miss — every
browser-based login will 401 with "invalid token: Invalid audience" even
though `bhyad-api`'s own mapper is configured correctly. The redirect URI
is bhyad's own backend callback, not the SPA's root — a wildcard
(`https://bhyad.example.com/*`, as below) already covers
`/api/auth/keycloak/callback` too, so there's nothing extra to add
there if it's already set up this way:

```sh
FID=$(kcadm.sh create clients -r bhyad -s clientId=bhyad-frontend \
  -s publicClient=true -s standardFlowEnabled=true -s directAccessGrantsEnabled=false \
  -s 'redirectUris=["https://bhyad.example.com/*","http://localhost:5173/*"]' \
  -s 'webOrigins=["https://bhyad.example.com","http://localhost:5173"]' \
  -s enabled=true -i)

kcadm.sh create clients/$FID/protocol-mappers/models -r bhyad \
  -s name=audience-mapper -s protocol=openid-connect \
  -s protocolMapper=oidc-audience-mapper \
  -s 'config."included.client.audience"=bhyad-api' \
  -s 'config."id.token.claim"=false' -s 'config."access.token.claim"=true'
```

(Set `email`/`firstName`/`lastName`/`emailVerified` on users you create —
Keycloak's declarative user-profile feature otherwise forces a
`VERIFY_PROFILE` required action, which surfaces as a confusing
`"Account is not fully set up"` error from the token endpoint.)

### Users portal

bhyad has its own "Users" page (Keycloak backend only) for adding/removing
users and granting/revoking their access, so day-to-day user management
never needs Keycloak's own admin console. It authenticates to Keycloak's
Admin REST API as a **separate, narrowly-scoped user** — deliberately not
`bhyad-api` or your own Keycloak admin login, so a leaked password here
can only manage users in the `bhyad` realm, nothing broader:

```sh
kcadm.sh create users -r master -s username=bhyad-admin -s enabled=true -s emailVerified=true
kcadm.sh set-password -r master --username bhyad-admin --new-password '<pick a password>' --temporary=false

kcadm.sh add-roles -r master --uusername bhyad-admin --cclientid bhyad-realm \
  --rolename manage-users --rolename view-users --rolename query-users \
  --rolename manage-realm --rolename view-realm
```

This is **a real user authenticated via password grant, not a service
account/client secret** — confirmed empirically that this Keycloak
install's Admin REST API rejects every service-account token's bearer
auth as inactive (reproducible across multiple clients and both the
`bhyad` and `master` realms; introspection always reports them inactive
despite the token itself being well-formed and holding the right roles),
while a real user's password-grant token is accepted correctly. If your
own Keycloak doesn't have this issue, a service-account client with the
same `realm-management` roles (granted directly in the `bhyad` realm,
rather than via `master`'s `bhyad-realm` cross-realm-management client)
works too — just swap `_get_token()` in `app/keycloak_admin.py` back to
`grant_type=client_credentials`.

The user lives in `master` only because that's where Keycloak's
auto-generated `{realm}-realm` cross-realm-management client
(`bhyad-realm` here) lives — its roles are still scoped to managing just
the `bhyad` realm, not master-admin privilege. `manage-users`/
`view-users`/`query-users` cover user CRUD and role mappings.
`manage-realm`/`view-realm` are broader — needed only so bhyad can push
the `smtp:` config section (above) into the realm's own SMTP settings at
startup, keeping `bhyad.yaml` as the one source of truth instead of
clicking through the Keycloak console.

Without this client configured, the Users page returns 503 and the rest
of bhyad is unaffected.

On FreeBSD without Docker, running Keycloak itself is simplest as a plain
Java process: download the official tarball from
[keycloak.org](https://www.keycloak.org/downloads), then:

```sh
bin/kc.sh start-dev --http-port=8180
```

For a persistent backend instead of the default in-memory dev store, point
it at Postgres via `conf/keycloak.conf`:

```
db=postgres
db-username=keycloak
db-password=<password>
db-url=jdbc:postgresql://localhost:5432/keycloak
```

## Current limitations

- **UEFI guests only** (`loader="uefi"`/`uefi-devel`/`uefi-csm`/`uefi-custom`
  in the guest `.conf`). Guests configured for `bhyveload`/`grub` loaders,
  passthru sound, or zvol/iscsi disks aren't supported — use `vm` itself
  for those. (Install media *is* supported — `POST /api/vms/{name}/cdrom`
  attaches an ISO as `ahci-cd`, and `/api/isos/*` manages a simple
  directory-list repo of where ISOs live.)
- **Switches**: `/api/switches` can create/destroy standard switches and
  add/remove ports — "vale"/"netgraph"/"vxlan" switch types and NAT aren't
  implemented (NAT isn't implemented in upstream vm-bhyve either).
- **No supervisor/auto-restart for a running guest's own bhyve process.**
  A guest-initiated reboot (bhyve exiting with status 0) will just stop,
  rather than relaunching as `vm-bhyve`'s own background loop would.
  Tap/vmm cleanup after `stop` happens lazily, on the *next* `start` of
  that guest. (bhyad's own API process restarting on crash — via
  `daemon -r` in the rc.d script — is unrelated and already handled.)
