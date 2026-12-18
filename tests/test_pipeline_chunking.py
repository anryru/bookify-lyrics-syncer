from __future__ import annotations

import logging
import uuid
from pathlib import Path

from app.asr_store import AsrStore
from app.audio_chunks import plan_audio_chunks
from app.pipeline import Pipeline
from app.schemas import AsrWord, AudioChapter
from app.transcriber import TranscriptionResult
from tests.fakes import FakeAbsClient, FakeTranscriber
from tests.support import FakeJobHandle, make_epub_bytes


class ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _capture_logger():
    logger = logging.getLogger(f"test.chunks.{uuid.uuid4().hex}")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = ListHandler()
    logger.addHandler(handler)
    return logger, handler.messages


def _book(make_book, *, seconds=1800, language="ru", chapters=None):
    if chapters is None:
        chapters = (
            AudioChapter(
                id=0,
                title="Глава 1",
                start=0.0,
                end=float(seconds),
            ),
        )
    return make_book(
        language=language,
        duration=float(seconds),
        chapters=chapters,
    )


def _handle(book, *, language=None, job_id="job-chunks"):
    return FakeJobHandle(
        job_id=job_id,
        library_item_id=book.library_item_id,
        language=language,
    )


def _pipeline(settings, book, epub_bytes, transcriber, monkeypatch, *, logger=None):
    extractions: list[tuple[Path, Path, float, float]] = []

    def fake_extract(source, destination, *, start, duration):
        extractions.append(
            (Path(source), Path(destination), float(start), float(duration))
        )
        destination.write_bytes(f"chunk-{start}-{duration}".encode())
        return destination

    monkeypatch.setattr(
        "app.pipeline.extract_audio_chunk",
        fake_extract,
    )
    abs_client = FakeAbsClient(book, epub_bytes)
    pipeline = Pipeline(
        settings,
        abs_client,
        transcriber,
        logger=logger,
    )
    return pipeline, abs_client, extractions


def test_long_track_is_transcribed_in_chunks(
    make_settings, make_book, monkeypatch
):
    settings = make_settings(asr_chunk_seconds=600)
    book = _book(make_book, seconds=1800)
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>один два три</p>")],
        language="ru",
    )
    transcriber = FakeTranscriber(
        [
            [("один", 0.2, 0.4)],
            [("два", 0.2, 0.4)],
            [("три", 0.2, 0.4)],
        ],
        detected_language="ru",
    )
    pipeline, abs_client, extractions = _pipeline(
        settings, book, epub_bytes, transcriber, monkeypatch
    )

    result = pipeline.run(_handle(book, language="ru"))

    assert [word.w for word in result.chapters[0].words] == [
        "один",
        "два",
        "три",
    ]
    assert [call.start_offset for call in transcriber.calls] == [
        0.0,
        600.0,
        1200.0,
    ]
    assert [call.duration for call in transcriber.calls] == [
        600.0,
        600.0,
        600.0,
    ]
    assert [(start, duration) for _, _, start, duration in extractions] == [
        (0.0, 600.0),
        (600.0, 600.0),
        (1200.0, 600.0),
    ]
    assert abs_client.track_calls == [0]


def test_long_track_logs_chunk_numbers_and_chapter_count(
    make_settings, make_book, monkeypatch
):
    settings = make_settings(asr_chunk_seconds=600)
    book = _book(
        make_book,
        seconds=1800,
        chapters=(
            AudioChapter(id=0, title="Глава 1", start=0.0, end=900.0),
            AudioChapter(id=1, title="Глава 2", start=900.0, end=1800.0),
        ),
    )
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>один два три</p>")],
        language="ru",
    )
    transcriber = FakeTranscriber(
        [
            [("один", 0.2, 0.4)],
            [("два", 0.2, 0.4)],
            [("три", 0.2, 0.4)],
        ],
        detected_language="ru",
    )
    logger, messages = _capture_logger()
    pipeline, _, _ = _pipeline(
        settings,
        book,
        epub_bytes,
        transcriber,
        monkeypatch,
        logger=logger,
    )

    pipeline.run(_handle(book, language="ru"))

    text = "\n".join(messages)
    assert "chapters=2" in text
    assert "chunk=1/3" in text
    assert "chunk=3/3" in text


