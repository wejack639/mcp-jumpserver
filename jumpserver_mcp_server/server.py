from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .client import JumpServerClient
from .config import Settings

READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)

TRANSIENT_CREATE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
)


def create_server(
    settings: Settings | None = None,
    *,
    client: JumpServerClient | None = None,
) -> FastMCP:
    active_settings = settings or Settings()
    jumpserver = client or JumpServerClient(active_settings)
    mcp = FastMCP(
        "mcp-jumpserver",
        instructions=(
            "Access database assets and temporary database proxy credentials from JumpServer. "
            "Never print, log, or repeat temporary credentials unless the user explicitly requests "
            "credential retrieval. "
            "Resolve assets and accounts first; require an explicit selector when multiple matches "
            "exist. When configured database assets exist, prefer the no-argument batch credential "
            "tool. Underlying account secrets are never exposed by this server. "
            "These tools never bypass JumpServer RBAC, ACL review, or MFA policies."
        ),
    )

    @mcp.tool(annotations=READ_ONLY)
    async def test_jumpserver_login() -> dict[str, Any]:
        """Verify URL and username/password authentication without returning the API token."""
        return await jumpserver.test_login()

    @mcp.tool(annotations=READ_ONLY)
    async def list_jumpserver_databases(
        search: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List JumpServer database assets. Optionally filter by name or address."""
        return await jumpserver.list_database_assets(search=search, limit=limit)

    @mcp.tool(annotations=READ_ONLY)
    async def list_jumpserver_database_accounts(
        asset: str,
        search: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """List non-secret accounts for an exact database asset name, address, or UUID."""
        return await jumpserver.list_database_accounts(
            asset=asset,
            search=search,
            limit=limit,
        )

    @mcp.tool(annotations=TRANSIENT_CREATE)
    async def get_jumpserver_temporary_database_credential(
        asset: str,
        account: str | None = None,
        protocol: str | None = None,
    ) -> dict[str, Any]:
        """Create temporary database proxy credentials like JumpServer's DB Guide page.

        The asset must be an exact name, address, or UUID. If multiple stored-secret accounts or
        database protocols are permitted, pass the account username/UUID and protocol explicitly.
        The returned connection.username and connection.password are short-lived plaintext
        credentials for the JumpServer database proxy, not the underlying database account secret.
        """
        return await jumpserver.get_temporary_database_credential(
            asset=asset,
            account=account,
            protocol=protocol,
        )

    @mcp.tool(annotations=TRANSIENT_CREATE)
    async def get_jumpserver_configured_database_credentials() -> dict[str, Any]:
        """Create temporary proxy credentials for every configured database asset.

        Asset names come from the JUMPSERVER_DATABASE_ASSETS JSON array. Callers must check that
        errors is empty before consuming credentials. Each successful item contains short-lived
        plaintext connection.username and connection.password values.
        """
        return await jumpserver.get_configured_temporary_database_credentials()

    return mcp
