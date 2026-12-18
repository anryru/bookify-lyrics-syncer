from __future__ import annotations

from types import SimpleNamespace

from app.errors import AppError
from app.schemas import AsrWord


class FakeAbsClient:
    """In-memory ABS client that writes deterministic files for pipelines."""

    def __init__(
        self,
        book,
        epub_bytes: bytes,
        *,
        get_error: Exception | None = None,
        epub_error: Exception | None = None,
        track_error: Exception | None = None,
    ) -> None:
        self.book = book
        self.epub_bytes = epub_bytes
        self.get_error = get_error
        self.epub_error = epub_error
        self.track_error = track_error
        self.get_calls: list[str] = []
        self.epub_calls = 0
        self.track_calls: list[int] = []

    def get_item(self, library_item_id: str):
        self.get_calls.append(library_item_id)
        if self.get_error is not None:
            raise self.get_error
        return self.book

    def download_epub(self, book, destination):
        self.epub_calls += 1
        if self.epub_error is not None:
            raise self.epub_error
        destination.write_bytes(self.epub_bytes)
        return destination

    def download_track(self, track, destination, *, on_progress=None):
        self.track_calls.append(track.index)
        if self.track_error is not None:
            raise self.track_error
        payload = f"audio-{track.index}".encode()
        destination.write_bytes(payload)
        if on_progress is not None:
            on_progress(len(payload), len(payload))
        return destination


class FakeTranscriber:
    """Configurable transcriber returning ASR words with absolute offsets."""

    def __init__(
        self,
        words_per_call,
        *,
        detected_language: str | None = None,
        error: Exception | None = None,
        on_call=None,
    ) -> None:
        self.words_per_call = words_per_call
        self.detected_language = detected_language
        self.error = error
        self.on_call = on_call
        self.calls: list[SimpleNamespace] = []

    def transcribe_track(
        self,
        audio_path,
        *,
        language,
        start_offset=0.0,
        duration=None,
        on_progress=None,
        cancel_event=None,
    ):
        if cancel_event is not None and cancel_event.is_set():
            raise AppError(code="CANCELLED", message="Cancelled")
        call_index = len(self.calls)
        self.calls.append(
            SimpleNamespace(
                path=audio_path,
                language=language,
                start_offset=start_offset,
                duration=duration,
            )
        )
        if self.on_call is not None:
            self.on_call(call_index)
        if self.error is not None:
            raise self.error

        local_words = (
            self.words_per_call[call_index]
            if call_index < len(self.words_per_call)
            else []
        )
        words = [
            AsrWord(w=word, s=start + start_offset, e=end + start_offset)
            for word, start, end in local_words
        ]
        if on_progress is not None:
            on_progress(1.0)
        return SimpleNamespace(
            words=words,
            language=language or self.detected_language,
        )
