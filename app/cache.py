from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path

from app.schemas import AbsBook, BookLyrics


class ResultCache:
    """Persistent result cache keyed by the book inputs and pipeline options."""

    def __init__(
        self,
        data_dir: Path,
        *,
        model: str,
        algorithm_version: str = "v1",
    ) -> None:
        self.data_dir = Path(data_dir)
        self.model = model
        self.algorithm_version = algorithm_version
        self.cache_dir = self.data_dir / "cache"

    def fingerprint(
        self,
        book: AbsBook,
        *,
        language: str | None = None,
        default_language: str | None = None,
    ) -> str:
        ebook = {
            "format": book.ebook.format,
            "filename": book.ebook.filename,
            "path": book.ebook.path,
            "updated_at": book.ebook.updated_at,
            "size": book.ebook.size,
        }
        tracks = [
            {
                "index": track.index,
                "start_offset": track.start_offset,
                "duration": track.duration,
                "content_url": track.content_url,
                "filename": track.filename,
                "mime_type": track.mime_type,
            }
            for track in book.tracks
        ]
        chapters = [
            {
                "id": chapter.id,
                "title": chapter.title,
                "start": chapter.start,
                "end": chapter.end,
            }
            for chapter in book.chapters
        ]
        payload = {
            "algorithm_version": self.algorithm_version,
            "model": self.model,
            "library_item_id": book.library_item_id,
            "duration": book.duration,
            "updated_at": book.updated_at,
            "metadata_language": book.metadata_language,
            "ebook": ebook,
            "tracks": tracks,
            "chapters": chapters,
            "requested_language": language,
            "default_language": default_language,
        }
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _book_dir(self, library_item_id: str) -> Path:
        digest = hashlib.sha256(library_item_id.encode("utf-8")).hexdigest()
        return self.cache_dir / digest

    def _path(self, library_item_id: str, fingerprint: str) -> Path:
        return self._book_dir(library_item_id) / f"{fingerprint}.json"

    def get(
        self, library_item_id: str, fingerprint: str
    ) -> BookLyrics | None:
        path = self._path(library_item_id, fingerprint)
        try:
            raw = path.read_text(encoding="utf-8")
            return BookLyrics.model_validate_json(raw)
        except (FileNotFoundError, OSError, ValueError):
            return None

    def put(
        self,
        library_item_id: str,
        fingerprint: str,
        result: BookLyrics,
    ) -> None:
        path = self._path(library_item_id, fingerprint)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            result.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        tmp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            tmp_path.write_text(payload, encoding="utf-8")
            os.replace(tmp_path, path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
