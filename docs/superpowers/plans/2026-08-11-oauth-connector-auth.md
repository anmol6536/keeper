# OAuth Connector Auth Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the flat nginx bearer-token check with a real, minimal OAuth 2.1 authorization server implemented in the connector itself (using the `mcp` SDK's built-in `OAuthAuthorizationServerProvider` support), so Claude's custom-connector UI can actually register and use this MCP server.

**Architecture:** A Postgres-backed `KeeperOAuthProvider` class implements the SDK's 9-method provider protocol; `FastMCP` is wired up with it via `auth_server_provider` + `auth: AuthSettings`, which makes the SDK auto-expose OAuth metadata discovery, dynamic client registration, `/authorize`, and `/token` routes. A `custom_route`-served HTML page (`/oauth/approve`) is the one piece of UI we build ourselves — gated by a reused secret (`KEEPER_APPROVAL_SECRET`) — where a human clicks through to approve a new client. nginx drops its bearer check entirely and becomes pure TLS termination + reverse proxy.

**Tech Stack:** Same as the existing connector (`mcp` 1.29.0, `psycopg`, Postgres/pgvector), no new dependencies. `starlette` (already a transitive dependency of `mcp`) provides `Request`/`Response`/`HTMLResponse`/`RedirectResponse` for the approve-page route.

## Global Constraints

- `OAuthAuthorizationServerProvider`'s 9 methods are `async def` (confirmed against the installed SDK's protocol definition) — but this project's DB layer (`connector/db.py`) is synchronous psycopg with no async equivalent. Per this plan: call the sync `db.get_connection()`/SQL directly inside each async method body (briefly blocks the event loop during that call). This is an accepted, deliberate tradeoff for a low-traffic single-user personal tool — matches the rest of the codebase's synchronous-only convention rather than introducing `asyncpg` or an executor-wrapper layer for no real benefit at this scale.
- PKCE (`code_verifier` vs `code_challenge`) verification is handled entirely by the SDK's `/token` handler before `exchange_authorization_code` is ever called — confirmed by reading the SDK's token handler source (`hashlib.sha256(code_verifier).digest()` compared against the stored `code_challenge`). Do not re-implement PKCE verification in the provider.
- `client_id`/`client_secret` generation for dynamic client registration is handled entirely by the SDK's `/register` handler before `register_client(client_info)` is called — the provider's job is purely to persist the already-fully-formed `OAuthClientInformationFull` object it receives, and to reconstruct/return it in `get_client`.
- Access tokens live 1 hour; authorization codes live ~10 minutes and are deleted on use (single-use); refresh tokens are long-lived and revocable but not rotated in this pass (per design doc — single trusted client, YAGNI on rotation).
- No secret material (the `KEEPER_APPROVAL_SECRET` value, OAuth client secrets, tokens) may ever be printed to logs, committed to git, or pasted into implementer/reviewer reports — same convention as every prior task in this project.
- `data/init/` migration files only run automatically on a fresh Postgres data directory — apply new ones to the already-running dev DB via `docker compose exec -T db psql -U keeper -d keeper < data/init/00N_file.sql`, per the existing README convention.

---

## File Structure

```
keeper/
├── data/init/
│   └── 003_oauth.sql              # new: drops old tokens table, adds 4 oauth_* tables
├── connector/
│   ├── oauth/
│   │   ├── __init__.py             # new, empty
│   │   ├── provider.py             # new: KeeperOAuthProvider (9 async methods)
│   │   └── routes.py               # new: /oauth/approve GET+POST handlers
│   ├── server.py                   # modified: wire AuthSettings + provider + custom routes
│   └── tests/
│       ├── test_oauth_provider.py  # new
│       └── test_oauth_routes.py    # new
├── deploy/
│   ├── nginx.conf                  # modified: bearer-check block removed
│   ├── README.md                   # modified: bearer-seeding steps replaced with approve-flow
│   └── secrets/
│       └── mcp_token.conf.example  # removed (obsolete)
├── .env.example                    # modified: KEEPER_APPROVAL_SECRET, KEEPER_PUBLIC_URL added
├── .gitignore                      # modified: deploy/secrets/mcp_token.conf line removed
└── README.md                       # modified: registration instructions updated
```

---

### Task 1: Schema migration — OAuth tables

**Files:**
- Create: `data/init/003_oauth.sql`

**Interfaces:**
- Produces: `oauth_clients` (`client_id TEXT PK`, `client_info JSONB NOT NULL`, `created_at`), `oauth_authorization_codes` (`code TEXT PK`, `client_id`, `code_challenge`, `redirect_uri`, `scopes JSONB`, `expires_at`, `created_at`), `oauth_access_tokens` (`token TEXT PK`, `client_id`, `scopes JSONB`, `expires_at`, `created_at`), `oauth_refresh_tokens` (`token TEXT PK`, `client_id`, `scopes JSONB`, `created_at`, `revoked_at`) — every later task's SQL depends on this exact shape. `client_info` stores the full `OAuthClientInformationFull` object as JSON (not individual columns) so the provider doesn't need to enumerate every possible DCR metadata field — it just round-trips the SDK's own serialization.

