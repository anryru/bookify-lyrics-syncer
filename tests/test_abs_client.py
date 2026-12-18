from __future__ import annotations

import logging

import httpx
import pytest

from app.abs_client import AbsClient
from app.errors import AppError
from app.schemas import TrackInfo
from tests.support import ABS_KEY

BASE = "http://abs.test"
_MISSING = object()
_DEFAULT = object()


def _track(
    *,
    index: int = 0,
    start_offset=_DEFAULT,
    duration: float = 10.0,
    content_url: str = "/api/items/li_test/file/0",
    filename: str | None = "part1.mp3",
) -> dict:
    track = {
        "index": index,
        "duration": duration,
        "contentUrl": content_url,
        "mimeType": "audio/mpeg",
    }
    if start_offset not in {_DEFAULT, _MISSING}:
        track["startOffset"] = start_offset
    if filename is not None:
        track["metadata"] = {"filename": filename}
    return track


def _chapter(
    *,
    chapter_id=_DEFAULT,
    start: float = 0.0,
    end: float = 30.0,
    title: str = "Глава 1",
) -> dict:
    chapter = {"start": start, "end": end, "title": title}
    if chapter_id is not _DEFAULT:
        chapter["id"] = chapter_id
    return chapter


def _raw_item(
    *,
    item_id: str = "li_test",
    media_type: str | None = "book",
    duration=_DEFAULT,
    ebook=_DEFAULT,
    tracks=_DEFAULT,
    chapters=_DEFAULT,
    language: str | None = "ru-RU",
    updated_at: str = "2026-12-17T00:00:00Z",
) -> dict:
    if duration is _DEFAULT:
        duration = 30.0
    if ebook is _DEFAULT:
        ebook = {
            "format": "epub",
            "filename": "book.epub",
            "path": f"/metadata/items/{item_id}/book.epub",
            "updatedAt": "2026-12-17T00:00:00Z",
            "size": 1234,
        }
    if tracks is _DEFAULT:
        tracks = [_track(content_url=f"/api/items/{item_id}/file/0")]
    if chapters is _DEFAULT:
        chapters = [_chapter(chapter_id=0, end=30.0)]

    media: dict = {}
    if duration is not _MISSING:
        media["duration"] = duration
    if ebook is not None:
        media["ebookFile"] = ebook
    if tracks is not _MISSING:
        media["tracks"] = tracks
    if chapters is not _MISSING:
        media["chapters"] = chapters
    if language is not None:
        media["metadata"] = {"language": language}

    payload = {"id": item_id, "updatedAt": updated_at, "media": media}
    if media_type is not None:
        payload["mediaType"] = media_type
    return payload


def _client(handler, *, api_key: str = ABS_KEY, **kwargs) -> AbsClient:
    return AbsClient(
        BASE,
        api_key,
        transport=httpx.MockTransport(handler),
        retry_delay=0.0,
        **kwargs,
    )


def test_get_item_parses_book_and_only_makes_read_requests():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_raw_item())

    with _client(handler) as client:
        book = client.get_item("li_test")

    assert len(seen) == 1
    request = seen[0]
    assert request.method == "GET"
    assert request.url.path == "/api/items/li_test"
    assert request.url.params.get("expanded") == "1"
    assert request.headers["authorization"] == f"Bearer {ABS_KEY}"

    assert book.library_item_id == "li_test"
    assert book.duration == pytest.approx(30.0)
    assert book.ebook.format == "epub"
    assert book.ebook.size == 1234
    assert book.metadata_language == "ru-RU"
    assert book.updated_at == "2026-12-17T00:00:00Z"
    assert [track.index for track in book.tracks] == [0]
    assert book.tracks[0].content_url == "/api/items/li_test/file/0"
    assert book.chapters[0].id == 0
    assert book.chapters[0].title == "Глава 1"

    assert all(request.method == "GET" for request in seen)
    assert all("/play" not in request.url.path for request in seen)
    assert all("progress" not in request.url.path for request in seen)


