from __future__ import annotations

import posixpath
import zipfile
from pathlib import Path
from urllib.parse import unquote

from lxml import etree

from app.errors import AppError
from app.schemas import EpubWord
from app.textnorm import normalize_language, normalize_token

_BLOCK_TAGS = {
    "p",
    "div",
    "br",
    "section",
    "article",
    "header",
    "footer",
    "main",
    "aside",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "li",
    "ul",
    "ol",
    "dl",
    "dt",
    "dd",
    "table",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "td",
    "th",
    "blockquote",
    "pre",
    "figure",
    "figcaption",
    "hr",
}
_EXCLUDED_TAGS = {"head", "script", "style", "nav", "title"}
_FONT_OBFUSCATION_ALGORITHMS = {
    "http://www.idpf.org/2008/embedding",
    "http://ns.adobe.com/pdf/enc#rc",
}
_MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024


def _parse_failed(message: str = "EPUB could not be parsed") -> AppError:
    return AppError(code="EPUB_PARSE_FAILED", message=message)


def _local_name(value: str) -> str:
    return value.rsplit("}", 1)[-1].lower()


def _xml_parser(*, recover: bool = False):
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        recover=recover,
        huge_tree=False,
    )


def _parse_xml(data: bytes, *, recover: bool = False):
    try:
        return etree.fromstring(data, parser=_xml_parser(recover=recover))
    except etree.XMLSyntaxError as exc:
        raise _parse_failed() from exc


def _resolve_path(base_dir: str, href: str) -> str:
    href = unquote(href.split("#", 1)[0])
    if not href:
        raise _parse_failed("EPUB contains an empty resource path")
    if href.startswith("/"):
        href = href.lstrip("/")
        base_dir = ""
    joined = posixpath.normpath(posixpath.join(base_dir, href))
    if joined == ".." or joined.startswith("../") or joined.startswith("/"):
        raise _parse_failed("EPUB contains an unsafe resource path")
    return joined


def _visible_text(root) -> str:
    body = root
    for element in root.iter():
        if _local_name(element.tag) == "body":
            body = element
            break

    parts: list[str] = []

    def walk(element) -> None:
        tag = _local_name(element.tag)
        if tag in _EXCLUDED_TAGS:
            if element.tail:
                parts.append(element.tail)
            return
        if tag == "br":
            parts.append(" ")
        elif tag in _BLOCK_TAGS:
            parts.append(" ")
        if element.text:
            parts.append(element.text)
        for child in element:
            walk(child)
        if element.tail:
            parts.append(element.tail)
        if tag in _BLOCK_TAGS:
            parts.append(" ")

    walk(body)
    return "".join(parts)


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    prefix = ""
    for chunk in text.split():
        if any(char.isalnum() for char in chunk):
            tokens.append(prefix + chunk)
            prefix = ""
        elif tokens:
            tokens[-1] += chunk
        else:
            prefix += chunk
    return tokens


def _read_drm_paths(archive: zipfile.ZipFile) -> set[str]:
    try:
        raw = archive.read("META-INF/encryption.xml")
    except KeyError:
        return set()
    root = _parse_xml(raw)
    encrypted_content: set[str] = set()
    for encrypted in root.iter():
        if _local_name(encrypted.tag) != "encrypteddata":
            continue
        algorithm = None
        uri = None
        for descendant in encrypted.iter():
            local = _local_name(descendant.tag)
            if local == "encryptionmethod":
                algorithm = (descendant.get("Algorithm") or "").lower()
            elif local == "cipherreference":
                raw_uri = descendant.get("URI")
                if raw_uri:
                    uri = _resolve_path("", raw_uri)
        if uri is None:
            continue
        if algorithm in _FONT_OBFUSCATION_ALGORITHMS:
            continue
        encrypted_content.add(uri)
    return encrypted_content


