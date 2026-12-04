"""
Repairs text that was decoded with the wrong character set before it reached the library.

Two failures show up in scraped sources:

  UTF-8 read as Latin-1 / Windows-1252   "ä¸­æ ‡" should be Chinese, "Ð Ð¾Ñ Ñ Ð¸Ñ" Russian
  Windows-1251 read as Latin-1           "Ðîññèÿ" should be "Россия"

Text damaged this way is invisible to search: no query in any language matches it. The
repair is conservative. A run of suspicious characters is replaced only when its bytes
are valid UTF-8, and the Windows-1251 path runs only when most letters of the whole text
sit in the range Cyrillic letters occupy in that code page, which real Western European
text never does.
"""
from __future__ import annotations

import re

# Characters Windows-1252 puts in 0x80-0x9F, mapped back to their byte.
_CP1252 = {}
for _b in range(0x80, 0xA0):
    try:
        _CP1252[bytes([_b]).decode("cp1252")] = _b
    except UnicodeDecodeError:
        pass

_SUSPECT = re.compile("[\u0080-ÿ" + "".join(re.escape(c) for c in _CP1252) + "]{2,}")


def _bytes(run: str) -> bytes:
    return bytes(_CP1252.get(ch, ord(ch) if ord(ch) < 256 else 0x3F) for ch in run)


def _fix_utf8(text: str) -> str:
    def sub(m: re.Match) -> str:
        raw = _bytes(m.group(0))
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
        # A long run with a few bytes lost on the way (a dropped or substituted character)
        # is still recovered; a short or mostly undecodable run is left exactly as it was.
        loose = raw.decode("utf-8", errors="ignore")
        kept = len(loose.encode("utf-8"))
        if len(raw) >= 12 and kept >= 0.85 * len(raw):
            return loose
        return m.group(0)
    return _SUSPECT.sub(sub, text)


def _looks_cp1251(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    if len(letters) < 20:
        return False
    high = sum("À" <= ch <= "ÿ" for ch in letters)
    return high / len(letters) > 0.5


def _fix_cp1251(text: str) -> str:
    out = []
    for ch in text:
        if "\u0080" <= ch <= "ÿ":
            try:
                out.append(bytes([ord(ch)]).decode("cp1251"))
                continue
            except UnicodeDecodeError:
                pass
        out.append(ch)
    return "".join(out)


def repair_info(text: str) -> tuple[str, str]:
    """(repaired text, what was wrong): "" when nothing was changed, else "utf8" or "cp1251"."""
    if not text or text.isascii():
        return text, ""
    kind = ""
    for _ in range(2):  # text can be mis-decoded twice
        fixed = _fix_utf8(text)
        if fixed == text:
            break
        text, kind = fixed, "utf8"
    if _looks_cp1251(text):
        return _fix_cp1251(text), "cp1251"
    return text, kind


def repair(text: str) -> str:
    return repair_info(text)[0]


_CJK = re.compile("[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff]+")


def cjk_expand(text: str) -> str:
    """Chinese, Japanese and Korean are written without spaces. Rewriting each run as its
    overlapping pairs of characters gives a keyword index something to match without a word
    segmenter. Applied to both the indexed text and the query."""
    def sub(m: re.Match) -> str:
        run = m.group(0)
        grams = [run] if len(run) == 1 else [run[i:i + 2] for i in range(len(run) - 1)]
        return " " + " ".join(grams) + " "
    return _CJK.sub(sub, text)


def script_of(text: str) -> str:
    """Dominant writing system of a text: latin, cyrillic, cjk, arabic, other or none."""
    counts = {"latin": 0, "cyrillic": 0, "cjk": 0, "arabic": 0, "other": 0}
    for ch in text:
        if not ch.isalpha():
            continue
        o = ord(ch)
        if o < 0x250:
            counts["latin"] += 1
        elif 0x400 <= o < 0x530:
            counts["cyrillic"] += 1
        elif 0x2E80 <= o < 0xA000 or 0xAC00 <= o < 0xD7B0 or 0xF900 <= o < 0xFB00 or 0x20000 <= o < 0x31350:
            counts["cjk"] += 1
        elif 0x600 <= o < 0x780 or 0xFB50 <= o < 0xFE00 or 0xFE70 <= o < 0xFF00:
            counts["arabic"] += 1
        else:
            counts["other"] += 1
    total = sum(counts.values())
    if total == 0:
        return "none"
    # One CJK character carries about as much as a short word, so weight it up.
    counts["cjk"] *= 3
    return max(counts, key=counts.get)
