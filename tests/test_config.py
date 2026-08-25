import pytest
from pydantic import ValidationError

from jumpserver_mcp_server.config import Settings


def test_settings_normalize_url_username_and_empty_org() -> None:
    settings = Settings(
        jumpserver_url=" https://jumpserver.test/// ",
        jumpserver_username=" codex-user ",
        jumpserver_password="secret",
        jumpserver_org_id=" ",
    )

    assert settings.jumpserver_url == "https://jumpserver.test"
    assert settings.jumpserver_username == "codex-user"
    assert settings.jumpserver_password.get_secret_value() == "secret"
    assert settings.jumpserver_org_id is None
    assert "secret" not in repr(settings)


@pytest.mark.parametrize("url", ["jumpserver.test", "http://jumpserver.test", "https://"])
def test_settings_require_valid_https_url(url: str) -> None:
    with pytest.raises(ValidationError, match="valid HTTPS URL"):
        Settings(
            jumpserver_url=url,
            jumpserver_username="codex-user",
            jumpserver_password="secret",
        )


def test_settings_parse_database_assets_json_from_environment(monkeypatch) -> None:
    monkeypatch.setenv(
        "JUMPSERVER_DATABASE_ASSETS",
        '[" DB-正式mysql-B ", "DB-正式mysql-A", "DB-正式mysql-B"]',
    )

    settings = Settings(
        jumpserver_url="https://jumpserver.test",
        jumpserver_username="codex-user",
        jumpserver_password="secret",
    )

    assert settings.jumpserver_database_assets == [
        "DB-正式mysql-B",
        "DB-正式mysql-A",
    ]
