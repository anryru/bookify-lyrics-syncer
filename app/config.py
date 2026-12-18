from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    abs_url: str
    abs_api_key: SecretStr
    bookify_syncer_api_key: SecretStr

    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_model_dir: Path = Path("/data/models")
    whisper_language: str | None = None

    data_dir: Path = Path("/data")
    port: int = Field(default=8787, ge=1, le=65535)
    max_concurrent_jobs: int = Field(default=1, ge=1)
    # Long single-file books are decoded in bounded windows; this is also the
    # checkpoint granularity for their ASR progress.
    asr_chunk_seconds: int = Field(default=900, ge=60, le=3600)

    # Internal safety limits. They are configurable for unusual libraries but
    # are deliberately not part of the public API contract.
    max_epub_bytes: int = Field(default=1024 * 1024 * 1024, ge=1)
    max_track_bytes: int = Field(default=4 * 1024 * 1024 * 1024, ge=1)
    http_timeout_seconds: float = Field(default=60.0, gt=0)

    @field_validator("abs_url", mode="before")
    @classmethod
    def _validate_abs_url(cls, value):
        if not isinstance(value, str):
            raise ValueError("ABS_URL must be a string")
        normalized = value.strip().rstrip("/")
        parsed = urlparse(normalized)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("ABS_URL must be an http(s) URL with a host")
        return normalized

    @field_validator("abs_api_key", "bookify_syncer_api_key", mode="before")
    @classmethod
    def _validate_secret(cls, value):
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if not isinstance(value, str) or not value.strip():
            raise ValueError("API keys must be non-empty strings")
        return SecretStr(value.strip())

    @field_validator("whisper_language", mode="before")
    @classmethod
    def _empty_language_is_auto(cls, value):
        if value is None:
            return None
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    @field_validator("whisper_device")
    @classmethod
    def _validate_device(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"auto", "cpu", "cuda"}:
            raise ValueError("WHISPER_DEVICE must be 'auto', 'cpu' or 'cuda'")
        return normalized

    @field_validator("whisper_compute_type")
    @classmethod
    def _validate_compute_type(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("WHISPER_COMPUTE_TYPE must not be empty")
        return normalized

    @field_validator("whisper_model")
    @classmethod
    def _validate_model(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("WHISPER_MODEL must not be empty")
        return normalized