@pytest.mark.parametrize(
    "payload",
    [
        _raw_item(media_type="podcast"),
        _raw_item(media_type=None),
        _raw_item(ebook=None),
        _raw_item(
            ebook={
                "format": "pdf",
                "filename": "book.pdf",
                "path": "/metadata/items/li_test/book.pdf",
            }
        ),
    ],
    ids=["podcast", "missing-media-type", "missing-ebook", "pdf"],
)
def test_non_epub_or_non_book_is_rejected(payload):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        with pytest.raises(AppError) as exc_info:
            client.get_item("li_test")

    assert exc_info.value.code == "NO_EPUB"


def test_new_abs_ebook_file_shape_is_supported():
    payload = _raw_item(
        ebook={
            "ino": "31253003",
            "metadata": {
                "filename": "book.epub",
                "ext": ".epub",
                "path": "/audiobooks/Author/Book/book.epub",
                "size": 3665352,
                "mtimeMs": 1781288834068,
            },
            "fileType": "ebook",
            "ebookFormat": "epub",
            "updatedAt": 1781288841529,
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        book = client.get_item("li_test")

    assert book.ebook.format == "epub"
    assert book.ebook.filename == "book.epub"
    assert book.ebook.path == "/audiobooks/Author/Book/book.epub"
    assert book.ebook.size == 3665352
    assert book.ebook.updated_at == "1781288841529"


def test_epub_extension_fallback_when_format_is_empty():
    payload = _raw_item(
        ebook={
            "format": "",
            "filename": "book.EPUB",
            "path": "/metadata/items/li_test/book.EPUB",
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        book = client.get_item("li_test")
    assert book.ebook.format == ""


@pytest.mark.parametrize(
    "payload",
    [
        _raw_item(tracks=[]),
        _raw_item(tracks=_MISSING),
        _raw_item(tracks=[], duration=_MISSING),
    ],
    ids=["empty-tracks", "no-tracks-field", "no-tracks-no-duration"],
)
def test_book_without_audio_is_rejected(payload):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        with pytest.raises(AppError) as exc_info:
            client.get_item("li_test")

    assert exc_info.value.code == "NO_AUDIO"


def test_book_duration_falls_back_to_track_sum():
    payload = _raw_item(
        duration=_MISSING,
        tracks=[
            _track(start_offset=_MISSING, duration=10.0),
            _track(index=1, start_offset=_MISSING, duration=5.0),
        ],
        chapters=[],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        book = client.get_item("li_test")

    assert book.duration == pytest.approx(15.0)
    assert [track.start_offset for track in book.tracks] == pytest.approx([0.0, 10.0])
    assert [(ch.start, ch.end) for ch in book.chapters] == [
        (pytest.approx(0.0), pytest.approx(10.0)),
        (pytest.approx(10.0), pytest.approx(15.0)),
    ]


def test_tracks_are_sorted_by_start_offset():
    payload = _raw_item(
        duration=40.0,
        tracks=[
            _track(index=1, start_offset=30.0, duration=10.0, filename="second.mp3"),
            _track(index=0, start_offset=0.0, duration=10.0, filename="first.mp3"),
        ],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        book = client.get_item("li_test")

    assert [track.start_offset for track in book.tracks] == [0.0, 30.0]
    assert [track.filename for track in book.tracks] == ["first.mp3", "second.mp3"]


def test_missing_track_offset_is_computed_from_previous_tracks():
    payload = _raw_item(
        duration=40.0,
        tracks=[
            _track(index=0, start_offset=0.0, duration=10.0),
            _track(index=1, start_offset=_DEFAULT, duration=5.0),
            _track(index=2, start_offset=20.0, duration=5.0),
        ],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        book = client.get_item("li_test")

    assert [track.start_offset for track in book.tracks] == [0.0, 10.0, 20.0]


def test_overlapping_and_out_of_bounds_chapters_are_normalized():
    payload = _raw_item(
        duration=200.0,
        chapters=[
            _chapter(chapter_id=2, start=100.0, end=250.0, title=""),
            _chapter(chapter_id=1, start=0.0, end=120.0, title="A"),
        ],
        tracks=[_track(duration=200.0)],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        book = client.get_item("li_test")

    assert [ch.id for ch in book.chapters] == [1, 2]
    assert [(ch.start, ch.end) for ch in book.chapters] == [(0.0, 100.0), (100.0, 200.0)]
    assert all(ch.title for ch in book.chapters)


def test_single_chapter_outside_book_duration_is_clipped():
    payload = _raw_item(
        duration=10.0,
        chapters=[_chapter(chapter_id=7, start=-5.0, end=99.0, title="X")],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        book = client.get_item("li_test")

    assert len(book.chapters) == 1
    assert (book.chapters[0].start, book.chapters[0].end) == (0.0, 10.0)
    assert book.chapters[0].id == 7


def test_chapters_are_built_from_tracks_when_absent():
    payload = _raw_item(
        duration=_MISSING,
        chapters=[],
        tracks=[
            _track(index=0, start_offset=0.0, duration=10.0, filename="part1.mp3"),
            _track(index=1, start_offset=10.0, duration=5.0, filename=None),
        ],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        book = client.get_item("li_test")

    assert book.duration == pytest.approx(15.0)
    assert [(ch.start, ch.end) for ch in book.chapters] == [(0.0, 10.0), (10.0, 15.0)]
    assert book.chapters[0].title == "part1.mp3"
    assert book.chapters[1].title
    assert all(ch.title for ch in book.chapters)


def test_chapter_id_falls_back_to_ordinal():
    payload = _raw_item(
        chapters=[_chapter(chapter_id=_DEFAULT, start=0.0, end=30.0, title="X")],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        book = client.get_item("li_test")

    assert isinstance(book.chapters[0].id, int)


def test_invalid_chapters_do_not_produce_invalid_output():
    payload = _raw_item(
        chapters=[_chapter(chapter_id=1, start=50.0, end=40.0, title="broken")],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        book = client.get_item("li_test")

    assert book.chapters
    assert all(ch.start < ch.end for ch in book.chapters)
    assert all(0.0 <= ch.start <= ch.end <= book.duration for ch in book.chapters)
    assert all(ch.title for ch in book.chapters)


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_item_get_retries_transient_server_errors(status):
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] < 3:
            return httpx.Response(status)
        return httpx.Response(200, json=_raw_item())

    with _client(handler) as client:
        book = client.get_item("li_test")

    assert book.library_item_id == "li_test"
    assert attempts["count"] == 3


def test_item_get_retries_network_error():
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise httpx.ConnectError("connection refused", request=request)
        return httpx.Response(200, json=_raw_item())

    with _client(handler) as client:
        assert client.get_item("li_test").library_item_id == "li_test"
    assert attempts["count"] == 2


def test_item_error_mapping():
    def make_handler(response):
        def handler(request: httpx.Request) -> httpx.Response:
            return response

        return handler

    cases = [
        (404, "ITEM_NOT_FOUND"),
        (401, "ABS_UNAUTHORIZED"),
        (403, "ABS_UNAUTHORIZED"),
        (500, "ABS_UNAVAILABLE"),
    ]
    for status, code in cases:
        with _client(make_handler(httpx.Response(status))) as client:
            with pytest.raises(AppError) as exc_info:
                client.get_item("li_test")
            assert exc_info.value.code == code, (status, exc_info.value)


def test_download_epub_uses_api_endpoint_and_writes_file(tmp_path, make_book):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.path == "/api/items/li_test/ebook"
        assert request.headers["authorization"] == f"Bearer {ABS_KEY}"
        return httpx.Response(200, content=b"epub-bytes")

    destination = tmp_path / "book.epub"
    with _client(handler) as client:
        result = client.download_epub(make_book(library_item_id="li_test"), destination)

    assert result == destination
    assert destination.read_bytes() == b"epub-bytes"
    assert [request.method for request in seen] == ["GET"]


def test_download_epub_falls_back_to_ebook_path(tmp_path, make_book):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/api/items/li_test/ebook":
            return httpx.Response(404)
        if request.url.path == "/metadata/items/li_test/book.epub":
            assert request.headers["authorization"] == f"Bearer {ABS_KEY}"
            return httpx.Response(200, content=b"fallback-epub")
        return httpx.Response(500)

    destination = tmp_path / "book.epub"
    with _client(handler) as client:
        client.download_epub(make_book(library_item_id="li_test"), destination)

    assert destination.read_bytes() == b"fallback-epub"
    assert [request.url.path for request in seen] == [
        "/api/items/li_test/ebook",
        "/metadata/items/li_test/book.epub",
    ]


def test_download_epub_fails_when_both_routes_fail(tmp_path, make_book):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    with _client(handler) as client:
        with pytest.raises(AppError) as exc_info:
            client.download_epub(
                make_book(library_item_id="li_test"), tmp_path / "book.epub"
            )

    assert exc_info.value.code == "DOWNLOAD_FAILED"


def test_download_track_uses_bearer_for_same_origin(tmp_path, make_book):
    book = make_book()
    track = book.tracks[0]
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.path == "/api/items/li_test/file/0"
        assert request.headers["authorization"] == f"Bearer {ABS_KEY}"
        return httpx.Response(200, content=b"audio")

    destination = tmp_path / "track.audio"
    with _client(handler) as client:
        client.download_track(track, destination)

    assert destination.read_bytes() == b"audio"
    assert all(request.method == "GET" for request in seen)


def test_download_track_reports_progress_and_total(tmp_path, make_book):
    book = make_book()
    track = book.tracks[0]
    payload = b"x" * 200_000

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=payload,
            headers={"content-length": str(len(payload))},
        )

    events: list[tuple[int, int | None]] = []
    destination = tmp_path / "track.audio"
    with _client(handler) as client:
        client.download_track(
            track,
            destination,
            on_progress=lambda downloaded, total: events.append(
                (downloaded, total)
            ),
        )

    assert destination.read_bytes() == payload
    assert events
    assert all(total == len(payload) for _, total in events)
    assert events[-1] == (len(payload), len(payload))


def test_download_track_token_fallback_preserves_query_and_encodes_token(tmp_path):
    api_key = "key/with+special&chars"
    track = TrackInfo(
        index=0,
        start_offset=0.0,
        duration=10.0,
        content_url="/api/items/li_test/file/0?foo=bar",
        filename="part1.mp3",
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.params.get("token") is None:
            return httpx.Response(401)
        assert request.url.params["token"] == api_key
        assert request.url.params["foo"] == "bar"
        return httpx.Response(200, content=b"audio-with-token")

    destination = tmp_path / "track.audio"
    with _client(handler, api_key=api_key) as client:
        client.download_track(track, destination)

    assert destination.read_bytes() == b"audio-with-token"
    assert len(seen) == 2
    assert seen[0].url.params.get("token") is None
    assert seen[0].headers["authorization"] == f"Bearer {api_key}"
    assert seen[1].url.params.get("token") == api_key
    assert seen[1].url.params["foo"] == "bar"


def test_download_track_final_auth_failure_is_unauthorized(tmp_path):
    track = TrackInfo(
        index=0,
        start_offset=0.0,
        duration=10.0,
        content_url="/api/items/li_test/file/0",
        filename="part1.mp3",
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(401)

    with _client(handler) as client:
        with pytest.raises(AppError) as exc_info:
            client.download_track(track, tmp_path / "track.audio")

    assert exc_info.value.code == "ABS_UNAUTHORIZED"
    assert len(seen) == 2


def test_download_track_does_not_send_abs_auth_to_foreign_origin(tmp_path):
    track = TrackInfo(
        index=0,
        start_offset=0.0,
        duration=10.0,
        content_url="https://cdn.example/audio.mp3",
        filename="part1.mp3",
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.host == "cdn.example"
        assert "authorization" not in request.headers
        assert "token" not in request.url.params
        return httpx.Response(200, content=b"external")

    destination = tmp_path / "track.audio"
    with _client(handler) as client:
        client.download_track(track, destination)

    assert destination.read_bytes() == b"external"
    assert len(seen) == 1


def test_foreign_origin_401_does_not_trigger_token_fallback(tmp_path):
    track = TrackInfo(
        index=0,
        start_offset=0.0,
        duration=10.0,
        content_url="https://cdn.example/audio.mp3",
        filename="part1.mp3",
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(401)

    with _client(handler) as client:
        with pytest.raises(AppError) as exc_info:
            client.download_track(track, tmp_path / "track.audio")

    assert exc_info.value.code == "DOWNLOAD_FAILED"
    assert len(seen) == 1
    assert all("authorization" not in request.headers for request in seen)
    assert all("token" not in request.url.params for request in seen)


def test_redirect_does_not_leak_credentials(tmp_path):
    track = TrackInfo(
        index=0,
        start_offset=0.0,
        duration=10.0,
        content_url="/api/items/li_test/file/0",
        filename="part1.mp3",
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "abs.test":
            return httpx.Response(
                302, headers={"Location": "https://cdn.example/audio.mp3"}
            )
        return httpx.Response(200, content=b"redirected")

    with _client(handler) as client:
        try:
            client.download_track(track, tmp_path / "track.audio")
        except AppError:
            pass

    foreign = [request for request in seen if request.url.host != "abs.test"]
    assert all("authorization" not in request.headers for request in foreign)
    assert all("token" not in request.url.params for request in foreign)
    assert all(ABS_KEY not in str(request.url) for request in foreign)


def test_download_track_retries_transient_server_error(tmp_path):
    track = TrackInfo(
        index=0,
        start_offset=0.0,
        duration=10.0,
        content_url="/api/items/li_test/file/0",
        filename="part1.mp3",
    )
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, content=b"audio")

    destination = tmp_path / "track.audio"
    with _client(handler) as client:
        client.download_track(track, destination)

    assert destination.read_bytes() == b"audio"
    assert attempts["count"] == 3


def test_download_track_size_limit(tmp_path):
    track = TrackInfo(
        index=0,
        start_offset=0.0,
        duration=10.0,
        content_url="/api/items/li_test/file/0",
        filename="part1.mp3",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"x" * 20,
            headers={"content-length": "20"},
        )

    with _client(handler, max_track_bytes=10) as client:
        with pytest.raises(AppError) as exc_info:
            client.download_track(track, tmp_path / "track.audio")

    assert exc_info.value.code == "DOWNLOAD_FAILED"


def test_download_epub_size_limit(tmp_path, make_book):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"x" * 20,
            headers={"content-length": "20"},
        )

    with _client(handler, max_epub_bytes=10) as client:
        with pytest.raises(AppError) as exc_info:
            client.download_epub(
                make_book(library_item_id="li_test"), tmp_path / "book.epub"
            )

    assert exc_info.value.code == "DOWNLOAD_FAILED"


def test_tokens_are_not_written_to_logs(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    api_key = "super-secret-abs-key"
    track = TrackInfo(
        index=0,
        start_offset=0.0,
        duration=10.0,
        content_url="/api/items/li_test/file/0",
        filename="part1.mp3",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("token") is None:
            return httpx.Response(401)
        return httpx.Response(200, content=b"audio")

    with _client(handler, api_key=api_key) as client:
        client.download_track(track, tmp_path / "track.audio")

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert api_key not in logged
