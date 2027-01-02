# PORTVERSION must match pyproject.toml's own [project] version exactly
# — the pep517 build step names the wheel after *that* version, not
# whatever DISTVERSION/GH_TAGNAME this Makefile fetches, and the
# install step fails if they don't match (confirmed the hard way).
# Bumping GH_TAGNAME to a newer commit without a corresponding
# pyproject.toml version bump should come with a PORTREVISION bump too,
# so pkg actually notices there's an update.
PORTNAME=	bhyad
PORTVERSION=	0.1.0
PORTREVISION=	31
CATEGORIES=	sysutils

MAINTAINER=	naoyukitai@gmail.com
COMMENT=	FastAPI management API for bhyve VMs
WWW=		https://github.com/ntai/bhyad

LICENSE=	BSD3CLAUSE
LICENSE_FILE=	${WRKSRC}/LICENSE

BUILD_DEPENDS=	${PYTHON_PKGNAMEPREFIX}poetry-core>=2.0:devel/py-poetry-core@${PY_FLAVOR}

# Matches pyproject.toml's own [project.dependencies] version floors —
# every one of these already exists as a py312 port (confirmed against
# the real ports tree; nothing bhyad needs is flavored past 3.12 yet,
# which is the whole reason this port targets 3.12 rather than a newer
# interpreter). pydantic2 is listed explicitly even though py-fastapi
# would pull it in transitively anyway, since app/schemas.py imports it
# directly — pyjwt's [crypto] extra has no dedicated port flavor of its
# own, so py-cryptography is listed directly instead.
RUN_DEPENDS=	${PYTHON_PKGNAMEPREFIX}fastapi>=0.115:www/py-fastapi@${PY_FLAVOR} \
		${PYTHON_PKGNAMEPREFIX}uvicorn>=0.32:www/py-uvicorn@${PY_FLAVOR} \
		${PYTHON_PKGNAMEPREFIX}pyjwt>=2.9:www/py-pyjwt@${PY_FLAVOR} \
		${PYTHON_PKGNAMEPREFIX}sqlalchemy20>=2.0:databases/py-sqlalchemy20@${PY_FLAVOR} \
		${PYTHON_PKGNAMEPREFIX}psycopg>=3.2:databases/py-psycopg@${PY_FLAVOR} \
		${PYTHON_PKGNAMEPREFIX}httpx>=0.28:www/py-httpx@${PY_FLAVOR} \
		${PYTHON_PKGNAMEPREFIX}python-multipart>=0.0.9:www/py-python-multipart@${PY_FLAVOR} \
		${PYTHON_PKGNAMEPREFIX}ruamel.yaml>=0.19.1:devel/py-ruamel.yaml@${PY_FLAVOR} \
		${PYTHON_PKGNAMEPREFIX}cryptography>0:security/py-cryptography@${PY_FLAVOR} \
		${PYTHON_PKGNAMEPREFIX}pydantic2>0:devel/py-pydantic2@${PY_FLAVOR} \
		${PYTHON_PKGNAMEPREFIX}python-pam>0:security/py-python-pam@${PY_FLAVOR} \
		${PYTHON_PKGNAMEPREFIX}websockets>=13:devel/py-websockets@${PY_FLAVOR} \
		qemu-img:emulators/qemu \
		mkisofs:sysutils/cdrtools \
		git:devel/git \
		${LOCALBASE}/share/uefi-firmware/BHYVE_UEFI.fd:sysutils/edk2

# Non-Python external commands bhyad shells out to (confirmed via a
# grep across app/ for subprocess.run/.Popen calls) that aren't part
# of the FreeBSD base system: qemu-img (cloud image qcow2->raw
# conversion), mkisofs (cloud-init seed ISOs), git (optional
# template_repo_url sync — degrades gracefully without it, but the
# point of a port is not needing a manual extra step for this either).
# edk2 isn't a command at all, but bhyve's own -l bootrom flag needs
# its BHYVE_UEFI.fd firmware file to start any UEFI guest — same
# "fresh install, nothing works until this is found by hand" gap as
# qemu-img, just a data file dependency instead of an executable one.
# Missing qemu-img specifically is what surfaced this gap — confirmed
# the hard way on a fresh install with none of these preinstalled.
# Everything else bhyad calls (bhyve, bhyvectl, ifconfig, arp, ping,
# ps, pgrep, sysctl, sysrc, zfs, zpool, geom, glabel, truncate, xz —
# the last one decompresses FreeBSD's own .xz-only cloud images before
# qemu-img convert, see app/storage/cloud_images.py) is FreeBSD base
# system, not a port, so no RUN_DEPENDS needed for those.

USES=		python:3.12+
USE_GITHUB=	yes
USE_PYTHON=	pep517 autoplist
USE_RC_SUBR=	bhyad

# No GROUPS= here for the local PAM auth backend's "bhyad" access-control
# group (app/auth_local.py) — confirmed the hard way: bsd.port.mk's
# USERS=/GROUPS= framework only accepts names already registered with a
# reserved GID in the shared /usr/ports/GIDs file (meant for well-known
# system daemon groups), which doesn't fit an arbitrary, per-deployment
# access group. `pw groupadd bhyad` (documented in the main README and
# pkg-message) is the actual mechanism — no different from an admin
# creating any other ordinary group by hand.

GH_ACCOUNT=	ntai
GH_PROJECT=	bhyad
GH_TAGNAME=	582014d789d9bae222dbd868af3b26c33e0a8d19

NO_ARCH=	yes

# Runs as root (same as the manual deploy/rc.d/bhyad install this port
# replaces) — it shells out to bhyve/ifconfig/mdconfig directly, which
# need root, so there's no dedicated service user/group to create.

# USE_RC_SUBR substitutes the standard tokens (%%PREFIX%% etc.) into
# files/bhyad.in automatically, but %%PYTHON_CMD%% isn't one of those —
# needs adding to SUB_LIST explicitly, confirmed the hard way (it was
# left as the literal, un-substituted string in the installed rc.d
# script without this).
SUB_LIST+=	PYTHON_CMD=${PYTHON_CMD}
SUB_FILES=	pkg-message

post-install:
	${MKDIR} ${STAGEDIR}${PREFIX}/etc/bhyad
	${INSTALL_DATA} ${WRKSRC}/deploy/etc/bhyad.yaml.example \
		${STAGEDIR}${PREFIX}/etc/bhyad/bhyad.yaml.sample

.include <bsd.port.mk>
