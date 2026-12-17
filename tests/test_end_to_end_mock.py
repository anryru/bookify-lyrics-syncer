from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from app.cache import ResultCache
from app.pipeline import Pipeline
from tests.api_helpers import get_result, open_client, post_job, wait_job
from tests.fakes import FakeAbsClient, FakeTranscriber
from tests.support import make_epub_bytes

SCHEMA = json.loads(
    (
        Path(__file__).parent / "fixtures" / "booklyrics-1.0.schema.json"
    ).read_text(encoding="utf-8")
)


def _pipeline(settings, book, epub_bytes, transcriber):
    abs_client = FakeAbsClient(book, epub_bytes)
    cache = ResultCache(settings.data_dir, model=settings.whisper_model)
    pipeline = Pipeline(settings, abs_client, transcriber, cache=cache)
    return pipeline, abs_client


def test_api_job_with_real_pipeline_and_cache(
    make_settings, make_book
):
    settings = make_settings()
    book = make_book()
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>Привет мир</p>")], language="ru"
    )
    transcriber = FakeTranscriber(
        [[("привет", 0.2, 0.4), ("мир", 0.5, 0.8)]],
        detected_language="ru",
    )
    pipeline, abs_client = _pipeline(
        settings, book, epub_bytes, transcriber
    )

    with open_client(settings, pipeline.run) as (client, _app):
        first = post_job(client, {"libraryItemId": "li_test"})
        assert first.status_code == 202
        first_job_id = first.json()["jobId"]
        done = wait_job(client, first_job_id, {"done"})
        assert done["status"] == "done"

        response = get_result(client, first_job_id)
        assert response.status_code == 200
        result = response.json()
        Draft202012Validator(SCHEMA, format_checker=FormatChecker()).validate(
            result
        )
        assert [word["w"] for word in result["chapters"][0]["words"]] == [
            "Привет",
            "мир",
        ]

        assert abs_client.epub_calls == 1
        assert abs_client.track_calls == [0]
        assert len(transcriber.calls) == 1

        second = post_job(
            client,
            {"libraryItemId": "li_test", "force": False},
        )
        assert second.status_code == 202
        second_job_id = second.json()["jobId"]
        assert second_job_id != first_job_id
        second_done = wait_job(client, second_job_id, {"done"})
        assert second_done["status"] == "done"

        second_response = get_result(client, second_job_id)
        assert second_response.status_code == 200
        assert second_response.json()["libraryItemId"] == "li_test"

        # The metadata request is still needed to compute the fingerprint, but
        # downloads and transcription must be skipped.
        assert abs_client.epub_calls == 1
        assert abs_client.track_calls == [0]
        assert len(transcriber.calls) == 1


def test_api_job_surfaces_pipeline_failure_code(
    make_settings, make_book
):
    settings = make_settings()
    book = make_book()
    transcriber = FakeTranscriber([])
    pipeline, _abs_client = _pipeline(
        settings, book, b"not-an-epub", transcriber
    )

    with open_client(settings, pipeline.run) as (client, _app):
        response = post_job(client, {"libraryItemId": "li_test"})
        assert response.status_code == 202
        job_id = response.json()["jobId"]
        failed = wait_job(client, job_id, {"failed"})
        assert failed["error"]["code"] == "EPUB_PARSE_FAILED"
        assert get_result(client, job_id).status_code == 409
        assert not (settings.data_dir / "tmp" / job_id).exists()