- [ ] **Step 1: Write `data/init/003_oauth.sql`**

```sql
DROP TABLE IF EXISTS tokens;

CREATE TABLE oauth_clients (
    client_id       TEXT PRIMARY KEY,
    client_info     JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE oauth_authorization_codes (
    code            TEXT PRIMARY KEY,
    client_id       TEXT NOT NULL REFERENCES oauth_clients(client_id),
    code_challenge  TEXT NOT NULL,
    redirect_uri    TEXT NOT NULL,
    scopes          JSONB NOT NULL DEFAULT '[]',
    expires_at      TIMESTAMPTZ NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE oauth_access_tokens (
    token           TEXT PRIMARY KEY,
    client_id       TEXT NOT NULL REFERENCES oauth_clients(client_id),
    scopes          JSONB NOT NULL DEFAULT '[]',
    expires_at      TIMESTAMPTZ NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE oauth_refresh_tokens (
    token           TEXT PRIMARY KEY,
    client_id       TEXT NOT NULL REFERENCES oauth_clients(client_id),
    scopes          JSONB NOT NULL DEFAULT '[]',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at      TIMESTAMPTZ
);
```

- [ ] **Step 2: Apply it to the running dev database**

```bash
docker compose exec -T db psql -U keeper -d keeper < data/init/003_oauth.sql
```

Expected: `DROP TABLE`, `CREATE TABLE` ×4 (or `NOTICE: table "tokens" does not exist, skipping` if
already absent — fine either way).

- [ ] **Step 3: Verify**

```bash
docker compose exec db psql -U keeper -d keeper -c "\dt"
```

Expected: `tokens` is gone; `oauth_clients`, `oauth_authorization_codes`, `oauth_access_tokens`,
`oauth_refresh_tokens` are present, alongside the existing `type_registry`, `types`, `entries`,
`forecasts`, `queries` tables.

- [ ] **Step 4: Commit**

