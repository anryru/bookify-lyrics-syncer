from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from tests.api_helpers import (
    delete_job,
    get_job,
    get_result,
    open_client,
    post_job,
    wait_job,
    wait_started,
)
from tests.support import BlockingRunner, RecordingRunner, api_headers

SCHEMA = json.loads(
    (
        Path(__file__).parent / "fixtures" / "booklyrics-1.0.schema.json"
    ).read_text(encoding="utf-8")
)


def _assert_envelope(response, status: int) -> dict:
    assert response.status_code == status, response.text
    payload = response.json()
    assert set(payload) == {"error"}
    error = payload["error"]
    assert isinstance(error.get("code"), str) and error["code"]
    assert isinstance(error.get("message"), str) and error["message"]
    return error


def _assert_error(response, status: int, code: str) -> dict:
    error = _assert_envelope(response, status)
    assert error["code"] == code
    return error


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None
    return parsed


def test_health_is_public_and_does_not_require_model_or_abs(make_settings, make_result):
    settings = make_settings(
        abs_url="http://127.0.0.1:9",
        whisper_model="this-model-is-not-installed",
    )
    with open_client(settings, RecordingRunner(make_result())) as (client, _app):
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "version": "0.1.0"}

        # A bogus Authorization header must not affect the public health route.
        response = client.get("/health", headers={"Authorization": "Basic nope"})
        assert response.status_code == 200


def test_health_with_production_wiring_does_not_load_model_or_contact_abs(
    make_settings,
):
    from fastapi.testclient import TestClient

    from app.main import create_app

    settings = make_settings(
        abs_url="http://127.0.0.1:9",
        whisper_model="this-model-is-not-installed",
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"


V1_REQUESTS = [
    ("GET", "/v1/jobs/unknown-job", None),
    ("POST", "/v1/jobs", {"libraryItemId": "li_auth"}),
    ("GET", "/v1/jobs/unknown-job/result", None),
    ("DELETE", "/v1/jobs/unknown-job", None),
    ("GET", "/v1/unknown", None),
]


@pytest.mark.parametrize("method,path,body", V1_REQUESTS)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer wrong-syncer-key"},
        {"Authorization": "Bearer"},
    ],
)
def test_all_v1_paths_require_valid_bearer(
    make_settings, make_result, method, path, body, headers
):
    with open_client(make_settings(), RecordingRunner(make_result())) as (
        client,
        _app,
    ):
        kwargs = {"headers": headers}
        if body is not None:
            kwargs["json"] = body
        response = client.request(method, path, **kwargs)
        error = _assert_error(response, 401, "UNAUTHORIZED")
        assert "wrong-syncer-key" not in response.text
        assert error["message"]


def test_auth_is_checked_before_body_validation(make_settings, make_result):
    with open_client(make_settings(), RecordingRunner(make_result())) as (
        client,
        _app,
    ):
        response = client.post(
            "/v1/jobs",
            content="{not-valid-json",
            headers={
                "Authorization": "Bearer wrong-key",
                "Content-Type": "application/json",
            },
        )
        _assert_error(response, 401, "UNAUTHORIZED")


def test_known_v1_route_with_valid_key_returns_not_found_error(
    make_settings, make_result
):
    with open_client(make_settings(), RecordingRunner(make_result())) as (
        client,
        _app,
    ):
        response = get_job(client, "unknown-job")
        _assert_error(response, 404, "JOB_NOT_FOUND")

        response = get_result(client, "unknown-job")
        _assert_error(response, 404, "JOB_NOT_FOUND")

        response = delete_job(client, "unknown-job")
        _assert_error(response, 404, "JOB_NOT_FOUND")


def test_unknown_routes_and_methods_use_error_envelope(make_settings, make_result):
    with open_client(make_settings(), RecordingRunner(make_result())) as (
        client,
        _app,
    ):
        response = client.get("/v1/does-not-exist", headers=api_headers())
        _assert_envelope(response, 404)

        response = client.put("/v1/jobs", headers=api_headers())
        _assert_envelope(response, 405)

        response = client.get("/not-a-route")
        _assert_envelope(response, 404)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"libraryItemId": ""},
        {"libraryItemId": "bad id"},
        {"libraryItemId": "bad/id"},
        {"libraryItemId": "a" * 129},
        {"libraryItemId": 123},
        {"libraryItemId": "li_valid", "extra": True},
        {"libraryItemId": "li_valid", "force": "true"},
        {"libraryItemId": "li_valid", "force": 1},
        {"libraryItemId": "li_valid", "language": "not a language"},
        {"libraryItemId": "li_valid", "language": 5},
        [],
        None,
    ],
)
def test_invalid_post_bodies_use_422_envelope(
    make_settings, make_result, payload
):
    runner = RecordingRunner(make_result())
    with open_client(make_settings(), runner) as (client, _app):
        response = post_job(client, payload)
        _assert_error(response, 422, "INVALID_REQUEST")
        assert runner.calls == []


