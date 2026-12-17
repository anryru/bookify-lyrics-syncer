from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from app.aligner import (
    build_book_lyrics,
    normalize_token,
    validate_book_lyrics,
)
from app.errors import AppError
from app.schemas import AsrWord, AudioChapter, EpubWord

SCHEMA = json.loads(
    (
        Path(__file__).parent / "fixtures" / "booklyrics-1.0.schema.json"
    ).read_text(encoding="utf-8")
)
GENERATED_AT = datetime(2026, 12, 17, 2, 0, tzinfo=timezone.utc)


def _epub(*words: str) -> list[EpubWord]:
    return [EpubWord(w=word, norm=normalize_token(word)) for word in words]


def _asr(*rows: tuple[str, float, float]) -> list[AsrWord]:
    return [AsrWord(w=w, s=s, e=e) for w, s, e in rows]


def _chapters(*rows: tuple[int, str, float, float]) -> list[AudioChapter]:
    return [
        AudioChapter(id=chapter_id, title=title, start=start, end=end)
        for chapter_id, title, start, end in rows
    ]


def _build(
    epub_words,
    asr_words,
    *,
    chapters=None,
    book_duration=10.0,
    generated_at=GENERATED_AT,
    language="ru",
):
    if chapters is None:
        chapters = _chapters((0, "Глава 1", 0.0, book_duration))
    return build_book_lyrics(
        library_item_id="li_test",
        language=language,
        epub_words=epub_words,
        asr_words=asr_words,
        chapters=chapters,
        book_duration=book_duration,
        generated_at=generated_at,
    )


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Привет,", "привет"),
        ("ЁЖИК", "ежик"),
        ("ёлка", "елка"),
        ("«Кот»", "кот"),
        ("Straße", "strasse"),
        ("ＡＢＣ１２３", "abc123"),
        ("—", ""),
        ("123", "123"),
        ("Hello, World!", "helloworld"),
        ("foo_bar", "foobar"),
    ],
)
def test_normalize_token(raw, expected):
    assert normalize_token(raw) == expected


def test_exact_alignment_uses_absolute_asr_times_and_epub_words():
    result = _build(
        _epub("Привет", "мир"),
        _asr(("привет", 0.5, 0.8), ("мир", 0.9, 1.2)),
    )

    assert result.version == "1.0"
    assert result.libraryItemId == "li_test"
    assert result.language == "ru"
    assert result.generatedAt == GENERATED_AT
    assert len(result.chapters) == 1
    chapter = result.chapters[0]
    assert chapter.chapterId == 0
    assert chapter.chapterTitle == "Глава 1"
    assert (chapter.start, chapter.end) == (0.0, 10.0)
    assert [word.w for word in chapter.words] == ["Привет", "мир"]
    assert [(word.s, word.e) for word in chapter.words] == [(0.5, 0.8), (0.9, 1.2)]


def test_extra_asr_words_are_ignored():
    result = _build(
        _epub("один", "два", "три"),
        _asr(
            ("вступление", 0.0, 0.2),
            ("один", 0.3, 0.6),
            ("лишнее", 0.7, 0.9),
            ("два", 1.0, 1.3),
            ("три", 1.4, 1.7),
        ),
    )

    assert [word.w for word in result.chapters[0].words] == ["один", "два", "три"]
    assert result.chapters[0].words[0].s == pytest.approx(0.3)
    assert result.chapters[0].words[2].e == pytest.approx(1.7)


def test_missing_asr_words_are_interpolated_by_length():
    result = _build(
        _epub("один", "aa", "bbbb", "три"),
        _asr(("один", 0.0, 1.0), ("три", 9.0, 10.0)),
    )

    words = result.chapters[0].words
    assert [word.w for word in words] == ["один", "aa", "bbbb", "три"]
    assert (words[0].s, words[0].e) == pytest.approx((0.0, 1.0))
    assert words[1].s == pytest.approx(1.0)
    assert words[1].e == pytest.approx(1.0 + 8.0 * 2.0 / 6.0)
    assert words[2].s == pytest.approx(words[1].e)
    assert words[2].e == pytest.approx(9.0)
    assert (words[3].s, words[3].e) == pytest.approx((9.0, 10.0))


