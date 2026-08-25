from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """JumpServer settings supplied to the MCP process through environment variables."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    jumpserver_url: str = Field(min_length=1)
    jumpserver_username: str = Field(min_length=1)
    jumpserver_password: SecretStr = Field(min_length=1)
    jumpserver_verify_ssl: bool = True
    jumpserver_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    jumpserver_org_id: str | None = None
    jumpserver_database_assets: list[str] = Field(default_factory=list)

    @field_validator("jumpserver_url")
    @classmethod
    def normalize_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        parsed = urlsplit(normalized)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ValueError("JUMPSERVER_URL must be a valid HTTPS URL")
        return normalized

    @field_validator("jumpserver_username")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        return value.strip()

    @field_validator("jumpserver_org_id", mode="before")
    @classmethod
    def normalize_org_id(cls, value: object) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip()
        return normalized or None

    @field_validator("jumpserver_database_assets")
    @classmethod
    def normalize_database_assets(cls, value: list[str]) -> list[str]:
        assets: list[str] = []
        for item in value:
            normalized = item.strip()
            if normalized and normalized not in assets:
                assets.append(normalized)
        return assets
