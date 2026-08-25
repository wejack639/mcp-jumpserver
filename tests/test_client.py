from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from jumpserver_mcp_server.client import (
    JumpServerAmbiguousError,
    JumpServerAuthenticationError,
    JumpServerClient,
    JumpServerNotFoundError,
    JumpServerPermissionError,
)
from jumpserver_mcp_server.config import Settings

ASSET_ID = "11111111-1111-1111-1111-111111111111"
ACCOUNT_ID = "22222222-2222-2222-2222-222222222222"


def make_settings() -> Settings:
    return Settings(
        jumpserver_url="https://jumpserver.test/",
        jumpserver_username="codex-user",
        jumpserver_password="top-secret",
        jumpserver_verify_ssl=False,
        jumpserver_org_id="org-1",
    )


def make_client(handler: Callable[[httpx.Request], httpx.Response]) -> JumpServerClient:
    return JumpServerClient(make_settings(), transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_get_temporary_database_credential_creates_db_guide_token() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path.endswith("/authentication/auth/"):
            return httpx.Response(200, json={"token": "api-token"})
        if path.endswith("/perms/users/self/assets/"):
            assert request.url.params["search"] == "DB-正式mysql-A"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": ASSET_ID,
                            "name": "DB-正式mysql-A",
                            "address": "mysql-a.example.test",
                        }
                    ]
                },
            )
        if path.endswith(f"/perms/users/self/assets/{ASSET_ID}/"):
            return httpx.Response(
                200,
                json={
                    "id": ASSET_ID,
                    "name": "DB-正式mysql-A",
                    "address": "mysql-a.example.test",
                    "spec_info": {"db_name": "mysql"},
                    "permed_protocols": [{"name": "mysql", "port": 3306}],
                    "permed_accounts": [
                        {
                            "id": ACCOUNT_ID,
                            "alias": ACCOUNT_ID,
                            "name": "readonly",
                            "username": "db_reader",
                            "has_secret": True,
                            "secret_type": "password",
                            "actions": [{"value": "connect", "label": "Connect"}],
                        }
                    ],
                },
            )
        if path.endswith("/authentication/connection-token/"):
            assert request.method == "POST"
            assert json.loads(request.content) == {
                "asset": ASSET_ID,
                "account": ACCOUNT_ID,
                "protocol": "mysql",
                "input_username": "db_reader",
                "input_secret": "",
                "input_secret_type": "password",
                "connect_method": "db_guide",
                "connect_options": {},
            }
            return httpx.Response(
                201,
                json={
                    "id": "35098d70-064f-460c-84f5-bf9ac3b670dc",
                    "value": "temporary-password",
                    "date_expired": "2026-08-25T14:02:13+08:00",
                    "expire_time": 300,
                },
            )
        if path.endswith("/terminal/endpoints/smart/"):
            assert request.url.params["protocol"] == "mysql"
            assert request.url.params["asset_id"] == ASSET_ID
            return httpx.Response(
                200,
                json={"host": "jumpserver.example.test", "mysql_port": 33061},
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    client = make_client(handler)
    try:
        result = await client.get_temporary_database_credential(asset="DB-正式mysql-A")
    finally:
        await client.close()

    assert result["connection"] == {
        "host": "jumpserver.example.test",
        "port": 33061,
        "username": "35098d70-064f-460c-84f5-bf9ac3b670dc",
        "password": "temporary-password",
        "database": "mysql",
        "protocol": "mysql",
        "date_expired": "2026-08-25T14:02:13+08:00",
        "expire_time": 300,
    }
    assert result["account"]["username"] == "db_reader"
    assert sum(request.url.path.endswith("/authentication/auth/") for request in requests) == 1


@pytest.mark.asyncio
async def test_get_configured_credentials_returns_successes_and_errors(monkeypatch) -> None:
    settings = make_settings().model_copy(
        update={
            "jumpserver_database_assets": [
                "DB-正式mysql-B",
                "DB-正式mysql-A",
            ]
        }
    )
    transport = httpx.MockTransport(lambda _: httpx.Response(500))
    client = JumpServerClient(settings, transport=transport)
    calls: list[str] = []

    async def fake_get_temporary_database_credential(
        *,
        asset: str,
        account: str | None = None,
        protocol: str | None = None,
    ) -> dict[str, object]:
        calls.append(asset)
        if asset == "DB-正式mysql-A":
            raise JumpServerNotFoundError("asset permission missing")
        return {
            "asset": {"name": asset},
            "connection": {"username": "temporary-user", "password": "temporary-password"},
        }

    monkeypatch.setattr(
        client,
        "get_temporary_database_credential",
        fake_get_temporary_database_credential,
    )
    try:
        result = await client.get_configured_temporary_database_credentials()
    finally:
        await client.close()

    assert calls == ["DB-正式mysql-B", "DB-正式mysql-A"]
    assert result["configured_assets"] == calls
    assert [item["asset"]["name"] for item in result["credentials"]] == ["DB-正式mysql-B"]
    assert result["errors"] == [{"asset": "DB-正式mysql-A", "error": "asset permission missing"}]


@pytest.mark.asyncio
async def test_reauthenticates_once_after_401() -> None:
    login_count = 0
    database_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal login_count, database_count
        if request.url.path.endswith("/authentication/auth/"):
            login_count += 1
            return httpx.Response(200, json={"token": f"token-{login_count}"})
        if request.url.path.endswith("/assets/databases/"):
            database_count += 1
            if database_count == 1:
                assert request.headers["Authorization"] == "Bearer token-1"
                return httpx.Response(401, json={"detail": "expired"})
            assert request.headers["Authorization"] == "Bearer token-2"
            return httpx.Response(200, json={"results": []})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    client = make_client(handler)
    try:
        assert await client.list_database_assets() == []
    finally:
        await client.close()

    assert login_count == 2
    assert database_count == 2


@pytest.mark.asyncio
async def test_reports_mfa_or_additional_login_verification() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": "mfa_required"})

    client = make_client(handler)
    try:
        with pytest.raises(JumpServerAuthenticationError, match="mfa_required"):
            await client.test_login()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_login_error_redacts_configured_password() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"detail": "invalid password top-secret"})

    client = make_client(handler)
    try:
        with pytest.raises(JumpServerAuthenticationError) as error:
            await client.test_login()
    finally:
        await client.close()

    assert "top-secret" not in str(error.value)
    assert "<redacted>" in str(error.value)


