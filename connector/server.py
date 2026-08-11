import os
from datetime import datetime

from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp import FastMCP

import db
from oauth.provider import KeeperOAuthProvider
from oauth.routes import approve_get, approve_post
from tools.entries import fetch_impl, get_by_id_impl, search_impl, write_impl
from tools.queries import get_known_query_impl
from tools.types import (
    add_type_impl,
    get_all_schemas_impl,
    get_keys_impl,
    get_schema_impl,
    list_types_impl,
    update_schema_impl,
)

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


@mcp.tool()
def list_types() -> list[dict]:
    """List every registered type and its latest schema version."""
    with db.get_connection() as conn:
        return list_types_impl(conn)


@mcp.tool()
def add_type(type_name: str, description: str, initial_fields: dict) -> dict:
    """Register a brand-new type (creates schema v1)."""
    with db.get_connection() as conn:
        return add_type_impl(conn, type_name, description, initial_fields)


@mcp.tool()
def get_schema(type_name: str, version: str = "latest") -> dict:
    """Field definitions for a type/version."""
    with db.get_connection() as conn:
        return get_schema_impl(conn, type_name, version)


@mcp.tool()
def get_all_schemas(type_name: str) -> list[dict]:
    """Every schema version ever created for a type, for interpreting old entries."""
    with db.get_connection() as conn:
        return get_all_schemas_impl(conn, type_name)


@mcp.tool()
def update_schema(type_name: str, new_fields: dict) -> dict:
    """Additively add fields to a type's schema, bumping its version."""
    with db.get_connection() as conn:
        return update_schema_impl(conn, type_name, new_fields)


@mcp.tool()
def get_keys(type_name: str) -> list[str]:
    """Every field name ever used under a type, across all schema versions."""
    with db.get_connection() as conn:
        return get_keys_impl(conn, type_name)


@mcp.tool()
def write(
    type_name: str,
    payload: dict,
    summary: str,
    confidence: float,
    occurred_at: datetime,
    entry_id: str | None = None,
) -> dict:
    """Insert a new entry, or update an existing one in place if entry_id is given."""
    with db.get_connection() as conn:
        return write_impl(conn, type_name, payload, summary, confidence, occurred_at, entry_id)


@mcp.tool()
def fetch(types: list[str], date_from: datetime, date_to: datetime) -> list[dict]:
    """Raw entries for given types + date range."""
    with db.get_connection() as conn:
        return fetch_impl(conn, types, date_from, date_to)


@mcp.tool()
def search(
    types: list[str] | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    filters: dict | None = None,
    query_text: str | None = None,
) -> list[dict]:
    """Structured filter + optional semantic similarity search."""
    with db.get_connection() as conn:
        return search_impl(conn, types, date_from, date_to, filters, query_text)


@mcp.tool()
def get_by_id(entry_id: str) -> dict | None:
    """Fetch a specific entry by id."""
    with db.get_connection() as conn:
        return get_by_id_impl(conn, entry_id)


@mcp.tool()
def get_known_query(query_text: str) -> dict | None:
    """Check whether a similar query was already asked before, without running a search.

    Returns the matched query's text, how many times it's been asked, and when it
    was last used — or None if nothing close enough exists yet. search() already
    does this check internally and reuses the embedding automatically; this tool
    is for explicitly probing the cache first, e.g. to decide whether to just
    re-run a search with different filters against an already-known semantic intent.
    """
    with db.get_connection() as conn:
        return get_known_query_impl(conn, query_text)


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
