"""Test helpers that do not import the application under test at module import time.

Keeping the EPUB builder dependency-free lets deployment and configuration tests
be collected even while the application modules are still being implemented.
"""

from __future__ import annotations

import io
import threading
import time
import zipfile
from typing import Any, Callable, Iterable, Sequence
from xml.sax.saxutils import escape, quoteattr

SYNCER_KEY = "test-syncer-api-key"
ABS_KEY = "test-abs-api-key"


def api_headers(key: str = SYNCER_KEY) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def wait_until(
    predicate: Callable[[], Any],
    *,
    timeout: float = 5.0,
    interval: float = 0.01,
    message: str = "condition was not met before timeout",
) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(interval)
    raise AssertionError(message)


def parse_env_file(text: str) -> dict[str, str]:
    """Parse the simple KEY=VALUE subset used by .env.example."""

    result: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        result[key.strip()] = value
    return result


def _xhtml_document(body: str, *, language: str | None, title: str) -> str:
    stripped = body.lstrip()
    if stripped.startswith("<?xml") or stripped.startswith("<html"):
        return body
    lang = language or "ru"
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        "<html xmlns=\"http://www.w3.org/1999/xhtml\" "
        "xmlns:epub=\"http://www.idpf.org/2007/ops\" "
        f"xml:lang={quoteattr(lang)} lang={quoteattr(lang)}>\n"
        f"  <head><title>{escape(title)}</title></head>\n"
        f"  <body>{body}</body>\n"
        "</html>\n"
    )


def _ncx_document(title: str, documents: Sequence[dict[str, str]]) -> str:
    nav_points = []
    for index, document in enumerate(documents, start=1):
        nav_points.append(
            f'    <navPoint id="np-{index}" playOrder="{index}">'
            f'<navLabel><text>{escape(document["href"])}</text></navLabel>'
            f'<content src={quoteattr(document["href"])}/></navPoint>'
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        '  <head><meta name="dtb:uid" content="urn:uuid:test-book"/></head>\n'
        f"  <docTitle><text>{escape(title)}</text></docTitle>\n"
        "  <navMap>\n"
        + "\n".join(nav_points)
        + "\n  </navMap>\n"
        "</ncx>\n"
    )


