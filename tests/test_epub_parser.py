from __future__ import annotations

import zipfile

import pytest

from app.epub_parser import extract_epub_words
from app.errors import AppError


def _texts(words):
    return [word.w for word in words]


def _assert_parse_failed(path):
    with pytest.raises(AppError) as exc_info:
        extract_epub_words(path)
    assert exc_info.value.code == "EPUB_PARSE_FAILED"


def test_extracts_visible_text_in_spine_order(epub_file):
    path = epub_file(
        [
            ("chapter1.xhtml", "<p>Первая глава.</p><p>Он пришёл.</p>"),
            ("chapter2.xhtml", "<p>Вторая глава.</p>"),
        ],
        language="ru",
    )

    words, language = extract_epub_words(path)

    assert _texts(words) == [
        "Первая",
        "глава.",
        "Он",
        "пришёл.",
        "Вторая",
        "глава.",
    ]
    assert language == "ru"
    assert words[3].norm == "пришел"
    assert all(word.w and not any(ch.isspace() for ch in word.w) for word in words)


def test_blocks_and_line_breaks_separate_words(epub_file):
    path = epub_file(
        [
            (
                "chapter.xhtml",
                "<p>Раз</p><p>Два</p><p>Три<br/>Четыре</p>",
            )
        ]
    )

    words, _ = extract_epub_words(path)

    assert _texts(words) == ["Раз", "Два", "Три", "Четыре"]


def test_inline_markup_does_not_split_a_word(epub_file):
    path = epub_file(
        [("chapter.xhtml", "<p>Сло<em>во</em> и <strong>мир</strong>!</p>")]
    )

    words, _ = extract_epub_words(path)

    assert _texts(words) == ["Слово", "и", "мир!"]


def test_entities_quotes_and_punctuation_are_preserved(epub_file):
    path = epub_file(
        [
            (
                "chapter.xhtml",
                "<p>&#171;Ёжик&#187; сказал: &#171;Привет!&#187;</p>",
            )
        ]
    )

    words, _ = extract_epub_words(path)

    assert _texts(words) == ["«Ёжик»", "сказал:", "«Привет!»"]
    assert words[0].norm == "ежик"
    assert words[1].norm == "сказал"
    assert words[2].norm == "привет"


def test_ampersand_entity_is_decoded_and_not_a_separate_token(epub_file):
    path = epub_file([("chapter.xhtml", "<p>Том &amp; Джерри</p>")])

    words, _ = extract_epub_words(path)

    assert len(words) == 2
    assert all(word.w and not any(ch.isspace() for ch in word.w) for word in words)
    assert all(any(ch.isalpha() for ch in word.w) for word in words)
    assert any("&" in word.w for word in words)


def test_standalone_dash_is_attached_to_a_word(epub_file):
    path = epub_file([("chapter.xhtml", "<p>Привет — мир...</p>")])

    words, _ = extract_epub_words(path)

    assert len(words) == 2
    assert all(any(ch.isalpha() for ch in word.w) for word in words)
    assert any("—" in word.w for word in words)
    assert any("..." in word.w for word in words)


def test_head_style_script_and_nav_are_not_book_text(epub_file):
    full_xhtml = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head>
    <title>Скрытый заголовок</title>
    <style>.hidden { display: none; }</style>
  </head>
  <body>
    <nav>Оглавление</nav>
    <script>var secret = "Скрипт";</script>
    <p>Видимый</p>
    <style>Ещё стиль</style>
  </body>