```bash
git add data/init/003_oauth.sql
git commit -m "Add OAuth tables migration, drop unused tokens table

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 2: `KeeperOAuthProvider` — full provider implementation

**Files:**
- Create: `connector/oauth/__init__.py` (empty)
- Create: `connector/oauth/provider.py`
- Test: `connector/tests/test_oauth_provider.py`

**Interfaces:**
- Consumes: `db.get_connection()` (existing, from `connector/db.py`).
- Produces: `KeeperOAuthProvider(approval_secret: str, public_url: str)` — a class implementing
  `mcp.server.auth.provider.OAuthAuthorizationServerProvider`. Task 3 (approve routes) and Task 4
  (server.py wiring) both depend on this class's exact method names/behavior:
  - `async def get_client(client_id: str) -> OAuthClientInformationFull | None`
  - `async def register_client(client_info: OAuthClientInformationFull) -> None`
  - `async def authorize(client, params: AuthorizationParams) -> str` — returns the absolute URL
    of `{public_url}/oauth/approve?...` (does NOT write anything to the DB — no code is minted
    until the human approves on that page).
  - `mint_authorization_code(client_id: str, code_challenge: str, redirect_uri: str, scopes: list[str]) -> str` —
    **not part of the SDK protocol**, a plain (sync-callable-from-async, but itself `async def` for
    consistency) helper Task 3's approve-POST handler calls directly after the secret check
    passes. Returns the newly minted authorization code string.
  - `async def load_authorization_code(client, authorization_code: str) -> AuthorizationCode | None`
  - `async def exchange_authorization_code(client, authorization_code: AuthorizationCode) -> OAuthToken`
  - `async def load_refresh_token(client, refresh_token: str) -> RefreshToken | None`
  - `async def exchange_refresh_token(client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken`
  - `async def load_access_token(token: str) -> AccessToken | None`
  - `async def revoke_token(token: AccessToken | RefreshToken) -> None`

- [ ] **Step 1: Write the failing tests `connector/tests/test_oauth_provider.py`**

```python
import time
import uuid

import pytest

from db import get_connection
from mcp.shared.auth import OAuthClientInformationFull
from mcp.server.auth.provider import AuthorizationParams
from oauth.provider import KeeperOAuthProvider

APPROVAL_SECRET = "test-secret-value"
PUBLIC_URL = "https://assistant.example.test"


@pytest.fixture
def provider():
    return KeeperOAuthProvider(approval_secret=APPROVAL_SECRET, public_url=PUBLIC_URL)


@pytest.fixture
def cleanup_client():
    client_ids = []
    yield client_ids
    if client_ids:
        with get_connection() as conn:
            conn.execute(
                "DELETE FROM oauth_refresh_tokens WHERE client_id = ANY(%s)", (client_ids,)
            )
            conn.execute(
                "DELETE FROM oauth_access_tokens WHERE client_id = ANY(%s)", (client_ids,)
            )
            conn.execute(
                "DELETE FROM oauth_authorization_codes WHERE client_id = ANY(%s)", (client_ids,)
            )
            conn.execute("DELETE FROM oauth_clients WHERE client_id = ANY(%s)", (client_ids,))


def _fake_client(client_id: str) -> OAuthClientInformationFull:
    return OAuthClientInformationFull(
        client_id=client_id,
        client_secret="fake-secret",
        redirect_uris=["https://claude.example.test/callback"],
        client_name="Test Client",
    )


@pytest.mark.anyio
async def test_register_and_get_client_round_trip(provider, cleanup_client):
    client_id = f"test-{uuid.uuid4().hex[:8]}"
    cleanup_client.append(client_id)
    client_info = _fake_client(client_id)

    await provider.register_client(client_info)
    fetched = await provider.get_client(client_id)

    assert fetched is not None
    assert fetched.client_id == client_id
    assert fetched.client_name == "Test Client"
    assert str(fetched.redirect_uris[0]) == "https://claude.example.test/callback"


@pytest.mark.anyio
async def test_get_client_returns_none_for_unknown(provider):
    result = await provider.get_client(f"nonexistent-{uuid.uuid4().hex[:8]}")
    assert result is None


@pytest.mark.anyio
async def test_authorize_returns_approve_url_without_writing_code(provider, cleanup_client):
    client_id = f"test-{uuid.uuid4().hex[:8]}"
    cleanup_client.append(client_id)
    client_info = _fake_client(client_id)
    await provider.register_client(client_info)

    params = AuthorizationParams(
        state="xyz",
        scopes=["keeper"],
        code_challenge="fake-challenge",
        redirect_uri="https://claude.example.test/callback",
        redirect_uri_provided_explicitly=True,
    )
    url = await provider.authorize(client_info, params)

    assert url.startswith(f"{PUBLIC_URL}/oauth/approve?")
    assert client_id in url

    with get_connection() as conn:
        cur = conn.execute(
            "SELECT count(*) FROM oauth_authorization_codes WHERE client_id = %s", (client_id,)
        )
        assert cur.fetchone()[0] == 0  # authorize() alone must not mint a code


@pytest.mark.anyio
async def test_full_code_to_token_to_refresh_flow(provider, cleanup_client):
    client_id = f"test-{uuid.uuid4().hex[:8]}"
    cleanup_client.append(client_id)
    client_info = _fake_client(client_id)
    await provider.register_client(client_info)

    code = await provider.mint_authorization_code(
        client_id=client_id,
        code_challenge="fake-challenge",
        redirect_uri="https://claude.example.test/callback",
        scopes=["keeper"],
    )
    assert code

    loaded_code = await provider.load_authorization_code(client_info, code)
    assert loaded_code is not None
    assert loaded_code.client_id == client_id
    assert loaded_code.code_challenge == "fake-challenge"

    token = await provider.exchange_authorization_code(client_info, loaded_code)
    assert token.access_token
    assert token.refresh_token
    assert token.token_type == "Bearer"

    # code is single-use — must be gone after exchange
    reloaded = await provider.load_authorization_code(client_info, code)
    assert reloaded is None

    access = await provider.load_access_token(token.access_token)
    assert access is not None
    assert access.client_id == client_id

    refresh = await provider.load_refresh_token(client_info, token.refresh_token)
    assert refresh is not None

    new_token = await provider.exchange_refresh_token(client_info, refresh, ["keeper"])
    assert new_token.access_token
    assert new_token.access_token != token.access_token

    await provider.revoke_token(access)
    revoked = await provider.load_access_token(token.access_token)
    assert revoked is None


@pytest.mark.anyio
async def test_load_access_token_returns_none_when_expired(provider, cleanup_client):
    client_id = f"test-{uuid.uuid4().hex[:8]}"
    cleanup_client.append(client_id)
    await provider.register_client(_fake_client(client_id))

    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO oauth_access_tokens (token, client_id, scopes, expires_at)
            VALUES (%s, %s, %s, now() - interval '1 minute')
            """,
            ("already-expired-token", client_id, ["keeper"]),
        )

    result = await provider.load_access_token("already-expired-token")
    assert result is None
```

Add `pytest.ini` (or `pyproject.toml`) config so `@pytest.mark.anyio` works — check whether
`anyio`'s pytest plugin is already active (it's a transitive dependency of `mcp`/`starlette`,
confirmed present in `connector/.venv` from earlier task runs). If `pytest connector/tests/test_oauth_provider.py`
fails with `"async def functions are not natively supported"` rather than a real test failure, add
a `connector/tests/conftest.py` addition:

```python
import pytest

@pytest.fixture
def anyio_backend():
    return "asyncio"
```

(Check `connector/tests/conftest.py`'s current content first — this fixture must be added
alongside the existing `.env`-loading logic already there, not replace it.)

- [ ] **Step 2: Run to verify failure**

```bash
./connector/.venv/bin/pytest connector/tests/test_oauth_provider.py -v
```

Expected: FAIL — `ModuleNotFoundError: No module named 'oauth'`.

- [ ] **Step 3: Write `connector/oauth/__init__.py`** (empty file)

- [ ] **Step 4: Write `connector/oauth/provider.py`**

```python
import secrets
import time
from urllib.parse import urlencode

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthToken,
)
from mcp.shared.auth import OAuthClientInformationFull
from psycopg.types.json import Json

from db import get_connection

_CODE_TTL_SECONDS = 600  # 10 minutes
_ACCESS_TOKEN_TTL_SECONDS = 3600  # 1 hour


class RefreshTokenRecord:
    """Minimal stand-in matching the shape load_refresh_token/exchange_refresh_token need."""

    def __init__(self, token: str, client_id: str, scopes: list[str]):
        self.token = token
        self.client_id = client_id
        self.scopes = scopes
        self.expires_at = None


class KeeperOAuthProvider:
    def __init__(self, approval_secret: str, public_url: str):
        self._approval_secret = approval_secret
        self._public_url = public_url.rstrip("/")

    def check_approval_secret(self, provided: str) -> bool:
        """Constant-time comparison — used by the /oauth/approve POST handler (Task 3)."""
        return secrets.compare_digest(provided, self._approval_secret)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with get_connection() as conn:
            cur = conn.execute(
                "SELECT client_info FROM oauth_clients WHERE client_id = %s", (client_id,)
            )
            row = cur.fetchone()
        if row is None:
            return None
        return OAuthClientInformationFull.model_validate(row[0])

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO oauth_clients (client_id, client_info) VALUES (%s, %s)",
                (client_info.client_id, Json(client_info.model_dump(mode="json"))),
            )

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        query = urlencode(
            {
                "client_id": client.client_id,
                "redirect_uri": str(params.redirect_uri),
                "code_challenge": params.code_challenge,
                "state": params.state or "",
                "scope": " ".join(params.scopes or []),
            }
        )
        return f"{self._public_url}/oauth/approve?{query}"

    async def mint_authorization_code(
        self, client_id: str, code_challenge: str, redirect_uri: str, scopes: list[str]
    ) -> str:
        code = secrets.token_urlsafe(32)
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO oauth_authorization_codes
                    (code, client_id, code_challenge, redirect_uri, scopes, expires_at)
                VALUES (%s, %s, %s, %s, %s, now() + interval '%s seconds')
                """,
                (code, client_id, code_challenge, redirect_uri, Json(scopes), _CODE_TTL_SECONDS),
            )
        return code

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        with get_connection() as conn:
            cur = conn.execute(
                """
                SELECT code, client_id, code_challenge, redirect_uri, scopes,
                       extract(epoch from expires_at)
                FROM oauth_authorization_codes
                WHERE code = %s AND client_id = %s AND expires_at > now()
                """,
                (authorization_code, client.client_id),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return AuthorizationCode(
            code=row[0],
            client_id=row[1],
            code_challenge=row[2],
            redirect_uri=row[3],
            redirect_uri_provided_explicitly=True,
            scopes=row[4],
            expires_at=row[5],
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        access_token = secrets.token_urlsafe(32)
        refresh_token = secrets.token_urlsafe(32)
        scopes = authorization_code.scopes
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO oauth_access_tokens (token, client_id, scopes, expires_at)
                VALUES (%s, %s, %s, now() + interval '%s seconds')
                """,
                (access_token, client.client_id, Json(scopes), _ACCESS_TOKEN_TTL_SECONDS),
            )
            conn.execute(
                "INSERT INTO oauth_refresh_tokens (token, client_id, scopes) VALUES (%s, %s, %s)",
                (refresh_token, client.client_id, Json(scopes)),
            )
            conn.execute(
                "DELETE FROM oauth_authorization_codes WHERE code = %s", (authorization_code.code,)
            )
        return OAuthToken(
            access_token=access_token,
            token_type="Bearer",
            expires_in=_ACCESS_TOKEN_TTL_SECONDS,
            refresh_token=refresh_token,
            scope=" ".join(scopes),
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshTokenRecord | None:
        with get_connection() as conn:
            cur = conn.execute(
                """
                SELECT token, client_id, scopes FROM oauth_refresh_tokens
                WHERE token = %s AND client_id = %s AND revoked_at IS NULL
                """,
                (refresh_token, client.client_id),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return RefreshTokenRecord(token=row[0], client_id=row[1], scopes=row[2])

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshTokenRecord,
        scopes: list[str],
    ) -> OAuthToken:
        access_token = secrets.token_urlsafe(32)
        effective_scopes = scopes or refresh_token.scopes
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO oauth_access_tokens (token, client_id, scopes, expires_at)
                VALUES (%s, %s, %s, now() + interval '%s seconds')
                """,
                (access_token, client.client_id, Json(effective_scopes), _ACCESS_TOKEN_TTL_SECONDS),
            )
        return OAuthToken(
            access_token=access_token,
            token_type="Bearer",
            expires_in=_ACCESS_TOKEN_TTL_SECONDS,
            refresh_token=refresh_token.token,
            scope=" ".join(effective_scopes),
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        with get_connection() as conn:
            cur = conn.execute(
                """
                SELECT token, client_id, scopes, extract(epoch from expires_at)
                FROM oauth_access_tokens
                WHERE token = %s AND expires_at > now()
                """,
                (token,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return AccessToken(token=row[0], client_id=row[1], scopes=row[2], expires_at=int(row[3]))

    async def revoke_token(self, token) -> None:
        with get_connection() as conn:
            if isinstance(token, AccessToken):
                conn.execute("DELETE FROM oauth_access_tokens WHERE token = %s", (token.token,))
            else:
                conn.execute(
                    "UPDATE oauth_refresh_tokens SET revoked_at = now() WHERE token = %s",
                    (token.token,),
                )
```

- [ ] **Step 5: Run the tests to verify they pass**

```bash
./connector/.venv/bin/pytest connector/tests/test_oauth_provider.py -v
```

Expected: all 6 PASS. If `anyio` marker issues appear, apply the `conftest.py` fixture noted in
Step 1 and re-run.

- [ ] **Step 6: Commit**

```bash
git add connector/oauth/__init__.py connector/oauth/provider.py connector/tests/test_oauth_provider.py connector/tests/conftest.py
git commit -m "Add KeeperOAuthProvider: Postgres-backed OAuth 2.1 provider

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 3: Approve-page routes

**Files:**
- Create: `connector/oauth/routes.py`
- Test: `connector/tests/test_oauth_routes.py`

**Interfaces:**
- Consumes: `KeeperOAuthProvider.check_approval_secret(provided)`,
  `KeeperOAuthProvider.mint_authorization_code(...)` (both from Task 2).
- Produces: `render_approve_form(client_id, redirect_uri, code_challenge, state, scope,
  error=None) -> str` (returns an HTML string — the pure, testable piece); `async def
  approve_get(provider, request) -> Response` and `async def approve_post(provider, request) ->
  Response` (thin Starlette handlers, wired into `server.py`'s `custom_route` in Task 4).

- [ ] **Step 1: Write the failing tests `connector/tests/test_oauth_routes.py`**

```python
from oauth.provider import KeeperOAuthProvider
from oauth.routes import render_approve_form

APPROVAL_SECRET = "test-secret-value"


def test_render_approve_form_includes_client_and_hidden_fields():
    html = render_approve_form(
        client_id="abc123",
        redirect_uri="https://claude.example.test/callback",
        code_challenge="chal",
        state="xyz",
        scope="keeper",
    )
    assert "abc123" in html
    assert "chal" in html
    assert "xyz" in html
    assert "<form" in html


def test_render_approve_form_shows_error_when_given():
    html = render_approve_form(
        client_id="abc123",
        redirect_uri="https://claude.example.test/callback",
        code_challenge="chal",
        state="xyz",
        scope="keeper",
        error="Incorrect secret",
    )
    assert "Incorrect secret" in html


def test_check_approval_secret_constant_time_match():
    provider = KeeperOAuthProvider(approval_secret=APPROVAL_SECRET, public_url="https://x.test")
    assert provider.check_approval_secret(APPROVAL_SECRET) is True
    assert provider.check_approval_secret("wrong") is False
    assert provider.check_approval_secret("") is False
```

- [ ] **Step 2: Run to verify failure**

```bash
./connector/.venv/bin/pytest connector/tests/test_oauth_routes.py -v
```

Expected: FAIL — `ModuleNotFoundError: No module named 'oauth.routes'`.

- [ ] **Step 3: Write `connector/oauth/routes.py`**

```python
import html

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from mcp.server.auth.provider import construct_redirect_uri


def render_approve_form(
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    state: str,
    scope: str,
    error: str | None = None,
) -> str:
    error_html = f'<p style="color:red">{html.escape(error)}</p>' if error else ""
    return f"""
    <html>
      <body>
        <h1>Approve access?</h1>
        <p>A client is requesting access to your keeper data.</p>
        {error_html}
        <form method="POST" action="/oauth/approve">
          <input type="hidden" name="client_id" value="{html.escape(client_id)}">
          <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}">
          <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}">
          <input type="hidden" name="state" value="{html.escape(state)}">
          <input type="hidden" name="scope" value="{html.escape(scope)}">
          <label>Secret: <input type="password" name="secret" autofocus></label>
          <button type="submit">Approve</button>
        </form>
      </body>
    </html>
    """


async def approve_get(provider, request: Request) -> HTMLResponse:
    params = request.query_params
    html_body = render_approve_form(
        client_id=params.get("client_id", ""),
        redirect_uri=params.get("redirect_uri", ""),
        code_challenge=params.get("code_challenge", ""),
        state=params.get("state", ""),
        scope=params.get("scope", ""),
    )
    return HTMLResponse(html_body)


async def approve_post(provider, request: Request) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    client_id = form.get("client_id", "")
    redirect_uri = form.get("redirect_uri", "")
    code_challenge = form.get("code_challenge", "")
    state = form.get("state", "")
    scope = form.get("scope", "")
    secret = form.get("secret", "")

    if not provider.check_approval_secret(secret):
        html_body = render_approve_form(
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_challenge=code_challenge,
            state=state,
            scope=scope,
            error="Incorrect secret",
        )
        return HTMLResponse(html_body, status_code=401)

    scopes = scope.split() if scope else []
    code = await provider.mint_authorization_code(
        client_id=client_id,
        code_challenge=code_challenge,
        redirect_uri=redirect_uri,
        scopes=scopes,
    )
    final_url = construct_redirect_uri(redirect_uri, code=code, state=state or None)
    return RedirectResponse(url=final_url, status_code=302)
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
./connector/.venv/bin/pytest connector/tests/test_oauth_routes.py -v
```

Expected: all 3 PASS.

- [ ] **Step 5: Commit**

```bash
git add connector/oauth/routes.py connector/tests/test_oauth_routes.py
git commit -m "Add OAuth approve-page routes (GET form, POST secret-check + code mint)

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 4: Wire into `server.py` + env vars

**Files:**
- Modify: `connector/server.py`
- Modify: `.env.example`
- Modify: `docker-compose.yml`

**Interfaces:**
- Consumes: `KeeperOAuthProvider` (Task 2), `approve_get`/`approve_post` (Task 3).
- Produces: a running connector whose `/mcp` endpoint requires a valid OAuth access token, and
  which exposes `/oauth/approve` (GET+POST), plus the SDK's auto-generated metadata/`/register`/
  `/authorize`/`/token` routes.

- [ ] **Step 1: Add to `.env.example`**

```
KEEPER_APPROVAL_SECRET=changeme
KEEPER_PUBLIC_URL=https://assistant.anmol-gorakshakar.com
```

(Local dev note, not part of the file itself: for the interactive OAuth dance to work at all — as
opposed to just running the unit tests from Tasks 2-3 — `KEEPER_PUBLIC_URL` must be a real,
externally-reachable HTTPS URL, since Claude's client needs to reach it directly. This only
matters once testing against the real deployed domain; the unit tests in Tasks 2-3 don't depend on
it being reachable.)

- [ ] **Step 2: Add `KEEPER_APPROVAL_SECRET` and `KEEPER_PUBLIC_URL` to `docker-compose.yml`'s connector service**

Find the `connector` service's `environment:` block (currently `DATABASE_URL` and
`VOYAGE_API_KEY`) and add two more lines:

```yaml
    environment:
      DATABASE_URL: ${CONTAINER_DATABASE_URL}
      VOYAGE_API_KEY: ${VOYAGE_API_KEY}
      KEEPER_APPROVAL_SECRET: ${KEEPER_APPROVAL_SECRET}
      KEEPER_PUBLIC_URL: ${KEEPER_PUBLIC_URL}
```

- [ ] **Step 3: Modify `connector/server.py`**

Add to the import block:

```python
import os

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions

from oauth.provider import KeeperOAuthProvider
from oauth.routes import approve_get, approve_post
```

Replace the existing `mcp = FastMCP("keeper", host="0.0.0.0", port=8000)` line with:

```python
_public_url = os.environ["KEEPER_PUBLIC_URL"]
_oauth_provider = KeeperOAuthProvider(
    approval_secret=os.environ["KEEPER_APPROVAL_SECRET"],
    public_url=_public_url,
)

mcp = FastMCP(
    "keeper",
    host="0.0.0.0",
    port=8000,
    auth_server_provider=_oauth_provider,
    auth=AuthSettings(
        issuer_url=_public_url,
        resource_server_url=_public_url,
        client_registration_options=ClientRegistrationOptions(enabled=True),
        revocation_options=RevocationOptions(enabled=True),
    ),
)


@mcp.custom_route("/oauth/approve", methods=["GET"])
async def _approve_get(request):
    return await approve_get(_oauth_provider, request)


@mcp.custom_route("/oauth/approve", methods=["POST"])
async def _approve_post(request):
    return await approve_post(_oauth_provider, request)
```

Leave every existing `@mcp.tool()` function (`list_types`, `write`, `search`, etc.) exactly as-is
— none of them change.

- [ ] **Step 4: Rebuild and restart the connector, run the full test suite**

```bash
docker compose up -d --build connector
./connector/.venv/bin/pytest connector/tests/ -v
```

Expected: all tests PASS (existing suite + Tasks 2-3's new tests). Note: this step requires
`KEEPER_APPROVAL_SECRET` and `KEEPER_PUBLIC_URL` to be set in the local `.env` (any placeholder
values are fine for the container to start and the unit-test suite to pass — e.g.
`KEEPER_PUBLIC_URL=http://localhost:8888` locally; only the real interactive OAuth dance, verified
manually in Task 5 after deployment, needs the real public HTTPS domain).

- [ ] **Step 5: Confirm the server starts and metadata is discoverable**

```bash
curl -s http://localhost:8888/.well-known/oauth-authorization-server | head -c 500
```

Expected: a JSON document containing `"authorization_endpoint"`, `"token_endpoint"`,
`"registration_endpoint"` keys pointing at your `KEEPER_PUBLIC_URL`.

- [ ] **Step 6: Commit**

```bash
git add connector/server.py .env.example docker-compose.yml
git commit -m "Wire OAuth provider into server.py, add KEEPER_APPROVAL_SECRET/KEEPER_PUBLIC_URL

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 5: Update nginx + deploy docs

**Files:**
- Modify: `deploy/nginx.conf`
- Modify: `deploy/README.md`
- Delete: `deploy/secrets/mcp_token.conf.example`
- Modify: `.gitignore`

**Interfaces:** None — infra/docs only.

- [ ] **Step 1: Modify `deploy/nginx.conf`** — remove the bearer-check block from the `location
  /mcp` block. Change this:

```nginx
    location /mcp {
        # Bearer-token gate. mcp_token.conf sets $keeper_expected_auth to
        # "Bearer <token>" — seeded once, gitignored, never in this file.
        include /etc/nginx/secrets/mcp_token.conf;
        if ($http_authorization != $keeper_expected_auth) {
            return 401;
        }

        proxy_pass http://127.0.0.1:8888;
```

to:

```nginx
    location /mcp {
        proxy_pass http://127.0.0.1:8888;
```

Also update the block covering `/oauth/`, `/.well-known/oauth-authorization-server`, and
`/.well-known/oauth-protected-resource` so they're proxied too (the connector serves all of
these on the same port) — add a second `location` block right after the modified `/mcp` one:

```nginx
    location /oauth/ {
        proxy_pass http://127.0.0.1:8888;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /.well-known/ {
        proxy_pass http://127.0.0.1:8888;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
```

(The `/mcp` block's existing `proxy_http_version 1.1`, `proxy_buffering off`, `proxy_read_timeout
300s`, and the four `proxy_set_header` lines below `proxy_pass` are unchanged — only the bearer
block above `proxy_pass` is removed. The two new blocks above don't need `proxy_buffering off`/
`proxy_read_timeout 300s` since those routes aren't long-lived streaming connections.)

- [ ] **Step 2: Update the top-of-file comment in `deploy/nginx.conf`** — replace the existing
  "Assumes... TLS certs are managed by certbot..." paragraph's final sentence (which currently
  says "Setup: see deploy/README.md — most importantly, seed deploy/secrets/mcp_token.conf...")
  with:

```
# Setup: see deploy/README.md. Auth is now handled entirely by the connector's
# built-in OAuth 2.1 support (see docs/superpowers/specs/2026-08-11-oauth-connector-auth-design.md)
# — nginx here does TLS termination and reverse-proxying only, no auth logic of its own.
```

- [ ] **Step 3: Delete the obsolete secret example file**

```bash
git rm deploy/secrets/mcp_token.conf.example
rmdir deploy/secrets 2>/dev/null || true
```

- [ ] **Step 4: Remove the now-unused line from `.gitignore`**

Remove this line (the file it referenced no longer exists, and the directory may be gone too):

```
deploy/secrets/mcp_token.conf
```

- [ ] **Step 5: Rewrite `deploy/README.md`'s steps 3 ("Seed the bearer token") — replace with:**

```markdown
3. **Set the approval secret and public URL:**
   ```bash
   openssl rand -hex 32   # copy the output — this becomes KEEPER_APPROVAL_SECRET
   ```
   Add to `.env` on the VM (alongside the existing `POSTGRES_PASSWORD`/`VOYAGE_API_KEY` values):
   ```
   KEEPER_APPROVAL_SECRET=<paste the generated value>
   KEEPER_PUBLIC_URL=https://assistant.anmol-gorakshakar.com
   ```
   You'll be asked for this secret once, in your browser, the first time Claude tries to connect
   — not on every request. Keep it somewhere safe; you'll need it again if you ever need to
   re-approve a client (e.g. after revoking one, or connecting a new device).
```

Also update the later "Registering the connector in Claude" section — replace the "with the
bearer token generated in step 3" instruction with:

```markdown
No token to paste anywhere in Claude's settings — just the URL. When Claude first tries to use
the connector, it will open a browser tab asking you to approve access; enter the
`KEEPER_APPROVAL_SECRET` value there once. Claude then holds an OAuth token it refreshes
automatically going forward.
```

And update the "Rotating the token" section: rotating now means updating
`KEEPER_APPROVAL_SECRET` in `.env`, restarting the connector (`docker compose up -d --build
connector`), and re-approving next time Claude connects — no nginx reload involved anymore (that
whole mechanism moved into the connector).

- [ ] **Step 6: Commit**

```bash
git add deploy/nginx.conf deploy/README.md .gitignore
git commit -m "Remove nginx bearer check, document OAuth approval flow instead

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 6: Update main README + deploy to the VM

**Files:**
- Modify: `README.md`

**Interfaces:** None — docs + live deployment verification.

- [ ] **Step 1: Modify `README.md`'s "Register as a Claude MCP connector" section** — replace:

```markdown
No auth token in v0 (local network only, per PLAN.md §6 — bearer-token auth arrives in v1 when
this moves to a public VM).
```

with:

```markdown
No token to paste into Claude's settings — the connector implements OAuth 2.1 itself (see
`docs/superpowers/specs/2026-08-11-oauth-connector-auth-design.md`). The first time Claude
connects, it opens a browser tab asking you to approve access with the `KEEPER_APPROVAL_SECRET`
value from your `.env`. This requires `KEEPER_PUBLIC_URL` to be set to a real, externally
reachable HTTPS URL — a purely local setup (no public domain) cannot complete the OAuth
handshake, since Claude's client needs to reach `/authorize`/`/token` directly.
```

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "README: update connector registration instructions for OAuth

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

- [ ] **Step 3: Deploy to the VM and verify live** (manual, not automatable — this is the one
  part of the OAuth dance that genuinely requires a human clicking through a real browser flow,
  per the design doc's Testing section)

On the VM: `git pull`, apply `data/init/003_oauth.sql` the same way as Task 1 Step 2, add
`KEEPER_APPROVAL_SECRET`/`KEEPER_PUBLIC_URL` to the VM's `.env`, `docker compose up -d --build
connector`, update `/etc/nginx/sites-available/assistant.anmol-gorakshakar.com.conf` to match the
new `deploy/nginx.conf`, `nginx -t && systemctl reload nginx`, then remove
`/etc/nginx/secrets/mcp_token.conf` (no longer read by anything).

Then: register `https://assistant.anmol-gorakshakar.com/mcp` in Claude's connector settings (just
the URL, no token field this time), approve in the browser prompt using
`KEEPER_APPROVAL_SECRET`, and confirm Claude lists all 11 tools.

---

## Self-Review Notes

- **Spec coverage:** every behavior in the design doc has a task — schema (Task 1), provider's 9
  methods + approval-secret check (Task 2), approve page (Task 3), server wiring + env vars (Task
  4), nginx/deploy-docs changes (Task 5), main README + live verification (Task 6).
- **Not implemented (intentionally, matches design's Out of Scope):** refresh-token rotation,
  admin UI for token management, rate-limiting `/register`/`/authorize`.
- **Placeholder scan:** none — every step has runnable code or exact shell commands.
- **Type consistency:** `KeeperOAuthProvider`'s method names/signatures in Task 2 are used
  identically by Task 3 (`check_approval_secret`, `mint_authorization_code`) and Task 4
  (`auth_server_provider=_oauth_provider` — the class satisfies the SDK's `Protocol` structurally,
  no explicit inheritance needed, confirmed against the SDK's `Protocol`-based definition). The
  `OAuthToken`/`AccessToken`/`AuthorizationCode`/`RefreshTokenRecord` field names used throughout
  Task 2 were verified directly against the installed `mcp==1.29.0` package's model definitions,
  not assumed.
