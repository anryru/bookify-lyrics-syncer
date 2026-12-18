from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from app.audio_chunks import AudioChunk
from app.schemas import AsrWord
from app.transcriber import TranscriptionResult


class AsrStore:
    """Durable transcription checkpoints.

    Short tracks are saved whole; long single-file tracks are saved per audio
    chunk so a retry can resume after the last completed chunk.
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

    def _chunk_path(
        self,
        library_item_id: str,
        fingerprint: str,
        position: int,
        chunk: AudioChunk,
    ) -> Path:
        if position < 0:
            raise ValueError("track position must be non-negative")
        if chunk.index < 0:
            raise ValueError("chunk index must be non-negative")
        return (
            self._book_dir(library_item_id)
            / fingerprint
            / f"track-{position}.chunk-{chunk.index}.json"
        )

    def clear(self, library_item_id: str, fingerprint: str) -> None:
        """Remove all track checkpoints for one transcription fingerprint."""

        directory = self._book_dir(library_item_id) / fingerprint
        shutil.rmtree(directory, ignore_errors=True)

    def _read_result(
        self,
        path: Path,
        *,
        metadata: dict | None = None,
    ) -> TranscriptionResult | None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if raw.get("format_version") != self.FORMAT_VERSION:
                return None
            if metadata is not None:
                for key, expected in metadata.items():
                    if key not in raw:
                        return None
                    actual = raw[key]
                    if isinstance(expected, float):
                        if abs(float(actual) - expected) > 1e-6:
                            return None
                    elif actual != expected:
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

    def _write_result(self, path: Path, payload: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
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

    @staticmethod
    def _result_payload(transcription) -> dict:
        return {
            "format_version": AsrStore.FORMAT_VERSION,
            "language": transcription.language,
            "words": [
                {"w": word.w, "s": word.s, "e": word.e}
                for word in transcription.words
            ],
        }

    def get_track(
        self,
        library_item_id: str,
        fingerprint: str,
        position: int,
    ) -> TranscriptionResult | None:
        return self._read_result(
            self._track_path(library_item_id, fingerprint, position)
        )

    def put_track(
        self,
        library_item_id: str,
        fingerprint: str,
        position: int,
        transcription,
    ) -> None:
        self._write_result(
            self._track_path(library_item_id, fingerprint, position),
            self._result_payload(transcription),
        )

    def get_chunk(
        self,
        library_item_id: str,
        fingerprint: str,
        position: int,
        chunk: AudioChunk,
        chunk_seconds: int,
    ) -> TranscriptionResult | None:
        return self._read_result(
            self._chunk_path(
                library_item_id,
                fingerprint,
                position,
                chunk,
            ),
            metadata={
                "chunk_seconds": int(chunk_seconds),
                "start": float(chunk.start),
                "duration": float(chunk.duration),
            },
        )

    def put_chunk(
        self,
        library_item_id: str,
        fingerprint: str,
        position: int,
        chunk: AudioChunk,
        chunk_seconds: int,
        transcription,
    ) -> None:
        payload = self._result_payload(transcription)
        payload.update(
            {
                "chunk_seconds": int(chunk_seconds),
                "start": float(chunk.start),
                "duration": float(chunk.duration),
            }
        )
        self._write_result(
            self._chunk_path(
                library_item_id,
                fingerprint,
                position,
                chunk,
            ),
            payload,
        )
