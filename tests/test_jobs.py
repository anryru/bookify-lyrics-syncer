from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from app.errors import AppError
from app.jobs import JobRecord, JobService, JobStore
from tests.support import BlockingRunner, RecordingRunner, wait_until


def _wait_job(service, statuses, job_id, timeout=5.0):
    def _ready():
        job = service.get_job(job_id)
        if job is not None and job.status in statuses:
            return job
        return None

    return wait_until(
        _ready, timeout=timeout, message=f"job {job_id} did not reach {statuses}"
    )


def test_job_store_round_trips_record_and_result(make_settings, make_result):
    store = JobStore(make_settings().data_dir)
    job = JobRecord(
        job_id="job-store-1",
        library_item_id="li_1",
        status="queued",
        progress=0.25,
        force=True,
        language="ru",
    )

    store.save_job(job)
    loaded = store.get_job("job-store-1")

    assert loaded is not None
    assert loaded.job_id == job.job_id
    assert loaded.library_item_id == "li_1"
    assert loaded.status == "queued"
    assert loaded.progress == pytest.approx(0.25)
    assert loaded.force is True
    assert loaded.language == "ru"
    assert isinstance(loaded.created_at, datetime)
    assert isinstance(loaded.updated_at, datetime)

    assert [item.job_id for item in store.list_jobs()] == ["job-store-1"]
    assert store.get_job("missing") is None

    result = make_result("li_1")
    store.write_result("job-store-1", result)
    raw = store.read_result("job-store-1")
    assert raw is not None
    assert json.loads(raw)["libraryItemId"] == "li_1"
    assert store.read_result("missing") is None


def test_job_store_survives_reopening(make_settings, make_result):
    settings = make_settings()
    job = JobRecord(job_id="job-persisted", library_item_id="li_persisted")
    JobStore(settings.data_dir).save_job(job)

    reopened = JobStore(settings.data_dir)
    assert reopened.get_job("job-persisted") is not None

    reopened.write_result("job-persisted", make_result("li_persisted"))
    assert json.loads(JobStore(settings.data_dir).read_result("job-persisted"))[
        "libraryItemId"
    ] == "li_persisted"


def test_service_runs_job_and_stores_result(make_settings, make_result):
    result = make_result("li_run")
    runner = RecordingRunner(result)
    service = JobService(make_settings(), runner)
    service.start()
    try:
        job, deduplicated = service.create_job("li_run")
        assert deduplicated is False
        assert job.job_id
        uuid.UUID(job.job_id)
        assert job.status == "queued"

        done = _wait_job(service, {"done"}, job.job_id)
        assert done.status == "done"
        assert done.error is None
        assert done.progress == pytest.approx(1.0)
        assert len(runner.calls) == 1

        raw = service.get_result(job.job_id)
        assert raw is not None
        assert json.loads(raw)["libraryItemId"] == "li_run"
    finally:
        service.stop()


def test_runner_receives_force_and_language(make_settings, make_result):
    result = make_result("li_meta")
    runner = RecordingRunner(result)
    service = JobService(make_settings(), runner)
    service.start()
    try:
        job, _ = service.create_job("li_meta", force=True, language="ru-RU")
        _wait_job(service, {"done"}, job.job_id)
        assert runner.calls[0].library_item_id == "li_meta"
        assert runner.calls[0].force is True
        assert runner.calls[0].language == "ru-RU"
        assert runner.calls[0].job_id == job.job_id
    finally:
        service.stop()


def test_create_job_deduplicates_active_jobs(make_settings, make_result):
    settings = make_settings()
    runner = RecordingRunner(make_result())
    service = JobService(settings, runner)

    first, first_dedup = service.create_job("li_same")
    second, second_dedup = service.create_job(
        "li_same", force=True, language="en"
    )
    other, other_dedup = service.create_job("li_other")

    assert first_dedup is False
    assert second_dedup is True
    assert second.job_id == first.job_id
    assert other.job_id != first.job_id
    assert other_dedup is False
    assert {job.job_id for job in JobStore(settings.data_dir).list_jobs()} == {
        first.job_id,
        other.job_id,
    }
    assert runner.calls == []


