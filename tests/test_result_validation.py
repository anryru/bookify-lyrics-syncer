from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from app.aligner import validate_book_lyrics
from app.errors import AppError
from app.schemas import BookLyrics, LyricsChapter, LyricsWord

SCHEMA = json.loads(
    (
        Path(__file__).parent / "fixtures" / "booklyrics-1.0.schema.json"
    ).read_text(encoding="utf-8")
)


def _word(w="слово", s=0.5, e=0.8) -> LyricsWord:
    return LyricsWord(w=w, s=s, e=e)


def _chapter(
    *,
    chapter_id=0,
    title="Глава 1",
    start=0.0,
    end=10.0,
    words=None,
) -> LyricsChapter:
    return LyricsChapter(
        chapterId=chapter_id,
        chapterTitle=title,
        start=start,
        end=end,
        words=words if words is not None else [_word()],
    )


def _result(
    *,
    chapters=None,
    language="ru",
    library_item_id="li_test",
    generated_at=None,
) -> BookLyrics:
    return BookLyrics(
        version="1.0",
        libraryItemId=library_item_id,
        language=language,
        generatedAt=generated_at or datetime(2026, 12, 17, 2, 0, tzinfo=timezone.utc),
        chapters=chapters if chapters is not None else [_chapter()],
    )


def _assert_invalid(result, **kwargs):
    with pytest.raises(AppError) as exc_info:
        validate_book_lyrics(result, **kwargs)
    assert exc_info.value.code == "ALIGNMENT_FAILED"
    return exc_info.value


def test_valid_result_is_accepted():
    validate_book_lyrics(_result(), book_duration=10.0, expected_words=["слово"])


def test_empty_chapter_list_is_rejected():
    _assert_invalid(_result(chapters=[]), book_duration=10.0)


def test_empty_words_are_rejected():
    _assert_invalid(
        _result(chapters=[_chapter(words=[])]),
        book_duration=10.0,
    )


@pytest.mark.parametrize("chapter_title", ["", "   "])
def test_empty_chapter_title_is_rejected(chapter_title):
    _assert_invalid(
        _result(chapters=[_chapter(title=chapter_title)]),
        book_duration=10.0,
    )


def test_chapter_start_after_end_is_rejected():
    _assert_invalid(
        _result(chapters=[_chapter(start=8.0, end=2.0)]),
        book_duration=10.0,
    )


def test_chapters_must_be_sorted_and_not_overlap():
    chapters = [
        _chapter(chapter_id=0, title="A", start=0.0, end=6.0),
        _chapter(chapter_id=1, title="B", start=5.0, end=10.0),
    ]
    _assert_invalid(_result(chapters=chapters), book_duration=10.0)

    chapters = [
        _chapter(chapter_id=1, title="B", start=5.0, end=10.0),
        _chapter(chapter_id=0, title="A", start=0.0, end=5.0),
    ]
    _assert_invalid(_result(chapters=chapters), book_duration=10.0)


def test_chapter_outside_book_duration_is_rejected():
    _assert_invalid(
        _result(chapters=[_chapter(end=11.0)]),
        book_duration=10.0,
    )


def test_word_outside_chapter_bounds_is_rejected():
    chapter = _chapter(words=[_word(s=10.0, e=10.5)])
    _assert_invalid(_result(chapters=[chapter]), book_duration=10.0)


def test_word_with_invalid_interval_is_rejected():
    chapter = _chapter(words=[_word(s=2.0, e=1.0)])
    _assert_invalid(_result(chapters=[chapter]), book_duration=10.0)


def test_word_with_whitespace_is_rejected():
    chapter = _chapter(words=[_word(w="два слова")])
    _assert_invalid(_result(chapters=[chapter]), book_duration=10.0)


def test_word_timestamps_must_be_monotonic_within_chapter():
    chapter = _chapter(
        words=[
            _word("a", 1.0, 1.2),
            _word("b", 0.9, 1.1),
        ]
    )
    _assert_invalid(_result(chapters=[chapter]), book_duration=10.0)


def test_negative_timestamps_are_rejected():
    chapter = _chapter(words=[_word(s=-0.1, e=0.5)])
    _assert_invalid(_result(chapters=[chapter]), book_duration=10.0)


def test_empty_language_and_library_id_are_rejected():
    _assert_invalid(_result(language=""), book_duration=10.0)
    _assert_invalid(_result(library_item_id=""), book_duration=10.0)


def test_naive_generated_at_is_rejected():
    _assert_invalid(
        _result(generated_at=datetime(2026, 12, 17, 2, 0)),
        book_duration=10.0,
    )


def test_expected_words_must_match_exactly():
    result = _result(
        chapters=[_chapter(words=[_word("a", 0.1, 0.2), _word("b", 0.3, 0.4)])]
    )

    _assert_invalid(result, book_duration=10.0, expected_words=["a"])
    _assert_invalid(result, book_duration=10.0, expected_words=["a", "c"])
    _assert_invalid(result, book_duration=10.0, expected_words=["a", "b", "c"])


def test_schema_accepts_some_results_that_custom_validator_rejects():
    # JSON Schema intentionally stops at structure and types. Cross-field
    # invariants such as e >= s cannot be expressed there.
    invalid = _result(chapters=[_chapter(words=[_word(s=2.0, e=1.0)])])
    payload = invalid.model_dump(mode="json")

    assert Draft202012Validator(SCHEMA).is_valid(payload)

    with pytest.raises(AppError) as exc_info:
        validate_book_lyrics(invalid, book_duration=10.0)
    assert exc_info.value.code == "ALIGNMENT_FAILED"


def test_schema_rejects_whitespace_word_and_empty_chapter_list():
    schema = Draft202012Validator(SCHEMA, format_checker=FormatChecker())

    whitespace = _result(
        chapters=[_chapter(words=[_word(w="two words")])]
    ).model_dump(mode="json")
    assert not schema.is_valid(whitespace)

    no_chapters = _result(chapters=[]).model_dump(mode="json")
    assert not schema.is_valid(no_chapters)
