# OAuth Connector Auth — Design

Date: 2026-08-11
Status: Approved
Parent spec: [`PLAN.md`](../../../PLAN.md) §6 (Security)
Related: [`2026-08-11-v0-connector-design.md`](2026-08-11-v0-connector-design.md),
[`deploy/nginx.conf`](../../../deploy/nginx.conf), [`deploy/README.md`](../../../deploy/README.md)

## Purpose

`PLAN.md` §6 specified bearer-token auth in front of the connector for v1, implemented as a flat
nginx-level check (a static secret compared against every `/mcp` request's `Authorization` header).
In practice, Claude's custom-connector UI (as of August 2026) requires either OAuth 2.1 or a
still-gated "Request headers" beta feature to register a remote MCP server — a flat bearer check
with no OAuth support fails to register at all ("Couldn't register with sign-in service").

This design replaces the nginx-level bearer check with a real, minimal OAuth 2.1 authorization
server implemented in the connector itself, using the `mcp` Python SDK's built-in
`OAuthAuthorizationServerProvider` support — so the connector satisfies what Claude's client
actually expects, without waiting on Anthropic's beta program.

## Why in the connector, not nginx or a separate service

The `mcp` SDK (pinned `1.29.0`) already implements the OAuth protocol mechanics — metadata
discovery, dynamic client registration, PKCE handling, `/authorize` and `/token` routing — once
`FastMCP` is given a class implementing 9 storage/logic methods
(`mcp.server.auth.provider.OAuthAuthorizationServerProvider`):
`register_client`, `get_client`, `authorize`, `load_authorization_code`,
`exchange_authorization_code`, `load_refresh_token`, `exchange_refresh_token`,
`load_access_token`, `revoke_token`. Building this in nginx or a separate service would mean
re-implementing protocol behavior the SDK already provides — no benefit, real added complexity.
`FastMCP.custom_route()` (confirmed present in the installed SDK) covers the one piece of UI this
needs: a plain HTML approve page.

## What changes for nginx

`deploy/nginx.conf` drops the bearer-check block entirely (`include
/etc/nginx/secrets/mcp_token.conf` + the `if ($http_authorization != ...)` guard). Once OAuth is
live, every `/mcp` request carries an OAuth-issued access token, not the old static secret — the
nginx-level comparison would just start failing all legitimate traffic. nginx's role becomes pure
TLS termination + reverse proxy, unchanged otherwise (same streaming-friendly proxy settings).

`deploy/secrets/mcp_token.conf` (and its `.example`) become obsolete and are removed.

## What happens to the existing secret

The secret value already generated (`openssl rand -hex 32`) is not discarded — it's repurposed as
the password gating the OAuth **approval** step (see flow below), moved from an nginx include file
into a connector env var (`KEEPER_APPROVAL_SECRET`). Same secret, different job: checked once per
new client approval instead of on every request.

## Schema

Replaces the existing, never-used `tokens` table (`id`, `token_hash`, `label`, `created_at`,
`revoked_at` — speculative schema from the original v0 design) with four tables shaped around
what the SDK's provider protocol actually needs:

```sql
DROP TABLE IF EXISTS tokens;

CREATE TABLE oauth_clients (
    client_id       TEXT PRIMARY KEY,
    client_secret   TEXT,
    client_name     TEXT,
    redirect_uris   JSONB NOT NULL,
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

Authorization codes are short-lived (~10 minutes) and deleted immediately on exchange (single-use,
per OAuth spec). Access tokens live 1 hour (per earlier decision — short exposure window, refresh
happens silently). Refresh tokens are long-lived and revocable but not rotated on use in this pass
— acceptable given a single trusted client; rotation is a possible future hardening, not needed
now (YAGNI).

## The approval flow

1. Claude registers itself as an OAuth client (`register_client`) — this endpoint is open per the
   Dynamic Client Registration spec, but registering alone grants nothing.
2. Claude redirects to `/authorize?...` with PKCE `code_challenge`, `redirect_uri`, `state`. The
   provider's `authorize()` method returns the URL of a `custom_route`-served HTML page (not the
   SDK's job — ours): **"Approve access for `<client_name>`? [secret field] [Approve]"**.
3. Submitting the correct `KEEPER_APPROVAL_SECRET` value mints an authorization code (stored with
   its `code_challenge`, tied to the requesting client, 10-minute expiry) and redirects to the
   client's registered `redirect_uri` with `?code=...&state=...`. A wrong secret re-renders the
   form with an error — no indication of whether the client_id itself was valid, to avoid leaking
   registration state to an unauthenticated visitor.
4. Claude exchanges the code + PKCE verifier at `/token` (`exchange_authorization_code`) — the
   code is deleted on use (single-use enforced), an access + refresh token pair is issued and
   stored.
5. Every `/mcp` call carries `Authorization: Bearer <access_token>`, validated via
   `load_access_token` on each request.
6. When the access token expires, Claude silently exchanges the refresh token
   (`exchange_refresh_token`) for a new access token — invisible to the user, no re-approval
   needed unless the refresh token itself is later revoked.

## Error handling

- Wrong secret on the approve page → re-render with an error, no information leak about client
  validity.
- Expired or already-used authorization code → standard OAuth `invalid_grant` error.
- Expired access token on `/mcp` → `401` with a `WWW-Authenticate` challenge (SDK-handled once
  `load_access_token` returns `None`), which is exactly the signal that should make Claude's
  client fall back to its refresh token automatically.
- Revoked/unknown client (`get_client` returns `None`) → any tokens issued under that client stop
  validating; effectively immediate revocation of that client's access.

## Revocation

No admin UI for v1 — a direct `DELETE FROM oauth_access_tokens WHERE client_id = '...'` (and the
matching `oauth_refresh_tokens` row) via `psql` is sufficient at this scale. Documented as an
operational note in `deploy/README.md`, not built as a feature.

## Testing

Real-DB tests (matching the project's established convention — no mocking Postgres) for the
provider's storage methods: register → get round-trip, authorization code issue → exchange →
confirmed deleted after use, access token issue → load → confirmed `None` after expiry, refresh
token exchange issuing a new access token. One test for the approve page's secret check (wrong
secret rejected, correct secret accepted). The full browser-redirect OAuth dance end-to-end is
inherently interactive and gets verified manually once, live, the same way the MCP handshake was
verified earlier in this project — not something a unit test can drive.

## Known Risk (accepted for v1, 2026-08-11)

**The `/oauth/approve` page is phishable, and this is a real gap, not a theoretical one.**
`/register` must stay open (Claude's client self-registers with no prior configuration — that's
the whole point of using DCR), so anyone can register a client pointing `redirect_uris` at their
own server. `/oauth/approve` currently renders whatever `client_id`/`redirect_uri` values are in
the request's query string/form data verbatim, without looking up the real client record or
validating the submitted `redirect_uri` against what that client actually registered. Concretely:

1. An attacker self-registers a client via `/register`, pointing `redirect_uri` at their own
   server, and sets their own `code_challenge` (so they hold the matching `code_verifier`).
2. They send the resource owner (you) a crafted link to `/oauth/approve?client_id=...` for that
   client. The page gives no signal distinguishing this from a legitimate approval prompt.
3. If you enter the real `KEEPER_APPROVAL_SECRET` believing it's a normal approval, a valid
   authorization code is minted and redirected straight to the attacker's server.
4. The attacker exchanges that code via the standard `/token` endpoint for a refresh token
   that's non-expiring and non-rotated (the access token itself expires in 1 hour, but the
   refresh token lets the attacker keep minting fresh ones indefinitely) — complete access to
   the keeper data.

**Decision:** accepted as-is for v1. Single-user personal tool, domain not publicly advertised,
low realistic exposure window. Mitigations were scoped but deferred; only one of them actually
closes the gap — the others help but don't:
- **Display hardening (helps a vigilant human, does NOT close the gap):** have the approve page
  look up the real client record (`get_client`) and display its actual registered
  `redirect_uri`/name instead of trusting query-string-supplied values. This does not stop the
  attack described above — an attacker's own legitimately-registered client passes this check
  trivially, since it IS their registered redirect_uri. It only gives a careful human a better
  chance of noticing an unfamiliar client name or destination domain before typing the secret.
- **Actual closing fix — client allowlisting:** maintain an allowlist of approved `client_id`s or
  redirect-URI hosts (e.g. only Claude's own known client identity/domains), and reject
  `/authorize`/`/oauth/approve` for anything not on it. This directly closes the gap, since it
  prevents an attacker's self-registered client from ever reaching the approve page at all,
  regardless of how convincing the phishing link looks.
- **Stronger still:** separate "prove it's you" (a `/oauth/login` page with zero request-specific
  content, sets a session cookie) from "approve this request" (a one-click consent screen showing
  real DB-sourced client info, no secret re-entry) — the standard pattern real OAuth providers use
  to prevent a shared secret and attacker-controlled content ever appearing on the same page
  together. Best combined with allowlisting above, not a substitute for it.

Revisit this section before this connector is ever exposed more broadly than "URL known only to
one person."

## Out of Scope

- Multi-user support, per-scope granular permissions (single trusted client, one implicit scope).
- Refresh-token rotation (noted above as a possible future hardening, not needed now).
- Admin UI for viewing/revoking issued tokens (direct SQL is enough at this scale).
- Rate-limiting `/register`/`/authorize` against abuse — low-traffic personal server, not a
  realistic near-term risk; worth a follow-up note if this domain ever becomes more widely known.
