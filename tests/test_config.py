from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings
from tests.support import ABS_KEY, SYNCER_KEY

ENV_KEYS = (
    "ABS_URL",
    "ABS_API_KEY",
    "BOOKIFY_SYNCER_API_KEY",
    "WHISPER_MODEL",
    "WHISPER_DEVICE",
    "WHISPER_COMPUTE_TYPE",
    "WHISPER_MODEL_DIR",
    "WHISPER_LANGUAGE",
    "DATA_DIR",
    "PORT",
    "MAX_CONCURRENT_JOBS",
    "ASR_CHUNK_SECONDS",
)


def _clear(monkeypatch) -> None:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _required_env(monkeypatch) -> None:
    monkeypatch.setenv("ABS_URL", "http://abs.test")
    monkeypatch.setenv("ABS_API_KEY", ABS_KEY)
    monkeypatch.setenv("BOOKIFY_SYNCER_API_KEY", SYNCER_KEY)


def test_defaults_match_the_contract(monkeypatch) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)

    settings = Settings(_env_file=None)

    assert settings.abs_url == "http://abs.test"
    assert settings.whisper_model == "small"
    assert settings.whisper_device == "cpu"
    assert settings.whisper_compute_type == "int8"
    assert settings.whisper_model_dir == Path("/data/models")
    assert settings.whisper_language is None
    assert settings.data_dir == Path("/data")
    assert settings.port == 8787
    assert settings.max_concurrent_jobs == 1
    assert settings.asr_chunk_seconds == 900


def test_required_keys_missing_fail_fast(monkeypatch) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)
    monkeypatch.delenv("ABS_API_KEY")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    "variable",
    ["ABS_URL", "ABS_API_KEY", "BOOKIFY_SYNCER_API_KEY"],
)
def test_required_values_cannot_be_empty(monkeypatch, variable) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)
    monkeypatch.setenv(variable, "   ")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_values_are_loaded_from_environment(monkeypatch, tmp_path) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)
    data_dir = tmp_path / "state"
    model_dir = tmp_path / "models"
    monkeypatch.setenv("ABS_URL", "https://abs.example:8443/library/")
    monkeypatch.setenv("WHISPER_MODEL", "medium")
    monkeypatch.setenv("WHISPER_DEVICE", "cuda")
    monkeypatch.setenv("WHISPER_COMPUTE_TYPE", "float16")
    monkeypatch.setenv("WHISPER_MODEL_DIR", str(model_dir))
    monkeypatch.setenv("WHISPER_LANGUAGE", "ru-RU")
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("PORT", "9001")
    monkeypatch.setenv("MAX_CONCURRENT_JOBS", "2")
    monkeypatch.setenv("ASR_CHUNK_SECONDS", "1200")

    settings = Settings(_env_file=None)

    assert settings.abs_url == "https://abs.example:8443/library"
    assert settings.whisper_model == "medium"
    assert settings.whisper_device == "cuda"
    assert settings.whisper_compute_type == "float16"
    assert settings.whisper_model_dir == model_dir
    assert settings.whisper_language == "ru-RU"
    assert settings.data_dir == data_dir
    assert settings.port == 9001
    assert settings.asr_chunk_seconds == 1200
    assert settings.max_concurrent_jobs == 2


def test_asr_chunk_seconds_must_stay_in_safe_range(monkeypatch) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)
    monkeypatch.setenv("ASR_CHUNK_SECONDS", "10")

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_auto_whisper_device_is_accepted(monkeypatch) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)
    monkeypatch.setenv("WHISPER_DEVICE", "auto")

    assert Settings(_env_file=None).whisper_device == "auto"


def test_empty_whisper_language_means_autodetect(monkeypatch) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)
    monkeypatch.setenv("WHISPER_LANGUAGE", "   ")

    assert Settings(_env_file=None).whisper_language is None


@pytest.mark.parametrize("value", ["ftp://abs.test", "not-a-url", "localhost:13378"])
def test_abs_url_must_be_http_url(monkeypatch, value) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)
    monkeypatch.setenv("ABS_URL", value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_abs_url_trailing_slashes_are_removed(monkeypatch) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)
    monkeypatch.setenv("ABS_URL", "http://host.docker.internal:13378///")

    assert Settings(_env_file=None).abs_url == "http://host.docker.internal:13378"


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_max_concurrent_jobs_must_be_positive(monkeypatch, value) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)
    monkeypatch.setenv("MAX_CONCURRENT_JOBS", value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize("value", ["0", "65536", "abc"])
def test_port_must_be_valid(monkeypatch, value) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)
    monkeypatch.setenv("PORT", value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_secrets_do_not_appear_in_repr_or_serialized_dump(monkeypatch, tmp_path) -> None:
    _clear(monkeypatch)
    _required_env(monkeypatch)
    monkeypatch.setenv("WHISPER_MODEL_DIR", str(tmp_path / "models"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))

    settings = Settings(_env_file=None)

    rendered = repr(settings) + str(settings)
    assert ABS_KEY not in rendered
    assert SYNCER_KEY not in rendered

    dumped = str(settings.model_dump(mode="json"))
    assert ABS_KEY not in dumped
    assert SYNCER_KEY not in dumped
