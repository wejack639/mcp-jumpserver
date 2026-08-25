from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from .config import Settings

DATABASE_PROTOCOLS = frozenset(
    {"mysql", "mariadb", "postgresql", "redis", "sqlserver", "oracle", "mongodb"}
)


class JumpServerError(RuntimeError):
    """Base error exposed to MCP callers without tokens or passwords."""


class JumpServerAuthenticationError(JumpServerError):
    pass


class JumpServerPermissionError(JumpServerError):
    pass


class JumpServerNotFoundError(JumpServerError):
    pass


class JumpServerAmbiguousError(JumpServerError):
    pass


class JumpServerClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._token: str | None = None
        self._http = httpx.AsyncClient(
            base_url=f"{settings.jumpserver_url}/api/v1/",
            verify=settings.jumpserver_verify_ssl,
            timeout=settings.jumpserver_timeout_seconds,
            follow_redirects=True,
            transport=transport,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def authenticate(self, *, force: bool = False) -> None:
        if self._token and not force:
            return

        try:
            response = await self._http.post(
                "authentication/auth/",
                json={
                    "username": self.settings.jumpserver_username,
                    "password": self.settings.jumpserver_password.get_secret_value(),
                },
            )
        except httpx.HTTPError as exc:
            raise JumpServerAuthenticationError(
                f"Cannot reach JumpServer at {self.settings.jumpserver_url}: "
                f"{exc.__class__.__name__}"
            ) from exc

        data = self._json_object(response)
        if response.status_code >= 400:
            raise JumpServerAuthenticationError(
                f"JumpServer login failed (HTTP {response.status_code}): {self._safe_message(data)}"
            )

        token = data.get("token") or data.get("access")
        if not token and isinstance(data.get("data"), dict):
            nested = data["data"]
            token = nested.get("token") or nested.get("access")

        if not isinstance(token, str) or not token:
            code = data.get("code") or data.get("error") or "additional_verification_required"
            raise JumpServerAuthenticationError(
                "JumpServer did not issue a token. The account may require MFA, captcha, "
                f"or login approval (code: {code})."
            )
        self._token = token

    async def test_login(self) -> dict[str, Any]:
        await self.authenticate(force=True)
        return {
            "authenticated": True,
            "url": self.settings.jumpserver_url,
            "username": self.settings.jumpserver_username,
            "org_id": self.settings.jumpserver_org_id,
        }

    async def list_database_assets(
        self,
        *,
        search: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": self._normalize_limit(limit)}
        if search:
            params["search"] = search.strip()
        data = await self._request_json("GET", "assets/databases/", params=params)
        return [self._safe_asset(item) for item in self._items(data)]

    async def list_database_accounts(
        self,
        *,
        asset: str,
        search: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        resolved_asset = await self._resolve_database_asset(asset)
        params: dict[str, Any] = {
            "asset": resolved_asset["id"],
            "limit": self._normalize_limit(limit),
        }
        if search:
            params["search"] = search.strip()
        data = await self._request_json("GET", "accounts/accounts/", params=params)
        accounts = [self._safe_account(item) for item in self._items(data)]
        return {"asset": self._safe_asset(resolved_asset), "accounts": accounts}

    async def get_temporary_database_credential(
        self,
        *,
        asset: str,
        account: str | None = None,
        protocol: str | None = None,
    ) -> dict[str, Any]:
        """Create the same temporary database connection token shown by Luna's DB guide."""
        resolved_asset = await self._resolve_permitted_database_asset(asset)
        resolved_account = self._resolve_permitted_database_account(resolved_asset, account)
        resolved_protocol = self._resolve_permitted_database_protocol(resolved_asset, protocol)

        endpoint = await self._request_json(
            "GET",
            "terminal/endpoints/smart/",
            params={"protocol": resolved_protocol, "asset_id": resolved_asset["id"]},
        )
        if not isinstance(endpoint, dict):
            raise JumpServerError("JumpServer returned an invalid smart-endpoint response.")

        host = endpoint.get("host") or urlsplit(self.settings.jumpserver_url).hostname
        port = endpoint.get("magnus_port") or endpoint.get(f"{resolved_protocol}_port")
        if not host or not port:
            raise JumpServerNotFoundError(
                "JumpServer did not return a usable database proxy host and Magnus port."
            )

        token_data = await self._request_json(
            "POST",
            "authentication/connection-token/",
            json_body={
                "asset": resolved_asset["id"],
                "account": resolved_account.get("alias") or resolved_account["id"],
                "protocol": resolved_protocol,
                "input_username": resolved_account.get("username") or "",
                "input_secret": "",
                "input_secret_type": resolved_account.get("secret_type") or "password",
                "connect_method": "db_guide",
                "connect_options": {},
            },
        )
        if not isinstance(token_data, dict):
            raise JumpServerError("JumpServer returned an invalid connection-token response.")

        temporary_username = token_data.get("id")
        temporary_password = token_data.get("value")
        if not temporary_username or not temporary_password:
            code = token_data.get("code") or "missing_token_value"
            raise JumpServerError(
                f"JumpServer did not issue a usable database connection token (code: {code})."
            )

        spec_info = resolved_asset.get("spec_info")
        database = spec_info.get("db_name") if isinstance(spec_info, dict) else None
        return {
            "asset": self._safe_asset(resolved_asset),
            "account": self._safe_permitted_account(resolved_account),
            "connection": {
                "host": host,
                "port": port,
                "username": str(temporary_username),
                "password": str(temporary_password),
                "database": database,
                "protocol": resolved_protocol,
                "date_expired": token_data.get("date_expired"),
                "expire_time": token_data.get("expire_time"),
            },
        }

    async def get_configured_temporary_database_credentials(self) -> dict[str, Any]:
        assets = self.settings.jumpserver_database_assets
        if not assets:
            raise JumpServerNotFoundError(
                "No database assets are configured. Set JUMPSERVER_DATABASE_ASSETS to a JSON "
                "array in the MCP environment."
            )

        credentials: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for asset in assets:
            try:
                credentials.append(await self.get_temporary_database_credential(asset=asset))
            except JumpServerError as exc:
                errors.append({"asset": asset, "error": str(exc)})

        return {
            "configured_assets": list(assets),
            "credentials": credentials,
            "errors": errors,
        }

    async def _resolve_permitted_database_asset(self, selector: str) -> dict[str, Any]:
        normalized = selector.strip()
        if not normalized:
            raise JumpServerNotFoundError("Database asset selector cannot be empty.")

        if self._is_uuid(normalized):
            asset_id = normalized
        else:
            data = await self._request_json(
                "GET",
                "perms/users/self/assets/",
                params={"search": normalized, "limit": 100},
            )
            candidates = [
                item
                for item in self._items(data)
                if normalized in {str(item.get("name", "")), str(item.get("address", ""))}
            ]
            if not candidates:
                raise JumpServerNotFoundError(
                    f"No exact permitted database asset matched: {normalized}"
                )
            if len(candidates) > 1:
                choices = ", ".join(f"{item.get('name')} ({item.get('id')})" for item in candidates)
                raise JumpServerAmbiguousError(
                    f"Multiple permitted assets matched '{normalized}'. Use an asset ID: {choices}"
                )
            asset_id = str(candidates[0].get("id") or "")

        detail = await self._request_json("GET", f"perms/users/self/assets/{asset_id}/")
        if not isinstance(detail, dict):
            raise JumpServerNotFoundError(f"Permitted database asset not found: {normalized}")
        return detail

    def _resolve_permitted_database_account(
        self,
        asset: dict[str, Any],
        selector: str | None,
    ) -> dict[str, Any]:
        raw_accounts = asset.get("permed_accounts")
        if not isinstance(raw_accounts, list):
            raise JumpServerNotFoundError(
                f"JumpServer returned no permitted accounts for asset '{asset.get('name')}'."
            )
        accounts = [item for item in raw_accounts if isinstance(item, dict)]

        if selector:
            normalized = selector.strip()
            candidates = [
                item
                for item in accounts
                if normalized
                in {
                    str(item.get("id", "")),
                    str(item.get("alias", "")),
                    str(item.get("name", "")),
                    str(item.get("username", "")),
                }
            ]
        else:
            candidates = [
                item
                for item in accounts
                if item.get("has_secret", True)
                and not str(item.get("alias") or item.get("username") or "").startswith("@")
            ]

        if not candidates:
            suffix = f" matching '{selector}'" if selector else " with a stored secret"
            raise JumpServerNotFoundError(
                f"No permitted database account{suffix} exists on asset '{asset.get('name')}'."
            )
        if len(candidates) > 1:
            choices = ", ".join(
                f"{item.get('username') or item.get('name')} "
                f"({item.get('alias') or item.get('id')})"
                for item in candidates
            )
            raise JumpServerAmbiguousError(
                "Multiple permitted database accounts matched. Pass the account username or "
                f"account UUID explicitly: {choices}"
            )

        selected = candidates[0]
        if not selected.get("has_secret", True):
            raise JumpServerNotFoundError(
                "The selected database account has no stored secret, so JumpServer requires "
                "manual authentication input."
            )
        return selected

    @staticmethod
    def _resolve_permitted_database_protocol(
        asset: dict[str, Any],
        selector: str | None,
    ) -> str:
        raw_protocols = asset.get("permed_protocols")
        protocols = {
            str(item.get("name"))
            for item in raw_protocols or []
            if isinstance(item, dict) and item.get("name") in DATABASE_PROTOCOLS
        }
        if selector:
            normalized = selector.strip().lower()
            if normalized not in protocols:
                choices = ", ".join(sorted(protocols)) or "none"
                raise JumpServerNotFoundError(
                    f"Protocol '{normalized}' is not permitted for this asset; available: {choices}"
                )
            return normalized
        if not protocols:
            raise JumpServerNotFoundError("The selected asset has no permitted database protocol.")
        if len(protocols) > 1:
            raise JumpServerAmbiguousError(
                "Multiple database protocols are permitted. Pass protocol explicitly: "
                + ", ".join(sorted(protocols))
            )
        return next(iter(protocols))

    async def _resolve_database_asset(self, selector: str) -> dict[str, Any]:
        normalized = selector.strip()
        if not normalized:
            raise JumpServerNotFoundError("Database asset selector cannot be empty.")

        if self._is_uuid(normalized):
            data = await self._request_json("GET", f"assets/databases/{normalized}/")
            if not isinstance(data, dict):
                raise JumpServerNotFoundError(f"Database asset not found: {normalized}")
            return data

        data = await self._request_json(
            "GET", "assets/databases/", params={"search": normalized, "limit": 100}
        )
        candidates = [
            item
            for item in self._items(data)
            if normalized in {str(item.get("name", "")), str(item.get("address", ""))}
        ]
        if not candidates:
            raise JumpServerNotFoundError(f"No exact database asset matched: {normalized}")
        if len(candidates) > 1:
            choices = ", ".join(f"{item.get('name')} ({item.get('id')})" for item in candidates)
            raise JumpServerAmbiguousError(
                f"Multiple database assets matched '{normalized}'. Use an asset ID: {choices}"
            )
        return candidates[0]

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        await self.authenticate()
        response = await self._send(method, path, params=params, json_body=json_body)
        if response.status_code == 401:
            await self.authenticate(force=True)
            response = await self._send(method, path, params=params, json_body=json_body)

        data = self._json_value(response)
        if response.status_code >= 400:
            message = self._safe_message(data)
            if response.status_code == 404:
                raise JumpServerNotFoundError(f"JumpServer resource not found: {path}")
            if response.status_code == 403:
                raise JumpServerPermissionError(
                    f"JumpServer permission denied for {path}: {message}"
                )
            raise JumpServerError(
                f"JumpServer request failed for {path} (HTTP {response.status_code}): {message}"
            )
        return data

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._token}"}
        if self.settings.jumpserver_org_id:
            headers["X-JMS-ORG"] = self.settings.jumpserver_org_id
        try:
            return await self._http.request(
                method,
                path,
                params=params,
                json=json_body,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise JumpServerError(f"JumpServer request failed: {exc.__class__.__name__}") from exc

    @staticmethod
    def _json_value(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError as exc:
            raise JumpServerError(
                f"JumpServer returned non-JSON data (HTTP {response.status_code})."
            ) from exc

    @classmethod
    def _json_object(cls, response: httpx.Response) -> dict[str, Any]:
        data = cls._json_value(response)
        if not isinstance(data, dict):
            raise JumpServerAuthenticationError("JumpServer login returned an invalid response.")
        return data

    @staticmethod
    def _items(data: Any) -> list[dict[str, Any]]:
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict):
            for key in ("results", "data"):
                value = data.get(key)
                if isinstance(value, list):
                    return [item for item in value if isinstance(item, dict)]
        raise JumpServerError("JumpServer returned an invalid list response.")

    def _safe_message(self, data: Any) -> str:
        if not isinstance(data, dict):
            return "request rejected"
        values: list[str] = []
        for key in ("detail", "message", "msg", "error", "code"):
            value = data.get(key)
            if isinstance(value, (str, int, float, bool)):
                values.append(f"{key}={value}")
        message = "; ".join(values)[:500] or "request rejected"
        sensitive_values = (
            self.settings.jumpserver_password.get_secret_value(),
            self._token,
        )
        for sensitive in sensitive_values:
            if sensitive:
                message = message.replace(sensitive, "<redacted>")
        return message

    @staticmethod
    def _safe_asset(item: dict[str, Any]) -> dict[str, Any]:
        return {
            key: item.get(key)
            for key in ("id", "name", "address", "platform", "protocols", "org_id", "comment")
            if key in item
        }

    @staticmethod
    def _safe_account(item: dict[str, Any]) -> dict[str, Any]:
        return {
            key: item.get(key)
            for key in (
                "id",
                "name",
                "username",
                "secret_type",
                "is_active",
                "privileged",
                "source",
                "comment",
            )
            if key in item
        }

    @staticmethod
    def _safe_permitted_account(item: dict[str, Any]) -> dict[str, Any]:
        return {
            key: item.get(key)
            for key in (
                "id",
                "alias",
                "name",
                "username",
                "secret_type",
                "has_secret",
                "actions",
                "date_expired",
            )
            if key in item
        }

    @staticmethod
    def _normalize_limit(limit: int) -> int:
        if limit < 1 or limit > 200:
            raise ValueError("limit must be between 1 and 200")
        return limit

    @staticmethod
    def _is_uuid(value: str) -> bool:
        try:
            UUID(value)
            return True
        except ValueError:
            return False