def test_head_and_tail_interpolation_uses_chapter_bounds():
    chapters = _chapters((4, "Глава", 100.0, 200.0))
    result = _build(
        _epub("голова", "один", "хвост"),
        _asr(("один", 150.0, 151.0)),
        chapters=chapters,
        book_duration=200.0,
    )

    words = result.chapters[0].words
    assert [word.w for word in words] == ["голова", "один", "хвост"]
    assert words[0].s == pytest.approx(100.0)
    assert words[0].e == pytest.approx(150.0)
    assert words[1].s == pytest.approx(150.0)
    assert words[1].e == pytest.approx(151.0)
    assert words[2].s == pytest.approx(151.0)
    assert words[2].e == pytest.approx(200.0)
    # Times are absolute, not relative to the chapter start.
    assert words[1].s == pytest.approx(150.0)


def test_multiple_head_and_tail_words_are_proportional():
    result = _build(
        _epub("aa", "bbbb", "один", "cc", "dddd"),
        _asr(("один", 5.0, 6.0)),
        chapters=_chapters((0, "Глава", 0.0, 10.0)),
        book_duration=10.0,
    )

    words = result.chapters[0].words
    assert words[0].s == pytest.approx(0.0)
    assert words[0].e == pytest.approx(5.0 * 2.0 / 6.0)
    assert words[1].s == pytest.approx(words[0].e)
    assert words[1].e == pytest.approx(5.0)
    assert words[2].s == pytest.approx(5.0)
    assert words[3].s == pytest.approx(6.0)
    assert words[3].e == pytest.approx(6.0 + 4.0 * 2.0 / 6.0)
    assert words[4].s == pytest.approx(words[3].e)
    assert words[4].e == pytest.approx(10.0)


def test_matching_ignores_case_punctuation_and_yo():
    result = _build(
        _epub("Ёж,", "пришёл!"),
        _asr(("еж", 1.0, 1.2), ("пришел", 1.3, 1.9)),
    )

    words = result.chapters[0].words
    assert [word.w for word in words] == ["Ёж,", "пришёл!"]
    assert words[0].s == pytest.approx(1.0)
    assert words[1].e == pytest.approx(1.9)


@pytest.mark.parametrize(
    "epub_words,asr_words",
    [
        (_epub("один"), _asr(("два", 0.0, 1.0))),
        (_epub("один"), _asr()),
        ([], _asr(("один", 0.0, 1.0))),
    ],
    ids=["no-match", "empty-asr", "empty-epub"],
)
def test_no_anchors_or_empty_input_is_alignment_failure(epub_words, asr_words):
    with pytest.raises(AppError) as exc_info:
        _build(epub_words, asr_words)

    assert exc_info.value.code == "ALIGNMENT_FAILED"


def test_low_coverage_one_anchor_is_still_aligned():
    words = _epub(*[f"w{i}" for i in range(10)])
    result = _build(words, _asr(("w0", 1.0, 1.2)))

    result_words = result.chapters[0].words
    assert [word.w for word in result_words] == [f"w{i}" for i in range(10)]
    assert result_words[0].s == pytest.approx(1.0)
    assert result_words[-1].e == pytest.approx(10.0)


def test_all_epub_words_are_preserved_in_order():
    result = _build(
        _epub("a", "b", "c", "d", "e"),
        _asr(("a", 0.2, 0.4), ("c", 2.0, 2.3), ("e", 4.5, 4.9)),
    )

    assert [word.w for word in result.chapters[0].words] == ["a", "b", "c", "d", "e"]


def test_empty_chapter_remains_in_output():
    chapters = _chapters(
        (0, "Первая", 0.0, 5.0),
        (1, "Пустая", 5.0, 10.0),
        (2, "Последняя", 10.0, 15.0),
    )
    result = _build(
        _epub("a", "b"),
        _asr(("a", 0.5, 0.8), ("b", 12.0, 12.4)),
        chapters=chapters,
        book_duration=15.0,
    )

    assert [chapter.chapterId for chapter in result.chapters] == [0, 1, 2]
    assert [chapter.chapterTitle for chapter in result.chapters] == [
        "Первая",
        "Пустая",
        "Последняя",
    ]
    assert result.chapters[1].words == []
    assert [word.w for word in result.chapters[0].words] == ["a"]
    assert [word.w for word in result.chapters[2].words] == ["b"]


