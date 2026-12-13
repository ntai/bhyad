.PHONY: bootstrap run test

bootstrap:
	poetry config virtualenvs.in-project true --local
	poetry install

run:
	poetry run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

test:
	poetry run pytest
