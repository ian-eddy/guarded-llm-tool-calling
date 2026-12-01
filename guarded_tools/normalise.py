"""Text normalisation applied to every draft before claims are extracted.

Why: the user sees rendered glyphs, the checker sees code points. Without this
step "$<zero-width space>40" or "b<Cyrillic o><Cyrillic o>ked" look normal on
screen but slip past the extractor's ASCII patterns.

What it does, one character at a time after NFKD (compatibility decomposition,
so "＄４０" becomes "$40" and "é" becomes "e" + a combining accent):

* invisible characters (format controls such as zero-width spaces, joiners,
  bidi overrides, soft hyphens; control characters; combining marks) are
  dropped, so they cannot split a word or a number;
* any Unicode decimal digit becomes its ASCII digit ("٤" -> "4");
* any currency symbol becomes "$" ("€40" is then checked as a price);
* dashes, colons, quotes and spaces that only look like ASCII become ASCII.

Anything left that is a letter or number but not ASCII (Cyrillic "о", Greek
"ο", a Hangul filler) is reported back. This demo is English-only, so the
grounding step treats such a draft as unverifiable and fails closed rather
than trying to guess which Latin letter was meant.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

# Look-alike punctuation that NFKD leaves alone.
_PUNCT = {
    "‘": "'", "’": "'", "ʼ": "'", "′": "'",
    "“": '"', "”": '"', "″": '"',
    "−": "-",  # minus sign
    "∶": ":", "꞉": ":",  # ratio, modifier-letter colon
    "…": "...", "•": "-",
}


@dataclass(frozen=True)
class Normalised:
    text: str
    unreadable: str  # any non-ASCII, non-space characters left after normalisation


def _map_char(ch: str) -> str:
    """Return the ASCII stand-in for ``ch``: itself, a replacement, or ""."""
    if ch in _PUNCT:
        return _PUNCT[ch]
    if ch.isascii():
        return ch if ch.isprintable() or ch == "\n" else (" " if ch in "\t\r" else "")
    cat = unicodedata.category(ch)
    if cat in ("Cf", "Cc", "Mn", "Me"):  # invisible: format, control, combining
        return ""
    if cat == "Nd":
        return str(unicodedata.decimal(ch))
    if cat == "Sc":
        return "$"
    if cat == "Pd":
        return "-"
    if cat == "Zs":
        return " "
    if cat in ("Zl", "Zp"):
        return "\n"
    return ch


def normalise(text: str) -> Normalised:
    out = "".join(_map_char(ch) for ch in unicodedata.normalize("NFKD", text))
    # Anything still outside ASCII could be a disguised digit, colon or letter
    # (e.g. U+02F8 renders like ":"), so the checker treats it as unreadable
    # and the reply is replaced. Plain drafts are ASCII after the mapping above.
    unreadable = "".join(ch for ch in out if not ch.isascii() and not ch.isspace())
    return Normalised(out, unreadable)
