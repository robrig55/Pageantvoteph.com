"""Split a pageant name into the stacked Top 9 / Congratulations infographic title: small line, big line(s), small line.

  Miss Generation 2026/2027                     -> MISS / GENERATION / 2026/2027
  Mr and Miss Crown Of Excellence SA 2027       -> MR AND MISS / CROWN OF EXCELLENCE SA / 2027
  Binibining Baluyot - Power Scents Award 2026  -> BINIBINING / BALUYOT / POWER SCENTS AWARD 2026

Organizers can choose the lines themselves by typing "|" in the title: "Miss | Generation | 2027".
"""
from __future__ import annotations

import re

# Letter widths of the title font (Mokoto), in em.
_WIDTHS = {
    "A": .65, "B": .64, "C": .58, "D": .64, "E": .57, "F": .57, "G": .64, "H": .63, "I": .19, "J": .54, "K": .59,
    "L": .55, "M": .83, "N": .68, "O": .66, "P": .63, "Q": .75, "R": .63, "S": .58, "T": .63, "U": .65, "V": .65,
    "W": .99, "X": .62, "Y": .64, "Z": .6, "1": .23, " ": .47, "/": .54, "-": .35, "&": .81, ".": .17, ",": .17,
    ":": .3, "(": .41, ")": .41, "'": .29, "!": .3,
}
_BIG_SPACING, _SMALL_SPACING = .16, .125        # letter-spacing, same as .w2 and .w1/.w3 in infograph_render.html
_MAX_WIDTH = 880                                # px available on the 1080 px board
_BIG, _WRAP_BELOW, _BIG_WRAPPED = 68, 44, 46    # wrap the big line in two when it would get smaller than 44 px
_SMALL, _SMALL_MIN = 41, 26

_RANK = r"(?:(?:little|teen)\s+)?(?:miss|m[ií]ster|mrs|mr|ms|binibining)\b\.?(?:\s+teen\b)?"
_PREFIX = re.compile(
    rf"(?:{_RANK}(?:\s*(?:&|\band\b)\s*{_RANK})*"
    r"|(?:the\s+)?(?:faces?|queen|king|princess|prince|mutya)\s+(?:of|ng)\b(?:\s+the\b)?)\s*(?=\S)", re.I)
_YEAR = re.compile(r"\s+((?:19|20)\d\d(?:\s*[/-]\s*\d{2,4})?)$")
_DASH = re.compile(r"\s+[-:]\s*|\s*[-:]\s+")


def _em(text: str, spacing: float) -> float:
    return sum(_WIDTHS.get(c, .68) + spacing for c in text.upper()) or 1


def _split(title: str) -> tuple[str, str, str]:
    title = " ".join(re.sub("[–—]", "-", title.replace("’", "'")).split())
    if "|" in title:
        parts = [x.strip() for x in title.split("|") if x.strip()]
        if len(parts) >= 3:
            return parts[0], parts[1], " ".join(parts[2:])
        if len(parts) == 2:
            return "", parts[0], parts[1]
        title = parts[0] if parts else ""
    main, last = title, ""
    if len(halves := _DASH.split(title, maxsplit=1)) == 2 and all(halves):
        main, last = halves
    elif m := _YEAR.search(title):
        main, last = title[:m.start()], m.group(1)
    m = _PREFIX.match(main)
    return (main[:m.end()].strip(), main[m.end():], last) if m else ("", main, last)


def title_lines(title: str, max_width: int = _MAX_WIDTH) -> dict:
    """Text and font sizes for the template: first, big (1 or 2 lines), last, their sizes, and the top position."""
    first, main, last = _split(title)
    big, size = [main], min(_BIG, max_width / _em(main, _BIG_SPACING))
    words = main.split()
    if size < _WRAP_BELOW and len(words) > 1:
        big = min(([" ".join(words[:i]), " ".join(words[i:])] for i in range(1, len(words))),
                  key=lambda pair: max(_em(x, _BIG_SPACING) for x in pair))
        size = min(_BIG_WRAPPED, max_width / max(_em(x, _BIG_SPACING) for x in big))
    big_width = size * max(_em(x, _BIG_SPACING) for x in big)

    def small(text: str) -> float:
        em = _em(text, _SMALL_SPACING)
        wanted = max(_SMALL_MIN, big_width * 1.1 / em)      # not much wider than the big line
        return round(min(_SMALL, .8 * size if len(big) > 1 else _SMALL, wanted, max_width / em), 1)

    first_size, last_size = small(first) if first else 0, small(last) if last else 0
    pull = .147 * size - .4 * (_SMALL - last_size) if last else 0     # tuck the last line under the big one
    height = first_size + size * len(big) + last_size - pull
    return {"first": first, "big": big, "last": last, "first_size": first_size, "big_size": round(size, 1),
            "last_size": last_size, "pull": round(pull, 1), "top": max(197, round(203 + (140 - height) / 2))}


# Congratulations (winner_new*): same three lines, in Arial Bold. Widths in em (Arial regular is never wider).
_ARIAL = {
    "B": .72, "E": .67, "F": .61, "G": .78, "I": .28, "J": .56, "L": .61, "M": .83, "O": .78, "P": .67, "Q": .78,
    "S": .67, "T": .61, "V": .67, "W": .94, "X": .67, "Y": .67, "Z": .61, " ": .28, "/": .28, "-": .33, ".": .28,
    ",": .28, ":": .33, "(": .33, ")": .33, "'": .24, "!": .33, **{n: .56 for n in "0123456789"},
}
_WIN_WIDTH, _WIN_BIG, _WIN_WRAP_BELOW, _WIN_BIG_WRAPPED, _WIN_SMALL = 900, 74, 50, 46, 38


def _arial_em(text: str) -> float:
    return sum(_ARIAL.get(c, .73) for c in text.upper()) or 1


def fit_arial(text: str, size: float, width: float) -> float:
    """Largest font size up to `size` that keeps the upper-cased text on one line of `width` px."""
    return round(min(size, width / _arial_em(text)), 1)


def winner_title_lines(title: str) -> dict:
    """Like title_lines(), for the space between the logos and the "Congratulations" lettering."""
    first, main, last = _split(title)
    big, size = [main], fit_arial(main, _WIN_BIG, _WIN_WIDTH)
    words = main.split()
    if size < _WIN_WRAP_BELOW and len(words) > 1:
        big = min(([" ".join(words[:i]), " ".join(words[i:])] for i in range(1, len(words))),
                  key=lambda pair: max(map(_arial_em, pair)))
        size = min(fit_arial(x, _WIN_BIG_WRAPPED, _WIN_WIDTH) for x in big)
    small = 27 if len(big) > 1 else _WIN_SMALL
    first_size = fit_arial(first, small, _WIN_WIDTH) if first else 0
    last_size = fit_arial(last, small, _WIN_WIDTH) if last else 0
    height = first_size + size * len(big) + last_size
    return {"first": first, "big": big, "last": last, "first_size": first_size, "big_size": size,
            "last_size": last_size, "top": round(203 + (148 - height) / 2)}
