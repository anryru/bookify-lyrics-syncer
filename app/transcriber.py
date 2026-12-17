from __future__ import annotations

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
    ) -> None:
        self.settings = settings
        self._model_factory = model_factory
        self._fallback_decoder = fallback_decoder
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

                    self._model = WhisperModel(
                        self.settings.whisper_model,
                        device=self.settings.whisper_device,
                        compute_type=self.settings.whisper_compute_type,
                        download_root=self.settings.whisper_model_dir,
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
