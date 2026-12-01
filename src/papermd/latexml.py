"""LaTeXML HTML (arXiv's native HTML and ar5iv) -> Document.

Both arXiv and ar5iv publish papers converted from TeX by LaTeXML, so one parser
covers both. It walks the `ltx_*` class vocabulary instead of doing a generic
HTML->Markdown pass, which is what keeps math (as LaTeX), equation numbers,
tables, captions, citations, footnotes and the bibliography intact.
"""
from __future__ import annotations

import base64
import binascii
import re
import sys
from typing import Iterable
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from bs4.element import NavigableString, Tag

from .safety import (
    IMAGE_RE, alt_text, code_fence, code_span, escape_text, map_text, safe_math, safe_url, same_origin, strip_controls,
    unescape_text,
)  # fmt: skip
from .model import Block, Document, Footnote, Reference, Section
from .textutil import identifiers, split_names, squash


class NotLatexml(ValueError):
    """The page is not LaTeXML output (for example an arXiv error page)."""


EMPTY: frozenset[str] = frozenset()
HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
SKIP_TAGS = frozenset(
    "script style button nav svg noscript head meta link footer header annotation annotation-xml "
    "template iframe form input select".split()
)
SKIP_CLASSES = frozenset(
    "ltx_page_footer ltx_page_header ltx_page_navbar ltx_page_logo ltx_TOC ltx_pagination ltx_rule "
    "ltx_ERROR ltx_role_affiliationtext package-alerts ar5iv-footer".split()
)
BLOCK_TAGS = frozenset(
    "p div section article figure table ul ol dl blockquote pre h1 h2 h3 h4 h5 h6 figcaption hr center "
    "tbody thead tfoot tr td th li dt dd".split()
)
BLOCK_CLASSES = frozenset(
    "ltx_equation ltx_equationgroup ltx_tabular ltx_listing ltx_theorem ltx_proof ltx_float".split()
)
SECTION_LEVELS = {
    "ltx_part": 2, "ltx_chapter": 2, "ltx_section": 2, "ltx_appendix": 2, "ltx_bibliography": 2,
    "ltx_glossary": 2, "ltx_index": 2, "ltx_subsection": 3, "ltx_subsubsection": 4, "ltx_paragraph": 5,
    "ltx_subparagraph": 6,
}  # fmt: skip
NOTE_ROLES = {"footnote", "footnotetext", "endnote"}
BULLETS = set("•∙·◦‣▪■□–—-*○●⁃")
PH_RE = re.compile("\x00(\\d+)\x00")
MATH_SPAN_RE = re.compile(r"(\$[^$]*\$)")


def classes(el: Tag) -> frozenset[str]:
    value = el.get("class")
    if not value:
        return EMPTY
    return frozenset(value.split() if isinstance(value, str) else value)


def math_tex(el: Tag, display: bool = False) -> str:
    """LaTeX source of a <math> element, made inert for renderers that do not typeset math."""
    tex = el.get("alttext") or ""
    if not tex:
        annotation = el.find("annotation", attrs={"encoding": "application/x-tex"})
        tex = annotation.get_text() if annotation else el.get_text()
    tex = re.sub(r"(?<!\\)%[ \t]*\r?\n\s*", "", tex)  # LaTeXML wraps long sources with "%\n"
    tex = squash(strip_controls(tex))
    if display:
        tex = re.sub(r"^(?:\\displaystyle\s*)+", "", tex)
    return safe_math(tex)


def equation_block(tex: str, number: str = "", eid: str = "") -> Block:
    body = f"{tex} \\tag{{{safe_math(number)}}}" if number else tex
    return Block("equation", f"$$\n{body}\n$$", {"latex": tex, "number": number, "id": eid})


def wrap(text: str, mark: str) -> str:
    """Wrap `text` in an emphasis mark, keeping surrounding whitespace outside."""
    core = text.strip()
    if not core or "\x00" in core:
        return text
    lead = text[: len(text) - len(text.lstrip())]
    trail = text[len(text.rstrip()) :]
    return f"{lead}{mark}{core}{mark}{trail}"


class _Code(str):
    """An inline code span that remembers its raw content, so that touching spans can merge."""

    raw: str = ""


def _code(raw: str) -> str:
    span = _Code(code_span(raw))
    span.raw = raw
    return span


def join_inline(pieces: Iterable[str]) -> str:
    """Concatenate inline Markdown without ever letting two code spans touch.

    Touching backtick strings read as one delimiter of another length: the spans no longer
    close where they should and their content, which is not escaped, is parsed as Markdown.
    Code from neighbouring elements (a font switch in the middle of an identifier) becomes one
    span; in any other case a space keeps the backticks apart.
    """
    out: list[str] = []
    raws: list[str] = []  # contents of the code spans at the end of the line so far

    def add(piece: str) -> None:
        if out and out[-1].endswith("`") and piece.startswith("`"):
            out.append(" ")
        out.append(piece)

    for piece in pieces:
        if isinstance(piece, _Code):
            raws.append(piece.raw)
        elif piece:
            if raws:
                add(_code("".join(raws)))
                raws.clear()
            add(piece)
    if raws and not out:
        return _code("".join(raws))  # still one span: an enclosing element can merge it further
    if raws:
        add(_code("".join(raws)))
    return "".join(out)


def tidy(text: str) -> str:
    text = squash(text)
    return re.sub(r"\s+(\[\^\d+\])", r"\1", text)


UNCONVERTED_INLINE = "LaTeXML could not convert part of this paragraph (unsupported macro); something may be missing"
UNCONVERTED_BLOCK = "LaTeXML could not convert content here (unsupported macro); something may be missing"


# Alt texts LaTeXML writes when the author gave none: they describe nothing.
EMPTY_ALTS = {"refer to caption", "[uncaptioned image]", "uncaptioned image", "image"}


class Converter:
    def __init__(self, base_url: str, strip_citations: bool = False, page_url: str = "") -> None:
        self.base_url = base_url  # what relative links resolve against (a <base> may change it)
        self.page_url = page_url or base_url  # where the page was really read from
        self.base_path = urlparse(base_url).path.rstrip("/")
        self.paper_dir = self.paper_segment = ""
        if re.search(r"//(?:www\.)?arxiv\.org/html/[^?#]*[^/?#]/?$", base_url):
            self.paper_url = base_url.rstrip("/")
            self.paper_dir = self.paper_url + "/"
            self.paper_segment = self.paper_url.rsplit("/", 1)[-1]
        self.strip_citations = strip_citations
        self.footnotes: list[Footnote] = []
        self.references: list[Reference] = []
        self.errors = 0
        self._held: list[Block] = []

    # -- helpers ----------------------------------------------------------
    def abs(self, href: str) -> str:
        """Resolve a link or image path against the page; "" if the result is not a safe URL.

        arXiv serves a paper at /html/<id>v<n> (no trailing slash) and writes image paths
        either with that segment ("<id>v<n>/x1.png") or without it ("x1.png"); both live
        below /html/<id>v<n>/.
        """
        if self.paper_dir and not urlparse(href).scheme and not href.startswith(("/", "#")):
            first = href.split("/", 1)[0]
            target = urljoin(self.paper_dir if first != self.paper_segment else self.paper_url, href)
        else:
            target = urljoin(self.base_url, href)
        # Only http(s)/mailto (and file: for a page saved on disk); "" for anything else.
        return safe_url(target, allow_file=self.base_url.startswith("file:"))

    def image(self, el: Tag) -> str:
        """`![description](url)` for an <img>, or "" if it has no source.

        The URL is kept only if the image is served from where the page itself came from (same
        scheme and host; for a page on disk, the page's own folder). Anything else, such as an
        image on a third-party host or one embedded as data, gets an empty URL: the renderer
        then shows the description, or nothing if there is none.
        """
        src = (el.get("src") or "").strip()
        if not src:
            return ""
        target = "" if src.lower().startswith("data:") else self.abs(src)
        if target and not same_origin(target, self.page_url):
            target = ""
        alt = squash(strip_controls(el.get("alt") or ""))
        return f"![{'' if alt.lower() in EMPTY_ALTS else alt_text(alt)}]({target})"

    def hold(self, blocks: Iterable[Block]) -> str:
        """Park block-level content found in an inline context; `_emit` restores it."""
        out = ""
        for block in blocks:
            self._held.append(block)
            out += f"\x00{len(self._held) - 1}\x00"
        return out

    def unhold(self, text: str) -> str:
        return PH_RE.sub(lambda m: " " + squash(self._held[int(m.group(1))].text) + " ", text)

    def plain(self, el: Tag) -> str:
        """Inline text without emphasis marks or footnotes (titles, labels)."""
        return squash(self.unhold(self.kids(el, emph=False, notes=False)))

    def rich(self, el: Tag) -> str:
        """Inline Markdown on a single line (captions, table cells, references)."""
        return tidy(self.unhold(self.kids(el, notes=False)))

    def is_block(self, el: Tag) -> bool:
        return el.name in BLOCK_TAGS or bool(classes(el) & BLOCK_CLASSES)

    # -- inline -----------------------------------------------------------
    def kids(self, el: Tag, **ctx) -> str:
        return join_inline(self.inline(child, **ctx) for child in el.children)

    def inline(
        self, node, emph: bool = True, notes: bool = True, bold: bool = False, ital: bool = False, code: bool = False
    ) -> str:
        """Inline Markdown for `node`. With `code`, the result goes inside a code span or fence,
        where nothing is interpreted and nothing can be escaped: text is kept as it is."""
        if isinstance(node, NavigableString):
            if type(node) is not NavigableString:  # comments, doctype, CDATA
                return ""
            text = re.sub(r"\s+", " ", strip_controls(str(node)))
            return text if code else escape_text(text)
        el, name, c = node, node.name, classes(node)
        if name in SKIP_TAGS or c & SKIP_CLASSES:
            if "ltx_ERROR" in c:
                self.errors += 1
            return ""
        if name == "math":
            if node.get("display") == "block":
                tex = math_tex(el, display=True)
                return self.hold([equation_block(tex)]) if tex else ""
            tex = math_tex(el)
            return f"${tex}$" if tex else ""
        if name == "br":
            return " "
        if name == "img":
            return self.image(el)
        if "ltx_note" in c:
            return self.note(el, c) if notes else ""
        if name == "cite" or "ltx_cite" in c:
            return "" if self.strip_citations else self.kids(el, emph=False, notes=notes, code=code)
        if self.is_block(el):
            return self.hold(self.block(el))

        if name in ("sup", "sub"):
            inner = self.kids(el, emph=False, notes=notes, code=code).strip()
            return f"<{name}>{inner}</{name}>" if inner and emph else inner
        mono = name in ("code", "tt", "kbd", "samp") or "ltx_font_typewriter" in c or "ltx_verbatim" in c
        if name == "a" and mono:
            return self.link(el, c, self.kids(el, emph=False, notes=notes, code=code))
        if mono and emph and self.stays_inline(el):
            return _code(self.kids(el, emph=False, notes=False, code=True))
        want_bold = name in ("b", "strong") or "ltx_font_bold" in c
        want_ital = name in ("i", "em") or bool(c & {"ltx_font_italic", "ltx_font_slanted", "ltx_emph"})
        add_bold, add_ital = want_bold and not bold, want_ital and not ital
        inner = self.kids(el, emph=emph, notes=notes, bold=bold or want_bold, ital=ital or want_ital, code=code)
        if name == "a":
            return self.link(el, c, inner)
        if name == "span" and "ltx_p" in c:
            inner += " "
        if emph and (add_bold or add_ital):
            return wrap(inner, "***" if add_bold and add_ital else "**" if add_bold else "*")
        return inner

    def stays_inline(self, el: Tag) -> bool:
        """Nothing inside `el` has to leave the line: no block, display equation or footnote."""
        for node in el.find_all(True):
            if "ltx_note" in classes(node) or self.is_block(node) or (node.name == "math" and node.get("display") == "block"):
                return False
        return True

    def link(self, el: Tag, c: frozenset[str], inner: str) -> str:
        href = (el.get("href") or "").strip()
        text = inner.strip()
        if not href or not text or href.startswith("#") or href.lower().startswith("mailto:"):
            return inner
        target = self.abs(href)
        if not target:  # javascript:, data:, vbscript: ... in any letter case
            return inner
        parsed = urlparse(target)
        internal = ("ltx_ref" in c and not c & {"ltx_href", "ltx_url"}) or (
            parsed.fragment and parsed.path.rstrip("/") == self.base_path
        )
        if internal or "\x00" in text:
            return inner
        if unescape_text(text) in (href, target):
            return f"<{target}>"
        return f"[{text}]({target})"

    def note(self, el: Tag, c: frozenset[str]) -> str:
        role = next((name[len("ltx_role_") :] for name in c if name.startswith("ltx_role_")), "footnote")
        content = el.find(class_="ltx_note_content")
        if role not in NOTE_ROLES or content is None:
            return ""
        parts = []
        for child in content.children:
            if isinstance(child, Tag) and classes(child) & {"ltx_note_mark", "ltx_tag_note", "ltx_tag"}:
                continue
            parts.append(self.inline(child, notes=False))
        text = tidy(self.unhold(join_inline(parts)))
        if not text:
            return ""
        self.footnotes.append(Footnote(len(self.footnotes) + 1, text))
        return f"[^{len(self.footnotes)}]"

    # -- block ------------------------------------------------------------
    def flow(self, nodes: Iterable) -> list[Block]:
        """Convert mixed inline/block content into a list of blocks."""
        out: list[Block] = []
        buffer: list[str] = []
        errors_before = self.errors

        def flush() -> None:
            nonlocal errors_before
            if buffer:
                blocks = self._emit(join_inline(buffer))
                if self.errors > errors_before:
                    if blocks:
                        next((b for b in blocks if b.kind == "paragraph"), blocks[0]).warn(UNCONVERTED_INLINE)
                    else:  # the paragraph held nothing but the unconverted macro
                        blocks = [Block("warning", "").warn(UNCONVERTED_BLOCK)]
                out.extend(blocks)
                buffer.clear()
            errors_before = self.errors

        for node in nodes:
            if isinstance(node, Tag) and self.is_block(node):
                flush()
                out.extend(self.block(node))
                errors_before = self.errors
            else:
                buffer.append(self.inline(node))
        flush()
        return out

    def _emit(self, text: str) -> list[Block]:
        out: list[Block] = []

        def paragraph(segment: str) -> None:
            segment = tidy(segment)
            if segment and (len(segment) > 3 or any(ch.isalnum() for ch in segment)):
                out.append(Block("paragraph", segment))

        position = 0
        for match in PH_RE.finditer(text):
            paragraph(text[position : match.start()])
            out.append(self._held[int(match.group(1))])
            position = match.end()
        paragraph(text[position:])
        return out

    def block(self, el: Tag) -> list[Block]:
        name, c = el.name, classes(el)
        if name in SKIP_TAGS or c & SKIP_CLASSES:
            if "ltx_ERROR" in c:
                self.errors += 1
                return [Block("warning", "").warn(UNCONVERTED_BLOCK)]
            return []
        if "ltx_equation" in c or "ltx_equationgroup" in c:
            return self.equation(el, c)
        if name == "figure" or "ltx_float" in c:
            return [self.float_block(el, c)]
        if "ltx_tabular" in c or name == "table":
            table = self.table(el)
            return [table] if table else []
        if name in ("ul", "ol", "dl"):
            text = self.list_md(el)
            return [Block("list", text)] if text else []
        if "ltx_listing" in c or name == "pre":
            return [self.code(el, c)]
        if name == "blockquote":
            inner = "\n\n".join(b.markdown() for b in self.flow(el.children))
            quoted = "\n".join(f"> {line}" if line else ">" for line in inner.split("\n"))
            return [Block("quote", quoted)] if inner else []
        if name in HEADINGS:
            text = self.plain(el)
            return [Block("paragraph", f"**{text}**")] if text else []
        if name == "section":  # a section somewhere unexpected: flatten it
            return self.titled(el)
        if any(isinstance(ch, Tag) and ch.name in HEADINGS for ch in el.children):
            return self.titled(el)  # theorems, proofs and other titled environments
        return self.flow(el.children)

    def titled(self, el: Tag) -> list[Block]:
        head = next((ch for ch in el.children if isinstance(ch, Tag) and ch.name in HEADINGS), None)
        blocks = self.flow(ch for ch in el.children if ch is not head)
        title = self.plain(head) if head is not None else ""
        if title:
            mark = "*" if "ltx_title_proof" in classes(head) else "**"
            lead = f"{mark}{title}{mark}"
            if blocks and blocks[0].kind == "paragraph":
                blocks[0] = Block("paragraph", f"{lead} {blocks[0].text}")
            else:
                blocks.insert(0, Block("paragraph", lead))
        return blocks

    def equation(self, el: Tag, c: frozenset[str]) -> list[Block]:
        aligned = bool(c & {"ltx_eqn_align", "ltx_eqn_eqnarray"})
        rows = el.find_all("tr") or [el]
        out: list[Block] = []
        pending: list[tuple[list[str], str, str]] = []  # (cells, number, id)

        def flush() -> None:
            if not pending:
                return
            numbers = {number for _, number, _ in pending if number}
            if len(pending) == 1 or len(numbers) > 1:
                for cells, number, eid in pending:
                    out.append(equation_block(" ".join(filter(None, cells)), number, eid))
            else:
                lines = [
                    f"{cells[0]} & {' '.join(filter(None, cells[1:]))}".strip()
                    if aligned and len(cells) > 1
                    else " ".join(filter(None, cells))
                    for cells, _, _ in pending
                ]
                tex = "\\begin{aligned}\n" + " \\\\\n".join(lines) + "\n\\end{aligned}"
                out.append(equation_block(tex, next(iter(numbers), ""), pending[0][2]))
            pending.clear()

        for row in rows:
            tag = row.find(class_="ltx_tag_equation") or row.find(class_="ltx_tag")
            number = squash(tag.get_text()).strip("()") if tag else ""
            cells = [ch for ch in row.children if isinstance(ch, Tag) and ch.name in ("td", "th")] or [row]
            tex_cells: list[str] = []
            words: list[str] = []
            for cell in cells:
                cell_classes = classes(cell)
                if "ltx_eqn_eqno" in cell_classes:
                    continue
                maths = cell.find_all("math")
                if maths:
                    tex = " ".join(filter(None, (math_tex(m, display=True) for m in maths)))
                    if tex:
                        tex_cells.append(tex)
                elif aligned and "ltx_td" in cell_classes and not cell.get_text(strip=True):
                    tex_cells.append("")  # empty alignment slot: keeps "& = ..." rows lined up
                else:
                    if tag is not None and any(node is tag for node in cell.descendants):
                        continue
                    text = self.rich(cell)
                    if text:
                        words.append(text)
            while tex_cells and not tex_cells[-1]:
                tex_cells.pop()
            if any(tex_cells):
                eid = row.get("id") or el.get("id") or ""
                pending.append((tex_cells, number, eid))
            elif words:  # \intertext between aligned rows
                flush()
                out.append(Block("paragraph", " ".join(words)))
        flush()
        return out

    def caption(self, el: Tag | None) -> tuple[str, str]:
        if el is None:
            return "", ""
        tag = el.find(class_="ltx_tag")
        label = ""
        if tag is not None:
            label = escape_text(squash(strip_controls(tag.get_text())).rstrip(":. "))
            tag.extract()
        return label, self.rich(el)

    def _float(self, el: Tag, c: frozenset[str]) -> tuple:
        """What a figure, table or algorithm float is made of."""
        if "ltx_table" in c:
            kind = "table"
        elif any(name.endswith("algorithm") for name in c):  # ltx_algorithm, ltx_float_algorithm
            kind = "algorithm"
        else:
            kind = "figure"
        caption_el = next((ch for ch in el.children if isinstance(ch, Tag) and ch.name == "figcaption"), None)
        label, caption = self.caption(caption_el)
        parts: list[str] = []
        image_md: list[str] = []
        rows: list = []
        self._float_walk(el, caption_el, parts, image_md, rows)
        caption_md = f"**{label}:** {caption}" if label and caption else f"**{label}**" if label else caption
        return kind, label, caption, caption_md, parts, image_md, rows

    def float_block(self, el: Tag, c: frozenset[str]) -> Block:
        kind, label, caption, caption_md, parts, image_md, rows = self._float(el, c)
        if kind == "figure":
            pieces = ["\n".join(image_md), *parts, caption_md]
        else:
            pieces = [caption_md, *parts, "\n".join(image_md)]
        images = [url for url in (IMAGE_RE.fullmatch(md).group(2) for md in image_md) if url]
        data = {"label": label, "caption": caption, "images": images, "id": el.get("id", ""), "caption_md": caption_md}
        if rows:
            data["rows"] = rows[0] if len(rows) == 1 else rows
        return Block(kind, "\n\n".join(p for p in pieces if p), data)

    def _float_walk(self, node: Tag, main_caption: Tag | None, parts: list[str], images: list[str], rows: list) -> None:
        """Collect what a float holds: `parts` (Markdown), `images` (Markdown, one per image), table `rows`."""
        for child in node.children:
            if child is main_caption:
                continue
            if isinstance(child, NavigableString):
                text = tidy(self.inline(child))
                if text:
                    parts.append(text)
                continue
            cc = classes(child)
            if child.name in SKIP_TAGS or cc & SKIP_CLASSES:
                continue
            if child.name == "img":
                if md := self.image(child):
                    images.append(md)
            elif child.name == "figure" or "ltx_float" in cc:
                kind, _, _, caption_md, sub_parts, sub_images, _ = self._float(child, cc)
                images.extend(sub_images)  # a sub-figure's images go next to the outer figure's
                parts.extend(p for p in ([*sub_parts, caption_md] if kind == "figure" else [caption_md, *sub_parts]) if p)
            elif child.name == "figcaption":
                label, caption = self.caption(child)
                parts.append(f"**{label}:** {caption}" if label and caption else label or caption)
            elif "ltx_tabular" not in cc and (child.find("img") is not None or child.find("figure") is not None):
                self._float_walk(child, None, parts, images, rows)
            else:
                for block in self.block(child) if self.is_block(child) else self.flow([child]):
                    parts.append(block.markdown())
                    if block.kind == "table" and "rows" in block.data:
                        rows.append(block.data["rows"])

    # -- tables -----------------------------------------------------------
    @staticmethod
    def _owner(node: Tag) -> Tag | None:
        parent = node.parent
        while parent is not None and not (parent.name == "table" or "ltx_tabular" in classes(parent)):
            parent = parent.parent
        return parent

    def cell_md(self, cell: Tag) -> str:
        text = self.rich(cell)
        if "|" not in text:
            return text
        pieces = MATH_SPAN_RE.split(text)  # odd indexes are $...$ spans
        return "".join(
            p.replace("|", r"\vert ").replace(r"\vert $", r"\vert$") if i % 2 else p.replace("|", r"\|")
            for i, p in enumerate(pieces)
        )

    def table(self, el: Tag) -> Block | None:
        rows = [
            r for r in el.find_all(lambda t: t.name == "tr" or "ltx_tr" in classes(t)) if self._owner(r) is el
        ]

        def row_cells(row: Tag) -> list[Tag]:
            return [
                ch for ch in row.children
                if isinstance(ch, Tag) and (ch.name in ("td", "th") or classes(ch) & {"ltx_td", "ltx_th"})
            ]  # fmt: skip

        def span(cell: Tag, key: str) -> int:
            value = str(cell.get(key) or "1")
            return max(1, int(value)) if value.isdigit() else 1

        width = max((sum(span(c, "colspan") for c in row_cells(r)) for r in rows), default=0)
        grid: list[tuple[bool, list[str]]] = []
        header_cells: list[list[bool]] = []  # per row: is each non-empty cell a <th>?
        carry: dict[int, tuple[int, str]] = {}  # column -> (rows still covered by a rowspan, text)
        first_rowspan = 1
        for index, row in enumerate(rows):
            line: list[str] = []
            col = 0

            def fill_carried() -> None:
                nonlocal col
                while carry.get(col, (0, ""))[0] > 0:
                    left, text = carry[col]
                    carry[col] = (left - 1, text)
                    line.append(text)  # a row-spanning cell belongs to every row it covers
                    col += 1

            kinds: list[bool] = []
            for cell in row_cells(row):
                fill_carried()
                colspan, rowspan = span(cell, "colspan"), span(cell, "rowspan")
                text = self.cell_md(cell)
                if index == 0:
                    first_rowspan = max(first_rowspan, rowspan)
                if text.strip():
                    kinds.append(cell.name == "th" or "ltx_th" in classes(cell))
                # A partial column span (a header over several columns) is repeated in each
                # column it covers; a cell across the whole table (a group label) is not.
                repeat = colspan < width
                for offset in range(colspan):
                    line.append(text if offset == 0 or repeat else "")
                    if rowspan > 1:
                        carry[col] = (rowspan - 1, text)
                    col += 1
            fill_carried()
            parent_classes = classes(row.parent) if row.parent is not None else EMPTY
            in_head = (row.parent is not None and row.parent.name == "thead") or "ltx_thead" in parent_classes
            grid.append((in_head, line))
            header_cells.append(kinds)
        if grid and not any(head for head, _ in grid) and first_rowspan > 1:
            # No <thead>: a first-row cell spanning several rows means those rows are the header.
            grid = [(i < first_rowspan, line) for i, (_, line) in enumerate(grid)]
        heads = [i for i, (head, _) in enumerate(grid) if head]
        if heads and heads == list(range(len(heads))):
            # A header continued in the body, e.g. "Sequential" over "Operations": only <th>
            # cells and an empty first column.
            for i in range(len(heads), len(grid)):
                head, line = grid[i]
                if line and not line[0].strip() and header_cells[i] and all(header_cells[i]):
                    grid[i] = (True, line)
                else:
                    break
        text, clean, header_rows = grid_to_md(grid)
        if not text:
            return None
        if header_rows is None:  # single column: not really a table
            return Block("paragraph", text)
        return Block("table", text, {"rows": clean, "header_rows": header_rows})

    # -- lists, code ------------------------------------------------------
    def list_md(self, el: Tag) -> str:
        lines: list[str] = []
        if el.name == "dl":
            term = ""
            for child in el.children:
                if not isinstance(child, Tag):
                    continue
                if child.name == "dt":
                    term = self.plain(child)
                elif child.name == "dd":
                    lead = f"**{term}**" if term else ""
                    lines.extend(_indent_item("-", _with_lead(lead, self.flow(child.children))))
                    term = ""
            return "\n".join(lines)
        ordered = el.name == "ol"
        index = 0
        for item in el.find_all("li", recursive=False):
            index += 1
            tag = next(
                (ch for ch in item.children if isinstance(ch, Tag) and "ltx_tag" in classes(ch)), None
            )
            label = squash(strip_controls(tag.get_text())) if tag is not None else ""
            blocks = self.flow(ch for ch in item.children if ch is not tag)
            lead = ""
            if ordered and re.fullmatch(r"\d+[.)]?", label):
                marker = label.rstrip(".)") + "."
            elif ordered and not label:
                marker = f"{index}."
            else:
                marker = "-"
                if label and not set(label) <= BULLETS:
                    lead = escape_text(label)
            lines.extend(_indent_item(marker, _with_lead(lead, blocks)))
        return "\n".join(lines)

    def code(self, el: Tag, c: frozenset[str]) -> Block:
        text = None
        link = el.find("a", href=re.compile(r"^data:text/plain"))
        if link is not None:
            try:
                text = base64.b64decode(link["href"].split(",", 1)[1]).decode("utf-8", "replace")
            except (binascii.Error, IndexError, ValueError):
                text = None
        if text is None:
            lines = el.find_all(class_="ltx_listingline")
            if lines:
                rendered = []
                for line in lines:
                    raw = line.get_text().replace("\xa0", " ")
                    indent = raw[: len(raw) - len(raw.lstrip(" "))]
                    rendered.append(indent + squash(self.unhold(self.kids(line, emph=False, notes=False, code=True))))
                text = "\n".join(rendered)
            else:
                text = el.get_text()
        text = strip_controls(text).replace("\xa0", " ").replace("\r\n", "\n").strip("\n")
        language = next((n[len("ltx_lst_language_") :] for n in c if n.startswith("ltx_lst_language_")), "")
        return Block("code", code_fence(text, language.lower()), {"code": text, "language": language})

    # -- document structure ----------------------------------------------
    def split_title(self, head: Tag) -> tuple[str, str]:
        tag = head.find(class_="ltx_tag")
        number = ""
        if tag is not None:
            number = escape_text(squash(strip_controls(tag.get_text())).rstrip(".: "))
            tag.extract()
        return number, self.plain(head)

    def section(self, el: Tag, parent_level: int, appendix: bool = False) -> Section:
        c = classes(el)
        level = next((lvl for name, lvl in SECTION_LEVELS.items() if name in c), parent_level + 1)
        level = min(max(level, 2), 6)
        appendix = appendix or "ltx_appendix" in c
        head = next((ch for ch in el.children if isinstance(ch, Tag) and ch.name in HEADINGS), None)
        number, title = self.split_title(head) if head is not None else ("", "")
        section = Section(
            title=title, level=level, number=number, id=el.get("id", ""), kind="appendix" if appendix else "section"
        )
        loose: list = []
        for child in el.children:
            if child is head:
                continue
            if isinstance(child, Tag) and child.name == "section":
                section.blocks.extend(self.flow(loose))
                loose = []
                if "ltx_bibliography" in classes(child):
                    self.references.extend(self.bibliography(child))
                else:
                    section.subsections.append(self.section(child, level, appendix))
            else:
                loose.append(child)
        section.blocks.extend(self.flow(loose))
        return section

    def bibliography(self, el: Tag) -> list[Reference]:
        references = []
        for item in el.find_all(class_="ltx_bibitem"):
            tag = item.find(class_="ltx_tag_bibitem") or item.find(class_="ltx_tag")
            label = squash(tag.get_text()) if tag is not None else ""
            blocks = [b for b in item.find_all(class_="ltx_bibblock") if "ltx_bib_cited" not in classes(b)]
            if blocks:
                text = " ".join(self.rich(b) for b in blocks)
            else:
                if tag is not None:
                    tag.extract()
                text = self.rich(item)
            text = squash(text)
            if text:
                references.append(Reference(id=item.get("id", ""), label=label, text=text, **identifiers(text)))
        return references


def _with_lead(lead: str, blocks: list[Block]) -> str:
    """Markdown of a list item's blocks after `lead` (its label or term). The lead shares the
    line of a first paragraph; anything else (code, an equation, a table) must start its own
    line to be what it is, so the lead then stands alone above it."""
    body = "\n\n".join(block.markdown() for block in blocks)
    if not lead:
        return body
    if not blocks or (blocks[0].kind == "paragraph" and not blocks[0].data.get("warnings")):
        return f"{lead} {body}"
    return f"{lead}\n\n{body}"


def _indent_item(marker: str, body: str) -> list[str]:
    pad = " " * (len(marker) + 1)
    lines = body.split("\n") if body else [""]
    return [f"{marker} {lines[0]}".rstrip()] + [f"{pad}{line}" if line else "" for line in lines[1:]]


def _dedupe(pieces) -> list[str]:
    """Non-empty pieces without consecutive repeats (a cell spanning header rows appears once)."""
    out: list[str] = []
    for piece in pieces:
        if piece and (not out or out[-1] != piece):
            out.append(piece)
    return out


def grid_to_md(grid: list[tuple[bool, list[str]]]) -> tuple[str, list[list[str]], int | None]:
    """Render a cell grid as a GFM table. Returns (markdown, cleaned rows, header row count)."""
    if not grid:
        return "", [], 0
    width = max(len(line) for _, line in grid)
    padded = [(head, line + [""] * (width - len(line))) for head, line in grid]
    keep = [i for i in range(width) if any(line[i].strip() for _, line in padded)]
    rows = [(head, [line[i] for i in keep]) for head, line in padded if any(cell.strip() for cell in line)]
    if not rows or not keep:
        return "", [], 0
    clean = [line for _, line in rows]
    if len(keep) == 1:
        return "\n\n".join(line[0] for line in clean), clean, None
    header = [line for head, line in rows if head]
    body = [line for head, line in rows if not head]
    if not header:
        header, body = [clean[0]], clean[1:]
    merged = [" ".join(_dedupe(line[i] for line in header)) for i in range(len(keep))]
    out = ["| " + " | ".join(merged) + " |", "| " + " | ".join("---" for _ in merged) + " |"]
    out += ["| " + " | ".join(line) + " |" for line in body]
    return "\n".join(out), clean, len(header)


def _person_lines(node) -> str:
    """Text of an author block with <br> kept as newlines and marks dropped."""
    if isinstance(node, NavigableString):
        return str(node) if type(node) is NavigableString else ""
    if node.name == "br":
        return "\n"
    if node.name in ("sup", "sub", "math", "script", "style") or classes(node) & {"ltx_note", "ltx_ERROR", "ltx_contact"}:
        return " "
    return "".join(_person_lines(child) for child in node.children)


def parse_authors(el: Tag) -> list[str]:
    names: list[str] = []
    people = el.find_all(class_="ltx_personname") or [el]
    for person in people:
        lines = [squash(line) for line in _person_lines(person).split("\n")]
        lines = [line for line in lines if line]
        for line in lines[:1] if len(people) > 1 else lines:
            for name in split_names(line):
                if name not in names:
                    names.append(name)
    return names


def is_latexml(soup: BeautifulSoup) -> bool:
    return soup.find(class_=re.compile(r"^ltx_(document|page_main|section|para|abstract|title)")) is not None


def parse_latexml(html: bytes | str, base_url: str, *, strip_citations: bool = False) -> Document:
    """Parse arXiv / ar5iv HTML. Raises NotLatexml when the page is something else."""
    if sys.getrecursionlimit() < 5000:
        sys.setrecursionlimit(5000)
    soup = BeautifulSoup(html, "lxml")
    if not is_latexml(soup):
        raise NotLatexml("page is not LaTeXML-generated HTML")
    base = soup.find("base", href=True)
    if base is not None:
        doc_url = urljoin(base_url, base["href"])
    else:
        doc_url = base_url

    article = soup.find("article") or soup.find(class_="ltx_document")
    if article is None:
        first = soup.find("section", class_=re.compile(r"^ltx_"))
        article = first.parent if first is not None else (soup.body or soup)

    conv = Converter(doc_url, strip_citations, page_url=base_url)
    doc = Document()

    title_el = article.find(class_="ltx_title_document")
    if title_el is not None:
        doc.title = conv.plain(title_el)
        title_el.extract()
    elif soup.title is not None:
        doc.title = escape_text(squash(strip_controls(soup.title.get_text())))
    authors_el = article.find(class_="ltx_authors")
    if authors_el is not None:
        doc.authors = parse_authors(authors_el)
        authors_el.extract()
    abstract_el = article.find(class_="ltx_abstract")
    if abstract_el is not None:
        head = next((ch for ch in abstract_el.children if isinstance(ch, Tag) and ch.name in HEADINGS), None)
        blocks = conv.flow(ch for ch in abstract_el.children if ch is not head)
        doc.abstract = "\n\n".join(b.text for b in blocks)
        abstract_el.extract()
    for class_name, key in (("ltx_keywords", "keywords"), ("ltx_classification", "classification"), ("ltx_dates", "date")):
        el = article.find(class_=class_name)
        if el is not None:
            value = unescape_text(conv.plain(el))  # metadata is plain text, not Markdown
            value = re.sub(r"^(key\s?words|index terms)\s*[:.—-]*\s*", "", value, flags=re.I).strip("() ")
            if value:
                doc.meta[key] = value
            el.extract()
    # arXiv wraps the article with a licence line and the usual stamp.
    licence = soup.find(id="license-tr")
    if licence is not None:
        doc.meta["license"] = re.sub(r"^licen[cs]e:\s*", "", squash(licence.get_text()), flags=re.I)
    stamp = soup.find(id="watermark-tr")
    if stamp is not None:
        doc.meta["stamp"] = squash(stamp.get_text())

    root = Section(title=doc.title, level=1)
    loose: list = []

    def flush_loose() -> None:
        blocks = conv.flow(loose)
        loose.clear()
        if not blocks:
            return
        if root.subsections:
            root.subsections.append(Section(level=2, kind="loose", blocks=blocks))
        else:
            root.blocks.extend(blocks)

    for child in list(article.children):
        c = classes(child) if isinstance(child, Tag) else EMPTY
        if "ltx_bibliography" in c:
            flush_loose()
            conv.references.extend(conv.bibliography(child))
        elif isinstance(child, Tag) and child.name == "section":
            flush_loose()
            root.subsections.append(conv.section(child, 1))
        elif "ltx_acknowledgements" in c:
            flush_loose()
            head = next((ch for ch in child.children if isinstance(ch, Tag) and ch.name in HEADINGS), None)
            title = conv.plain(head).rstrip(".: ") if head is not None else ""
            blocks = conv.flow(ch for ch in child.children if ch is not head)
            root.subsections.append(
                Section(title=title or "Acknowledgements", level=2, kind="acknowledgements", blocks=blocks)
            )
        else:
            loose.append(child)
    flush_loose()

    doc.body = root
    doc.references = conv.references
    doc.footnotes = conv.footnotes
    if conv.errors:
        doc.warnings.append(
            f"the HTML contains {conv.errors} LaTeXML conversion error(s) (unsupported macros), marked where they occur; "
            "some content may be missing there"
        )
    if strip_citations:
        _tidy_after_citation_removal(doc)
    return doc


def _tidy_after_citation_removal(doc: Document) -> None:
    def clean(text: str) -> str:
        text = re.sub(r"[ \t]+([,.;:!?)])", r"\1", text)
        text = re.sub(r"\(\s*\)|\[\s*\]", "", text)
        return re.sub(r"[ \t]{2,}", " ", text)

    for section in doc.body.walk():
        for block in section.blocks:
            if block.kind in ("paragraph", "list", "quote"):
                block.text = map_text(block.text, clean)
    doc.abstract = map_text(doc.abstract, clean)
