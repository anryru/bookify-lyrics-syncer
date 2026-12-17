from __future__ import annotations

from dataclasses import replace

import pytest

from app.cache import ResultCache
from app.errors import AppError
from app.pipeline import Pipeline
from app.schemas import AudioChapter, TrackInfo
from tests.fakes import FakeAbsClient, FakeTranscriber
from tests.support import FakeJobHandle, make_epub_bytes


def _cache(settings):
    return ResultCache(settings.data_dir, model=settings.whisper_model)


def _pipeline(settings, book, epub_bytes, transcriber, cache=None):
    abs_client = FakeAbsClient(book, epub_bytes)
    cache = cache if cache is not None else _cache(settings)
    pipeline = Pipeline(settings, abs_client, transcriber, cache=cache)
    return pipeline, abs_client, cache


def _handle(book, *, language=None, force=False, job_id="job-pipeline"):
    return FakeJobHandle(
        job_id=job_id,
        library_item_id=book.library_item_id,
        language=language,
        force=force,
    )


def _two_track_book(make_book, *, language="ru"):
    tracks = (
        TrackInfo(
            index=0,
            start_offset=0.0,
            duration=10.0,
            content_url="/api/items/li_test/file/0",
            filename="part1.mp3",
        ),
        TrackInfo(
            index=1,
            start_offset=10.0,
            duration=10.0,
            content_url="/api/items/li_test/file/1",
            filename="part2.mp3",
        ),
    )
    return make_book(
        language=language,
        duration=20.0,
        tracks=tracks,
        chapters=(AudioChapter(id=0, title="Глава 1", start=0.0, end=20.0),),
    )


def test_pipeline_builds_lyrics_and_reports_stages(
    make_settings, make_book, tmp_path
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
    pipeline, abs_client, _ = _pipeline(
        settings, book, epub_bytes, transcriber
    )
    handle = _handle(book)

    result = pipeline.run(handle)

    assert result.libraryItemId == "li_test"
    assert result.language == "ru"
    assert len(result.chapters) == 1
    assert [word.w for word in result.chapters[0].words] == ["Привет", "мир"]
    assert result.chapters[0].words[0].s == pytest.approx(0.2)
    assert result.chapters[0].words[1].e == pytest.approx(0.8)

    assert handle.statuses[0] == "fetching"
    for stage in ("parsing", "transcribing", "aligning"):
        assert stage in handle.statuses
    assert handle.statuses.index("parsing") < handle.statuses.index(
        "transcribing"
    )
    assert handle.statuses.index("transcribing") < handle.statuses.index(
        "aligning"
    )

    assert abs_client.get_calls == ["li_test"]
    assert abs_client.epub_calls == 1
    assert abs_client.track_calls == [0]
    assert len(transcriber.calls) == 1
    assert handle.progress_values
    assert all(
        value is None or 0.0 <= value <= 1.0
        for value in handle.progress_values
    )
    assert not (settings.data_dir / "tmp" / handle.job_id).exists()


def test_pipeline_never_uses_asr_text_as_result_words(
    make_settings, make_book
):
    settings = make_settings()
    book = make_book()
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>Привет мир</p>")], language="ru"
    )
    transcriber = FakeTranscriber(
        [[("привет", 0.2, 0.4), ("лишнее", 0.45, 0.5), ("мир", 0.5, 0.8)]],
        detected_language="ru",
    )
    pipeline, _, _ = _pipeline(settings, book, epub_bytes, transcriber)

    result = pipeline.run(_handle(book))

    assert [word.w for word in result.chapters[0].words] == ["Привет", "мир"]


def test_pipeline_uses_track_offsets_and_transcribes_in_order(
    make_settings, make_book
):
    settings = make_settings()
    book = _two_track_book(make_book)
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>один два</p>")], language="ru"
    )
    transcriber = FakeTranscriber(
        [
            [("один", 0.2, 0.4)],
            [("два", 0.3, 0.6)],
        ],
        detected_language="ru",
    )
    pipeline, abs_client, _ = _pipeline(
        settings, book, epub_bytes, transcriber
    )

    result = pipeline.run(_handle(book, job_id="job-offsets"))

    assert abs_client.track_calls == [0, 1]
    assert [call.start_offset for call in transcriber.calls] == [0.0, 10.0]
    assert [call.duration for call in transcriber.calls] == [10.0, 10.0]
    assert [(word.w, word.s, word.e) for word in result.chapters[0].words] == [
        ("один", pytest.approx(0.2), pytest.approx(0.4)),
        ("два", pytest.approx(10.3), pytest.approx(10.6)),
    ]


