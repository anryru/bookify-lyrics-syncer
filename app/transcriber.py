from __future__ import annotations

import logging
import math
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.errors import AppError
from app.schemas import AsrWord
from app.textnorm import is_supported_whisper_language

logger = logging.getLogger(__name__)


def _compatible_compute_type(device: str, requested: str) -> str:
    try:
        import ctranslate2

        supported = set(ctranslate2.get_supported_compute_types(device))
    except Exception:
        supported = (
            {"int8", "float32", "int16", "int8_float32"}
            if device == "cpu"
            else {"float16", "int8_float16", "int8", "float32"}
        )
    if requested in supported:
        return requested
    preferences = (
        ("int8", "float32", "int16", "int8_float32")
        if device == "cpu"
        else ("float16", "int8_float16", "int8", "float32")
    )
    for candidate in preferences:
        if candidate in supported:
            return candidate
    return "float32"


def resolve_whisper_runtime(
    settings,
    *,
    log: logging.Logger | None = None,
) -> tuple[str, str]:
    """Resolve ``auto``/``cuda`` to a usable Whisper device and compute type.

    A GPU is optional: if it is not visible to the container, the service falls
    back to CPU instead of failing a long job.  CPU users keep their configured
    CPU compute type; GPU-specific float16 is mapped to a CPU-supported type.
    """

    active_logger = log or logger
    requested_device = str(getattr(settings, "whisper_device", "cpu")).lower()
    requested_compute = str(
        getattr(settings, "whisper_compute_type", "int8")
    ).strip()
    device = "cpu"

    if requested_device in {"auto", "cuda"}:
        cuda_count = 0
        try:
            import ctranslate2

            cuda_count = int(ctranslate2.get_cuda_device_count())
        except Exception:
            cuda_count = 0
        if cuda_count > 0:
            device = "cuda"
            active_logger.info("Using NVIDIA CUDA for Whisper")
        else:
            if requested_device == "cuda":
                active_logger.warning(
                    "CUDA was requested but no NVIDIA GPU is available; "
                    "falling back to CPU"
                )
            else:
                active_logger.info(
                    "No NVIDIA GPU is available; using CPU for Whisper"
                )

    compute_type = _compatible_compute_type(device, requested_compute)
    if compute_type != requested_compute:
        active_logger.info(
            "Compute type %s is not supported on %s; using %s",
            requested_compute,
            device,
            compute_type,
        )
    return device, compute_type


@dataclass(frozen=True, slots=True)
class TranscriptionResult:
    words: list[AsrWord]
    language: str | None