def make_epub_bytes(
    documents: Sequence[tuple[str, str]],
    *,
    language: str | None = "ru",
    version: int = 3,
    title: str = "Test Book",
    nav: bool = False,
    nav_in_spine: bool = False,
    linear_no: Iterable[str] = (),
    cover: bool = False,
    extra_files: dict[str, str | bytes] | None = None,
    encryption_xml: str | None = None,
) -> bytes:
    """Build a small, structurally valid EPUB 2 or 3 archive.

    ``documents`` is an ordered sequence of ``(href, body)`` pairs. ``body`` may
    be either an inner HTML fragment or a complete XHTML document. A cover and
    a navigation document can be added automatically for parser tests.
    """

    linear_no_set = set(linear_no)
    docs: list[dict[str, str]] = []

    if cover:
        docs.append(
            {
                "id": "cover",
                "href": "cover.xhtml",
                "xhtml": _xhtml_document(
                    "<p>Обложка</p>", language=language, title="Cover"
                ),
                "properties": "",
            }
        )

    for index, (href, body) in enumerate(documents):
        docs.append(
            {
                "id": f"doc{index + 1}",
                "href": href,
                "xhtml": _xhtml_document(body, language=language, title=title),
                "properties": "",
            }
        )

    if nav:
        nav_html = (
            '<nav xmlns:epub="http://www.idpf.org/2007/ops" epub:type="toc">'
            "<ol>"
            + "".join(
                f'<li><a href={quoteattr(doc["href"])}>Навигация</a></li>'
                for doc in docs
            )
            + "</ol></nav>"
        )
        docs.append(
            {
                "id": "nav",
                "href": "nav.xhtml",
                "xhtml": _xhtml_document(nav_html, language=language, title="TOC"),
                "properties": "nav",
            }
        )

    manifest_items = [
        '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
    ]
    for doc in docs:
        properties = f' properties={quoteattr(doc["properties"])}' if doc["properties"] else ""
        manifest_items.append(
            f'    <item id={quoteattr(doc["id"])} href={quoteattr(doc["href"])} '
            f'media-type="application/xhtml+xml"{properties}/>'
        )

    spine_items: list[str] = []
    for doc in docs:
        if doc["id"] == "nav" and not nav_in_spine:
            continue
        linear = ' linear="no"' if doc["href"] in linear_no_set else ""
        spine_items.append(
            f'    <itemref idref={quoteattr(doc["id"])}{linear}/>'
        )

    language_xml = (
        f"    <dc:language>{escape(language)}</dc:language>\n" if language else ""
    )
    guide_xml = ""
    if cover:
        guide_xml = (
            '  <guide><reference type="cover" href="cover.xhtml" title="Cover"/></guide>\n'
        )

    opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" '
        f'version="{version}.0" unique-identifier="bookid">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        '    <dc:identifier id="bookid">urn:uuid:test-book</dc:identifier>\n'
        f"    <dc:title>{escape(title)}</dc:title>\n"
        f"{language_xml}"
        "  </metadata>\n"
        "  <manifest>\n"
        + "\n".join(manifest_items)
        + "\n  </manifest>\n"
        '  <spine toc="ncx">\n'
        + "\n".join(spine_items)
        + "\n  </spine>\n"
        + guide_xml
        + "</package>\n"
    )

    container = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" '
        'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" '
        'media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/content.opf", opf)
        archive.writestr("OEBPS/toc.ncx", _ncx_document(title, docs))
        for doc in docs:
            archive.writestr(f"OEBPS/{doc['href']}", doc["xhtml"])
        for path, content in (extra_files or {}).items():
            archive.writestr(path, content)
        if encryption_xml is not None:
            archive.writestr("META-INF/encryption.xml", encryption_xml)
    return buffer.getvalue()


def make_epub_file(path, documents: Sequence[tuple[str, str]], **kwargs: Any):
    path.write_bytes(make_epub_bytes(documents, **kwargs))
    return path


class RecordingRunner:
    """A fast runner returning one canned result and recording handles."""

    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls: list[Any] = []

    def __call__(self, handle: Any) -> Any:
        self.calls.append(handle)
        return self.result


class BlockingRunner:
    """Runner that keeps a job active until the test releases or cancels it."""

    def __init__(self, result: Any, *, max_wait: float = 5.0) -> None:
        self.result = result
        self.max_wait = max_wait
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls: list[Any] = []

    def __call__(self, handle: Any) -> Any:
        from app.errors import AppError

        self.calls.append(handle)
        handle.set_status("transcribing")
        handle.set_progress(0.42)
        self.started.set()
        deadline = time.monotonic() + self.max_wait
        while not self.release.is_set():
            if handle.cancel_event.is_set():
                raise AppError(code="CANCELLED", message="Cancelled")
            if time.monotonic() > deadline:
                raise AppError(code="INTERNAL_ERROR", message="Test runner timed out")
            self.release.wait(0.01)
        if handle.cancel_event.is_set():
            raise AppError(code="CANCELLED", message="Cancelled")
        return self.result


class FakeJobHandle:
    """In-memory implementation of the handle a job runner receives."""

    def __init__(
        self,
        *,
        job_id: str = "job-test",
        library_item_id: str = "li_test",
        force: bool = False,
        language: str | None = None,
    ) -> None:
        self.job_id = job_id
        self.library_item_id = library_item_id
        self.force = force
        self.language = language
        self.cancel_event = threading.Event()
        self.status = "queued"
        self.statuses: list[str] = []
        self.progress_values: list[float | None] = []

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def set_status(self, status: str) -> None:
        self.status = status
        self.statuses.append(status)

    def set_progress(self, value: float | None) -> None:
        self.progress_values.append(value)
