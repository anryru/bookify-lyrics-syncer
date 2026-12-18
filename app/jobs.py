from __future__ import annotations

import json
import logging
import os
import queue
import re
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Callable

from app.errors import AppError
from app.logging_config import get_logger
from app.progress import format_duration, format_progress_bar
from app.schemas import JobError, JobRecord, BookLyrics, utcnow

ACTIVE_STATUSES = {
    "queued",
    "fetching",
    "parsing",
    "transcribing",
    "aligning",
}
IN_PROGRESS_STATUSES = ACTIVE_STATUSES - {"queued"}
TERMINAL_STATUSES = {"done", "failed", "cancelled"}

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def _validate_job_id(job_id: str) -> None:
    if not _JOB_ID_RE.fullmatch(job_id):
        raise ValueError("invalid job id")


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


class JobStore:
    """Small durable store for job records and results."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.jobs_dir = self.data_dir / "jobs"
        self.results_dir = self.data_dir / "results"

    def _job_path(self, job_id: str) -> Path:
        _validate_job_id(job_id)
        return self.jobs_dir / f"{job_id}.json"

    def _result_path(self, job_id: str) -> Path:
        _validate_job_id(job_id)
        return self.results_dir / f"{job_id}.json"

    def save_job(self, job: JobRecord) -> None:
        payload = json.dumps(
            job.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        _atomic_write(self._job_path(job.job_id), payload)

    def get_job(self, job_id: str) -> JobRecord | None:
        try:
            path = self._job_path(job_id)
            raw = path.read_text(encoding="utf-8")
        except (FileNotFoundError, OSError, ValueError):
            return None
        try:
            return JobRecord.model_validate_json(raw)
        except ValueError:
            return None

    def list_jobs(self) -> list[JobRecord]:
        if not self.jobs_dir.exists():
            return []
        jobs: list[JobRecord] = []
        for path in self.jobs_dir.glob("*.json"):
            try:
                jobs.append(JobRecord.model_validate_json(path.read_text("utf-8")))
            except (OSError, ValueError):
                continue
        return sorted(jobs, key=lambda job: (job.created_at, job.job_id))

    def write_result(self, job_id: str, result: BookLyrics | dict[str, Any]) -> None:
        if isinstance(result, BookLyrics):
            payload = json.dumps(
                result.model_dump(mode="json"),
                ensure_ascii=False,
                separators=(",", ":"),
            )
        else:
            payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        _atomic_write(self._result_path(job_id), payload.encode("utf-8"))

    def read_result(self, job_id: str) -> bytes | None:
        try:
            return self._result_path(job_id).read_bytes()
        except (FileNotFoundError, OSError, ValueError):
            return None


class JobHandle:
    """The runner-facing view of one job."""

    def __init__(self, service: "JobService", job: JobRecord, cancel_event):
        self._service = service
        self.job_id = job.job_id
        self.library_item_id = job.library_item_id
        self.force = job.force
        self.language = job.language
        self.cancel_event = cancel_event

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def set_status(self, status: str) -> None:
        self._service._set_status(self.job_id, status)

    def set_progress(self, value: float | None) -> None:
        self._service._set_progress(self.job_id, value)


Runner = Callable[[JobHandle], BookLyrics]


class JobService:
    """Queue, worker pool, persistent job store and cancellation."""

    def __init__(
        self,
        settings,
        runner: Runner,
        *,
        store: JobStore | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.settings = settings
        self.runner = runner
        self.store = store if store is not None else JobStore(settings.data_dir)
        self.logger = logger or get_logger("jobs")
        self._jobs: dict[str, JobRecord] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.RLock()
        self._workers: list[threading.Thread] = []
        self._started = False
        self._shutdown = threading.Event()

    @property
    def max_workers(self) -> int:
        return max(1, int(getattr(self.settings, "max_concurrent_jobs", 1)))

    @staticmethod
    def _elapsed(job: JobRecord) -> float:
        return max((utcnow() - job.created_at).total_seconds(), 0.0)

    @staticmethod
    def _progress_text(progress: float | None) -> str:
        if progress is None:
            return "n/a"
        value = min(max(float(progress), 0.0), 1.0)
        return f"{format_progress_bar(value)} {value * 100.0:5.1f}%"

    @staticmethod
    def _word_count(result) -> int:
        try:
            return sum(len(chapter.words) for chapter in result.chapters)
        except Exception:
            return 0

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._jobs = {
                job.job_id: job for job in self.store.list_jobs()
            }
            queued: list[str] = []
            for job in self._jobs.values():
                self._cancel_events[job.job_id] = threading.Event()
                if job.status in IN_PROGRESS_STATUSES:
                    job.status = "failed"
                    job.error = JobError(
                        code="INTERRUPTED",
                        message="Interrupted by service restart",
                    )
                    job.updated_at = utcnow()
                    self.store.save_job(job)
                    self.logger.warning(
                        "job=%s item=%s interrupted",
                        job.job_id,
                        job.library_item_id,
                    )
                elif job.status == "queued":
                    queued.append(job.job_id)
                    self.logger.info(
                        "job=%s item=%s requeued",
                        job.job_id,
                        job.library_item_id,
                    )

            self._shutdown.clear()
            self._started = True
            for index in range(self.max_workers):
                thread = threading.Thread(
                    target=self._worker_loop,
                    name=f"lyrics-syncer-worker-{index + 1}",
                    daemon=True,
                )
                thread.start()
                self._workers.append(thread)
            for job_id in queued:
                self._queue.put(job_id)

    def stop(self) -> None:
        with self._lock:
            if not self._started:
                return
            self._started = False
            self._shutdown.set()
            workers = list(self._workers)
            for _ in workers:
                self._queue.put(None)
        for worker in workers:
            worker.join()
        with self._lock:
            self._workers = []

    def create_job(
        self,
        library_item_id: str,
        *,
        force: bool = False,
        language: str | None = None,
    ) -> tuple[JobRecord, bool]:
        with self._lock:
            for existing in self._jobs.values():
                if (
                    existing.library_item_id == library_item_id
                    and existing.status in ACTIVE_STATUSES
                ):
                    self.logger.info(
                        "job=%s item=%s deduplicated",
                        existing.job_id,
                        existing.library_item_id,
                    )
                    return existing.model_copy(deep=True), True

            job = JobRecord(
                job_id=str(uuid.uuid4()),
                library_item_id=library_item_id,
                status="queued",
                progress=None,
                error=None,
                force=bool(force),
                language=language,
            )
            self._jobs[job.job_id] = job
            self._cancel_events[job.job_id] = threading.Event()
            self.store.save_job(job)
            if self._started:
                self._queue.put(job.job_id)
            self.logger.info(
                "job=%s item=%s created force=%s language=%s",
                job.job_id,
                job.library_item_id,
                job.force,
                job.language,
            )
            return job.model_copy(deep=True), False

    def get_job(self, job_id: str) -> JobRecord | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.model_copy(deep=True) if job is not None else None

    def get_result(self, job_id: str) -> bytes | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status != "done":
                return None
        return self.store.read_result(job_id)

    def cancel_job(self, job_id: str) -> bool | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job.status in TERMINAL_STATUSES:
                return True
            cancel_event = self._cancel_events.setdefault(
                job_id, threading.Event()
            )
            cancel_event.set()
            if job.status == "queued":
                job.status = "cancelled"
                job.error = JobError(code="CANCELLED", message="Cancelled by user")
                job.updated_at = utcnow()
                self.store.save_job(job)
                self.logger.info(
                    "job=%s item=%s cancelled elapsed=%s",
                    job.job_id,
                    job.library_item_id,
                    format_duration(self._elapsed(job)),
                )
            else:
                self.logger.info(
                    "job=%s item=%s cancel_requested",
                    job.job_id,
                    job.library_item_id,
                )
            return True

    def _set_status(self, job_id: str, status: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if (
                job is None
                or job.status in TERMINAL_STATUSES
                or job.status == status
            ):
                return
            job.status = status
            job.updated_at = utcnow()
            self.store.save_job(job)
            self.logger.info(
                "job=%s item=%s stage=%s progress=%s",
                job.job_id,
                job.library_item_id,
                status,
                self._progress_text(job.progress),
            )

    def _set_progress(self, job_id: str, value: float | None) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.status in TERMINAL_STATUSES:
                return
            job.progress = value
            job.updated_at = utcnow()
            self.store.save_job(job)

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                if self._shutdown.is_set():
                    continue
                with self._lock:
                    job = self._jobs.get(item)
                    if job is None or job.status != "queued":
                        continue
                    handle = JobHandle(
                        self,
                        job,
                        self._cancel_events.setdefault(item, threading.Event()),
                    )
                self._execute(item, handle)
            finally:
                self._queue.task_done()

    def _execute(self, job_id: str, handle: JobHandle) -> None:
        self.logger.info(
            "job=%s item=%s started",
            job_id,
            handle.library_item_id,
        )
        try:
            result = self.runner(handle)
        except AppError as exc:
            self._finish_error(job_id, exc)
            return
        except Exception:
            self._finish_error(
                job_id,
                AppError(
                    code="INTERNAL_ERROR",
                    message="Internal server error",
                ),
            )
            return

        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            if handle.cancel_event.is_set():
                job.status = "cancelled"
                job.error = JobError(code="CANCELLED", message="Cancelled by user")
                job.updated_at = utcnow()
                self.store.save_job(job)
                self.logger.info(
                    "job=%s item=%s cancelled elapsed=%s",
                    job.job_id,
                    job.library_item_id,
                    format_duration(self._elapsed(job)),
                )
                return
            try:
                self.store.write_result(job_id, result)
            except Exception:
                job.status = "failed"
                job.error = JobError(
                    code="INTERNAL_ERROR",
                    message="Could not persist result",
                )
                job.updated_at = utcnow()
                self.store.save_job(job)
                self.logger.error(
                    "job=%s item=%s failed code=INTERNAL_ERROR "
                    "elapsed=%s message=Could not persist result",
                    job.job_id,
                    job.library_item_id,
                    format_duration(self._elapsed(job)),
                )
                return
            job.status = "done"
            job.progress = 1.0
            job.error = None
            job.updated_at = utcnow()
            self.store.save_job(job)
            self.logger.info(
                "job=%s item=%s done elapsed=%s words=%d",
                job.job_id,
                job.library_item_id,
                format_duration(self._elapsed(job)),
                self._word_count(result),
            )

    def _finish_error(self, job_id: str, exc: AppError) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            if exc.code == "CANCELLED":
                job.status = "cancelled"
            else:
                job.status = "failed"
            job.error = JobError(code=exc.code, message=exc.message)
            job.updated_at = utcnow()
            self.store.save_job(job)
            elapsed = format_duration(self._elapsed(job))
            if exc.code == "CANCELLED":
                self.logger.info(
                    "job=%s item=%s cancelled elapsed=%s",
                    job.job_id,
                    job.library_item_id,
                    elapsed,
                )
                return
            message = (
                "job=%s item=%s failed code=%s elapsed=%s message=%s"
            )
            values = (
                job.job_id,
                job.library_item_id,
                exc.code,
                elapsed,
                exc.message,
            )
            if exc.code == "INTERNAL_ERROR":
                self.logger.error(message, *values)
            else:
                self.logger.warning(message, *values)
