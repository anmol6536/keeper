.PHONY: up server test

up:
	docker compose up -d db

server:
	docker compose up -d --build connector

test:
	@test -x connector/.venv/bin/pytest || (python3 -m venv connector/.venv && ./connector/.venv/bin/pip install -q -r connector/requirements.txt)
	./connector/.venv/bin/pytest connector/tests/ -v
