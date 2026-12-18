from __future__ import annotations

from dataclasses import replace

from app.asr_store import AsrStore
from app.audio_chunks import AudioChunk
from app.schemas import AsrWord, AudioChapter, EbookInfo
from app.transcriber import TranscriptionResult


def _store(settings, *, model="small", device="cpu", compute_type="int8"):
    return AsrStore(
        settings.data_dir,
        model=model,
        device=device,
        compute_type=compute_type,
    )


def test_asr_store_round_trip_and_reopen(make_settings, make_book):
    settings = make_settings()
    book = make_book()
    store = _store(settings)
    fingerprint = store.fingerprint(book, language="ru")
    first = TranscriptionResult(
        words=[AsrWord("один", 0.2, 0.4), AsrWord("два", 10.5, 10.8)],
        language="ru",
    )
    second = TranscriptionResult(
        words=[AsrWord("три", 20.1, 20.4)],
        language="ru",
    )

    store.put_track(book.library_item_id, fingerprint, 0, first)
    store.put_track(book.library_item_id, fingerprint, 1, second)

    reopened = _store(settings)
    loaded_first = reopened.get_track(book.library_item_id, fingerprint, 0)
    loaded_second = reopened.get_track(book.library_item_id, fingerprint, 1)

    assert loaded_first is not None
    assert loaded_second is not None
    assert [(w.w, w.s, w.e) for w in loaded_first.words] == [
        ("один", 0.2, 0.4),
        ("два", 10.5, 10.8),
    ]
    assert loaded_first.language == "ru"
    assert [w.w for w in loaded_second.words] == ["три"]
    assert reopened.get_track(book.library_item_id, fingerprint, 2) is None
    assert reopened.get_track("li_other", fingerprint, 0) is None


def test_asr_store_round_trips_chunk_checkpoints(
    make_settings, make_book
):
    settings = make_settings()
    book = make_book()
    store = _store(settings)
    fingerprint = store.fingerprint(book, language="ru")
    chunk = AudioChunk(index=2, start=1800.0, duration=900.0)
    result = TranscriptionResult(
        words=[AsrWord("один", 1800.2, 1800.4)],
        language="ru",
    )

    store.put_chunk(
        book.library_item_id,
        fingerprint,
        0,
        chunk,
        900,
        result,
    )

    reopened = _store(settings)
    loaded = reopened.get_chunk(
        book.library_item_id, fingerprint, 0, chunk, 900
    )
    assert loaded is not None
    assert loaded.language == "ru"
    assert [(word.w, word.s, word.e) for word in loaded.words] == [
        ("один", 1800.2, 1800.4)
    ]
    assert (
        reopened.get_chunk(book.library_item_id, fingerprint, 0, chunk, 600)
        is None
    )
    assert (
        reopened.get_chunk(
            book.library_item_id,
            fingerprint,
            0,
            AudioChunk(index=3, start=2700.0, duration=900.0),
            900,
        )
        is None
    )
    assert reopened.get_track(book.library_item_id, fingerprint, 0) is None


def test_asr_store_clear_removes_only_one_fingerprint(
    make_settings, make_book
):
    settings = make_settings()
    book = make_book()
    store = _store(settings)
    ru = store.fingerprint(book, language="ru")
    en = store.fingerprint(book, language="en")
    result = TranscriptionResult(
        words=[AsrWord("один", 0.2, 0.4)], language="ru"
    )
    store.put_track(book.library_item_id, ru, 0, result)
    store.put_track(book.library_item_id, en, 0, result)

    store.clear(book.library_item_id, ru)

    assert store.get_track(book.library_item_id, ru, 0) is None
    assert store.get_track(book.library_item_id, en, 0) is not None


def test_asr_fingerprint_depends_on_audio_and_transcription_settings(
    make_settings, make_book
):
    store = _store(make_settings())
    book = make_book()
    base = store.fingerprint(book, language="ru")

    track = book.tracks[0]
    variants = [
        replace(book, updated_at="2026-12-18T00:00:00Z"),
        replace(book, duration=11.0),
        replace(book, tracks=(replace(track, duration=11.0),)),
        replace(book, tracks=(replace(track, content_url="/api/items/li_test/file/9"),)),
    ]
    for variant in variants:
        assert store.fingerprint(variant, language="ru") != base

    assert store.fingerprint(book, language="en") != base
    assert _store(make_settings(), model="medium").fingerprint(
        book, language="ru"
    ) != base
    assert _store(make_settings(), device="cuda").fingerprint(
        book, language="ru"
    ) != base
    assert _store(make_settings(), compute_type="float16").fingerprint(
        book, language="ru"
    ) != base


def test_asr_fingerprint_ignores_epub_and_chapter_metadata(
    make_settings, make_book
):
    store = _store(make_settings())
    book = make_book()
    base = store.fingerprint(book, language="ru")

    changed_chapters = replace(
        book,
        chapters=(AudioChapter(id=1, title="Другая", start=0.0, end=10.0),),
    )
    changed_ebook = replace(
        book,
        ebook=EbookInfo(
            format="epub",
            filename="new.epub",
            path="/metadata/items/li_test/new.epub",
            updated_at="2026-12-18T00:00:00Z",
            size=9999,
        ),
    )

    assert store.fingerprint(changed_chapters, language="ru") == base
    assert store.fingerprint(changed_ebook, language="ru") == base
