from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True, slots=True)
class EpubWord:
    w: str
    norm: str


@dataclass(frozen=True, slots=True)
class AsrWord:
    w: str
    s: float
    e: float


@dataclass(frozen=True, slots=True)
class EbookInfo:
    format: str
    filename: str
    path: str
    updated_at: str | None = None
    size: int | None = None


@dataclass(frozen=True, slots=True)
class TrackInfo:
    index: int
    start_offset: float
    duration: float
    content_url: str
    filename: str | None = None
    mime_type: str | None = None


@dataclass(frozen=True, slots=True)
class AudioChapter:
    id: int
    title: str
    start: float
    end: float


@dataclass(frozen=True, slots=True)
class AbsBook:
    library_item_id: str
    duration: float
    ebook: EbookInfo
    tracks: tuple[TrackInfo, ...] = field(default_factory=tuple)
    chapters: tuple[AudioChapter, ...] = field(default_factory=tuple)
    metadata_language: str | None = None
    updated_at: str | None = None


class JobError(BaseModel):
    code: str
    message: str


class JobRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    job_id: str
    library_item_id: str
    status: str = "queued"
    progress: float | None = None
    error: JobError | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    force: bool = False
    language: str | None = None


class JobCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    libraryItemId: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_-]{1,128}$",
    )
    force: bool = False
    language: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$",
    )


class LyricsWord(BaseModel):
    w: str
    s: float
    e: float


class LyricsChapter(BaseModel):
    chapterId: int
    chapterTitle: str
    start: float
    end: float
    words: list[LyricsWord]


class BookLyrics(BaseModel):
    version: Literal["1.0"] = "1.0"
    libraryItemId: str
    language: str
    generatedAt: datetime
    chapters: list[LyricsChapter]
