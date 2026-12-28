# bhyad FreeBSD port

A `sysutils/bhyad` port, for installing bhyad via `pkg`/`poudriere` instead of a manual
`git clone` + `make bootstrap`. Not submitted to the official ports tree — lives here so it can
be copied/symlinked into a local `/usr/ports` checkout and iterated on.

Every one of bhyad's runtime dependencies currently exists in the ports tree only as a `py312`
flavor (nothing's flavored for 3.13+ yet) — that's why bhyad's own `pyproject.toml` targets
Python 3.12 rather than something newer.

## Versioning

There's no tagged release yet, so the port fetches a snapshot of a specific commit from
`github.com/ntai/bhyad` via `USE_GITHUB`, with `GH_TAGNAME=<full SHA>` pinning the actual fetched
ref. `PORTVERSION` is kept in lockstep with `pyproject.toml`'s own `[project]` version (currently
`0.1.0`) rather than encoding the commit/date — confirmed the hard way that the pep517 build step
names the installed wheel after *that* version, and the install fails if `PORTVERSION` doesn't
match it. Bumping the port to a newer commit means updating `GH_TAGNAME` and, if
`pyproject.toml`'s version didn't also change, bumping `PORTREVISION` so `pkg` notices there's an
update at all.

## Trying it out

```sh
# on a box with /usr/ports already populated (a shallow clone of
# https://git.FreeBSD.org/ports.git is enough — no need for the full history)
mkdir -p /usr/ports/sysutils/bhyad
cp -R /path/to/this/checkout/deploy/freebsd/* /usr/ports/sysutils/bhyad/

cd /usr/ports/sysutils/bhyad
make makesum         # fetches the tarball, writes distinfo
make install clean
```

`distinfo` isn't checked in here — it has to be generated (`make makesum`) against whatever
commit `DISTVERSION`/`GH_TAGNAME` currently point at, which only works once that commit is
actually pushed to GitHub.

After install, see the `pkg-message` it prints (copy `bhyad.yaml.sample` to `bhyad.yaml`, fill in
real values, `sysrc bhyad_enable=YES`, `service bhyad start`) — same configuration steps as the
main [README](../../README.md#configuration), just at the ports-installed path instead of a
poetry venv inside a git checkout.
