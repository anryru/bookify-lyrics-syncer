from __future__ import annotations

from contextlib import contextmanager

from fastapi.testclient import TestClient

from app.main import create_app
from tests.support import api_headers, wait_until


@contextmanager
def open_client(settings, runner, *, raise_server_exceptions: bool = True):
    app = create_app(settings, runner=runner)
    with TestClient(app, raise_server_exceptions=raise_server_exceptions) as client:
        yield client, app


def post_job(client, payload, *, headers=None):
    return client.post("/v1/jobs", json=payload, headers=headers or api_headers())


def get_job(client, job_id, *, headers=None):
    return client.get(f"/v1/jobs/{job_id}", headers=headers or api_headers())


def get_result(client, job_id, *, headers=None):
    return client.get(
        f"/v1/jobs/{job_id}/result", headers=headers or api_headers()
    )


def delete_job(client, job_id, *, headers=None):
    return client.delete(f"/v1/jobs/{job_id}", headers=headers or api_headers())


def wait_job(
    client,
    job_id: str,
    statuses: set[str],
    *,
    timeout: float = 5.0,
    headers=None,
):
    last: dict | None = None

    def _ready():
        nonlocal last
        response = get_job(client, job_id, headers=headers)
        assert response.status_code == 200, response.text
        last = response.json()
        return last if last["status"] in statuses else None

    try:
        return wait_until(_ready, timeout=timeout)
    except AssertionError as exc:
        raise AssertionError(
            f"job {job_id} did not reach {sorted(statuses)}; last response: {last}"
        ) from exc


def wait_started(runner, *, timeout: float = 5.0) -> None:
    if not runner.started.wait(timeout):
        raise AssertionError("blocking runner did not start before timeout")


__all__ = [
    "open_client",
    "post_job",
    "get_job",
    "get_result",
    "delete_job",
    "wait_job",
    "wait_started",
]