def test_concurrent_job_creation_is_thread_safe(make_settings, make_result):
    settings = make_settings()
    service = JobService(settings, RecordingRunner(make_result()))
    barrier = threading.Barrier(16)

    def create(_):
        barrier.wait()
        return service.create_job("li_race")

    with ThreadPoolExecutor(max_workers=16) as pool:
        outcomes = list(pool.map(create, range(16)))

    ids = {job.job_id for job, _ in outcomes}
    deduplicated = [flag for _, flag in outcomes]
    assert len(ids) == 1
    assert deduplicated.count(False) == 1
    assert deduplicated.count(True) == 15
    assert len(JobStore(settings.data_dir).list_jobs()) == 1


def test_queued_job_is_cancelled_before_worker_starts(make_settings, make_result):
    called = threading.Event()

    def runner(_handle):
        called.set()
        return make_result()

    service = JobService(make_settings(), runner)
    job, _ = service.create_job("li_queued_cancel")
    assert service.cancel_job(job.job_id) is True
    assert service.get_job(job.job_id).status == "cancelled"
    assert service.get_job(job.job_id).error.code == "CANCELLED"

    service.start()
    try:
        assert called.wait(0.2) is False
        assert service.get_job(job.job_id).status == "cancelled"
    finally:
        service.stop()


def test_running_job_cancel_is_cooperative(make_settings, make_result):
    runner = BlockingRunner(make_result())
    service = JobService(make_settings(), runner)
    service.start()
    try:
        job, _ = service.create_job("li_running_cancel")
        assert runner.started.wait(5)
        assert service.cancel_job(job.job_id) is True
        cancelled = _wait_job(service, {"cancelled"}, job.job_id)
        assert cancelled.error.code == "CANCELLED"
        assert service.get_result(job.job_id) is None
    finally:
        runner.release.set()
        service.stop()


def test_cancel_unknown_and_terminal_jobs(make_settings, make_result):
    runner = RecordingRunner(make_result())
    service = JobService(make_settings(), runner)
    service.start()
    try:
        job, _ = service.create_job("li_terminal")
        _wait_job(service, {"done"}, job.job_id)

        assert service.cancel_job("no-such-job") is None
        assert service.cancel_job(job.job_id) is True
        after = service.get_job(job.job_id)
        assert after.status == "done"
        assert after.error is None
        assert service.get_result(job.job_id) is not None
    finally:
        service.stop()


def test_app_error_marks_job_failed_with_code_and_message(
    make_settings, make_result
):
    def runner(_handle):
        raise AppError(code="NO_EPUB", message="No EPUB file")

    service = JobService(make_settings(), runner)
    service.start()
    try:
        job, _ = service.create_job("li_fail")
        failed = _wait_job(service, {"failed"}, job.job_id)
        assert failed.error is not None
        assert failed.error.code == "NO_EPUB"
        assert failed.error.message == "No EPUB file"
        assert service.get_result(job.job_id) is None

        other, _ = service.create_job("li_fail_again")
        assert other.job_id != job.job_id
    finally:
        service.stop()


def test_cancelled_app_error_becomes_cancelled_status(make_settings, make_result):
    def runner(_handle):
        raise AppError(code="CANCELLED", message="Cancelled by user")

    service = JobService(make_settings(), runner)
    service.start()
    try:
        job, _ = service.create_job("li_cancelled_error")
        cancelled = _wait_job(service, {"cancelled"}, job.job_id)
        assert cancelled.error.code == "CANCELLED"
    finally:
        service.stop()


def test_unexpected_worker_error_is_internal_and_sanitized(
    make_settings, make_result
):
    def runner(_handle):
        raise RuntimeError("a very secret payload")

    service = JobService(make_settings(), runner)
    service.start()
    try:
        job, _ = service.create_job("li_internal")
        failed = _wait_job(service, {"failed"}, job.job_id)
        assert failed.error.code == "INTERNAL_ERROR"
        assert "very secret payload" not in failed.error.message
        assert service.get_result(job.job_id) is None
    finally:
        service.stop()


def test_worker_stays_alive_after_failure(make_settings, make_result):
    def runner(handle):
        if handle.library_item_id == "li_bad":
            raise AppError(code="DOWNLOAD_FAILED", message="Download failed")
        return make_result(handle.library_item_id)

    service = JobService(make_settings(), runner)
    service.start()
    try:
        bad, _ = service.create_job("li_bad")
        _wait_job(service, {"failed"}, bad.job_id)
        good, _ = service.create_job("li_good")
        done = _wait_job(service, {"done"}, good.job_id)
        assert done.status == "done"
        assert good.job_id != bad.job_id
    finally:
        service.stop()


