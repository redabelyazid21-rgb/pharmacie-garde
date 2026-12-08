from __future__ import annotations

import re
import unicodedata

_PREFIX_RE = re.compile(r"^(?:PHARMACIE|PHARMACY|PHCIE|PHC|PHARM)\s*", re.I)
_ROMAN_NUMERALS = {"II": "2", "III": "3", "IV": "4"}
_PHONE_RE = re.compile(r"(?:\+?212|00212|0)[\s().-]*[5-7](?:[\s().-]*\d){8}")


def _fold(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = "".join(char for char in value if not unicodedata.combining(char))
    value = value.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه"}))
    return value.upper()


def normalize_name(value: str) -> str:
    """Stable key: remove pharmacy prefixes, accents, separators and known variants."""
    if not isinstance(value, str):
        raise TypeError("pharmacy name must be a string")
    text = _fold(value.strip())
    text = _PREFIX_RE.sub("", text)
    text = re.sub(r"\b(?:AL|EL)\b", "AL", text)
    text = text.replace("OU", "U")
    text = re.sub(r"\b(II|III|IV)\b", lambda match: _ROMAN_NUMERALS[match.group(1)], text)
    text = re.sub(r"[^A-Z0-9\u0600-\u06FF]+", "", text)
    if not text:
        raise ValueError("pharmacy name normalizes to an empty key")
    return text


def normalize_phone(value: str | None) -> str | None:
    """Return canonical +212 format for Moroccan 05/06/07 numbers, else None."""
    if value is None:
        return None
    digits = re.sub(r"\D", "", value)
    if digits.startswith("00212"):
        digits = digits[5:]
    elif digits.startswith("212"):
        digits = digits[3:]
    elif digits.startswith("0"):
        digits = digits[1:]
    if len(digits) != 9 or digits[0] not in "567":
        return None
    return "+212" + digits


def extract_phone(text: str) -> str | None:
    match = _PHONE_RE.search(text or "")
    return normalize_phone(match.group(0)) if match else None


def strip_phone(text: str) -> str:
    return _PHONE_RE.sub("", text or "").strip()