def test_word_in_chapter_gap_goes_to_nearest_chapter_and_is_clamped():
    chapters = _chapters(
        (0, "Первая", 0.0, 2.0),
        (1, "Вторая", 5.0, 7.0),
    )
    result = _build(
        _epub("a", "b", "c"),
        _asr(("a", 0.5, 0.8), ("b", 4.0, 4.2), ("c", 5.5, 5.8)),
        chapters=chapters,
        book_duration=7.0,
    )

    assert [word.w for word in result.chapters[0].words] == ["a"]
    assert [word.w for word in result.chapters[1].words] == ["b", "c"]
    b = result.chapters[1].words[0]
    assert b.s == pytest.approx(5.0)
    assert b.e == pytest.approx(5.0)


def test_word_crossing_chapter_boundary_is_clipped_by_start():
    chapters = _chapters(
        (0, "Первая", 0.0, 5.0),
        (1, "Вторая", 5.0, 10.0),
    )
    result = _build(
        _epub("слово"),
        _asr(("слово", 4.9, 5.5)),
        chapters=chapters,
        book_duration=10.0,
    )

    assert [word.w for word in result.chapters[0].words] == ["слово"]
    assert result.chapters[1].words == []
    word = result.chapters[0].words[0]
    assert word.s == pytest.approx(4.9)
    assert word.e == pytest.approx(5.0)


def test_words_before_and_after_last_chapter_are_clamped():
    chapters = _chapters((3, "Глава", 10.0, 20.0))
    result = _build(
        _epub("a", "b"),
        _asr(("a", 5.0, 6.0), ("b", 25.0, 26.0)),
        chapters=chapters,
        book_duration=20.0,
    )

    words = result.chapters[0].words
    assert [word.w for word in words] == ["a", "b"]
    assert words[0].s == pytest.approx(10.0)
    assert words[0].e == pytest.approx(10.0)
    assert words[1].s == pytest.approx(20.0)
    assert words[1].e == pytest.approx(20.0)


def test_nonmonotonic_asr_end_times_are_repaired():
    result = _build(
        _epub("a", "b", "c"),
        _asr(("a", 0.0, 3.0), ("b", 0.5, 0.8), ("c", 1.0, 1.2)),
    )

    words = result.chapters[0].words
    assert [word.w for word in words] == ["a", "b", "c"]
    assert [word.s for word in words] == pytest.approx([0.0, 0.5, 1.0])
    assert [word.e for word in words] == pytest.approx([0.5, 0.8, 1.2])
    validate_book_lyrics(result, book_duration=10.0)


def test_nonmonotonic_asr_start_times_are_repaired():
    result = _build(
        _epub("a", "b", "c"),
        _asr(("a", 0.5, 0.8), ("b", 0.2, 0.4), ("c", 1.0, 1.2)),
    )

    words = result.chapters[0].words
    assert [word.w for word in words] == ["a", "b", "c"]
    assert [word.s for word in words] == pytest.approx([0.5, 0.5, 1.0])
    assert [word.e for word in words] == pytest.approx([0.5, 0.5, 1.2])
    validate_book_lyrics(result, book_duration=10.0)


def test_generated_at_defaults_to_utc_now():
    result = _build(
        _epub("a"),
        _asr(("a", 0.1, 0.2)),
        generated_at=None,
    )

    assert result.generatedAt.tzinfo is not None
    assert result.generatedAt.utcoffset() == timezone.utc.utcoffset(None)


def test_result_matches_json_schema_with_format_checker():
    result = _build(
        _epub("Привет", "мир"),
        _asr(("привет", 0.5, 0.8), ("мир", 0.9, 1.2)),
    )

    payload = result.model_dump(mode="json")
    assert "Привет" in json.dumps(payload, ensure_ascii=False)
    Draft202012Validator(SCHEMA, format_checker=FormatChecker()).validate(payload)


def test_validator_accepts_built_result():
    result = _build(
        _epub("a", "b"),
        _asr(("a", 0.5, 0.8), ("b", 1.0, 1.2)),
    )

    validate_book_lyrics(
        result,
        book_duration=10.0,
        expected_words=["a", "b"],
    )