def test_queued_jobs_are_picked_up_after_restart(make_settings, make_result):
    settings = make_settings()
    store = JobStore(settings.data_dir)
    job = JobRecord(job_id="job-queued-restart", library_item_id="li_queued")
    store.save_job(job)
    runner = RecordingRunner(make_result("li_queued"))

    service = JobService(settings, runner, store=store)
    service.start()
    try:
        done = _wait_job(service, {"done"}, job.job_id)
        assert done.status == "done"
        assert [call.job_id for call in runner.calls] == [job.job_id]
    finally:
        service.stop()


@pytest.mark.parametrize(
    "status", ["fetching", "parsing", "transcribing", "aligning"]
)
def test_active_jobs_become_interrupted_on_restart(
    make_settings, make_result, status
):
    settings = make_settings()
    store = JobStore(settings.data_dir)
    job = JobRecord(
        job_id=f"job-{status}",
        library_item_id=f"li_{status}",
        status=status,
        progress=0.5,
    )
    store.save_job(job)
    runner = RecordingRunner(make_result())

    service = JobService(settings, runner, store=store)
    service.start()
    try:
        recovered = service.get_job(job.job_id)
        assert recovered.status == "failed"
        assert recovered.error.code == "INTERRUPTED"
        assert runner.calls == []
        assert JobStore(settings.data_dir).get_job(job.job_id).status == "failed"
    finally:
        service.stop()


def test_terminal_jobs_are_preserved_on_restart(make_settings, make_result):
    settings = make_settings()
    store = JobStore(settings.data_dir)
    done = JobRecord(job_id="job-done", library_item_id="li_done", status="done")
    failed = JobRecord(
        job_id="job-failed",
        library_item_id="li_failed",
        status="failed",
        error={"code": "NO_EPUB", "message": "No EPUB"},
    )
    cancelled = JobRecord(
        job_id="job-cancelled",
        library_item_id="li_cancelled",
        status="cancelled",
        error={"code": "CANCELLED", "message": "Cancelled"},
    )
    for record in (done, failed, cancelled):
        store.save_job(record)
    result = make_result("li_done")
    store.write_result("job-done", result)
    runner = RecordingRunner(make_result())

    service = JobService(settings, runner, store=store)
    service.start()
    try:
        assert service.get_job(done.job_id).status == "done"
        assert service.get_job(done.job_id).error is None
        assert service.get_job(failed.job_id).status == "failed"
        assert service.get_job(failed.job_id).error.code == "NO_EPUB"
        assert service.get_job(cancelled.job_id).status == "cancelled"
        assert service.get_job(cancelled.job_id).error.code == "CANCELLED"
        assert json.loads(service.get_result(done.job_id))["libraryItemId"] == "li_done"
        assert runner.calls == []
    finally:
        service.stop()


def test_result_survives_service_restart(make_settings, make_result):
    settings = make_settings()
    first_runner = RecordingRunner(make_result("li_keep"))
    first = JobService(settings, first_runner)
    first.start()
    try:
        job, _ = first.create_job("li_keep")
        _wait_job(first, {"done"}, job.job_id)
        job_id = job.job_id
    finally:
        first.stop()

    def must_not_run(_handle):
        raise AssertionError("completed job must not run after restart")

    second = JobService(settings, must_not_run)
    second.start()
    try:
        raw = second.get_result(job_id)
        assert raw is not None
        assert json.loads(raw)["libraryItemId"] == "li_keep"
        assert second.get_job(job_id).status == "done"
    finally:
        second.stop()


def test_max_concurrent_jobs_controls_parallel_workers(make_settings, make_result):
    settings = make_settings(max_concurrent_jobs=2)
    release = threading.Event()
    both_started = threading.Event()
    lock = threading.Lock()
    active = 0
    peak = 0

    def runner(handle):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            if active == 2:
                both_started.set()
        release.wait(5)
        with lock:
            active -= 1
        return make_result(handle.library_item_id)

    service = JobService(settings, runner)
    first, _ = service.create_job("li_parallel_1")
    second, _ = service.create_job("li_parallel_2")
    service.start()
    try:
        assert both_started.wait(5), "two jobs should start simultaneously"
        assert peak == 2
        release.set()
        _wait_job(service, {"done"}, first.job_id)
        _wait_job(service, {"done"}, second.job_id)
    finally:
        release.set()
        service.stop()
