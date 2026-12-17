from __future__ import annotations

import math
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Sequence

from app.errors import AppError
from app.schemas import (
    AsrWord,
    AudioChapter,
    BookLyrics,
    EpubWord,
    LyricsChapter,
    LyricsWord,
)
from app.textnorm import normalize_language, normalize_token

__all__ = [
    "build_book_lyrics",
    "normalize_token",
    "normalize_language",
    "validate_book_lyrics",
]


def _alignment_failed(message: str) -> AppError:
    return AppError(code="ALIGNMENT_FAILED", message=message)


def _chapter_for_time(time_value: float, chapters: Sequence[AudioChapter]) -> int:
    """Pick the chapter containing a time, or the nearest chapter in a gap."""

    if not chapters:
        raise _alignment_failed("No chapters available for alignment")

    if time_value <= chapters[0].start:
        return 0
    if time_value >= chapters[-1].end:
        return len(chapters) - 1

    for index, chapter in enumerate(chapters):
        if chapter.start <= time_value < chapter.end:
            return index
        if time_value < chapter.start and index > 0:
            previous = chapters[index - 1]
            distance_to_previous = time_value - previous.end
            distance_to_next = chapter.start - time_value
            if distance_to_previous <= distance_to_next:
                return index - 1
            return index
    return len(chapters) - 1


def _normalize_word_timings(
    words: Sequence[LyricsWord],
    chapter: AudioChapter,
) -> list[LyricsWord]:
    """Bound words to their chapter and make word intervals monotonic.

    Whisper word end timestamps can occasionally overlap the next word or
    arrive slightly out of order.  Rejecting the whole multi-hour result for
    that is not useful; repair the boundaries instead while keeping every
    original EPUB token and its start time order.
    """

    if not words:
        return []

    normalized: list[LyricsWord] = []
    previous_start = chapter.start
    for word in words:
        start = min(max(word.s, chapter.start), chapter.end)
        start = max(start, previous_start)
        start = min(start, chapter.end)
        end = min(max(word.e, chapter.start), chapter.end)
        end = max(end, start)
        normalized.append(LyricsWord(w=word.w, s=start, e=end))
        previous_start = start

    for current, following in zip(normalized, normalized[1:]):
        if current.e > following.s:
            current.e = following.s

    last = normalized[-1]
    last.e = max(last.s, min(last.e, chapter.end))
    return normalized


def _distribute(
    epub_words: Sequence[EpubWord],
    indices: Sequence[int],
    start: float,
    end: float,
    times: list[tuple[float, float] | None],
) -> None:
    if not indices:
        return
    if end < start:
        end = start
    weights = [max(len(epub_words[index].norm), 1) for index in indices]
    total_weight = sum(weights)
    cursor = start
    for index, weight in zip(indices, weights):
        duration = (end - start) * (weight / total_weight)
        times[index] = (cursor, cursor + duration)
        cursor += duration


def validate_book_lyrics(
    result: BookLyrics,
    *,
    book_duration: float | None = None,
    expected_words: Sequence[str] | None = None,
) -> None:
    """Validate all result invariants that JSON Schema cannot express."""

    if not result.chapters:
        raise _alignment_failed("Result has no chapters")
    if not result.libraryItemId:
        raise _alignment_failed("Result has no libraryItemId")
    if not result.language:
        raise _alignment_failed("Result has no language")
    if result.generatedAt.tzinfo is None:
        raise _alignment_failed("generatedAt must contain a timezone")
    if book_duration is not None:
        if not math.isfinite(book_duration) or book_duration < 0:
            raise _alignment_failed("book_duration must be a non-negative number")

    total_words = 0
    previous_chapter_end: float | None = None
    collected: list[str] = []

    for chapter in result.chapters:
        if not chapter.chapterTitle.strip():
            raise _alignment_failed("Chapter title must not be empty")
        if not math.isfinite(chapter.start) or not math.isfinite(chapter.end):
            raise _alignment_failed("Chapter times must be finite")
        if chapter.start < 0 or chapter.end < chapter.start:
            raise _alignment_failed("Chapter interval is invalid")
        if book_duration is not None and chapter.end > book_duration:
            raise _alignment_failed("Chapter exceeds book duration")
        if previous_chapter_end is not None and chapter.start < previous_chapter_end:
            raise _alignment_failed("Chapters overlap")

        previous_s: float | None = None
        previous_e: float | None = None
        for word in chapter.words:
            total_words += 1
            collected.append(word.w)
            if not word.w or any(char.isspace() for char in word.w):
                raise _alignment_failed("Words must be non-empty and contain no whitespace")
            if not math.isfinite(word.s) or not math.isfinite(word.e):
                raise _alignment_failed("Word times must be finite")
            if word.s < 0 or word.e < word.s:
                raise _alignment_failed("Word interval is invalid")
            if word.s < chapter.start or word.e > chapter.end:
                raise _alignment_failed("Word is outside its chapter")
            if previous_s is not None and word.s < previous_s:
                raise _alignment_failed("Word start times are not monotonic")
            if previous_e is not None and word.e < previous_e:
                raise _alignment_failed("Word end times are not monotonic")
            previous_s = word.s
            previous_e = word.e

        previous_chapter_end = chapter.end

    if total_words == 0:
        raise _alignment_failed("Result contains no words")
    if expected_words is not None and collected != list(expected_words):
        raise _alignment_failed("Result words do not match EPUB words")