@pytest.mark.asyncio
async def test_requires_explicit_account_when_multiple_accounts_exist() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/authentication/auth/"):
            return httpx.Response(200, json={"token": "api-token"})
        if path.endswith(f"/perms/users/self/assets/{ASSET_ID}/"):
            return httpx.Response(
                200,
                json={
                    "id": ASSET_ID,
                    "name": "DB-正式mysql-A",
                    "permed_protocols": [{"name": "mysql", "port": 3306}],
                    "permed_accounts": [
                        {
                            "id": ACCOUNT_ID,
                            "alias": ACCOUNT_ID,
                            "username": "reader",
                            "has_secret": True,
                        },
                        {
                            "id": "33333333-3333-3333-3333-333333333333",
                            "alias": "33333333-3333-3333-3333-333333333333",
                            "username": "writer",
                            "has_secret": True,
                        },
                    ],
                },
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    client = make_client(handler)
    try:
        with pytest.raises(JumpServerAmbiguousError, match="Multiple permitted database accounts"):
            await client.get_temporary_database_credential(asset=ASSET_ID)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_reports_temporary_credential_permission_error_without_leaking_credentials() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/authentication/auth/"):
            return httpx.Response(200, json={"token": "api-token"})
        if path.endswith(f"/perms/users/self/assets/{ASSET_ID}/"):
            return httpx.Response(
                200,
                json={
                    "id": ASSET_ID,
                    "name": "DB-正式mysql-A",
                    "permed_protocols": [{"name": "mysql", "port": 3306}],
                    "permed_accounts": [
                        {
                            "id": ACCOUNT_ID,
                            "alias": ACCOUNT_ID,
                            "username": "reader",
                            "has_secret": True,
                            "secret_type": "password",
                        }
                    ],
                },
            )
        if path.endswith("/terminal/endpoints/smart/"):
            return httpx.Response(
                200, json={"host": "jumpserver.example.test", "mysql_port": 33061}
            )
        if path.endswith("/authentication/connection-token/"):
            return httpx.Response(
                403,
                json={"code": "permission_denied", "detail": "denied top-secret api-token"},
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    client = make_client(handler)
    try:
        with pytest.raises(JumpServerPermissionError) as error:
            await client.get_temporary_database_credential(asset=ASSET_ID)
    finally:
        await client.close()

    message = str(error.value)
    assert "permission denied" in message
    assert "top-secret" not in message
    assert "api-token" not in message
    assert "<redacted>" in message
