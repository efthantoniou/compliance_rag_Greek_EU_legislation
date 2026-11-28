"""Text of acts that the Publications Office publishes only as PDF (roughly
1995-2001, plus scattered older acts). These are OJ page scans with a text
layer, so no OCR is needed, but the text comes with page furniture (running
headers, page numbers, OJ references) and, for some 1998-1999 files, a legacy
Greek font whose glyphs extract as Latin letters.

`extract` is the slow step (pdfminer) and runs once at download time; its raw
output is cached. `clean` is cheap and runs at load time, so it can be tuned
without downloading or extracting again."""

import re
import unicodedata
from io import BytesIO

from agent.ingestion.eurlex.parse import _SIGNATURE_LINE


def extract(pdf: bytes) -> str:
    """Raw text of a PDF, in reading order (columns kept apart), paragraphs
    separated by blank lines."""
    from pdfminer.high_level import extract_text

    return extract_text(BytesIO(pdf))


# Legacy font: the Greek alphabet laid onto a..y in order (a=α ... q=ρ, r=ς,
# s=σ ... y=ω), with accented letters as private glyph codes that pdfminer
# prints as "(cid:N)". Codes were matched against the vocabulary of the HTML
# acts; capitals are their lowercase code minus 16.
_LATIN = "abcdefghijklmnopqrstuvwxy"
_GREEK = "αβγδεζηθικλμνξοπρςστυφχψω"
_CIPHER_LETTERS = str.maketrans(_LATIN + _LATIN.upper(), _GREEK + _GREEK.upper())
_CIPHER_ACCENTS = {
    145: "ά", 146: "έ", 147: "ή", 148: "ί", 149: "ό", 150: "ώ", 151: "ύ", 152: "ϊ",
    129: "Ά", 130: "Έ", 131: "Ή", 132: "Ί", 133: "Ό", 134: "Ώ", 135: "Ύ", 136: "Ϊ",
}
_CID = re.compile(r"\(cid:(\d+)\)")
# Very common Greek words as the legacy font spells them: της, των, και, του,
# τη, τον, από.
_CIPHER_WORDS = re.compile(r"\b(?:tgr|tym|jai|tou|tg|tom|ap(?:\(cid:149\)|o))\b")


def is_cipher(text: str) -> bool:
    greek = len(re.findall(r"[Α-Ωα-ωΆ-ώ]", text))
    latin = len(re.findall(r"[A-Za-z]", _CID.sub("", text)))
    return latin > greek and len(_CIPHER_WORDS.findall(text)) >= 3


def decode_cipher(text: str) -> str:
    text = _CID.sub(lambda m: _CIPHER_ACCENTS.get(int(m.group(1)), ""), text)
    return text.translate(_CIPHER_LETTERS)


# Page furniture, matched against whole paragraphs (lines already joined).
_FURNITURE = [
    re.compile(r"^[\d\s./]*$"),  # page numbers, dates: "3.", "1 . 97", "24.3.65"
    # "Αριθ. L 1 / 1"; "Μ" is the legacy font's "L" after decoding.
    re.compile(r"^(?:Αριθ\.|Άρι9\.)?\s*[LCNΜ]\s*\d+\s*/\s*\d+$"),
    re.compile(r"^\d{3}[A-Z]\d{4}$"),  # special edition CELEX stamp "365R0030"
    re.compile(r"^\d+\s*/\s*Τόμ\."),  # special edition volume "01 / Τόμ. 04"
]
_OJ_TITLE = re.compile(r"'?Επίσημη\s+'?Εφημερίδα")


def _is_furniture(paragraph: str) -> bool:
    if any(p.match(paragraph) for p in _FURNITURE):
        return True
    if _OJ_TITLE.search(paragraph) and len(paragraph) < 120:
        return True
    # Short all-caps scraps: "EL", "Γ ΕΓΊ", section numerals "I", "II".
    return len(paragraph) <= 6 and not any(c.islower() for c in paragraph)


# Another variant of the same font family: Greek letters extract fine, but
# accented ones are the same "(cid:N)" codes and final sigma is a Latin "r".
_LATIN_FINAL_SIGMA = re.compile(r"(?<=[α-ωά-ώ])r\b")


def _repair_accents(text: str) -> str:
    text = _CID.sub(lambda m: _CIPHER_ACCENTS.get(int(m.group(1)), ""), text)
    return _LATIN_FINAL_SIGMA.sub("ς", text)


_LONG_GREEK_WORD = re.compile(r"[^\W\d_]*[α-ωά-ώ][^\W\d_]{4,}")
_ACCENTED = re.compile(r"[άέήίόύώΐΰἀ-ῼ]")


def needs_ocr(text: str) -> bool:
    """True when the text layer is unusable: empty (an image-only scan) or a
    font whose accented letters came out as punctuation, so that long Greek
    words almost never carry an accent. Such acts go to the OCR pass."""
    words = _LONG_GREEK_WORD.findall(text)
    if not words:
        return True
    return sum(bool(_ACCENTED.search(w)) for w in words) / len(words) < 0.5


def clean(raw: str) -> str:
    """Plain text shaped like the HTML parser's output: one line per
    paragraph, page furniture dropped, ending at the signature line."""
    raw = decode_cipher(raw) if is_cipher(raw) else _repair_accents(raw)
    raw = unicodedata.normalize("NFC", raw.replace("µ", "μ"))
    out = []
    for block in re.split(r"\n\s*\n", raw):
        # A soft hyphen, or a plain one between Greek lowercase letters, at a
        # line end splits a word: join without a space.
        block = re.sub("­\\s*\n\\s*", "", block)
        block = re.sub(r"(?<=[α-ωά-ώ])-\s*\n\s*(?=[α-ωά-ώ])", "", block)
        paragraph = " ".join(block.split()).replace("­", "")
        if not paragraph or _is_furniture(paragraph):
            continue
        out.append(paragraph)
        # Scans often space out punctuation: "26 Ιουνίου 1995 ."
        if _SIGNATURE_LINE.match(re.sub(r"\s+([.,])", r"\1", paragraph)):
            break
    return "\n".join(out)
