from __future__ import annotations

import logging
import math
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urljoin, urlsplit

import httpx

from app.errors import AppError
from app.schemas import AbsBook, AudioChapter, EbookInfo, TrackInfo

_RETRY_STATUSES = {500, 502, 503, 504}

# HTTPX logs full request URLs at INFO level. File URLs can contain a fallback
# ``token=`` query parameter, so request logging must not emit those URLs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class AbsClient:
    """Read-only Audiobookshelf client with streaming downloads."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 60.0,
        retry_delay: float = 0.5,
        max_epub_bytes: int = 1024 * 1024 * 1024,
        max_track_bytes: int = 4 * 1024 * 1024 * 1024,
        max_attempts: int = 3,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.retry_delay = retry_delay
        self.max_epub_bytes = max_epub_bytes
        self.max_track_bytes = max_track_bytes
        self.max_attempts = max_attempts
        self._client = httpx.Client(
            transport=transport,
            timeout=timeout,
            follow_redirects=False,
        )

    def __enter__(self) -> "AbsClient":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _sleep(self) -> None:
        if self.retry_delay > 0:
            time.sleep(self.retry_delay)

    def _same_origin(self, url: str) -> bool:
        def origin(value: str):
            parsed = urlsplit(value)
            port = parsed.port
            if port is None:
                port = 443 if parsed.scheme == "https" else 80
            return parsed.scheme.lower(), (parsed.hostname or "").lower(), port

        return origin(self.base_url) == origin(url)

    def _auth_headers(self, url: str) -> dict[str, str]:
        if self._same_origin(url):
            return {"Authorization": f"Bearer {self.api_key}"}
        return {}

    def _url_with_token(self, url: str) -> str:
        target = httpx.URL(url)
        if "token" in target.params:
            return str(target)
        return str(target.copy_merge_params({"token": self.api_key}))

    def _request_with_retries(
        self, url: str, *, headers: dict[str, str]
    ) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(self.max_attempts):
            try:
                response = self._client.get(url, headers=headers)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt + 1 < self.max_attempts:
                    self._sleep()
                    continue
                raise AppError(
                    code="ABS_UNAVAILABLE",
                    message="Audiobookshelf is unavailable",
                ) from exc
            if (
                response.status_code in _RETRY_STATUSES
                and attempt + 1 < self.max_attempts
            ):
                self._sleep()
                continue
            return response
        raise AppError(
            code="ABS_UNAVAILABLE",
            message="Audiobookshelf is unavailable",
        ) from last_error

    def get_item(self, library_item_id: str) -> AbsBook:
        url = (
            f"{self.base_url}/api/items/"
            f"{quote(library_item_id, safe='')}?expanded=1"
        )
        response = self._request_with_retries(
            url, headers=self._auth_headers(url)
        )

        if response.status_code == 404:
            raise AppError(
                code="ITEM_NOT_FOUND",
                message="Library item was not found in Audiobookshelf",
            )
        if response.status_code in {401, 403}:
            raise AppError(
                code="ABS_UNAUTHORIZED",
                message="Audiobookshelf rejected the API key",
            )
        if not response.is_success:
            raise AppError(
                code="ABS_UNAVAILABLE",
                message="Audiobookshelf returned an error",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise AppError(
                code="ABS_UNAVAILABLE",
                message="Audiobookshelf returned invalid JSON",
            ) from exc
        return self._parse_item(payload, library_item_id)

    def _parse_item(self, payload: Any, library_item_id: str) -> AbsBook:
        if not isinstance(payload, dict):
            raise AppError(
                code="NO_EPUB",
                message="Audiobookshelf item is not a book",
            )
        if payload.get("mediaType") != "book":
            raise AppError(
                code="NO_EPUB",
                message="Library item is not a book",
            )
        media = payload.get("media")
        if not isinstance(media, dict):
            raise AppError(
                code="NO_EPUB",
                message="Library item has no ebook",
            )

        ebook = self._parse_ebook(media.get("ebookFile"))
        tracks, book_duration = self._parse_tracks(media)
        chapters = self._parse_chapters(
            media.get("chapters"), tracks, book_duration
        )
        metadata = media.get("metadata")
        language = None
        if isinstance(metadata, dict):
            raw_language = metadata.get("language")
            if isinstance(raw_language, str) and raw_language.strip():
                language = raw_language
        updated_at = payload.get("updatedAt")
        if updated_at is not None:
            updated_at = str(updated_at)

        return AbsBook(
            library_item_id=library_item_id,
            duration=book_duration,
            ebook=ebook,
            tracks=tuple(tracks),
            chapters=tuple(chapters),
            metadata_language=language,
            updated_at=updated_at,
        )

    def _parse_ebook(self, raw: Any) -> EbookInfo:
        if not isinstance(raw, dict):
            raise AppError(
                code="NO_EPUB",
                message="Library item has no EPUB file",
            )
        # ABS 2.37+ stores file details inside ``metadata`` and uses
        # ``ebookFormat``; older servers exposed format/filename/path directly.
        metadata = raw.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        format_value = str(
            raw.get("format")
            or raw.get("ebookFormat")
            or metadata.get("format")
            or ""
        ).strip()
        filename = str(
            raw.get("filename") or metadata.get("filename") or ""
        )
        extension = str(metadata.get("ext") or "").lower()
        path = str(raw.get("path") or metadata.get("path") or "")
        lower_format = format_value.lower()
        is_epub = (
            lower_format == "epub"
            or filename.lower().endswith(".epub")
            or extension == ".epub"
        )
        if not is_epub:
            raise AppError(
                code="NO_EPUB",
                message="Library item has no supported EPUB file",
            )
        updated_at = raw.get("updatedAt")
        if updated_at is None:
            updated_at = metadata.get("mtimeMs")
        if updated_at is not None:
            updated_at = str(updated_at)
        size = raw.get("size")
        if size is None:
            size = metadata.get("size")
        if not isinstance(size, int) or isinstance(size, bool):
            size = None
        return EbookInfo(
            format=format_value,
            filename=filename,
            path=path or f"/metadata/items/{filename}",
            updated_at=updated_at,
            size=size,
        )

    def _parse_tracks(
        self, media: dict[str, Any]
    ) -> tuple[list[TrackInfo], float]:
        raw_tracks = media.get("tracks")
        if not isinstance(raw_tracks, list) or not raw_tracks:
            raise AppError(
                code="NO_AUDIO",
                message="Library item has no audio tracks",
            )

        tracks: list[TrackInfo] = []
        fallback_offset = 0.0
        for position, raw in enumerate(raw_tracks):
            if not isinstance(raw, dict):
                continue
            raw_duration = raw.get("duration")
            duration = self._as_number(raw_duration, default=0.0)
            raw_offset = raw.get("startOffset")
            if self._is_number(raw_offset):
                start_offset = float(raw_offset)
            else:
                start_offset = fallback_offset
            fallback_offset = max(fallback_offset, start_offset + duration)

            content_url = str(raw.get("contentUrl") or "")
            raw_index = raw.get("index")
            index = raw_index if isinstance(raw_index, int) and not isinstance(
                raw_index, bool
            ) else position
            metadata = raw.get("metadata")
            filename = None
            if isinstance(metadata, dict):
                raw_filename = metadata.get("filename")
                if isinstance(raw_filename, str):
                    filename = raw_filename
            mime_type = raw.get("mimeType")
            if not isinstance(mime_type, str):
                mime_type = None
            tracks.append(
                TrackInfo(
                    index=index,
                    start_offset=start_offset,
                    duration=max(duration, 0.0),
                    content_url=content_url,
                    filename=filename,
                    mime_type=mime_type,
                )
            )

        if not tracks:
            raise AppError(
                code="NO_AUDIO",
                message="Library item has no valid audio tracks",
            )
        tracks.sort(key=lambda track: (track.start_offset, track.index))

        raw_duration = media.get("duration")
        book_duration = (
            float(raw_duration)
            if self._is_number(raw_duration)
            else 0.0
        )
        if not math.isfinite(book_duration) or book_duration <= 0:
            book_duration = sum(track.duration for track in tracks)
        if not math.isfinite(book_duration) or book_duration <= 0:
            raise AppError(
                code="NO_AUDIO",
                message="Library item has no usable audio duration",
            )
        return tracks, book_duration

    def _parse_chapters(
        self,
        raw_chapters: Any,
        tracks: list[TrackInfo],
        book_duration: float,
    ) -> list[AudioChapter]:
        chapters = self._normalize_raw_chapters(raw_chapters, book_duration)
        if not chapters:
            chapters = self._chapters_from_tracks(tracks, book_duration)
        if not chapters:
            chapters = [
                AudioChapter(
                    id=0,
                    title="Part 1",
                    start=0.0,
                    end=book_duration,
                )
            ]
        return chapters

    def _normalize_raw_chapters(
        self, raw_chapters: Any, book_duration: float
    ) -> list[AudioChapter]:
        if not isinstance(raw_chapters, list):
            return []
        candidates: list[dict[str, Any]] = []
        for position, raw in enumerate(raw_chapters):
            if not isinstance(raw, dict):
                continue
            start = raw.get("start")
            end = raw.get("end")
            if not (self._is_number(start) and self._is_number(end)):
                continue
            raw_id = raw.get("id")
            if isinstance(raw_id, int) and not isinstance(raw_id, bool):
                chapter_id = raw_id
            else:
                chapter_id = position
            title = raw.get("title")
            title = title.strip() if isinstance(title, str) else ""
            candidates.append(
                {
                    "id": chapter_id,
                    "title": title,
                    "start": min(max(float(start), 0.0), book_duration),
                    "end": min(max(float(end), 0.0), book_duration),
                }
            )

        candidates.sort(key=lambda item: (item["start"], item["id"]))
        trimmed: list[dict[str, Any]] = []
        for index, item in enumerate(candidates):
            next_start = (
                candidates[index + 1]["start"]
                if index + 1 < len(candidates)
                else book_duration
            )
            end = min(item["end"], next_start, book_duration)
            trimmed.append({**item, "end": end})

        result: list[AudioChapter] = []
        previous_end = 0.0
        for item in trimmed:
            start = max(item["start"], previous_end)
            end = item["end"]
            if end <= start:
                continue
            result.append(
                AudioChapter(
                    id=int(item["id"]),
                    title=item["title"] or f"Part {len(result) + 1}",
                    start=start,
                    end=end,
                )
            )
            previous_end = end
        return result

    def _chapters_from_tracks(
        self, tracks: list[TrackInfo], book_duration: float
    ) -> list[AudioChapter]:
        chapters: list[AudioChapter] = []
        for position, track in enumerate(tracks):
            start = min(max(track.start_offset, 0.0), book_duration)
            end = min(track.start_offset + track.duration, book_duration)
            if end <= start:
                continue
            title = track.filename or f"Part {position + 1}"
            chapters.append(
                AudioChapter(
                    id=track.index,
                    title=title,
                    start=start,
                    end=end,
                )
            )
        return chapters

    @staticmethod
    def _is_number(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    @classmethod
    def _as_number(cls, value: Any, *, default: float) -> float:
        if not cls._is_number(value):
            return default
        number = float(value)
        return number if math.isfinite(number) else default

    def download_epub(self, book: AbsBook, destination: Path) -> Path:
        destination = Path(destination)
        endpoint = (
            f"{self.base_url}/api/items/"
            f"{quote(book.library_item_id, safe='')}/ebook"
        )
        try:
            self._download(
                endpoint,
                destination,
                max_bytes=self.max_epub_bytes,
                token_fallback=True,
            )
            return destination
        except AppError:
            pass

        fallback_url = urljoin(self.base_url + "/", book.ebook.path.lstrip("/"))
        self._download(
            fallback_url,
            destination,
            max_bytes=self.max_epub_bytes,
            token_fallback=True,
        )
        return destination

    def download_track(
        self,
        track: TrackInfo,
        destination: Path,
        *,
        on_progress: Callable[[int, int | None], None] | None = None,
    ) -> Path:
        if track.content_url.lower().startswith(("http://", "https://")):
            url = track.content_url
        else:
            url = urljoin(self.base_url + "/", track.content_url)
        self._download(
            url,
            Path(destination),
            max_bytes=self.max_track_bytes,
            token_fallback=True,
            on_progress=on_progress,
        )
        return Path(destination)

    def _download(
        self,
        url: str,
        destination: Path,
        *,
        max_bytes: int,
        token_fallback: bool,
        on_progress: Callable[[int, int | None], None] | None = None,
    ) -> None:
        same_origin = self._same_origin(url)
        if not same_origin:
            status = self._download_attempt(
                url,
                destination,
                max_bytes=max_bytes,
                headers={},
                on_progress=on_progress,
            )
            if status is None:
                return
            raise AppError(
                code="DOWNLOAD_FAILED",
                message="Could not download file from Audiobookshelf",
            )

        status = self._download_attempt(
            url,
            destination,
            max_bytes=max_bytes,
            headers=self._auth_headers(url),
            on_progress=on_progress,
        )
        if status is None:
            return
        if status in {401, 403} and token_fallback:
            token_url = self._url_with_token(url)
            if token_url != url:
                second = self._download_attempt(
                    token_url,
                    destination,
                    max_bytes=max_bytes,
                    headers={},
                    on_progress=on_progress,
                )
                if second is None:
                    return
                if second in {401, 403}:
                    raise AppError(
                        code="ABS_UNAUTHORIZED",
                        message="Audiobookshelf rejected the API key",
                    )
        elif status in {401, 403}:
            raise AppError(
                code="ABS_UNAUTHORIZED",
                message="Audiobookshelf rejected the API key",
            )
        raise AppError(
            code="DOWNLOAD_FAILED",
            message="Could not download file from Audiobookshelf",
        )

    def _download_attempt(
        self,
        url: str,
        destination: Path,
        *,
        max_bytes: int,
        headers: dict[str, str],
        on_progress: Callable[[int, int | None], None] | None = None,
    ) -> int | None:
        last_error: Exception | None = None
        for attempt in range(self.max_attempts):
            try:
                with self._client.stream(
                    "GET", url, headers=headers
                ) as response:
                    status = response.status_code
                    if (
                        status in _RETRY_STATUSES
                        and attempt + 1 < self.max_attempts
                    ):
                        self._sleep()
                        continue
                    if not (200 <= status < 300):
                        return status

                    total_bytes: int | None = None
                    content_length = response.headers.get("content-length")
                    if content_length is not None:
                        try:
                            total_bytes = int(content_length)
                            if total_bytes > max_bytes:
                                raise AppError(
                                    code="DOWNLOAD_FAILED",
                                    message="Downloaded file exceeds size limit",
                                )
                        except ValueError:
                            total_bytes = None

                    destination.parent.mkdir(parents=True, exist_ok=True)
                    fd, temporary_name = tempfile.mkstemp(
                        dir=str(destination.parent),
                        prefix=f".{destination.name}.",
                        suffix=".part",
                    )
                    temporary_path = Path(temporary_name)
                    try:
                        total = 0
                        with os.fdopen(fd, "wb") as handle:
                            for chunk in response.iter_bytes(chunk_size=65536):
                                total += len(chunk)
                                if total > max_bytes:
                                    raise AppError(
                                        code="DOWNLOAD_FAILED",
                                        message="Downloaded file exceeds size limit",
                                    )
                                handle.write(chunk)
                                if on_progress is not None:
                                    on_progress(total, total_bytes)
                        os.replace(temporary_path, destination)
                    finally:
                        temporary_path.unlink(missing_ok=True)
                    return None
            except AppError:
                raise
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt + 1 < self.max_attempts:
                    self._sleep()
                    continue
                raise AppError(
                    code="ABS_UNAVAILABLE",
                    message="Audiobookshelf is unavailable",
                ) from exc
        raise AppError(
            code="ABS_UNAVAILABLE",
            message="Audiobookshelf is unavailable",
        ) from last_error
