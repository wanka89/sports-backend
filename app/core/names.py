"""Name helpers shared by the collector and the club-language layer.

Normalisation, transliteration and slugging of club names — the pieces both
``app/collect.py`` (club keys, merging) and ``app/core/club_lang.py``
(cross-language dictionaries) need. Kept dependency-free so neither module
import-circles the other.
"""
from __future__ import annotations

import re

#: characters that only decorate club names — «АО "Спартак"» vs АО Спартак
QUOTE_CHARS = "«»\"'`´'’“”"

#: Cyrillic -> Latin, for slugging canonical club keys (ЦСКА -> cska).
#: Deterministic and total: every Cyrillic letter maps, nothing else changes.
TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "kh", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "y",
    "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def normalize_name(name: str) -> str:
    """Conservative normalisation for cross-provider club matching.

    Lowercase, ё->е, quotes/punctuation -> space, whitespace collapsed.
    Deliberately does not strip words or translate anything: only cosmetic
    differences should merge («ХК СКА» vs «хк ска»), anything else stays
    distinct — a wrong merge is worse than a missed one.
    """
    s = name.lower().replace("ё", "е")
    for ch in QUOTE_CHARS:
        s = s.replace(ch, " ")
    s = "".join(ch if ch.isalnum() or ch == "-" else " " for ch in s)
    return " ".join(s.split())


def has_cyrillic(text: str) -> bool:
    return any("а" <= ch.lower() <= "я" or ch.lower() == "ё" for ch in text)


def transliterate(text: str) -> str:
    """Cyrillic -> Latin per letter; anything else passes through unchanged."""
    return "".join(TRANSLIT.get(ch.lower(), ch) for ch in text)


def slugify(name: str) -> str:
    """ASCII slug for a canonical club key: «HC CSKA Moscow» -> ``hc-cska-moscow``.

    Transliterated first (so «ЦСКА» slugs to ``cska``), then lowercased; runs
    of non-alphanumerics collapse to a single ``-``. Never empty.
    """
    s = _slugify_raw(transliterate(name).lower())
    return s or "club"


def _slugify_raw(s: str) -> str:
    return "-".join(p for p in re.split(r"[^a-z0-9]+", s) if p)
