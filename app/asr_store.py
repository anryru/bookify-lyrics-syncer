from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from app.schemas import AsrWord
from app.transcriber import TranscriptionResult


class AsrStore:
    """Durable per-track transcription checkpoints.

    Transcription is by far the most expensive stage.  Keeping each completed
    track on disk lets a retry reuse finished tracks if alignment or a later
    stage fails, or if the container restarts mid-book.
    """

    FORMAT_VERSION = 1

    def __init__(
        self,
        data_dir: Path,
        *,
        model: str,
        device: str = "cpu",
        compute_type: str = "int8",
    ) -> None:
        self.data_dir = Path(data_dir)
        self.model = model
        self.device = device
        self.compute_type = compute_type
        self.asr_dir = self.data_dir / "asr"

    def fingerprint(self, book, *, language: str | None = None) -> str:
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
        payload = {
            "format_version": self.FORMAT_VERSION,
            "model": self.model,
            "device": self.device,
            "compute_type": self.compute_type,
            "language": language,
            "library_item_id": book.library_item_id,
            "duration": book.duration,
            "updated_at": book.updated_at,
            "tracks": tracks,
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
        return self.asr_dir / digest

    def _track_path(
        self, library_item_id: str, fingerprint: str, position: int
    ) -> Path:
        if position < 0:
            raise ValueError("track position must be non-negative")
        return (
            self._book_dir(library_item_id)
            / fingerprint
            / f"track-{position}.json"
        )

    def clear(self, library_item_id: str, fingerprint: str) -> None:
        """Remove all track checkpoints for one transcription fingerprint."""

        directory = self._book_dir(library_item_id) / fingerprint
        shutil.rmtree(directory, ignore_errors=True)

    def get_track(
        self,
        library_item_id: str,
        fingerprint: str,
        position: int,
    ) -> TranscriptionResult | None:
        path = self._track_path(library_item_id, fingerprint, position)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if raw.get("format_version") != self.FORMAT_VERSION:
                return None
            words = [
                AsrWord(
                    w=str(item["w"]),
                    s=float(item["s"]),
                    e=float(item["e"]),
                )
                for item in raw["words"]
            ]
            language = raw.get("language")
            if language is not None:
                language = str(language)
            return TranscriptionResult(words=words, language=language)
        except (FileNotFoundError, OSError, ValueError, KeyError, TypeError):
            return None

    def put_track(
        self,
        library_item_id: str,
        fingerprint: str,
        position: int,
        transcription,
    ) -> None:
        path = self._track_path(library_item_id, fingerprint, position)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "format_version": self.FORMAT_VERSION,
            "language": transcription.language,
            "words": [
                {"w": word.w, "s": word.s, "e": word.e}
                for word in transcription.words
            ],
        }
        data = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        fd, temporary_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)
