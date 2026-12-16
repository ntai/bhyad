.PHONY: bootstrap run test

bootstrap:
	poetry config virtualenvs.in-project true --local
	poetry install

run:
	# bhyve/bhyvectl/ifconfig tap and the vm-bhyve datastore all require
	# root on FreeBSD, so the service runs as root. Config (database
	# connection, Keycloak settings) comes from /usr/local/etc/bhyad/bhyad.yaml
	# by default — set BHYAD_CONFIG to point elsewhere instead. Invoking
	# .venv's uvicorn directly (rather than `poetry run`) since sudo's
	# secure_path means root won't have poetry on PATH.
	sudo -E .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

test:
	poetry run pytest