def build_book_lyrics(
    *,
    library_item_id: str,
    language: str,
    epub_words: Sequence[EpubWord],
    asr_words: Sequence[AsrWord],
    chapters: Sequence[AudioChapter],
    book_duration: float,
    generated_at: datetime | None = None,
) -> BookLyrics:
    """Align EPUB tokens to ASR timestamps and assemble chapter lyrics."""

    chapters = list(chapters)
    epub_words = list(epub_words)
    asr_words = list(asr_words)

    if not chapters:
        raise _alignment_failed("No chapters available for alignment")
    if not epub_words or not asr_words:
        raise _alignment_failed("No text or no transcription words to align")

    # Empty normalized forms are preserved as output tokens but cannot anchor
    # matching. SequenceMatcher works on filtered normalized sequences.
    epub_indices = [i for i, word in enumerate(epub_words) if word.norm]
    asr_normalized = [normalize_token(word.w) for word in asr_words]
    asr_indices = [i for i, value in enumerate(asr_normalized) if value]
    if not epub_indices or not asr_indices:
        raise _alignment_failed("No alignable tokens")

    matcher = SequenceMatcher(
        None,
        [epub_words[i].norm for i in epub_indices],
        [asr_normalized[i] for i in asr_indices],
        autojunk=False,
    )

    anchors: dict[int, tuple[float, float]] = {}
    for block in matcher.get_matching_blocks():
        for offset in range(block.size):
            epub_index = epub_indices[block.a + offset]
            asr_index = asr_indices[block.b + offset]
            anchor = asr_words[asr_index]
            anchors[epub_index] = (anchor.s, max(anchor.e, anchor.s))

    if not anchors:
        raise _alignment_failed("No anchors between EPUB text and transcription")

    times: list[tuple[float, float] | None] = [None] * len(epub_words)
    for index, value in anchors.items():
        times[index] = value

    anchor_indices = sorted(anchors)

    first_index = anchor_indices[0]
    first_anchor_start = anchors[first_index][0]
    first_chapter = chapters[_chapter_for_time(first_anchor_start, chapters)]
    _distribute(
        epub_words,
        list(range(0, first_index)),
        first_chapter.start,
        first_anchor_start,
        times,
    )

    last_index = anchor_indices[-1]
    last_anchor_end = anchors[last_index][1]
    last_chapter = chapters[_chapter_for_time(last_anchor_end, chapters)]
    _distribute(
        epub_words,
        list(range(last_index + 1, len(epub_words))),
        last_anchor_end,
        last_chapter.end,
        times,
    )

    for left, right in zip(anchor_indices, anchor_indices[1:]):
        if right - left <= 1:
            continue
        start = anchors[left][1]
        end = anchors[right][0]
        _distribute(
            epub_words,
            list(range(left + 1, right)),
            start,
            end,
            times,
        )

    grouped: dict[int, list[LyricsWord]] = {
        index: [] for index in range(len(chapters))
    }
    for index, word in enumerate(epub_words):
        value = times[index]
        if value is None:
            continue
        start, end = value
        if end < start:
            end = start
        chapter_index = _chapter_for_time(start, chapters)
        chapter = chapters[chapter_index]
        clamped_start = min(max(start, chapter.start), chapter.end)
        clamped_end = min(max(end, chapter.start), chapter.end)
        grouped[chapter_index].append(
            LyricsWord(w=word.w, s=clamped_start, e=clamped_end)
        )

    result_chapters = [
        LyricsChapter(
            chapterId=chapter.id,
            chapterTitle=chapter.title.strip() or f"Part {index + 1}",
            start=chapter.start,
            end=chapter.end,
            words=_normalize_word_timings(grouped[index], chapter),
        )
        for index, chapter in enumerate(chapters)
    ]
    result = BookLyrics(
        version="1.0",
        libraryItemId=library_item_id,
        language=language,
        generatedAt=generated_at or datetime.now(timezone.utc),
        chapters=result_chapters,
    )
    validate_book_lyrics(
        result,
        book_duration=book_duration,
        expected_words=[word.w for word in epub_words],
    )
    return result
