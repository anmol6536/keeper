.PHONY: up server test health

up:
	docker compose up -d db

server:
	docker compose up -d --build connector

test:
	@test -x connector/.venv/bin/pytest || (python3 -m venv connector/.venv && ./connector/.venv/bin/pip install -q -r connector/requirements.txt)
	./connector/.venv/bin/pytest connector/tests/ -v

# No dedicated /health route exists (FastMCP doesn't expose one) — a real
# MCP initialize handshake returning HTTP 200 is the equivalent check.
health:
	@code=$$(curl -s -o /dev/null -w "%{http_code}" -X POST http://localhost:8888/mcp \
		-H "Content-Type: application/json" \
		-H "Accept: application/json, text/event-stream" \
		-d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"health","version":"1.0"}}}'); \
	if [ "$$code" = "200" ]; then \
		echo "server is up (HTTP $$code)"; \
	else \
		echo "server is down or unreachable (HTTP $$code)"; exit 1; \
	fi
