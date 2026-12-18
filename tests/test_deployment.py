from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.support import parse_env_file

ROOT = Path(__file__).resolve().parents[1]

REQUIRED_ENV = {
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
}

CPU_IMAGE = "ghcr.io/anryru/bookify-lyrics-syncer:1.0"
GPU_IMAGE = "ghcr.io/anryru/bookify-lyrics-syncer:1.0-gpu"

REQUIRED_FILES = [
    ".github/workflows/docker-publish.yml",
    "Dockerfile",
    "docker-compose.yml",
    "docker-compose.gpu.yml",
    ".dockerignore",
    ".env.example",
    ".gitignore",
    "README.md",
    "requirements.txt",
    "requirements-gpu.txt",
]


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_required_project_files_exist():
    missing = [name for name in REQUIRED_FILES if not (ROOT / name).is_file()]
    assert not missing, f"missing project files: {missing}"


def test_env_example_contains_all_contract_variables_and_no_secrets():
    values = parse_env_file(_text(".env.example"))

    assert set(values) >= REQUIRED_ENV
    assert values["ABS_API_KEY"] == ""
    assert values["BOOKIFY_SYNCER_API_KEY"] == ""
    assert values["WHISPER_LANGUAGE"] == ""
    assert values["ABS_URL"]
    assert "host.docker.internal" in values["ABS_URL"]


def test_dockerignore_and_gitignore_exclude_runtime_and_secrets():
    dockerignore = _text(".dockerignore").lower()
    gitignore = _text(".gitignore").lower()

    for needle in (".env", "data", ".git", "__pycache__", ".pytest_cache", ".venv"):
        assert needle in dockerignore, f".dockerignore must exclude {needle}"
    for needle in (".env", "data", ".git", "__pycache__", ".pytest_cache", ".venv"):
        assert needle in gitignore, f".gitignore must exclude {needle}"


def test_requirements_are_pinned():
    names: set[str] = set()
    for raw_line in _text("requirements.txt").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        assert "==" in line, f"dependency is not pinned: {raw_line!r}"
        name = re.split(r"[<>=!~\s\[]", line, maxsplit=1)[0]
        names.add(name.lower().replace("_", "-"))

    assert {"fastapi", "uvicorn", "pydantic", "pydantic-settings", "httpx"} <= names
    assert "faster-whisper" in names
    assert "lxml" in names or "beautifulsoup4" in names


def test_dockerfile_has_expected_runtime_and_security_properties():
    dockerfile = _text("Dockerfile")
    lower = dockerfile.lower()

    assert "from python:3.11-slim" in lower
    assert "ffmpeg" in lower
    assert "libgomp1" in lower
    assert "uvicorn" in lower
    assert "/health" in lower
    assert "healthcheck" in lower
    assert "8787" in lower
    assert "arg install_cuda=0" in lower
    assert "requirements-gpu.txt" in lower
    assert "ld_library_path" in lower

    user_lines = [
        line.strip()
        for line in dockerfile.splitlines()
        if line.strip().upper().startswith("USER ")
    ]
    assert user_lines, "Dockerfile must switch to a non-root user"
    assert user_lines[-1].split()[1].lower() not in {"root", "0"}

    assert not re.search(r"--workers\s+[2-9]\d*", lower)
    assert "--reload" not in lower


def test_compose_binds_loopback_and_uses_data_volume():
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load(_text("docker-compose.yml"))
    assert isinstance(compose, dict)
    services = compose.get("services") or {}
    assert services
    service = services.get("lyrics-syncer")
    assert service is not None, "compose must define the lyrics-syncer service"
    assert service.get("image") == CPU_IMAGE
    assert "build" not in service

    env_file = service.get("env_file")
    if isinstance(env_file, str):
        env_files = [env_file]
    else:
        env_files = [
            item if isinstance(item, str) else item.get("path")
            for item in (env_file or [])
        ]
    assert ".env" in env_files

    volumes = service.get("volumes") or []
    assert any(":/data" in str(volume) for volume in volumes)

    ports = [str(port) for port in service.get("ports") or []]
    assert ports
    assert any("127.0.0.1:8787:8787" in port for port in ports)
    assert all(port.startswith("127.0.0.1:") for port in ports)
    assert "gpus" not in service


def test_gpu_dependencies_and_compose_override_are_pinned_and_optional():
    names: set[str] = set()
    for raw_line in _text("requirements-gpu.txt").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        assert "==" in line, f"GPU dependency is not pinned: {raw_line!r}"
        name = re.split(r"[<>=!~\s\[]", line, maxsplit=1)[0]
        names.add(name.lower().replace("_", "-"))

    assert {
        "nvidia-cublas-cu12",
        "nvidia-cudnn-cu12",
        "nvidia-cuda-nvrtc-cu12",
    } <= names

    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load(_text("docker-compose.gpu.yml"))
    service = compose["services"]["lyrics-syncer"]
    assert service["gpus"] == "all"
    assert service["environment"]["WHISPER_DEVICE"] == "auto"
    assert service["environment"]["WHISPER_COMPUTE_TYPE"] == "float16"
    assert service["image"] == GPU_IMAGE
    assert "build" not in service


def test_publish_workflow_builds_cpu_and_gpu_images():
    workflow = _text(".github/workflows/docker-publish.yml")

    assert "ghcr.io" in workflow
    assert "packages: write" in workflow
    assert "docker/build-push-action" in workflow
    assert "INSTALL_CUDA=${{ matrix.cuda }}" in workflow
    assert "-gpu" in workflow
    assert "github.ref_name" in workflow


def test_readme_is_a_user_setup_guide_not_a_tester_checklist():
    readme = _text("README.md").lower()

    for needle in (
        "docker compose up -d",
        "docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d",
        "docker compose pull",
        "ghcr.io/anryru/bookify-lyrics-syncer:1.0",
        "ghcr.io/anryru/bookify-lyrics-syncer:1.0-gpu",
        "raw.githubusercontent.com/anryru/bookify-lyrics-syncer/main/docker-compose.yml",
        "raw.githubusercontent.com/anryru/bookify-lyrics-syncer/main/.env.example",
        "abs_url",
        "abs_api_key",
        "bookify_syncer_api_key",
        "host.docker.internal",
        "health",
        "whisper_model",
        "data",
        "gpu",
        "docker logs",
        "asr_chunk_seconds",
        "bookify",
    ):
        assert needle in readme, f"README must document {needle!r}"

    assert "офлайн" in readme or "offline" in readme
    assert "ограничен" in readme or "limitation" in readme
    assert "том" in readme or "volume" in readme
    assert "pytest" not in readme
    assert "post /v1/jobs" not in readme
    assert "sk-" not in readme
    assert "git clone" not in readme