</html>"""
    path = epub_file([("chapter.xhtml", full_xhtml)])

    words, _ = extract_epub_words(path)

    assert _texts(words) == ["Видимый"]


def test_navigation_document_in_spine_is_skipped(epub_file):
    path = epub_file(
        [("chapter.xhtml", "<p>Текст книги</p>")],
        nav=True,
        nav_in_spine=True,
    )

    words, _ = extract_epub_words(path)

    assert _texts(words) == ["Текст", "книги"]


def test_linear_no_items_are_not_part_of_reading_order(epub_file):
    path = epub_file(
        [
            ("chapter.xhtml", "<p>Основной текст</p>"),
            ("extra.xhtml", "<p>Служебный текст</p>"),
        ],
        linear_no={"extra.xhtml"},
    )

    words, _ = extract_epub_words(path)

    assert _texts(words) == ["Основной", "текст"]


def test_cover_is_not_extracted(epub_file):
    path = epub_file(
        [("chapter.xhtml", "<p>Текст книги</p>")],
        version=2,
        cover=True,
    )

    words, _ = extract_epub_words(path)

    assert _texts(words) == ["Текст", "книги"]


@pytest.mark.parametrize("version", [2, 3])
def test_epub2_and_epub3_are_supported(epub_file, version):
    path = epub_file(
        [("chapter.xhtml", "<p>Привет из EPUB</p>")],
        version=version,
        language="ru",
    )

    words, language = extract_epub_words(path)

    assert _texts(words) == ["Привет", "из", "EPUB"]
    assert language == "ru"


@pytest.mark.parametrize(
    "raw_language,expected",
    [
        ("ru", "ru"),
        ("ru-RU", "ru"),
        ("en-US", "en"),
        ("de", "de"),
        (None, None),
    ],
)
def test_language_is_read_from_opf_and_normalized(
    epub_file, raw_language, expected
):
    path = epub_file(
        [("chapter.xhtml", "<p>Текст</p>")],
        language=raw_language,
    )

    _, language = extract_epub_words(path)

    assert language == expected


def test_empty_text_is_a_parse_failure(epub_file):
    path = epub_file([("chapter.xhtml", "<p> </p><div><img src='x.png'/></div>")])
    _assert_parse_failed(path)


def test_missing_file_is_a_parse_failure(tmp_path):
    _assert_parse_failed(tmp_path / "missing.epub")


def test_not_a_zip_is_a_parse_failure(tmp_path):
    path = tmp_path / "book.epub"
    path.write_bytes(b"this is not a zip archive")
    _assert_parse_failed(path)


def test_zip_without_epub_container_is_a_parse_failure(tmp_path):
    path = tmp_path / "book.epub"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("hello.txt", "not an EPUB")
    _assert_parse_failed(path)


def test_zip_without_container_xml_is_a_parse_failure(tmp_path):
    path = tmp_path / "book.epub"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("OEBPS/content.opf", "<package/>")
    _assert_parse_failed(path)


def test_content_encryption_is_rejected(epub_file):
    encryption = """<?xml version="1.0" encoding="utf-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes256-cbc"/>
    <enc:CipherData>
      <enc:CipherReference URI="OEBPS/chapter.xhtml"/>
    </enc:CipherData>
  </enc:EncryptedData>
</encryption>
"""
    path = epub_file(
        [("chapter.xhtml", "<p>Зашифрованный текст</p>")],
        encryption_xml=encryption,
    )
    _assert_parse_failed(path)


def test_font_obfuscation_does_not_look_like_content_drm(epub_file):
    encryption = """<?xml version="1.0" encoding="utf-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/>
    <enc:CipherData>
      <enc:CipherReference URI="OEBPS/fonts/font.otf"/>
    </enc:CipherData>
  </enc:EncryptedData>
</encryption>
"""
    path = epub_file(
        [("chapter.xhtml", "<p>Доступный текст</p>")],
        encryption_xml=encryption,
        extra_files={"OEBPS/fonts/font.otf": b"font-bytes"},
    )

    words, _ = extract_epub_words(path)

    assert _texts(words) == ["Доступный", "текст"]


def test_script_content_with_tags_does_not_leak_into_text(epub_file):
    full_xhtml = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head><title>Head</title></head>
  <body><p>До</p><script type="text/javascript">document.write('Скрипт');</script><p>После</p></body>
</html>"""
    path = epub_file([("chapter.xhtml", full_xhtml)])

    words, _ = extract_epub_words(path)

    assert _texts(words) == ["До", "После"]