def test_malformed_json_and_missing_body_use_422_envelope(
    make_settings, make_result
):
    runner = RecordingRunner(make_result())
    with open_client(make_settings(), runner) as (client, _app):
        response = client.post(
            "/v1/jobs",
            content="{not-valid-json",
            headers={
                **api_headers(),
                "Content-Type": "application/json",
            },
        )
        _assert_error(response, 422, "INVALID_REQUEST")

        response = client.post("/v1/jobs", headers=api_headers())
        _assert_error(response, 422, "INVALID_REQUEST")
        assert runner.calls == []


def test_accepts_boundary_identifier_and_bcp47_language(
    make_settings, make_result
):
    runner = RecordingRunner(make_result())
    with open_client(make_settings(), runner) as (client, _app):
        response = post_job(
            client,
            {
                "libraryItemId": "A" * 128,
                "force": True,
                "language": "ru-RU",
            },
        )
        assert response.status_code == 202, response.text
        body = response.json()
        assert body["libraryItemId"] == "A" * 128
        assert body["deduplicated"] is False
        assert body["status"] == "queued"
        uuid.UUID(body["jobId"])

        job = wait_job(client, body["jobId"], {"done"})
        assert job["status"] == "done"
        assert len(runner.calls) == 1
        assert runner.calls[0].force is True
        assert runner.calls[0].language == "ru-RU"
        assert runner.calls[0].library_item_id == "A" * 128


def test_get_job_contract_while_active(make_settings, make_result):
    runner = BlockingRunner(make_result())
    with open_client(make_settings(), runner) as (client, _app):
        response = post_job(client, {"libraryItemId": "li_active"})
        assert response.status_code == 202
        created = response.json()
        assert created["status"] == "queued"
        job_id = created["jobId"]
        wait_started(runner)

        try:
            response = get_job(client, job_id)
            assert response.status_code == 200
            job = response.json()
            assert job["jobId"] == job_id
            assert job["libraryItemId"] == "li_active"
            assert job["status"] == "transcribing"
            assert job["progress"] == pytest.approx(0.42)
            assert job["error"] is None
            _parse_timestamp(job["createdAt"])
            _parse_timestamp(job["updatedAt"])
        finally:
            runner.release.set()

        done = wait_job(client, job_id, {"done"})
        assert done["progress"] == pytest.approx(1.0)
        assert done["error"] is None


def test_result_is_not_available_before_done(make_settings, make_result):
    runner = BlockingRunner(make_result("li_later"))
    with open_client(make_settings(), runner) as (client, _app):
        response = post_job(client, {"libraryItemId": "li_later"})
        job_id = response.json()["jobId"]
        wait_started(runner)
        try:
            response = get_result(client, job_id)
            _assert_error(response, 409, "RESULT_NOT_READY")
        finally:
            runner.release.set()

        wait_job(client, job_id, {"done"})


def test_result_is_utf8_json_validates_and_uses_exact_content_type(
    make_settings, make_result
):
    runner = BlockingRunner(make_result("li_result"))
    with open_client(make_settings(), runner) as (client, _app):
        response = post_job(client, {"libraryItemId": "li_result"})
        job_id = response.json()["jobId"]
        wait_started(runner)
        runner.release.set()

        wait_job(client, job_id, {"done"})
        response = get_result(client, job_id)
        assert response.status_code == 200
        assert response.headers["content-type"].lower() == (
            "application/json; charset=utf-8"
        )
        assert "Привет" in response.text

        result = response.json()
        assert result["libraryItemId"] == "li_result"
        assert result["version"] == "1.0"
        Draft202012Validator(SCHEMA, format_checker=FormatChecker()).validate(result)


def test_post_deduplicates_active_job_even_with_force(make_settings, make_result):
    runner = BlockingRunner(make_result())
    with open_client(make_settings(), runner) as (client, _app):
        first = post_job(client, {"libraryItemId": "li_duplicate"})
        assert first.status_code == 202
        first_body = first.json()
        job_id = first_body["jobId"]
        wait_started(runner)

        try:
            second = post_job(
                client,
                {
                    "libraryItemId": "li_duplicate",
                    "force": True,
                    "language": "en",
                },
            )
            assert second.status_code == 202
            second_body = second.json()
            assert second_body["jobId"] == job_id
            assert second_body["deduplicated"] is True
            assert second_body["status"] in {
                "queued",
                "fetching",
                "parsing",
                "transcribing",
                "aligning",
            }
            assert len(runner.calls) == 1
        finally:
            runner.release.set()

        done = wait_job(client, job_id, {"done"})
        assert done["status"] == "done"


