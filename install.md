# Installing bhyad on a fresh FreeBSD box

Boiled-down, copy/paste-able path from a bare FreeBSD install to a running
bhyad. Everything here is root. For anything not covered (Keycloak auth,
reverse proxy/TLS, full config reference), see [README.md](README.md) —
linked inline where relevant.

## 0. Kernel bits bhyve itself needs

Not bhyad-specific — any bhyve usage needs these. `vmm` doesn't auto-load
on demand the way `if_bridge`/`if_tap` do, so without this every VM start
fails outright.

```sh
sysrc -f /boot/loader.conf vmm_load="YES"
sysrc -f /boot/loader.conf nmdm_load="YES"   # serial console device pairs
kldload vmm
kldload nmdm
```

Confirm your CPU actually supports virtualization first if you're not sure
(`cpuid` or `dmesg | grep -i VT-x` / `-i SVM`) — bhyve just fails to start
anything if it doesn't.

## 1. A database — PostgreSQL (suggested) or SQLite

Every guest's config lives here; nothing else is optional. `app/db.py`
supports either via a plain `database_url` string.

**PostgreSQL** (suggested — what both of the project's own real
deployments actually run):

```sh
pkg install -y postgresql16-server postgresql16-client
sysrc postgresql_enable=YES
service postgresql initdb
service postgresql start

psql -U postgres -c "CREATE ROLE bhyad WITH LOGIN PASSWORD '<pick one>';"
psql -U postgres -c "CREATE DATABASE bhyad OWNER bhyad;"
```

**SQLite** — not a hard dependency, just the less-trodden path: no extra
package, no separate service, nothing to start. Fine for bhyad's actual
usage pattern (one process, low write volume):

```sh
mkdir -p /var/db/bhyad
```

(that's it — `bhyad.yaml`'s `database.url` in step 4 points straight at
a file here; SQLAlchemy creates it on first run.)

(The port's rc.d script lists `postgresql` under `REQUIRE` purely for
start-order-if-it's-installed — it doesn't force installing it, so
SQLite needs nothing from that line.)

## 2. Build and install the bhyad port

Not in the official ports tree — it lives in bhyad's own repo and gets
copied into a local `/usr/ports` checkout. Skip this part if `/usr/ports`
already exists (`ls /usr/ports` — a bare install usually doesn't have it
yet):

```sh
pkg install -y git
git clone --depth 1 https://git.FreeBSD.org/ports.git /usr/ports
```

Then clone bhyad and drop its port skeleton into place:

```sh
git clone https://github.com/ntai/bhyad.git /root/bhyad
mkdir -p /usr/ports/sysutils/bhyad
cp -R /root/bhyad/deploy/freebsd/* /usr/ports/sysutils/bhyad/

cd /usr/ports/sysutils/bhyad
make makesum        # fetches the real source tarball from GitHub, writes distinfo
make install clean  # pulls in every other dependency (python, qemu-img,
                     # mkisofs, git, edk2 UEFI firmware) automatically
```

`/root/bhyad` itself isn't needed again after this — the port fetched its
own copy of the source. Keep it around only if you want to track/edit the
actual repo from this box.

## 3. Access control

Pick one auth backend. **`local`** is the boiled-down option — no extra
service to stand up, just this host's own accounts:

```sh
pw groupadd bhyad
pw groupmod bhyad -m <your-username>   # repeat per user who should get access
```

(For `keycloak` instead — an existing realm, or multiple bhyad hosts
sharing one identity provider — see README's
[Authentication](README.md#authentication) and
[Keycloak setup](README.md#keycloak-setup) sections. Skip the group
commands above if going this route.)

## 4. Configure

```sh
cp /usr/local/etc/bhyad/bhyad.yaml.sample /usr/local/etc/bhyad/bhyad.yaml
chmod 600 /usr/local/etc/bhyad/bhyad.yaml
$EDITOR /usr/local/etc/bhyad/bhyad.yaml
```

Minimum for a `local`-auth, no-TLS-yet, single-box setup:

```yaml
database:
  url: "postgresql+psycopg://bhyad:<the password from step 1>@localhost/bhyad"
  # SQLite instead: url: "sqlite:////var/db/bhyad/bhyad.db"

server:
  host: 0.0.0.0        # drop this line to stay 127.0.0.1-only behind a reverse proxy
  cookie_secure: false # REQUIRED if there's no TLS in front yet — see README

auth:
  backend: local
  secret: "<openssl rand -hex 32>"
```

Full key reference: README's [Configuration](README.md#configuration)
table.

## 5. A datastore for VMs

Defaults to `/vm` if nothing's configured — make sure something's there
before creating a guest:

```sh
mkdir -p /vm
```

(A ZFS dataset works too — add it later from the Settings page once
logged in; `/vm` is just what a fresh, unconfigured install assumes.)

## 6. Enable and start

```sh
sysrc bhyad_enable=YES
service bhyad start
```

## 7. Verify

```sh
curl http://localhost:8000/healthz   # {"status":"ok"}
```

Open `http://<this host>:8000/` in a browser (or whatever fronts it — see
README's [Running](README.md#running) section for nginx/reverse-proxy
notes) and log in with the FreeBSD account added to the `bhyad` group in
step 3.

That's it — create a switch, then a VM, from the UI.
