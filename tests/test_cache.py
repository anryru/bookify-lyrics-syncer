from __future__ import annotations

from dataclasses import replace

import pytest

from app.cache import ResultCache
from app.schemas import AudioChapter, EbookInfo


def _cache(settings, *, model="small", algorithm_version="v1"):
    return ResultCache(
        settings.data_dir,
        model=model,
        algorithm_version=algorithm_version,
    )


def _fingerprint(cache, book, *, language=None, default_language=None):
    return cache.fingerprint(
        book,
        language=language,
        default_language=default_language,
    )


def test_cache_put_get_and_reopen(make_settings, make_book, make_result):
    settings = make_settings()
    book = make_book(library_item_id="li_cache")
    result = make_result("li_cache")
    cache = _cache(settings)
    key = _fingerprint(cache, book, language="ru")

    cache.put(book.library_item_id, key, result)

    reopened = _cache(settings)
    loaded = reopened.get(book.library_item_id, key)
    assert loaded is not None
    assert loaded.libraryItemId == "li_cache"
    assert [word.w for word in loaded.chapters[0].words] == ["Привет", "мир"]
    assert reopened.get(book.library_item_id, "not-the-key") is None
    assert reopened.get("li_other", key) is None


def test_fingerprint_is_stable_for_same_inputs(make_settings, make_book):
    book = make_book()
    cache = _cache(make_settings())

    first = _fingerprint(cache, book, language="ru", default_language=None)
    second = _fingerprint(cache, book, language="ru", default_language=None)

    assert first == second
    assert isinstance(first, str) and first


def test_fingerprint_changes_with_item_update_and_epub(make_settings, make_book):
    book = make_book()
    cache = _cache(make_settings())
    base = _fingerprint(cache, book)

    updated = replace(book, updated_at="2026-12-18T00:00:00Z")
    assert _fingerprint(cache, updated) != base

    ebook_updated = replace(
        book,
        ebook=replace(book.ebook, updated_at="2026-12-18T00:00:00Z"),
    )
    assert _fingerprint(cache, ebook_updated) != base

    ebook_resized = replace(book, ebook=replace(book.ebook, size=9999))
    assert _fingerprint(cache, ebook_resized) != base

    new_ebook = replace(
        book,
        ebook=EbookInfo(
            format="epub",
            filename="other.epub",
            path="/metadata/items/li_test/other.epub",
            updated_at=book.ebook.updated_at,
            size=book.ebook.size,
        ),
    )
    assert _fingerprint(cache, new_ebook) != base


def test_fingerprint_changes_with_tracks(make_settings, make_book):
    book = make_book()
    cache = _cache(make_settings())
    base = _fingerprint(cache, book)
    track = book.tracks[0]

    variants = [
        replace(book, tracks=(replace(track, start_offset=1.0),)),
        replace(book, tracks=(replace(track, duration=11.0),)),
        replace(book, tracks=(replace(track, content_url="/api/items/li_test/file/9"),)),
        replace(book, tracks=(replace(track, filename="other.mp3"),)),
        replace(book, duration=11.0),
    ]
    for variant in variants:
        assert _fingerprint(cache, variant) != base

    extra = replace(book, tracks=(track, replace(track, index=1, start_offset=10.0)))
    assert _fingerprint(cache, extra) != base


def test_fingerprint_changes_with_chapters(make_settings, make_book):
    book = make_book()
    cache = _cache(make_settings())
    base = _fingerprint(cache, book)
    chapter = book.chapters[0]

    variants = [
        replace(book, chapters=(replace(chapter, id=5),)),
        replace(book, chapters=(replace(chapter, title="Другая глава"),)),
        replace(book, chapters=(replace(chapter, start=1.0),)),
        replace(book, chapters=(replace(chapter, end=9.0),)),
        replace(
            book,
            chapters=(
                chapter,
                AudioChapter(id=1, title="Глава 2", start=5.0, end=10.0),
            ),
        ),
    ]
    for variant in variants:
        assert _fingerprint(cache, variant) != base


@pytest.mark.parametrize(
    "kwargs",
    [
        {"language": None, "default_language": None},
        {"language": "en", "default_language": None},
        {"language": None, "default_language": "fr"},
        {"language": "ru", "default_language": "fr"},
    ],
)
def test_fingerprint_changes_with_language_inputs(
    make_settings, make_book, kwargs
):
    book = make_book()
    cache = _cache(make_settings())
    base = _fingerprint(cache, book, language="ru", default_language=None)
    assert _fingerprint(cache, book, **kwargs) != base


def test_fingerprint_changes_with_media_language(make_settings, make_book):
    book = make_book(language="ru")
    cache = _cache(make_settings())
    base = _fingerprint(cache, book)
    assert _fingerprint(cache, replace(book, metadata_language="en")) != base


def test_fingerprint_changes_with_model_and_algorithm_version(
    make_settings, make_book
):
    book = make_book()
    settings = make_settings()
    base = _fingerprint(_cache(settings), book)
    assert _fingerprint(_cache(settings, model="medium"), book) != base
    assert _fingerprint(_cache(settings, algorithm_version="v2"), book) != base
