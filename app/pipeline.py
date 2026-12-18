from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

from app.aligner import build_book_lyrics
from app.asr_store import AsrStore
from app.audio_chunks import extract_audio_chunk, plan_audio_chunks
from app.cache import ResultCache
from app.errors import AppError
from app.epub_parser import extract_epub_words
from app.logging_config import get_logger
from app.progress import (
    ProgressThrottle,
    format_bytes,
    format_duration,
    format_progress_bar,
)
from app.schemas import BookLyrics
from app.textnorm import is_supported_whisper_language, normalize_language
from app.transcriber import TranscriptionResult


class Pipeline:
    """Fetch, transcribe and align one library item."""

    def __init__(
        self,
        settings,
        abs_client,
        transcriber,
        cache: ResultCache | None = None,
        asr_store: AsrStore | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.settings = settings
        self.abs_client = abs_client
        self.transcriber = transcriber
        self.logger = logger or get_logger("pipeline")
        self.cache = cache or ResultCache(
            settings.data_dir,
            model=settings.whisper_model,
        )
        self.asr_store = asr_store or AsrStore(
            settings.data_dir,
            model=settings.whisper_model,
            device=settings.whisper_device,
            compute_type=settings.whisper_compute_type,
        )

    @staticmethod
    def _cancelled() -> AppError:
        return AppError(code="CANCELLED", message="Cancelled")

    @staticmethod
    def _check_cancel(handle) -> None:
        if handle.cancel_event.is_set():
            raise Pipeline._cancelled()

    @staticmethod
    def _set_progress(handle, value: float) -> None:
        handle.set_progress(min(max(value, 0.0), 1.0))

    def run(self, handle) -> BookLyrics:
        handle.set_status("fetching")
        self._check_cancel(handle)
        book = self.abs_client.get_item(handle.library_item_id)
        self._check_cancel(handle)

        fingerprint = self.cache.fingerprint(
            book,
            language=handle.language,
            default_language=self.settings.whisper_language,
        )
        if not handle.force:
            cached = self.cache.get(book.library_item_id, fingerprint)
            if cached is not None:
                self.logger.info(
                    "job=%s item=%s cache_hit=true",
                    handle.job_id,
                    book.library_item_id,
                )
                return cached

        temporary_dir = (
            Path(self.settings.data_dir) / "tmp" / handle.job_id
        )
        temporary_dir.mkdir(parents=True, exist_ok=True)
        try:
            self._check_cancel(handle)
            epub_path = temporary_dir / "book.epub"
            self.abs_client.download_epub(book, epub_path)
            self._check_cancel(handle)

            handle.set_status("parsing")
            epub_words, epub_language = extract_epub_words(epub_path)
            if not epub_words:
                raise AppError(
                    code="EPUB_PARSE_FAILED",
                    message="EPUB contains no readable text",
                )

            requested_language = normalize_language(handle.language)
            book_language = normalize_language(book.metadata_language)
            document_language = normalize_language(epub_language)
            default_language = normalize_language(
                self.settings.whisper_language
            )
            selected_language = next(
                (
                    candidate
                    for candidate in (
                        requested_language,
                        book_language,
                        document_language,
                        default_language,
                    )
                    if candidate and is_supported_whisper_language(candidate)
                ),
                None,
            )

            handle.set_status("transcribing")
            self._set_progress(handle, 0.15)
            total_duration = sum(
                max(track.duration, 0.0) for track in book.tracks
            ) or max(book.duration, 0.0)
            processed_duration = 0.0
            asr_words = []
            track_count = len(book.tracks)
            transcription_started = time.monotonic()
            progress_throttle = ProgressThrottle()
            reused_tracks = 0
            reused_chunks = 0
            chunk_seconds = int(
                getattr(self.settings, "asr_chunk_seconds", 900)
            )
            self.logger.info(
                "job=%s item=%s transcribing tracks=%d chapters=%d "
                "duration=%s model=%s language=%s",
                handle.job_id,
                book.library_item_id,
                track_count,
                len(book.chapters),
                format_duration(total_duration),
                self.settings.whisper_model,
                selected_language or "auto",
            )

            def report_progress(
                api_progress: float,
                position: int,
                suffix: str = "",
            ) -> None:
                if progress_throttle.allow(api_progress):
                    self.logger.info(
                        "job=%s item=%s transcribing %s %5.1f%% "
                        "progress=%.3f track=%d/%d%s",
                        handle.job_id,
                        book.library_item_id,
                        format_progress_bar(api_progress),
                        api_progress * 100.0,
                        api_progress,
                        position + 1,
                        track_count,
                        suffix,
                    )
            asr_fingerprint = self.asr_store.fingerprint(
                book,
                language=selected_language,
            )
            if handle.force:
                self.asr_store.clear(
                    book.library_item_id, asr_fingerprint
                )

            def transcribe_chunks(
                audio_path,
                track,
                position,
                language,
                chunks,
            ):
                combined_words = []
                reused = 0
                for chunk in chunks:
                    self._check_cancel(handle)
                    cached = None
                    if not handle.force:
                        cached = self.asr_store.get_chunk(
                            book.library_item_id,
                            asr_fingerprint,
                            position,
                            chunk,
                            chunk_seconds,
                        )
                        if cached is not None:
                            if language is None:
                                if cached.language:
                                    detected = normalize_language(
                                        cached.language
                                    )
                                    if detected and is_supported_whisper_language(
                                        detected
                                    ):
                                        language = detected
                            elif (
                                cached.language is not None
                                and normalize_language(cached.language)
                                != language
                            ):
                                cached = None

                    from_cache = cached is not None
                    if cached is not None:
                        transcription = cached
                        reused += 1
                    else:
                        chunk_path = (
                            temporary_dir
                            / f"track-{position}.chunk-{chunk.index}.wav"
                        )
                        self.logger.info(
                            "job=%s item=%s preparing chunk=%d/%d "
                            "track=%d/%d start=%s duration=%s",
                            handle.job_id,
                            book.library_item_id,
                            chunk.index + 1,
                            len(chunks),
                            position + 1,
                            track_count,
                            format_duration(chunk.start),
                            format_duration(chunk.duration),
                        )

                        def on_chunk_progress(
                            fraction,
                            _chunk=chunk,
                        ) -> None:
                            if total_duration <= 0:
                                return
                            overall = (
                                processed_duration
                                + _chunk.start
                                + min(max(fraction, 0.0), 1.0)
                                * _chunk.duration
                            ) / total_duration
                            api_progress = 0.15 + 0.7 * overall
                            self._set_progress(handle, api_progress)
                            report_progress(
                                api_progress,
                                position,
                                f" chunk={_chunk.index + 1}/{len(chunks)}",
                            )

                        try:
                            extract_audio_chunk(
                                audio_path,
                                chunk_path,
                                start=chunk.start,
                                duration=chunk.duration,
                            )
                            self._check_cancel(handle)
                            transcription = (
                                self.transcriber.transcribe_track(
                                    chunk_path,
                                    language=language,
                                    start_offset=(
                                        track.start_offset + chunk.start
                                    ),
                                    duration=chunk.duration,
                                    on_progress=on_chunk_progress,
                                    cancel_event=handle.cancel_event,
                                )
                            )
                        except AppError:
                            raise
                        except Exception as exc:
                            raise AppError(
                                code="TRANSCRIPTION_FAILED",
                                message="Audio transcription failed",
                            ) from exc
                        finally:
                            chunk_path.unlink(missing_ok=True)

                        self.asr_store.put_chunk(
                            book.library_item_id,
                            asr_fingerprint,
                            position,
                            chunk,
                            chunk_seconds,
                            transcription,
                        )
                        if language is None and transcription.language:
                            language = normalize_language(
                                transcription.language
                            )

                    combined_words.extend(transcription.words)
                    if total_duration > 0:
                        api_progress = (
                            0.15
                            + 0.7
                            * (
                                (
                                    processed_duration
                                    + chunk.start
                                    + chunk.duration
                                )
                                / total_duration
                            )
                        )
                        self._set_progress(handle, api_progress)
                        report_progress(
                            api_progress,
                            position,
                            f" chunk={chunk.index + 1}/{len(chunks)}"
                            + (" cached" if from_cache else ""),
                        )
                    self._check_cancel(handle)

                return (
                    TranscriptionResult(
                        words=combined_words,
                        language=language,
                    ),
                    language,
                    reused,
                )

            for position, track in enumerate(book.tracks):
                self._check_cancel(handle)
                transcription = None
                from_checkpoint = False

                if not handle.force:
                    checkpoint = self.asr_store.get_track(
                        book.library_item_id,
                        asr_fingerprint,
                        position,
                    )
                    if checkpoint is not None:
                        if selected_language is None:
                            if checkpoint.language:
                                detected = normalize_language(
                                    checkpoint.language
                                )
                                if detected and is_supported_whisper_language(
                                    detected
                                ):
                                    selected_language = detected
                        elif (
                            checkpoint.language is not None
                            and normalize_language(checkpoint.language)
                            != selected_language
                        ):
                            checkpoint = None
                        if checkpoint is not None:
                            transcription = checkpoint
                            from_checkpoint = True

                if transcription is None:
                    audio_path = temporary_dir / f"track-{position}.audio"
                    self.logger.info(
                        "job=%s item=%s preparing track=%d/%d duration=%s",
                        handle.job_id,
                        book.library_item_id,
                        position + 1,
                        track_count,
                        format_duration(max(track.duration, 0.0)),
                    )
                    download_throttle = ProgressThrottle()

                    def on_download_progress(
                        downloaded,
                        total,
                        _position=position,
                    ) -> None:
                        fraction = (
                            min(max(downloaded / total, 0.0), 1.0)
                            if total
                            else 0.0
                        )
                        if not download_throttle.allow(fraction):
                            return
                        if total:
                            self.logger.info(
                                "job=%s item=%s downloading %s %5.1f%% "
                                "bytes=%s total=%s track=%d/%d",
                                handle.job_id,
                                book.library_item_id,
                                format_progress_bar(fraction),
                                fraction * 100.0,
                                format_bytes(downloaded),
                                format_bytes(total),
                                _position + 1,
                                track_count,
                            )
                        else:
                            self.logger.info(
                                "job=%s item=%s downloading bytes=%s "
                                "track=%d/%d",
                                handle.job_id,
                                book.library_item_id,
                                format_bytes(downloaded),
                                _position + 1,
                                track_count,
                            )

                    self.abs_client.download_track(
                        track,
                        audio_path,
                        on_progress=on_download_progress,
                    )
                    self._check_cancel(handle)
                    self.logger.info(
                        "job=%s item=%s downloaded track=%d/%d bytes=%s",
                        handle.job_id,
                        book.library_item_id,
                        position + 1,
                        track_count,
                        format_bytes(audio_path.stat().st_size),
                    )

                    chunks = plan_audio_chunks(
                        max(track.duration, 0.0),
                        chunk_seconds,
                    )
                    if len(chunks) > 1:
                        (
                            transcription,
                            selected_language,
                            reused_here,
                        ) = transcribe_chunks(
                            audio_path,
                            track,
                            position,
                            selected_language,
                            chunks,
                        )
                        reused_chunks += reused_here
                        from_checkpoint = reused_here == len(chunks)
                        audio_path.unlink(missing_ok=True)
                    else:

                        def on_progress(
                            fraction,
                            _track=track,
                            _position=position,
                        ) -> None:
                            if total_duration <= 0:
                                return
                            overall = (
                                processed_duration
                                + min(max(fraction, 0.0), 1.0)
                                * max(track.duration, 0.0)
                            ) / total_duration
                            api_progress = 0.15 + 0.7 * overall
                            self._set_progress(handle, api_progress)
                            report_progress(api_progress, _position)

                        try:
                            transcription = self.transcriber.transcribe_track(
                                audio_path,
                                language=selected_language,
                                start_offset=track.start_offset,
                                duration=track.duration,
                                on_progress=on_progress,
                                cancel_event=handle.cancel_event,
                            )
                        except AppError:
                            raise
                        except Exception as exc:
                            raise AppError(
                                code="TRANSCRIPTION_FAILED",
                                message="Audio transcription failed",
                            ) from exc
                        finally:
                            audio_path.unlink(missing_ok=True)

                        self.asr_store.put_track(
                            book.library_item_id,
                            asr_fingerprint,
                            position,
                            transcription,
                        )

                asr_words.extend(transcription.words)
                processed_duration += max(track.duration, 0.0)
                if from_checkpoint:
                    reused_tracks += 1
                if selected_language is None and transcription.language:
                    selected_language = normalize_language(
                        transcription.language
                    )
                if total_duration > 0:
                    api_progress = (
                        0.15
                        + 0.7 * (processed_duration / total_duration)
                    )
                    self._set_progress(handle, api_progress)
                    report_progress(
                        api_progress,
                        position,
                        " cached" if from_checkpoint else "",
                    )
                self._check_cancel(handle)

            self.logger.info(
                "job=%s item=%s transcription_complete tracks=%d "
                "reused_tracks=%d reused_chunks=%d elapsed=%s",
                handle.job_id,
                book.library_item_id,
                track_count,
                reused_tracks,
                reused_chunks,
                format_duration(time.monotonic() - transcription_started),
            )
            handle.set_status("aligning")
            self._set_progress(handle, 0.9)
            result = build_book_lyrics(
                library_item_id=book.library_item_id,
                language=selected_language or "und",
                epub_words=epub_words,
                asr_words=asr_words,
                chapters=book.chapters,
                book_duration=book.duration,
            )
            self.cache.put(book.library_item_id, fingerprint, result)
            self._set_progress(handle, 1.0)
            return result
        finally:
            shutil.rmtree(temporary_dir, ignore_errors=True)
