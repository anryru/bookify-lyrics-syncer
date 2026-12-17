from __future__ import annotations

import atexit
import os
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tests.support import ABS_KEY, SYNCER_KEY

# Required settings must exist before test modules import ``app.main`` because
# the production module exposes a module-level FastAPI application.
_BOOTSTRAP_DIR = Path(tempfile.mkdtemp(prefix="bookify-lyrics-tests-"))
atexit.register(shutil.rmtree, _BOOTSTRAP_DIR, ignore_errors=True)

os.environ["ABS_URL"] = "http://abs.test"
os.environ["ABS_API_KEY"] = ABS_KEY
os.environ["BOOKIFY_SYNCER_API_KEY"] = SYNCER_KEY
os.environ["WHISPER_MODEL"] = "tiny"
os.environ["WHISPER_DEVICE"] = "cpu"
os.environ["WHISPER_COMPUTE_TYPE"] = "int8"
os.environ["WHISPER_MODEL_DIR"] = str(_BOOTSTRAP_DIR / "models")
os.environ["DATA_DIR"] = str(_BOOTSTRAP_DIR / "data")
os.environ["PORT"] = "8787"
os.environ["MAX_CONCURRENT_JOBS"] = "1"
os.environ.pop("WHISPER_LANGUAGE", None)


@pytest.fixture
def make_settings(tmp_path):
    """Factory for isolated Settings instances.

    The application imports are deliberately lazy so that a missing module only
    fails tests that actually need that module.
    """

    def _make(**overrides):
        from app.config import Settings

        data_dir = Path(
            overrides.pop("data_dir", tmp_path / f"data-{uuid.uuid4().hex}")
        )
        model_dir = Path(
            overrides.pop(
                "whisper_model_dir", tmp_path / f"models-{uuid.uuid4().hex}"
            )
        )
        values = {
            "abs_url": "http://abs.test",
            "abs_api_key": ABS_KEY,
            "bookify_syncer_api_key": SYNCER_KEY,
            "whisper_model": "tiny",
            "whisper_device": "cpu",
            "whisper_compute_type": "int8",
            "whisper_model_dir": model_dir,
            "whisper_language": None,
            "data_dir": data_dir,
            "port": 8787,
            "max_concurrent_jobs": 1,
        }
        values.update(overrides)
        return Settings(_env_file=None, **values)

    return _make


@pytest.fixture
def settings(make_settings):
    return make_settings()


@pytest.fixture
def make_result():
    """Factory for a small schema- and invariant-valid result."""

    def _make(library_item_id: str = "li_test", *, language: str = "ru"):
        from app.schemas import BookLyrics, LyricsChapter, LyricsWord

        return BookLyrics(
            version="1.0",
            libraryItemId=library_item_id,
            language=language,
            generatedAt=datetime(2026, 12, 17, 2, 0, tzinfo=timezone.utc),
            chapters=[
                LyricsChapter(
                    chapterId=0,
                    chapterTitle="Глава 1",
                    start=0.0,
                    end=10.0,
                    words=[
                        LyricsWord(w="Привет", s=0.5, e=0.8),
                        LyricsWord(w="мир", s=0.9, e=1.2),
                    ],
                )
            ],
        )

    return _make


@pytest.fixture
def make_book():
    """Factory for an AbsBook with valid audio, EPUB and one chapter."""

    def _make(
        *,
        library_item_id: str = "li_test",
        language: str | None = "ru",
        duration: float = 10.0,
        tracks=None,
        chapters=None,
        ebook=None,
        updated_at: str = "2026-12-17T00:00:00Z",
    ):
        from app.schemas import AbsBook, AudioChapter, EbookInfo, TrackInfo

        if ebook is None:
            ebook = EbookInfo(
                format="epub",
                filename="book.epub",
                path="/metadata/items/li_test/book.epub",
                updated_at="2026-12-17T00:00:00Z",
                size=1234,
            )
        if tracks is None:
            tracks = (
                TrackInfo(
                    index=0,
                    start_offset=0.0,
                    duration=duration,
                    content_url="/api/items/li_test/file/0",
                    filename="part1.mp3",
                    mime_type="audio/mpeg",
                ),
            )
        if chapters is None:
            chapters = (AudioChapter(id=0, title="Глава 1", start=0.0, end=duration),)
        return AbsBook(
            library_item_id=library_item_id,
            duration=duration,
            ebook=ebook,
            tracks=tuple(tracks),
            chapters=tuple(chapters),
            metadata_language=language,
            updated_at=updated_at,
        )

    return _make


@pytest.fixture
def epub_file(tmp_path):
    """Write an EPUB from the shared builder and return its path."""

    counter = iter(range(1000))

    def _write(documents, **kwargs):
        from tests.support import make_epub_bytes

        path = tmp_path / f"book-{next(counter)}.epub"
        path.write_bytes(make_epub_bytes(documents, **kwargs))
        return path

    return _write
