from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.abs_client import AbsClient
from app.cache import ResultCache
from app.config import Settings
from app.errors import AppError
from app.jobs import JobRecord, JobService
from app.logging_config import configure_logging, get_logger
from app.pipeline import Pipeline
from app.schemas import JobCreateRequest
from app.transcriber import WhisperTranscriber

logger = get_logger("api")


def _error_response(
    status_code: int,
    code: str,
    message: str,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


def _iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _job_payload(job: JobRecord) -> dict:
    return {
        "jobId": job.job_id,
        "libraryItemId": job.library_item_id,
        "status": job.status,
        "progress": job.progress,
        "error": job.error.model_dump() if job.error is not None else None,
        "createdAt": _iso_utc(job.created_at),
        "updatedAt": _iso_utc(job.updated_at),
    }


def _bearer_token(header: str | None) -> str | None:
    if not header:
        return None
    scheme, separator, token = header.partition(" ")
    if not separator or scheme.lower() != "bearer":
        return None
    token = token.strip()
    return token or None


def create_app(
    settings: Settings | None = None,
    *,
    runner=None,
) -> FastAPI:
    settings = settings or Settings()
    configure_logging()

    abs_client: AbsClient | None = None
    if runner is None:
        abs_client = AbsClient(
            settings.abs_url,
            settings.abs_api_key.get_secret_value(),
            timeout=settings.http_timeout_seconds,
            max_epub_bytes=settings.max_epub_bytes,
            max_track_bytes=settings.max_track_bytes,
        )
        cache = ResultCache(
            settings.data_dir,
            model=settings.whisper_model,
        )
        transcriber = WhisperTranscriber(
            settings,
            logger=get_logger("transcriber"),
        )
        pipeline = Pipeline(settings, abs_client, transcriber, cache=cache)
        runner = pipeline.run

    service = JobService(settings, runner)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        service.start()
        try:
            yield
        finally:
            service.stop()
            if abs_client is not None:
                abs_client.close()

    app = FastAPI(
        title="bookify-lyrics-syncer",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.job_service = service
    app.state.settings = settings
    app.state.abs_client = abs_client

    expected_key = settings.bookify_syncer_api_key.get_secret_value()

    @app.middleware("http")
    async def bearer_auth_middleware(request: Request, call_next):
        path = request.url.path
        if path == "/v1" or path.startswith("/v1/"):
            token = _bearer_token(request.headers.get("authorization"))
            if token is None or not secrets.compare_digest(token, expected_key):
                return _error_response(
                    401,
                    "UNAUTHORIZED",
                    "Missing or invalid syncer API key",
                )
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        _request: Request, _exc: RequestValidationError
    ):
        return _error_response(422, "INVALID_REQUEST", "Invalid request")

    @app.exception_handler(AppError)
    async def app_exception_handler(_request: Request, exc: AppError):
        return _error_response(exc.http_status, exc.code, exc.message)

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        _request: Request, exc: StarletteHTTPException
    ):
        code_by_status = {
            401: "UNAUTHORIZED",
            404: "NOT_FOUND",
            405: "METHOD_NOT_ALLOWED",
        }
        code = code_by_status.get(exc.status_code, "HTTP_ERROR")
        message = "Not found" if exc.status_code == 404 else "Request failed"
        return _error_response(exc.status_code, code, message)

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(
        _request: Request, _exc: Exception
    ):
        logger.error("Unhandled API error")
        return _error_response(500, "INTERNAL_ERROR", "Internal server error")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.post("/v1/jobs", status_code=202)
    def create_job(payload: JobCreateRequest) -> JSONResponse:
        job, deduplicated = service.create_job(
            payload.libraryItemId,
            force=payload.force,
            language=payload.language,
        )
        return JSONResponse(
            status_code=202,
            content={
                "jobId": job.job_id,
                "libraryItemId": job.library_item_id,
                "status": job.status,
                "deduplicated": deduplicated,
            },
        )

    @app.get("/v1/jobs/{job_id}")
    def get_job(job_id: str) -> dict:
        job = service.get_job(job_id)
        if job is None:
            raise AppError(
                "JOB_NOT_FOUND",
                "Job was not found",
                http_status=404,
            )
        return _job_payload(job)

    @app.get("/v1/jobs/{job_id}/result")
    def get_job_result(job_id: str) -> Response:
        job = service.get_job(job_id)
        if job is None:
            raise AppError(
                "JOB_NOT_FOUND",
                "Job was not found",
                http_status=404,
            )
        if job.status != "done":
            raise AppError(
                "RESULT_NOT_READY",
                "Job result is not ready",
                http_status=409,
            )
        raw = service.get_result(job_id)
        if raw is None:
            raise AppError(
                "INTERNAL_ERROR",
                "Job result is missing",
                http_status=500,
            )
        return Response(
            content=raw,
            media_type="application/json; charset=utf-8",
        )

    @app.delete("/v1/jobs/{job_id}", status_code=204)
    def cancel_job(job_id: str) -> Response:
        cancelled = service.cancel_job(job_id)
        if cancelled is None:
            raise AppError(
                "JOB_NOT_FOUND",
                "Job was not found",
                http_status=404,
            )
        return Response(status_code=204)

    return app


app = create_app()