def _ffmpeg_to_wav(source: Path, target: Path) -> Path:
    executable = shutil.which("ffmpeg")
    if executable is None:
        raise RuntimeError("ffmpeg is not installed")
    subprocess.run(
        [
            executable,
            "-y",
            "-i",
            str(source),
            "-ac",
            "1",
            "-ar",
            "16000",
            str(target),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return target


class WhisperTranscriber:
    """Lazy faster-whisper wrapper with word-level absolute timestamps."""

    def __init__(
        self,
        settings,
        *,
        model_factory: Callable[[], object] | None = None,
        fallback_decoder: Callable[[Path, Path], Path] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.settings = settings
        self._model_factory = model_factory
        self._fallback_decoder = fallback_decoder
        self.logger = logger or logging.getLogger(__name__)
        self._model = None
        self._model_lock = threading.Lock()

    def _load_model(self):
        if self._model is not None:
            return self._model
        with self._model_lock:
            if self._model is not None:
                return self._model
            try:
                if self._model_factory is not None:
                    self._model = self._model_factory()
                else:
                    from faster_whisper import WhisperModel

                    device, compute_type = resolve_whisper_runtime(
                        self.settings,
                        log=self.logger,
                    )
                    self.logger.info(
                        "loading Whisper model model=%s device=%s "
                        "compute_type=%s",
                        self.settings.whisper_model,
                        device,
                        compute_type,
                    )
                    self._model = WhisperModel(
                        self.settings.whisper_model,
                        device=device,
                        compute_type=compute_type,
                        download_root=self.settings.whisper_model_dir,
                    )
                    self.logger.info(
                        "Whisper model loaded model=%s device=%s",
                        self.settings.whisper_model,
                        device,
                    )
            except Exception as exc:
                raise AppError(
                    code="TRANSCRIPTION_FAILED",
                    message="Could not load transcription model",
                ) from exc
            return self._model

    @staticmethod
    def _cancelled() -> AppError:
        return AppError(code="CANCELLED", message="Cancelled")

    def _transcribe_once(
        self,
        model,
        audio_path: Path,
        *,
        language: str | None,
        start_offset: float,
        duration: float | None,
        on_progress: Callable[[float], None] | None,
        cancel_event,
    ) -> TranscriptionResult:
        if cancel_event is not None and cancel_event.is_set():
            raise self._cancelled()

        model_language = (
            language if is_supported_whisper_language(language) else None
        )
        segments, info = model.transcribe(
            audio_path,
            language=model_language,
            word_timestamps=True,
        )

        collected: list[AsrWord] = []
        last_progress = 0.0
        for segment in segments:
            if cancel_event is not None and cancel_event.is_set():
                raise self._cancelled()
            segment_words = getattr(segment, "words", None) or []
            for word in segment_words:
                if cancel_event is not None and cancel_event.is_set():
                    raise self._cancelled()
                raw_text = getattr(word, "word", None)
                if not isinstance(raw_text, str) or not raw_text.strip():
                    continue
                raw_start = getattr(word, "start", None)
                raw_end = getattr(word, "end", None)
                if not (
                    isinstance(raw_start, (int, float))
                    and isinstance(raw_end, (int, float))
                ):
                    continue
                start = float(raw_start) + start_offset
                end = float(raw_end) + start_offset
                if not (math.isfinite(start) and math.isfinite(end)):
                    continue
                collected.append(
                    AsrWord(w=raw_text.strip(), s=start, e=max(end, start))
                )

            if duration and duration > 0:
                segment_end = getattr(segment, "end", None)
                if isinstance(segment_end, (int, float)) and math.isfinite(
                    float(segment_end)
                ):
                    fraction = min(max(float(segment_end) / duration, 0.0), 1.0)
                    if fraction >= last_progress:
                        last_progress = fraction
                        if on_progress is not None:
                            on_progress(fraction)

            if cancel_event is not None and cancel_event.is_set():
                raise self._cancelled()

        effective_language = model_language or getattr(info, "language", None)
        return TranscriptionResult(
            words=collected,
            language=effective_language,
        )

    def transcribe_track(
        self,
        audio_path: Path,
        *,
        language: str | None,
        start_offset: float = 0.0,
        duration: float | None = None,
        on_progress: Callable[[float], None] | None = None,
        cancel_event=None,
    ) -> TranscriptionResult:
        if cancel_event is not None and cancel_event.is_set():
            raise self._cancelled()

        model = self._load_model()
        audio_path = Path(audio_path)
        try:
            return self._transcribe_once(
                model,
                audio_path,
                language=language,
                start_offset=start_offset,
                duration=duration,
                on_progress=on_progress,
                cancel_event=cancel_event,
            )
        except AppError as exc:
            if exc.code == "CANCELLED":
                raise
        except Exception:
            pass

        # Decoding can fail in PyAV for exotic audio containers. Convert once
        # with ffmpeg and retry; the transcriber never exposes raw audio.
        decoder = self._fallback_decoder or _ffmpeg_to_wav
        try:
            with tempfile.TemporaryDirectory(prefix="bookify-wav-") as temp_dir:
                target = Path(temp_dir) / "audio.wav"
                decoded = decoder(audio_path, target)
                retry_path = Path(decoded) if decoded is not None else target
                return self._transcribe_once(
                    model,
                    retry_path,
                    language=language,
                    start_offset=start_offset,
                    duration=duration,
                    on_progress=on_progress,
                    cancel_event=cancel_event,
                )
        except AppError as exc:
            if exc.code == "CANCELLED":
                raise
            raise AppError(
                code="TRANSCRIPTION_FAILED",
                message="Audio transcription failed",
            ) from exc
        except Exception as exc:
            raise AppError(
                code="TRANSCRIPTION_FAILED",
                message="Audio transcription failed",
            ) from exc
