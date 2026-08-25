from __future__ import annotations

import os
import sys

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


async def test_stdio_server_initializes_and_lists_tools() -> None:
    env = os.environ.copy()
    env.update(
        {
            "JUMPSERVER_URL": "https://jumpserver.test",
            "JUMPSERVER_USERNAME": "codex-user",
            "JUMPSERVER_PASSWORD": "test-password",
        }
    )
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "jumpserver_mcp_server"],
        env=env,
    )

    async with stdio_client(parameters) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.list_tools()

    assert [tool.name for tool in result.tools] == [
        "test_jumpserver_login",
        "list_jumpserver_databases",
        "list_jumpserver_database_accounts",
        "get_jumpserver_temporary_database_credential",
        "get_jumpserver_configured_database_credentials",
    ]