@pytest.mark.parametrize(
    "request_language,book_language,epub_language,default_language,detected,expected",
    [
        ("ru-RU", "en-US", "de-DE", "fr-FR", "es", "ru"),
        (None, "en-US", "de-DE", "fr-FR", "es", "en"),
        (None, None, "de-DE", "fr-FR", "es", "de"),
        (None, None, None, "fr-FR", "es", "fr"),
        (None, None, None, None, "es", "es"),
        (None, None, None, None, None, "und"),
    ],
)
def test_language_resolution_precedence(
    make_settings,
    make_book,
    request_language,
    book_language,
    epub_language,
    default_language,
    detected,
    expected,
):
    settings = make_settings(whisper_language=default_language)
    book = make_book(language=book_language)
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>Текст</p>")], language=epub_language
    )
    transcriber = FakeTranscriber(
        [[("текст", 0.2, 0.4)]], detected_language=detected
    )
    pipeline, _, _ = _pipeline(settings, book, epub_bytes, transcriber)

    result = pipeline.run(_handle(book, language=request_language))

    assert result.language == expected
    selected = (
        request_language or book_language or epub_language or default_language
    )
    if selected is not None:
        assert transcriber.calls[0].language == selected[:2].lower()
    else:
        assert transcriber.calls[0].language is None


def test_unsupported_requested_language_falls_back_to_available_source(
    make_settings, make_book
):
    settings = make_settings()
    book = make_book(language="en-US")
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>Текст</p>")], language="de-DE"
    )
    transcriber = FakeTranscriber(
        [[("текст", 0.2, 0.4)]], detected_language="es"
    )
    pipeline, _, _ = _pipeline(settings, book, epub_bytes, transcriber)

    result = pipeline.run(_handle(book, language="zz"))

    assert result.language == "en"
    assert transcriber.calls[0].language == "en"


def test_und_language_is_treated_as_unknown(make_settings, make_book):
    settings = make_settings()
    book = make_book(language="und")
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>Текст</p>")], language=None
    )
    transcriber = FakeTranscriber(
        [[("текст", 0.2, 0.4)]], detected_language="de"
    )
    pipeline, _, _ = _pipeline(settings, book, epub_bytes, transcriber)

    result = pipeline.run(_handle(book))

    assert result.language == "de"
    assert transcriber.calls[0].language is None


def test_autodetected_language_is_reused_for_all_tracks(
    make_settings, make_book
):
    settings = make_settings()
    book = _two_track_book(make_book, language=None)
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>один два</p>")], language=None
    )
    transcriber = FakeTranscriber(
        [[("один", 0.2, 0.4)], [("два", 0.3, 0.6)]],
        detected_language="de",
    )
    pipeline, _, _ = _pipeline(settings, book, epub_bytes, transcriber)

    result = pipeline.run(_handle(book, job_id="job-autodetect"))

    assert result.language == "de"
    assert [call.language for call in transcriber.calls] == [None, "de"]


def test_cache_hit_skips_downloads_and_transcription(
    make_settings, make_book
):
    settings = make_settings()
    book = make_book()
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>Привет мир</p>")], language="ru"
    )
    first_transcriber = FakeTranscriber(
        [[("привет", 0.2, 0.4), ("мир", 0.5, 0.8)]],
        detected_language="ru",
    )
    first_pipeline, first_abs, _ = _pipeline(
        settings, book, epub_bytes, first_transcriber
    )
    first_result = first_pipeline.run(_handle(book, job_id="job-cache-1"))
    assert first_abs.epub_calls == 1
    assert len(first_transcriber.calls) == 1

    second_abs = FakeAbsClient(book, epub_bytes)
    second_transcriber = FakeTranscriber(
        [[("привет", 0.2, 0.4), ("мир", 0.5, 0.8)]],
        detected_language="ru",
    )
    second_pipeline = Pipeline(
        settings, second_abs, second_transcriber, cache=_cache(settings)
    )
    second_result = second_pipeline.run(_handle(book, job_id="job-cache-2"))

    assert second_abs.get_calls == ["li_test"]
    assert second_abs.epub_calls == 0
    assert second_abs.track_calls == []
    assert second_transcriber.calls == []
    assert second_result.model_dump(mode="json") == first_result.model_dump(
        mode="json"
    )


