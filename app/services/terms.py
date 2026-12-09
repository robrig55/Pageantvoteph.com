"""Split the Terms & Conditions content row into an intro and numbered sections for terms.html.

The stored HTML comes from the old Froala editor: section titles are short top-level paragraphs set at 16px
(not <h2>), and every run of text carries inline Tahoma/grey styles. This rebuilds it with a small tag
allowlist (no style/class attributes) so the page's own design applies, and finds the structure:
  * <h2>, or a short top-level <p> styled 16px          -> new numbered section
  * <h3>/<h4>, or another short top-level title-like <p> -> sub-heading inside the section
  * the first intro paragraph                           -> lead
  * an all-caps intro paragraph (arbitration notice)    -> callout
Manual "1. " prefixes inside <li> are dropped, since the list already numbers its items.
"""
import re
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser

ALLOWED = {"p", "ol", "ul", "li", "a", "strong", "b", "em", "i", "u", "br", "h3", "h4", "img", "blockquote"}
VOID = {"br", "img", "hr", "input", "meta", "link"}
WRAPPERS = {"div", "span", "section", "article", "font"}
KEEP_ATTRS = {"a": ("href", "title", "target", "rel"), "img": ("src", "alt", "title", "width")}
TITLE_MAX = 60


@dataclass
class _Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    kids: list = field(default_factory=list)  # _Node | str

    def text(self) -> str:
        return "".join(k if isinstance(k, str) else k.text() for k in self.kids)

    def has_tag(self, *tags) -> bool:
        return any(isinstance(k, _Node) and (k.tag in tags or k.has_tag(*tags)) for k in self.kids)

    def has_16px(self) -> bool:
        return "16px" in self.attrs.get("style", "") or any(isinstance(k, _Node) and k.has_16px() for k in self.kids)


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].kids.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].kids.append(_Node(tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].kids.append(data)


def _html(node) -> str:
    if isinstance(node, str):
        return escape(node, quote=False)
    inner = "".join(_html(k) for k in node.kids)
    if node.tag not in ALLOWED:  # span, font, div...: keep the contents only
        return inner
    attrs = ""
    for name in KEEP_ATTRS.get(node.tag, ()):
        val = node.attrs.get(name)
        if val is None or (name in ("href", "src") and not re.match(r"^\s*(https?:|mailto:|/|#)", val, re.IGNORECASE)):
            continue
        attrs += f' {name}="{escape(val.strip())}"'
    if node.tag in VOID:
        return f"<{node.tag}{attrs}>"
    if node.tag == "a" and "href" not in attrs:
        return inner
    return f"<{node.tag}{attrs}>{inner}</{node.tag}>"


def _strip_manual_number(li: _Node) -> None:
    """'1. No Refund Policy' inside an auto-numbered <li> -> 'No Refund Policy'."""
    node = li
    while True:
        for i, k in enumerate(node.kids):
            if isinstance(k, str):
                if k.strip():
                    node.kids[i] = re.sub(r"^\s*\d{1,2}\s*[.)]\s+", "", k, count=1)
                    return
                continue
            node = k
            break
        else:
            return


def _clean(s: str) -> str:
    return " ".join(s.replace("\xad", "").replace("\xa0", " ").split())


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "section"


def _is_title(text: str) -> bool:
    return 0 < len(text) <= TITLE_MAX and not re.search(r"[.,:;!?]$", text)


def _is_caps(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return len(letters) > 40 and sum(c.isupper() for c in letters) / len(letters) > 0.9


def _blocks(node):
    """Top-level blocks, looking through wrapper elements."""
    for k in node.kids:
        if isinstance(k, _Node) and k.tag in WRAPPERS:
            yield from _blocks(k)
        else:
            yield k


def split_sections(source: str | None) -> dict:
    """Return {"lead", "intro": [html], "callout": [html], "sections": [{"id", "num", "title", "html"}]}."""
    tree = _Tree()
    tree.feed(source or "")
    tree.close()
    lead, intro, callout, sections, seen = "", [], [], [], set()
    for k in _blocks(tree.root):
        if isinstance(k, str):
            if not k.strip():
                continue
            k = _Node("p", kids=[k])
        for li in k.kids if k.tag in ("ol", "ul") else ():
            if isinstance(li, _Node) and li.tag == "li":
                _strip_manual_number(li)
        text = _clean(k.text())
        if not text and k.tag != "img":
            continue
        title_p = k.tag == "p" and _is_title(text) and not k.has_tag("a", "img")  # a link/image is content, not a title
        if k.tag == "h2" or (title_p and k.has_16px()):
            sid, n = _slug(text), 2
            while sid in seen:
                sid, n = f"{_slug(text)}-{n}", n + 1
            seen.add(sid)
            sections.append({"id": sid, "num": f"{len(sections) + 1:02d}", "title": text, "html": ""})
        elif sections:
            sub = k.tag in ("h3", "h4") or title_p
            sections[-1]["html"] += f"<h3>{escape(text, quote=False)}</h3>" if sub else _html(k)
        elif not lead and k.tag == "p":
            lead = re.sub(r"(\s*<br>)+\s*$", "", "".join(_html(x) for x in k.kids)).strip()
        elif _is_caps(text):
            callout.append(_html(k))
        else:
            intro.append(_html(k))
    return {"lead": lead, "intro": intro, "callout": callout, "sections": sections}
