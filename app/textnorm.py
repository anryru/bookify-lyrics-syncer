from __future__ import annotations

import unicodedata


def normalize_token(text: str) -> str:
    """Normalize a token for matching while preserving digits and letters.

    The original token is never stored in normalized form in the result; this
    function is used only for lookup/alignment.
    """

    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = normalized.replace("ё", "е")
    return "".join(
        char
        for char in normalized
        if unicodedata.category(char)[0] in {"L", "N"}
    )


def normalize_language(value: str | None) -> str | None:
    """Reduce a BCP 47 / ISO 639 identifier to its primary language code."""

    if value is None:
        return None
    normalized = value.strip().lower().replace("_", "-")
    if not normalized:
        return None
    primary = normalized.split("-", 1)[0]
    if primary == "und":
        return "und"
    return primary or None


def is_supported_whisper_language(value: str | None) -> bool:
    """Return whether Whisper can be explicitly asked for this language."""

    if not value or value == "und":
        return False
    try:
        from faster_whisper.tokenizer import _LANGUAGE_CODES
    except Exception:
        return False
    return value in _LANGUAGE_CODES