def test_force_ignores_cached_result(make_settings, make_book):
    settings = make_settings()
    book = make_book()
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>Привет мир</p>")], language="ru"
    )
    first_transcriber = FakeTranscriber(
        [[("привет", 0.2, 0.4), ("мир", 0.5, 0.8)]],
        detected_language="ru",
    )
    first_pipeline, _, _ = _pipeline(
        settings, book, epub_bytes, first_transcriber
    )
    first_pipeline.run(_handle(book, job_id="job-force-1"))

    second_transcriber = FakeTranscriber(
        [[("привет", 0.2, 0.4), ("мир", 0.5, 0.8)]],
        detected_language="ru",
    )
    second_pipeline, second_abs, _ = _pipeline(
        settings, book, epub_bytes, second_transcriber
    )
    second_pipeline.run(_handle(book, force=True, job_id="job-force-2"))

    assert second_abs.epub_calls == 1
    assert second_abs.track_calls == [0]
    assert len(second_transcriber.calls) == 1


def test_language_change_invalidates_cache(make_settings, make_book):
    settings = make_settings()
    book = make_book()
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>Привет мир</p>")], language="ru"
    )
    first_pipeline, _, _ = _pipeline(
        settings,
        book,
        epub_bytes,
        FakeTranscriber(
            [[("привет", 0.2, 0.4), ("мир", 0.5, 0.8)]],
            detected_language="ru",
        ),
    )
    first_pipeline.run(_handle(book, language="ru", job_id="job-lang-1"))

    second_transcriber = FakeTranscriber(
        [[("привет", 0.2, 0.4), ("мир", 0.5, 0.8)]],
        detected_language="en",
    )
    second_pipeline, second_abs, _ = _pipeline(
        settings, book, epub_bytes, second_transcriber
    )
    result = second_pipeline.run(
        _handle(book, language="en", job_id="job-lang-2")
    )

    assert second_abs.epub_calls == 1
    assert second_transcriber.calls
    assert result.language == "en"


def test_changed_chapters_invalidate_cache(make_settings, make_book):
    settings = make_settings()
    book = make_book()
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>Привет мир</p>")], language="ru"
    )
    first_pipeline, _, _ = _pipeline(
        settings,
        book,
        epub_bytes,
        FakeTranscriber(
            [[("привет", 0.2, 0.4), ("мир", 0.5, 0.8)]],
            detected_language="ru",
        ),
    )
    first_pipeline.run(_handle(book, job_id="job-chapters-1"))

    changed_book = replace(
        book,
        chapters=(AudioChapter(id=0, title="Новое название", start=0.0, end=10.0),),
    )
    second_transcriber = FakeTranscriber(
        [[("привет", 0.2, 0.4), ("мир", 0.5, 0.8)]],
        detected_language="ru",
    )
    second_pipeline, second_abs, _ = _pipeline(
        settings, changed_book, epub_bytes, second_transcriber
    )
    result = second_pipeline.run(
        _handle(changed_book, job_id="job-chapters-2")
    )

    assert second_abs.epub_calls == 1
    assert second_abs.track_calls == []
    assert second_transcriber.calls == []
    assert result.chapters[0].chapterTitle == "Новое название"


def test_pipeline_cleans_temp_on_parse_failure(make_settings, make_book):
    settings = make_settings()
    book = make_book()
    pipeline, abs_client, _ = _pipeline(
        settings,
        book,
        b"not an epub",
        FakeTranscriber([]),
    )
    handle = _handle(book, job_id="job-parse-fail")

    with pytest.raises(AppError) as exc_info:
        pipeline.run(handle)

    assert exc_info.value.code == "EPUB_PARSE_FAILED"
    assert abs_client.epub_calls == 1
    assert not (settings.data_dir / "tmp" / handle.job_id).exists()


