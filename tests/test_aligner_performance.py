from __future__ import annotations

import os
import time
from datetime import datetime, timezone

import pytest

from app.aligner import build_book_lyrics
from app.schemas import AsrWord, AudioChapter, EpubWord

pytestmark = [
    pytest.mark.performance,
    pytest.mark.skipif(
        os.environ.get("RUN_PERF_TESTS") != "1",
        reason="set RUN_PERF_TESTS=1 to run alignment performance checks",
    ),
]


def test_alignment_scales_to_tens_of_thousands_of_words():
    token_count = 50_000
    words = [f"слово{i}" for i in range(token_count)]

    epub_words = [EpubWord(w=word, norm=word) for word in words]
    asr_words = []
    for position, word in enumerate(words):
        if position % 97 == 0:
            continue
        start = position * 0.1
        asr_words.append(AsrWord(w=word, s=start, e=start + 0.08))
        if position % 501 == 0:
            asr_words.append(
                AsrWord(w="лишнее", s=start + 0.02, e=start + 0.03)
            )

    started = time.monotonic()
    result = build_book_lyrics(
        library_item_id="li_perf",
        language="ru",
        epub_words=epub_words,
        asr_words=asr_words,
        chapters=[AudioChapter(id=0, title="Глава 1", start=0.0, end=token_count * 0.1)],
        book_duration=token_count * 0.1,
        generated_at=datetime(2026, 12, 17, 2, 0, tzinfo=timezone.utc),
    )
    elapsed = time.monotonic() - started

    assert len(result.chapters[0].words) == token_count
    assert elapsed < 30.0, f"alignment took {elapsed:.2f}s for {token_count} words"
