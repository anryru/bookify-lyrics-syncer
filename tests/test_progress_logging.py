from __future__ import annotations

import logging
import uuid

from app.errors import AppError
from app.jobs import JobService
from app.logging_config import (
    APP_LOGGER_NAME,
    configure_logging,
    get_logger,
)
from app.pipeline import Pipeline
from app.progress import (
    ProgressThrottle,
    format_bytes,
    format_duration,
    format_progress_bar,
)
from tests.fakes import FakeAbsClient, FakeTranscriber
from tests.support import (
    BlockingRunner,
    FakeJobHandle,
    make_epub_bytes,
    wait_until,
)


class ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _capture_logger():
    logger = logging.getLogger(f"test.progress.{uuid.uuid4().hex}")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = ListHandler()
    logger.addHandler(handler)
    return logger, handler.messages


def test_progress_bar_and_duration_formatting():
    assert format_progress_bar(0.0) == "[" + "." * 20 + "]"
    assert format_progress_bar(0.5, width=4) == "[##..]"
    assert format_progress_bar(1.0) == "[" + "#" * 20 + "]"
    assert format_progress_bar(2.0) == "[" + "#" * 20 + "]"
    assert format_progress_bar(-1.0) == "[" + "." * 20 + "]"
    assert format_duration(3725) == "1h02m05s"
    assert format_duration(65) == "1m05s"
    assert format_duration(5) == "5s"
    assert format_bytes(0) == "0 B"
    assert format_bytes(999) == "999 B"
    assert format_bytes(1000) == "1.0 KB"
    assert format_bytes(695_375_322) == "695.4 MB"


def test_progress_throttle_limits_log_frequency_and_accepts_force():
    now = [0.0]
    throttle = ProgressThrottle(
        interval_seconds=10.0,
        percent_step=5.0,
        clock=lambda: now[0],
    )

    assert throttle.allow(0.10)
    now[0] = 1.0
    assert not throttle.allow(0.11)
    now[0] = 10.0
    assert throttle.allow(0.12)
    now[0] = 11.0
    assert not throttle.allow(0.13)
    assert throttle.allow(0.18)
    assert throttle.allow(0.19, force=True)


def test_job_service_logs_lifecycle_progress_and_done(
    make_settings, make_result
):
    settings = make_settings()
    logger, messages = _capture_logger()
    result = make_result()

    def runner(handle):
        handle.set_status("fetching")
        handle.set_status("transcribing")
        handle.set_progress(0.5)
        return result

    service = JobService(settings, runner, logger=logger)
    service.start()
    try:
        job, deduplicated = service.create_job("li_test")
        assert not deduplicated
        wait_until(
            lambda: service.get_job(job.job_id).status == "done",
            message="job did not complete",
        )
    finally:
        service.stop()

    text = "\n".join(messages)
    assert f"job={job.job_id}" in text
    assert "item=li_test" in text
    assert "created force=False language=None" in text
    assert "started" in text
    assert "stage=fetching" in text
    assert "stage=transcribing" in text
    assert "done elapsed=" in text
    assert "words=2" in text


def test_job_service_logs_terminal_error(make_settings):
    settings = make_settings()
    logger, messages = _capture_logger()

    def runner(_handle):
        raise AppError(code="NO_EPUB", message="No EPUB")

    service = JobService(settings, runner, logger=logger)
    service.start()
    try:
        job, _ = service.create_job("li_test")
        wait_until(
            lambda: service.get_job(job.job_id).status == "failed",
            message="job did not fail",
        )
    finally:
        service.stop()

    text = "\n".join(messages)
    assert f"job={job.job_id}" in text
    assert "failed code=NO_EPUB" in text
    assert "message=No EPUB" in text


def test_job_service_logs_cancellation(make_settings, make_result):
    settings = make_settings()
    logger, messages = _capture_logger()
    runner = BlockingRunner(make_result())
    service = JobService(settings, runner, logger=logger)
    service.start()
    try:
        job, _ = service.create_job("li_test")
        wait_until(runner.started.is_set, message="runner did not start")
        service.cancel_job(job.job_id)
        wait_until(
            lambda: service.get_job(job.job_id).status == "cancelled",
            message="job did not cancel",
        )
    finally:
        service.stop()

    text = "\n".join(messages)
    assert f"job={job.job_id}" in text
    assert "cancel_requested" in text
    assert "cancelled elapsed=" in text


def test_pipeline_logs_periodic_progress_bar(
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
    abs_client = FakeAbsClient(book, epub_bytes)
    logger, messages = _capture_logger()
    pipeline = Pipeline(
        settings,
        abs_client,
        transcriber,
        logger=logger,
    )
    handle = FakeJobHandle(job_id="job-progress", library_item_id="li_test")

    pipeline.run(handle)

    text = "\n".join(messages)
    assert "job=job-progress" in text
    assert "item=li_test" in text
    assert "transcribing tracks=1" in text
    assert "preparing track=1/1" in text
    assert "downloading [" in text
    assert "downloaded track=1/1" in text
    assert "transcribing [" in text
    assert "track=1/1" in text
    assert "transcription_complete tracks=1 reused_tracks=0" in text


def test_configure_logging_writes_application_info_to_stdout(capsys):
    logger = logging.getLogger(APP_LOGGER_NAME)
    old_handlers = list(logger.handlers)
    old_level = logger.level
    old_propagate = logger.propagate
    try:
        for handler in old_handlers:
            logger.removeHandler(handler)
        configure_logging()
        get_logger("test").info("progress-log-probe")
        captured = capsys.readouterr()
        assert "progress-log-probe" in captured.out
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
        for handler in old_handlers:
            logger.addHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate
