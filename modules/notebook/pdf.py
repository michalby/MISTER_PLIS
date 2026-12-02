"""A note of the lab notebook as a PDF, in the style of MISTER PLIS's other documents (``mister_plis/report.py``,
``printout.py``: the same header, fonts and footer): its headings, text, lists and tasks, callouts, tables, code,
embedded notes and pictures.

The note's HTML is the one shown on the page (``obsidian.py``); only the subset it produces is understood, every text
is escaped, so nothing in a note becomes PDF markup. Pictures come from the vault (``picture(path) -> bytes``); a
picture from the web isn't fetched.
"""

from __future__ import annotations

from html.parser import HTMLParser
from typing import Callable
from urllib.parse import unquote
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Flowable, KeepTogether, Paragraph, Spacer, Table, TableStyle, XPreformatted

from mister_plis import printout
from mister_plis.i18n import tr
from mister_plis.report import ACCENT, GREY, PANEL, ReportInfo, _Layout, _meta_flowables, fonts

VOID = {"br", "img", "input", "hr", "meta", "link", "wbr", "col", "source"}
# callout kind (obsidian.CALLOUTS' values) → (tint, line)
CALLOUT = {"note": ("#eef3fb", "#2a5d9f"), "tip": ("#e9f6f1", "#1f8a6b"), "success": ("#e9f5ee", "#2e8b57"),
           "warning": ("#fdf4e3", "#d08c00"), "danger": ("#fbeaea", "#c0392b"), "question": ("#f3eefb", "#7c4ef0"),
           "quote": ("#f2f2f2", "#8a8a8a"), "example": ("#f3eefb", "#7c4ef0"), "info": ("#eef3fb", "#2a5d9f")}
FILES = "/notes/files/"


class Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag: str, attrs: dict):
        self.tag, self.attrs, self.children = tag, attrs, []

    @property
    def cls(self) -> str:
        return self.attrs.get("class") or ""


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(Node(tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse(html: str) -> Node:
    t = _Tree()
    t.feed(html or "")
    t.close()
    return t.root


def _styles() -> dict:
    base = printout._styles()  # registers the bold face for <b>
    f = fonts()
    body = ParagraphStyle("nb", parent=base["body"], fontSize=10, leading=13.6, spaceAfter=5)
    return {
        "body": body,
        "h1": ParagraphStyle("n1", fontName=f["bold"], fontSize=15, leading=18.5, spaceBefore=10, spaceAfter=5, textColor="#1d2a3a"),
        "h2": ParagraphStyle("n2", fontName=f["bold"], fontSize=13, leading=16, spaceBefore=9, spaceAfter=4, textColor="#1d2a3a"),
        "h3": ParagraphStyle("n3", fontName=f["bold"], fontSize=11.2, leading=14, spaceBefore=7, spaceAfter=3),
        "h4": ParagraphStyle("n4", fontName=f["bold"], fontSize=10, leading=13, spaceBefore=5, spaceAfter=2),
        "code": ParagraphStyle("nc", fontName="Courier", fontSize=8.4, leading=10.6),
        "cell": ParagraphStyle("nt", parent=body, fontSize=8.6, leading=10.8, spaceAfter=0),
        "head": ParagraphStyle("nth", parent=body, fontName=f["bold"], fontSize=8.6, leading=10.8, spaceAfter=0),
        "callout": ParagraphStyle("nct", parent=body, fontName=f["bold"], spaceAfter=3),
        "small": ParagraphStyle("ns", parent=base["small"], fontSize=8, leading=10),
    }


def _x(text: str) -> str:
    return printout._x(text)


class _Writer:
    def __init__(self, picture: Callable[[str], bytes | None], width: float):
        self.picture = picture
        self.st = _styles()
        self.width = width

    # ---- inline: one paragraph's markup ----
    def inline(self, node: Node) -> str:
        out = []
        for c in node.children:
            if isinstance(c, str):
                out.append(_x(c))
                continue
            t = c.tag
            inner = self.inline(c) if t not in VOID else ""
            if t in ("strong", "b"):
                out.append(f"<b>{inner}</b>")
            elif t in ("em", "i"):
                out.append(f"<i>{inner}</i>")
            elif t == "code":
                out.append(f'<font face="Courier" backColor="{PANEL}">{inner}</font>')
            elif t == "mark":
                out.append(f'<font backColor="#fff1a8">{inner}</font>')
            elif t in ("del", "s"):
                out.append(f"<strike>{inner}</strike>")
            elif t in ("sub", "sup"):
                out.append(f"<{t}>{inner}</{t}>")
            elif t == "br":
                out.append("<br/>")
            elif t == "a":
                href = c.attrs.get("href", "")
                if href.lower().startswith(("https:", "http:", "mailto:")):
                    out.append(f'<a href="{escape(href, {chr(34): "&quot;"})}" color="{ACCENT}">{inner}</a>')
                else:
                    out.append(f'<font color="{ACCENT}">{inner}</font>')
            elif t == "input" and c.attrs.get("type") == "checkbox":
                pass  # a task's box is drawn beside its text (listing)
            elif t == "span" and ("note-missing" in c.cls or "wikilink-missing" in c.cls):
                out.append(f'<font color="{GREY}">{inner}</font>')
            elif t == "img":
                alt = c.attrs.get("alt") or ""
                out.append(f'<font color="{GREY}">[{_x(tr("picture"))}{": " + _x(alt) if alt else ""}]</font>')
            else:
                out.append(inner)
        return "".join(out)

    def para(self, node: Node, style) -> list:
        """A paragraph, its pictures on their own (between the text before and after them)."""
        out, run = [], Node(node.tag, node.attrs)

        def flush():
            text = self.inline(run).strip()
            if text and text != "<br/>":
                out.append(Paragraph(text, style))
            run.children = []

        for c in node.children:
            if isinstance(c, Node) and c.tag == "img":
                flush()
                pic = self.image(c)
                out.append(pic if pic is not None else Paragraph(self.inline(_wrap(c)), style))
            else:
                run.children.append(c)
        flush()
        return out

    def image(self, node: Node, width: float | None = None):
        src = node.attrs.get("src", "")
        if not src.startswith(FILES):
            return None
        data = self.picture(unquote(src[len(FILES):]))
        if not data:
            return None
        room = width or self.width
        try:
            wanted = float(node.attrs.get("width") or 0) * 0.75  # Obsidian's |300: CSS pixels → points
        except ValueError:
            wanted = 0
        pic = printout._picture(data, min(room, wanted) if wanted else room, 150 * mm)
        if pic is not None:
            pic.spaceBefore, pic.spaceAfter = 2, 6
        return pic

    # ---- blocks ----
    def blocks(self, node: Node, width: float | None = None) -> list:
        width = width or self.width
        out: list = []
        loose = Node("p", {})  # text and inline tags straight inside a block (a list item without <p>)

        def flush():
            if any(isinstance(c, Node) or c.strip() for c in loose.children):
                out.extend(self.para(loose, self.st["body"]))
            loose.children = []

        for c in node.children:
            if isinstance(c, str) or c.tag not in BLOCK_TAGS:
                loose.children.append(c)
                continue
            flush()
            out += self.block(c, width)
        flush()
        return out

    def block(self, c: Node, width: float) -> list:
        t = c.tag
        if t in ("h1", "h2", "h3", "h4", "h5", "h6"):
            return [Paragraph(self.inline(c), self.st[t if t in ("h1", "h2", "h3") else "h4"])]
        if t == "p":
            return self.para(c, self.st["body"])
        if t in ("ul", "ol"):
            return self.listing(c, width, 0)
        if t == "pre":
            return [self.boxed([XPreformatted(_x(_text(c).rstrip("\n")), self.st["code"])], width, PANEL, None)]
        if t == "hr":
            return [Spacer(0, 3), printout._Rule(width), Spacer(0, 6)]
        if t == "table":
            return self.table(c, width)
        if t == "blockquote":
            return [self.boxed(self.blocks(c, width - 14), width, None, "#c9ced6")]
        if t == "div" and "callout" in c.cls:
            kind = next((k[len("callout-"):] for k in c.cls.split() if k.startswith("callout-")), "note")
            tint, line = CALLOUT.get(kind, CALLOUT["note"])
            inner = []
            for d in c.children:
                if isinstance(d, Node) and "callout-title" in d.cls:
                    inner.append(Paragraph(self.inline(d), ParagraphStyle("ct", parent=self.st["callout"], textColor=line)))
                elif isinstance(d, Node) and d.tag in BLOCK_TAGS:
                    inner += self.block(d, width - 16)
                elif isinstance(d, Node) or d.strip():
                    inner += self.para(_wrap(d), self.st["body"])
            return [self.boxed(inner, width, tint, line)]
        if t == "div" and "note-embed" in c.cls:
            inner = []
            for d in c.children:
                if isinstance(d, Node) and d.tag == "a" and "note-embed-title" in d.cls:
                    inner.append(Paragraph(f'<font color="{ACCENT}">{self.inline(d)}</font>', self.st["h4"]))
                elif isinstance(d, Node) and d.tag in BLOCK_TAGS:
                    inner += self.block(d, width - 16)
            return [self.boxed(inner, width, "#fafbfc", "#c9ced6", box=True)]
        return self.blocks(c, width)  # div.note-table and anything else: its content

    def listing(self, node: Node, width: float, depth: int) -> list:
        out, n = [], 0
        start = node.attrs.get("start")
        if start and start.isdigit():
            n = int(start) - 1
        for li in (c for c in node.children if isinstance(c, Node) and c.tag == "li"):
            n += 1
            task = "task" in li.cls
            bullet = "" if task else (f"{n}." if node.tag == "ol" else ("•" if depth % 2 == 0 else "–"))
            indent = 14 * (depth + 1)
            style = ParagraphStyle(f"li{depth}", parent=self.st["body"], leftIndent=indent, bulletIndent=indent - 12, spaceAfter=2)
            sub = [c for c in li.children if isinstance(c, Node) and c.tag in ("ul", "ol")]
            rest = Node("li", li.attrs)
            rest.children = [c for c in li.children if c not in sub]
            first = True
            for f in self.blocks(rest, width - indent):
                if isinstance(f, Paragraph) and first and task:  # the tick box, drawn, beside the task's first line
                    box = _Check(any(i.tag == "input" and "checked" in i.attrs for i in _all(li, "input")))
                    t = Table([["", box, Paragraph(f.text, self.st["body"])]], colWidths=[indent - 14, 14, width - indent], hAlign="LEFT")
                    t.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                           ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (1, 0), (1, 0), 2.2)]))
                    t.spaceAfter = 2
                    f, first = t, False
                elif isinstance(f, Paragraph):
                    f = Paragraph(f.text, style, bulletText=bullet if first and bullet else None)
                    first = False
                out.append(f)
            for s in sub:
                out += self.listing(s, width, depth + 1)
        return out + [Spacer(0, 3)] if depth == 0 else out

    def table(self, node: Node, width: float) -> list:
        rows: list[list] = []
        head = 0
        for tr_ in _all(node, "tr"):
            cells = [c for c in tr_.children if isinstance(c, Node) and c.tag in ("td", "th")]
            if not cells:
                continue
            if all(c.tag == "th" for c in cells) and len(rows) == head:
                head += 1
            rows.append([Paragraph(self.inline(c) or "", self.st["head" if c.tag == "th" else "cell"]) for c in cells])
        if not rows:
            return []
        n = max(len(r) for r in rows)
        rows = [r + [""] * (n - len(r)) for r in rows]
        t = Table(rows, colWidths=[width / n] * n, repeatRows=head, hAlign="LEFT")
        style = [("INNERGRID", (0, 0), (-1, -1), 0.25, "#c2c2c2"), ("BOX", (0, 0), (-1, -1), 0.6, "#555555"),
                 ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                 ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("ROWBACKGROUNDS", (0, head), (-1, -1), ["#ffffff", "#f6f7f9"])]
        if head:
            style += [("BACKGROUND", (0, 0), (-1, head - 1), "#e4e4e4"), ("LINEBELOW", (0, head - 1), (-1, head - 1), 0.6, "#555555")]
        t.setStyle(TableStyle(style))
        return [t, Spacer(0, 7)]

    @staticmethod
    def boxed(inner: list, width: float, tint: str | None, line: str | None, box: bool = False) -> Table:
        """``inner`` in a tinted box with a line down its left side (a callout, a quote, code)."""
        t = Table([[inner or [Spacer(0, 0)]]], colWidths=[width], hAlign="LEFT")
        style = [("LEFTPADDING", (0, 0), (-1, -1), 10 if line else 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                 ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
        if tint:
            style.append(("BACKGROUND", (0, 0), (-1, -1), tint))
        if box:
            style.append(("BOX", (0, 0), (-1, -1), 0.5, line))
        elif line:
            style.append(("LINEBEFORE", (0, 0), (0, -1), 2.2, line))
        t.setStyle(TableStyle(style))
        t.spaceAfter = 7
        return t


class _Check(Flowable):
    """A task's tick box: empty, or ticked in the accent colour."""

    def __init__(self, on: bool, size: float = 8.4):
        super().__init__()
        self.on, self.size = on, size

    def wrap(self, *_):
        return self.size, self.size

    def draw(self):
        c, s = self.canv, self.size
        c.setLineWidth(0.8)
        c.setStrokeColor(ACCENT if self.on else GREY)
        c.roundRect(0, 0, s, s, 1.2, stroke=1, fill=0)
        if self.on:
            c.setLineWidth(1.3)
            c.setLineCap(1)
            c.setLineJoin(1)
            p = c.beginPath()
            p.moveTo(s * 0.2, s * 0.52)
            p.lineTo(s * 0.42, s * 0.28)
            p.lineTo(s * 0.82, s * 0.78)
            c.drawPath(p, stroke=1, fill=0)


BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "pre", "hr", "table", "blockquote", "div"}


def _wrap(c) -> Node:
    n = Node("p", {})
    n.children = [c]
    return n


def _text(node: Node) -> str:
    return "".join(c if isinstance(c, str) else _text(c) for c in node.children)


def _all(node: Node, tag: str):
    for c in node.children:
        if isinstance(c, Node):
            if c.tag == tag:
                yield c
            else:
                yield from _all(c, tag)


def note_flowables(html: str, picture: Callable[[str], bytes | None], width: float) -> list:
    return _Writer(picture, width).blocks(parse(html))


def note_pdf(note: dict, info: ReportInfo, picture: Callable[[str], bytes | None]) -> bytes:
    """``note``: the index's note (``title``, ``folder``, ``html``, ``backlinks``); ``info``: the document's header
    (``mister_plis.services.report_info``); ``picture(vault path)``: a picture's bytes, or None."""
    width = printout._width()
    lay = _Layout(A4, False, 8, 0.8, printout.MARGIN)
    story = _meta_flowables(info, lay, 0, 0, "") + note_flowables(note.get("html") or "", picture, width)
    if note.get("backlinks"):
        names = " · ".join(_x(b.get("title") or "") for b in note["backlinks"])
        st = _styles()
        story += [Spacer(0, 6), printout._Rule(width), Spacer(0, 3),
                  KeepTogether([Paragraph(f'<font color="{GREY}">{_x(tr("Linked from"))}:</font> {names}', st["small"])])]
    return printout._doc(info, story)