def test_pipeline_cleans_temp_on_transcription_failure(
    make_settings, make_book
):
    settings = make_settings()
    book = make_book()
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>Привет</p>")], language="ru"
    )
    transcriber = FakeTranscriber(
        [],
        error=AppError(code="TRANSCRIPTION_FAILED", message="Decode failed"),
    )
    pipeline, _, _ = _pipeline(settings, book, epub_bytes, transcriber)
    handle = _handle(book, job_id="job-transcribe-fail")

    with pytest.raises(AppError) as exc_info:
        pipeline.run(handle)

    assert exc_info.value.code == "TRANSCRIPTION_FAILED"
    assert not (settings.data_dir / "tmp" / handle.job_id).exists()


def test_pipeline_propagates_alignment_failure(make_settings, make_book):
    settings = make_settings()
    book = make_book()
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>Привет мир</p>")], language="ru"
    )
    transcriber = FakeTranscriber(
        [[("совсем", 0.2, 0.3), ("другое", 0.4, 0.5)]],
        detected_language="ru",
    )
    pipeline, _, _ = _pipeline(settings, book, epub_bytes, transcriber)
    handle = _handle(book, job_id="job-align-fail")

    with pytest.raises(AppError) as exc_info:
        pipeline.run(handle)

    assert exc_info.value.code == "ALIGNMENT_FAILED"
    assert not (settings.data_dir / "tmp" / handle.job_id).exists()


def test_asr_checkpoint_is_reused_after_alignment_failure(
    make_settings, make_book
):
    settings = make_settings()
    book = make_book()
    bad_text_epub = make_epub_bytes(
        [("chapter.xhtml", "<p>Привет</p>")], language="ru"
    )
    first_transcriber = FakeTranscriber(
        [[("другое", 0.2, 0.4)]], detected_language="ru"
    )
    first_pipeline, first_abs, _ = _pipeline(
        settings, book, bad_text_epub, first_transcriber
    )
    with pytest.raises(AppError) as exc_info:
        first_pipeline.run(_handle(book, job_id="job-asr-fail-1"))

    assert exc_info.value.code == "ALIGNMENT_FAILED"
    assert first_abs.track_calls == [0]
    assert first_transcriber.calls

    matching_epub = make_epub_bytes(
        [("chapter.xhtml", "<p>другое</p>")], language="ru"
    )
    second_transcriber = FakeTranscriber([], detected_language="ru")
    second_pipeline, second_abs, _ = _pipeline(
        settings, book, matching_epub, second_transcriber
    )

    result = second_pipeline.run(_handle(book, job_id="job-asr-fail-2"))

    assert second_abs.epub_calls == 1
    assert second_abs.track_calls == []
    assert second_transcriber.calls == []
    assert [word.w for word in result.chapters[0].words] == ["другое"]


def test_pipeline_propagates_abs_failure(make_settings, make_book):
    settings = make_settings()
    book = make_book()
    abs_client = FakeAbsClient(
        book,
        b"",
        get_error=AppError(code="ITEM_NOT_FOUND", message="No such item"),
    )
    pipeline = Pipeline(
        settings, abs_client, FakeTranscriber([]), cache=_cache(settings)
    )
    handle = _handle(book, job_id="job-abs-fail")

    with pytest.raises(AppError) as exc_info:
        pipeline.run(handle)

    assert exc_info.value.code == "ITEM_NOT_FOUND"
    assert not (settings.data_dir / "tmp" / handle.job_id).exists()


def test_pipeline_cancels_between_tracks(make_settings, make_book):
    settings = make_settings()
    book = _two_track_book(make_book)
    epub_bytes = make_epub_bytes(
        [("chapter.xhtml", "<p>один два</p>")], language="ru"
    )
    handle = _handle(book, job_id="job-cancel-pipeline")
    transcriber = FakeTranscriber(
        [[("один", 0.2, 0.4)], [("два", 0.3, 0.6)]],
        detected_language="ru",
        on_call=lambda index: (
            handle.cancel_event.set() if index == 0 else None
        ),
    )
    pipeline, abs_client, _ = _pipeline(
        settings, book, epub_bytes, transcriber
    )

    with pytest.raises(AppError) as exc_info:
        pipeline.run(handle)

    assert exc_info.value.code == "CANCELLED"
    assert len(transcriber.calls) == 1
    assert not (settings.data_dir / "tmp" / handle.job_id).exists()
