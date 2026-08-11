import uuid

import pytest

from db import get_connection
from mcp.shared.auth import OAuthClientInformationFull
from mcp.server.auth.provider import AuthorizationParams
from oauth.provider import KeeperOAuthProvider
from psycopg.types.json import Json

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
async def test_mint_authorization_code_stores_and_reloads_explicit_flag(provider, cleanup_client):
    client_id = f"test-{uuid.uuid4().hex[:8]}"
    cleanup_client.append(client_id)
    client_info = _fake_client(client_id)
    await provider.register_client(client_info)

    code = await provider.mint_authorization_code(
        client_id=client_id,
        code_challenge="fake-challenge",
        redirect_uri="https://claude.example.test/callback",
        scopes=["keeper"],
        redirect_uri_provided_explicitly=False,
    )

    loaded_code = await provider.load_authorization_code(client_info, code)
    assert loaded_code is not None
    assert loaded_code.redirect_uri_provided_explicitly is False


@pytest.mark.anyio
async def test_mint_authorization_code_defaults_explicit_flag_true(provider, cleanup_client):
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

    loaded_code = await provider.load_authorization_code(client_info, code)
    assert loaded_code.redirect_uri_provided_explicitly is True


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
            ("already-expired-token", client_id, Json(["keeper"])),
        )

    result = await provider.load_access_token("already-expired-token")
    assert result is None
