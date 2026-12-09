"""Split a staff-written legal page (the "privacy-policy" content row) into numbered sections.

The content editor stores one HTML blob: intro paragraphs, then an <h2> per section. The
privacy template shows each section as its own card with a table of contents, so we split on
<h2> here. A heading ending in ":" (e.g. "Cookies offer you many conveniences:") is a
sub-heading, so it stays inside the previous section as an <h3>. The legacy editor's inline
styles and empty wrappers are stripped so the page's own styles apply.
"""
import html
import re

H2 = re.compile(r"<h2\b[^>]*>(.*?)</h2>", re.S | re.I)
TAG = re.compile(r"<[^>]+>")
ANCHOR = re.compile(r"<a\b[^>]*>.*?</a>", re.S | re.I)
EMAIL = re.compile(r"(?<![\w.+-])([\w.+-]+@[\w-]+(?:\.[\w-]+)+)")


def _text(fragment: str) -> str:
    return " ".join(html.unescape(TAG.sub(" ", fragment)).split())


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "section"


def _linkify_emails(fragment: str) -> str:
    """Turn bare email addresses into mailto links, leaving existing <a> elements alone."""
    out, pos = [], 0
    for m in ANCHOR.finditer(fragment):
        out.append(EMAIL.sub(r'<a href="mailto:\1">\1</a>', fragment[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(EMAIL.sub(r'<a href="mailto:\1">\1</a>', fragment[pos:]))
    return "".join(out)


def _clean(fragment: str) -> str:
    fragment = re.sub(r'\s(?:style|class)="[^"]*"', "", fragment)
    fragment = re.sub(r"</?span>", "", fragment)
    fragment = re.sub(r"<a>(.*?)</a>", r"\1", fragment, flags=re.S)  # anchors left with no href
    fragment = re.sub(r"<p>(?:\s|&nbsp;|<br>)*</p>", "", fragment)
    return _linkify_emails(fragment.strip())


def split_sections(source: str | None) -> tuple[str, list[dict]]:
    """Return (intro_html, [{"id", "title", "html"}, ...]) for a legal page."""
    parts = H2.split(source or "")
    intro, sections, seen = _clean(parts[0]), [], set()
    for raw_title, body in zip(parts[1::2], parts[2::2]):
        title = _text(raw_title)
        if not title:
            continue
        if title.endswith(":") and sections:
            sections[-1]["html"] += f"<h3>{html.escape(title)}</h3>" + _clean(body)
            continue
        sid = _slug(title)
        while sid in seen:
            sid += "-2"
        seen.add(sid)
        sections.append({"id": sid, "title": title, "html": _clean(body)})
    return intro, sections