def test_long_track_resumes_from_saved_chunks(
    make_settings, make_book, monkeypatch
):
    settings = make_settings(asr_chunk_seconds=600)
    book = _book(make_book, seconds=1800)
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>один два три</p>")],
        language="ru",
    )
    store = AsrStore(
        settings.data_dir,
        model=settings.whisper_model,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
    )
    fingerprint = store.fingerprint(book, language="ru")
    chunks = plan_audio_chunks(1800.0, 600)
    store.put_chunk(
        book.library_item_id,
        fingerprint,
        0,
        chunks[0],
        600,
        TranscriptionResult(
            words=[AsrWord("один", 0.2, 0.4)],
            language="ru",
        ),
    )
    store.put_chunk(
        book.library_item_id,
        fingerprint,
        0,
        chunks[1],
        600,
        TranscriptionResult(
            words=[AsrWord("два", 600.2, 600.4)],
            language="ru",
        ),
    )
    transcriber = FakeTranscriber(
        [[("три", 0.2, 0.4)]],
        detected_language="ru",
    )
    pipeline, abs_client, extractions = _pipeline(
        settings, book, epub_bytes, transcriber, monkeypatch
    )

    result = pipeline.run(_handle(book, language="ru"))

    assert [word.w for word in result.chapters[0].words] == [
        "один",
        "два",
        "три",
    ]
    assert [call.start_offset for call in transcriber.calls] == [1200.0]
    assert [call.duration for call in transcriber.calls] == [600.0]
    assert [(start, duration) for _, _, start, duration in extractions] == [
        (1200.0, 600.0)
    ]
    assert abs_client.track_calls == [0]
    assert store.get_chunk(
        book.library_item_id,
        fingerprint,
        0,
        chunks[2],
        600,
    ) is not None


def test_long_track_uses_all_saved_chunks_without_transcribing(
    make_settings, make_book, monkeypatch
):
    settings = make_settings(asr_chunk_seconds=600)
    book = _book(make_book, seconds=1800)
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>один два три</p>")],
        language="ru",
    )
    store = AsrStore(
        settings.data_dir,
        model=settings.whisper_model,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
    )
    fingerprint = store.fingerprint(book, language="ru")
    chunks = plan_audio_chunks(1800.0, 600)
    words = ("один", "два", "три")
    for index, (chunk, word) in enumerate(zip(chunks, words)):
        store.put_chunk(
            book.library_item_id,
            fingerprint,
            0,
            chunk,
            600,
            TranscriptionResult(
                words=[
                    AsrWord(word, index * 600.0 + 0.2, index * 600.0 + 0.4)
                ],
                language="ru",
            ),
        )
    transcriber = FakeTranscriber([], detected_language="ru")
    pipeline, abs_client, extractions = _pipeline(
        settings, book, epub_bytes, transcriber, monkeypatch
    )

    result = pipeline.run(_handle(book, language="ru"))

    assert [word.w for word in result.chapters[0].words] == [
        "один",
        "два",
        "три",
    ]
    assert transcriber.calls == []
    assert extractions == []
    assert abs_client.track_calls == [0]


def test_auto_language_is_reused_for_following_chunks(
    make_settings, make_book, monkeypatch
):
    settings = make_settings(asr_chunk_seconds=600)
    book = _book(make_book, seconds=1200, language=None)
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>hallo welt</p>")],
        language=None,
    )
    transcriber = FakeTranscriber(
        [
            [("hallo", 0.2, 0.4)],
            [("welt", 0.2, 0.4)],
        ],
        detected_language="de",
    )
    pipeline, _, _ = _pipeline(
        settings, book, epub_bytes, transcriber, monkeypatch
    )

    result = pipeline.run(_handle(book, language=None))

    assert [call.language for call in transcriber.calls] == [None, "de"]
    assert result.language == "de"
