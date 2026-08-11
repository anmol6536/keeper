import secrets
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
                "explicit": "1" if params.redirect_uri_provided_explicitly else "0",
            }
        )
        return f"{self._public_url}/oauth/approve?{query}"

    async def mint_authorization_code(
        self,
        client_id: str,
        code_challenge: str,
        redirect_uri: str,
        scopes: list[str],
        redirect_uri_provided_explicitly: bool = True,
    ) -> str:
        code = secrets.token_urlsafe(32)
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO oauth_authorization_codes
                    (code, client_id, code_challenge, redirect_uri, scopes, expires_at,
                     redirect_uri_provided_explicitly)
                VALUES (%s, %s, %s, %s, %s, now() + %s * interval '1 second', %s)
                """,
                (
                    code,
                    client_id,
                    code_challenge,
                    redirect_uri,
                    Json(scopes),
                    _CODE_TTL_SECONDS,
                    redirect_uri_provided_explicitly,
                ),
            )
        return code

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        with get_connection() as conn:
            cur = conn.execute(
                """
                SELECT code, client_id, code_challenge, redirect_uri, scopes,
                       extract(epoch from expires_at), redirect_uri_provided_explicitly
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
            redirect_uri_provided_explicitly=row[6],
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
                VALUES (%s, %s, %s, now() + %s * interval '1 second')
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
                VALUES (%s, %s, %s, now() + %s * interval '1 second')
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