def _parse_opf(
    opf_root,
    opf_path: str,
) -> tuple[str | None, list[tuple[str, dict[str, str]]], set[str]]:
    base_dir = posixpath.dirname(opf_path)

    language = None
    # dc:language lives in <metadata>; the OPF metadata is the only source of
    # the EPUB language used by this service.
    for element in opf_root.iter():
        if _local_name(element.tag) == "language":
            text = (element.text or "").strip()
            if text:
                language = normalize_language(text)
                break

    manifest: dict[str, dict[str, str]] = {}
    for manifest_element in opf_root.iter():
        if _local_name(manifest_element.tag) != "manifest":
            continue
        for item in manifest_element:
            if _local_name(item.tag) != "item":
                continue
            item_id = item.get("id")
            href = item.get("href")
            if not item_id or not href:
                continue
            manifest[item_id] = {
                "href": href,
                "path": _resolve_path(base_dir, href),
                "media_type": item.get("media-type") or "",
                "properties": (item.get("properties") or "").lower(),
            }
        break

    cover_paths: set[str] = set()
    for guide_element in opf_root.iter():
        if _local_name(guide_element.tag) != "guide":
            continue
        for reference in guide_element:
            if _local_name(reference.tag) != "reference":
                continue
            if (reference.get("type") or "").lower() != "cover":
                continue
            href = reference.get("href")
            if href:
                try:
                    cover_paths.add(_resolve_path(base_dir, href))
                except AppError:
                    continue
        break

    spine_items: list[tuple[str, dict[str, str]]] = []
    for spine_element in opf_root.iter():
        if _local_name(spine_element.tag) != "spine":
            continue
        for itemref in spine_element:
            if _local_name(itemref.tag) != "itemref":
                continue
            idref = itemref.get("idref")
            if not idref or idref not in manifest:
                continue
            if (itemref.get("linear") or "").lower() == "no":
                continue
            item = manifest[idref]
            if "nav" in item["properties"].split():
                continue
            if item["path"] in cover_paths:
                continue
            spine_items.append((idref, item))
        break
    return language, spine_items, cover_paths


def extract_epub_words(path: Path | str) -> tuple[list[EpubWord], str | None]:
    epub_path = Path(path)
    try:
        with zipfile.ZipFile(epub_path) as archive:
            names = set(archive.namelist())
            if sum(info.file_size for info in archive.infolist()) > _MAX_UNCOMPRESSED_BYTES:
                raise _parse_failed("EPUB is too large when uncompressed")
            if "META-INF/container.xml" not in names:
                raise _parse_failed("EPUB container is missing")

            container = _parse_xml(archive.read("META-INF/container.xml"))
            opf_path = None
            for element in container.iter():
                if _local_name(element.tag) == "rootfile":
                    opf_path = element.get("full-path")
                    if opf_path:
                        break
            if not opf_path:
                raise _parse_failed("EPUB package path is missing")

            opf_root = _parse_xml(archive.read(opf_path))
            language, spine_items, _cover_paths = _parse_opf(
                opf_root, opf_path
            )
            if not spine_items:
                raise _parse_failed("EPUB has no readable spine items")

            content_paths = {item["path"] for _, item in spine_items}
            encrypted_paths = _read_drm_paths(archive)
            if encrypted_paths & content_paths:
                raise _parse_failed("EPUB content is protected by DRM")

            tokens: list[str] = []
            for _idref, item in spine_items:
                document_path = item["path"]
                try:
                    data = archive.read(document_path)
                except KeyError as exc:
                    raise _parse_failed("EPUB spine resource is missing") from exc
                try:
                    document = _parse_xml(data)
                except AppError:
                    # Broken XHTML is not accepted silently; a recover parser
                    # would risk inventing text that is not in the book.
                    raise
                text = _visible_text(document)
                tokens.extend(_tokenize(text))

            if not tokens:
                raise _parse_failed("EPUB contains no readable text")
            words = [
                EpubWord(w=token, norm=normalize_token(token))
                for token in tokens
            ]
            return words, language
    except AppError:
        raise
    except (OSError, zipfile.BadZipFile, KeyError, etree.LxmlError) as exc:
        raise _parse_failed() from exc
    except (ValueError, UnicodeError) as exc:
        raise _parse_failed() from exc