def test_cancel_active_job(make_settings, make_result):
    runner = BlockingRunner(make_result())
    with open_client(make_settings(), runner) as (client, _app):
        response = post_job(client, {"libraryItemId": "li_cancel"})
        job_id = response.json()["jobId"]
        wait_started(runner)

        try:
            response = delete_job(client, job_id)
            assert response.status_code == 204
            assert response.content == b""

            job = wait_job(client, job_id, {"cancelled"})
            assert job["error"]["code"] == "CANCELLED"
            _assert_error(get_result(client, job_id), 409, "RESULT_NOT_READY")
        finally:
            runner.release.set()


def test_cancel_queued_job(make_settings, make_result):
    runner = BlockingRunner(make_result())
    settings = make_settings(max_concurrent_jobs=1)
    with open_client(settings, runner) as (client, _app):
        first = post_job(client, {"libraryItemId": "li_running"}).json()
        wait_started(runner)
        second = post_job(client, {"libraryItemId": "li_queued"}).json()
        assert second["jobId"] != first["jobId"]

        try:
            response = delete_job(client, second["jobId"])
            assert response.status_code == 204
            queued_job = wait_job(client, second["jobId"], {"cancelled"})
            assert queued_job["error"]["code"] == "CANCELLED"
        finally:
            runner.release.set()

        wait_job(client, first["jobId"], {"done"})


def test_delete_completed_job_is_a_noop(make_settings, make_result):
    runner = RecordingRunner(make_result("li_done"))
    with open_client(make_settings(), runner) as (client, _app):
        job_id = post_job(client, {"libraryItemId": "li_done"}).json()["jobId"]
        wait_job(client, job_id, {"done"})

        response = delete_job(client, job_id)
        assert response.status_code == 204
        job = wait_job(client, job_id, {"done"})
        assert job["status"] == "done"
        assert get_result(client, job_id).status_code == 200


def test_failed_job_returns_error_and_no_result(make_settings, make_result):
    from app.errors import AppError

    def failing_runner(_handle):
        raise AppError(code="NO_EPUB", message="No EPUB file")

    with open_client(make_settings(), failing_runner) as (client, _app):
        job_id = post_job(client, {"libraryItemId": "li_no_epub"}).json()["jobId"]
        job = wait_job(client, job_id, {"failed"})
        assert job["error"] == {"code": "NO_EPUB", "message": "No EPUB file"}
        _assert_error(get_result(client, job_id), 409, "RESULT_NOT_READY")


def test_unexpected_worker_error_is_sanitized(make_settings, make_result):
    def failing_runner(_handle):
        raise RuntimeError("worker-secret-token")

    with open_client(make_settings(), failing_runner) as (client, _app):
        job_id = post_job(client, {"libraryItemId": "li_broken"}).json()["jobId"]
        job = wait_job(client, job_id, {"failed"})
        assert job["error"]["code"] == "INTERNAL_ERROR"
        assert "worker-secret-token" not in json.dumps(job, ensure_ascii=False)


def test_worker_failure_does_not_break_next_job(make_settings, make_result):
    from app.errors import AppError

    def selective_runner(handle):
        if handle.library_item_id == "li_bad":
            raise AppError(code="DOWNLOAD_FAILED", message="Download failed")
        return make_result()

    with open_client(make_settings(), selective_runner) as (client, _app):
        bad_id = post_job(client, {"libraryItemId": "li_bad"}).json()["jobId"]
        wait_job(client, bad_id, {"failed"})

        good = post_job(client, {"libraryItemId": "li_good"})
        assert good.status_code == 202
        job = wait_job(client, good.json()["jobId"], {"done"})
        assert job["status"] == "done"


def test_unhandled_endpoint_exception_returns_safe_500_envelope(
    make_settings, make_result, monkeypatch
):
    with open_client(
        make_settings(),
        RecordingRunner(make_result()),
        raise_server_exceptions=False,
    ) as (client, app):
        service = app.state.job_service

        def boom(*_args, **_kwargs):
            raise RuntimeError("boom-secret-value")

        monkeypatch.setattr(service, "create_job", boom)
        response = post_job(client, {"libraryItemId": "li_boom"})
        error = _assert_error(response, 500, "INTERNAL_ERROR")
        assert "boom-secret-value" not in response.text
        assert "Traceback" not in response.text
        assert error["message"]
