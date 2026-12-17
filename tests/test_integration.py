from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator, FormatChecker

pytestmark = pytest.mark.integration

SCHEMA = json.loads(
    (
        Path(__file__).parent / "fixtures" / "booklyrics-1.0.schema.json"
    ).read_text(encoding="utf-8")
)


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        pytest.skip(
            f"integration test requires {name}; provide a running syncer and a real AUDIOBOOKSHELF book"
        )
    return value


def _validate_invariants(result: dict) -> None:
    assert result["chapters"], "result must contain at least one chapter"
    total_words = 0
    previous_chapter_end = 0.0
    for chapter in result["chapters"]:
        assert chapter["chapterTitle"].strip()
        assert chapter["start"] <= chapter["end"]
        assert chapter["start"] >= previous_chapter_end
        previous_chapter_end = chapter["end"]
        previous_s = chapter["start"]
        for word in chapter["words"]:
            total_words += 1
            assert word["w"] and not any(ch.isspace() for ch in word["w"])
            assert word["s"] <= word["e"]
            assert chapter["start"] <= word["s"] <= word["e"] <= chapter["end"]
            assert word["s"] >= previous_s
            previous_s = word["s"]
    assert total_words > 0


def test_real_abs_book_end_to_end():
    base_url = os.environ.get("SYNCER_URL", "http://127.0.0.1:8787").rstrip("/")
    api_key = _required_env("BOOKIFY_SYNCER_API_KEY")
    library_item_id = _required_env("TEST_LIBRARY_ITEM_ID")
    headers = {"Authorization": f"Bearer {api_key}"}
    timeout = float(os.environ.get("TEST_SYNCER_TIMEOUT", "3600"))
    poll_interval = float(os.environ.get("TEST_SYNCER_POLL_INTERVAL", "2"))

    payload = {
        "libraryItemId": library_item_id,
        "force": os.environ.get("TEST_SYNCER_FORCE", "").lower()
        in {"1", "true", "yes"},
    }
    if os.environ.get("TEST_SYNCER_LANGUAGE"):
        payload["language"] = os.environ["TEST_SYNCER_LANGUAGE"]

    with httpx.Client(timeout=30.0) as client:
        health = client.get(f"{base_url}/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        created = client.post(f"{base_url}/v1/jobs", json=payload, headers=headers)
        assert created.status_code == 202, created.text
        job = created.json()
        job_id = job["jobId"]

        deadline = time.monotonic() + timeout
        while True:
            status_response = client.get(
                f"{base_url}/v1/jobs/{job_id}", headers=headers
            )
            assert status_response.status_code == 200, status_response.text
            job = status_response.json()
            if job["status"] in {"done", "failed", "cancelled"}:
                break
            if time.monotonic() > deadline:
                pytest.fail(
                    f"job {job_id} did not finish within {timeout}s; last status: {job}"
                )
            time.sleep(poll_interval)

        if job["status"] != "done":
            pytest.fail(f"job {job_id} ended as {job['status']}: {job.get('error')}")

        response = client.get(
            f"{base_url}/v1/jobs/{job_id}/result", headers=headers
        )
        assert response.status_code == 200
        assert response.headers["content-type"].lower() == (
            "application/json; charset=utf-8"
        )
        assert api_key not in response.text

    result = response.json()
    Draft202012Validator(SCHEMA, format_checker=FormatChecker()).validate(result)
    assert result["libraryItemId"] == library_item_id
    assert result["language"]
    _validate_invariants(result)
