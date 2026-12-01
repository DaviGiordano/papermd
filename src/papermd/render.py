"""Document -> Markdown / plain text / JSON."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, replace
from typing import Mapping

from .model import Document, Footnote, Section, warning_line
from .safety import (
    IMAGE_RE, code_span, escape_text, map_text, sanitize_data, sanitize_markdown, segments, strip_controls,
    unescape_text,
)  # fmt: skip

FOOTNOTE_MARK_RE = re.compile(r"\[\^(\d+)\]")
SOURCE_NAMES = {
    "arxiv-html": "arXiv HTML",
    "ar5iv": "ar5iv HTML",
    "arxiv-pdf": "arXiv PDF",
    "pdf": "PDF",
    "html": "LaTeXML HTML",
}
MATH_FROM_PDF = (
    "extracted from a PDF: math is plain text, not LaTeX (super/subscripts as ^ and _); "
    "display equations may be split across lines or out of order"
)
AUTHORS_FROM_PDF = "author names are a best guess from the PDF title block"
TOC_MARKER = "@@papermd-contents@@"
HEADING_RE = re.compile(r"^(#{2,6}) (.+)$")
FLOAT_RE = re.compile(r"^\*\*((?:Table|Figure|Algorithm|Listing)\s[^*:]{1,20}):\*\*\s*(.*)$")
FOOTNOTE_DEF_RE = re.compile(r"^\[\^\d+\]:")
PSEUDO_ABSTRACT = {"abstract"}
PSEUDO_REFERENCES = {"references", "refs", "bibliography"}


@dataclass
class RenderOptions:
    front_matter: bool = False  # YAML metadata block at the top (Markdown only)
    references: bool = True
    footnotes: bool = True
    # {image URL: link to a saved copy}, from images.save_images(). An image without a copy is
    # never linked: its description takes its place ("[image: ...]"), or nothing if it has none
    # (a figure's caption stays in any case). Empty by default, so nothing makes a reader fetch.
    images: Mapping[str, str] = field(default_factory=dict)
    appendix: bool = True
    sections: tuple[str, ...] = ()  # keep only sections matching these (number or title substring)
    toc: bool = True  # "## Contents" with exact line numbers, for agents that grep and read ranges

    def __post_init__(self) -> None:
        if self.images is True:
            raise ValueError("images takes {url: link to a saved copy}, as returned by papermd.images.save_images()")
        self.images = dict(self.images or {})  # images=False, the old way to leave them out, still means that


# -- selection ---------------------------------------------------------------
def _matches(section: Section, pattern: str) -> bool:
    pattern = pattern.strip().lower()
    if not pattern:
        return False
    number = section.number.lower()
    if number and pattern in (number, number.split()[-1]):
        return True
    return bool(section.title) and pattern in unescape_text(section.title).lower()


def select_sections(doc: Document, options: RenderOptions) -> list[Section]:
    """Top-level sections to print, honouring --section / --no-appendix / --no-footnotes."""

    def allowed(section: Section) -> bool:
        if section.kind == "appendix" and not options.appendix:
            return False
        if section.kind == "footnotes" and not options.footnotes:
            return False
        return True

    if not options.sections:
        return [s for s in doc.body.subsections if allowed(s)]
    picked: list[Section] = []

    def visit(section: Section) -> None:
        if any(_matches(section, p) for p in options.sections):
            picked.append(section)
            return
        for sub in section.subsections:
            visit(sub)

    for section in doc.body.subsections:
        visit(section)
    return picked


def _wants(options: RenderOptions, names: set[str]) -> bool:
    return any(p.strip().lower() in names for p in options.sections)


# -- markdown ----------------------------------------------------------------
def _yaml(value) -> str:
    """A YAML flow value. Where front matter is not understood the block is read as Markdown,
    so "<" and "](" are written as escapes that YAML decodes and Markdown does not act on."""
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c").replace("](", "]\\u0028")


def front_matter(doc: Document) -> str:
    fields: dict = {"title": unescape_text(doc.title), "authors": doc.authors}  # YAML holds plain text
    if doc.arxiv_id:
        fields["arxiv_id"] = doc.arxiv_id + doc.version
    for key in ("published", "updated", "primary_category", "categories", "doi", "journal_ref", "license", "keywords"):
        if doc.meta.get(key):
            fields[key] = doc.meta[key]
    fields["source"] = doc.source
    fields["url"] = doc.meta.get("abs_url") or doc.source_url
    return "---\n" + "\n".join(f"{key}: {_yaml(value)}" for key, value in fields.items() if value) + "\n---"


def _byline(doc: Document) -> str:
    bits = []
    if doc.arxiv_id:
        category = doc.meta.get("primary_category")
        bits.append(f"arXiv:{doc.arxiv_id}{doc.version}" + (f" [{escape_text(category, brackets=True)}]" if category else ""))
    if doc.meta.get("published"):
        bits.append(escape_text(doc.meta["published"]))
    if doc.meta.get("abs_url"):
        bits.append(doc.meta["abs_url"])
    bits.append(f"extracted from {SOURCE_NAMES.get(doc.source, doc.source or 'unknown source')}")
    return "*" + " · ".join(bits) + "*"


def _section_md(section: Section, options: RenderOptions, out: list[str]) -> None:
    if section.kind == "appendix" and not options.appendix:
        return
    if section.heading:
        out.append("#" * min(max(section.level, 2), 6) + " " + section.heading)
    out.extend(block.markdown() for block in section.blocks)
    for sub in section.subsections:
        _section_md(sub, options, out)


def references_md(doc: Document) -> str:
    lines = []
    for ref in doc.references:
        label = ref.label.strip("[]() ")
        show = bool(label) and len(label) <= 12 and " " not in label
        lines.append(f"- [{escape_text(label, brackets=True)}] {ref.text}" if show else f"- {ref.text}")
    return "\n".join(lines)


def to_markdown(doc: Document, options: RenderOptions | None = None, first_line: int = 1) -> str:
    """Render Markdown. `first_line` is the line this text will start on in the output (for the
    table of contents when several papers are printed one after another)."""
    options = options or RenderOptions()
    filtering = bool(options.sections)
    out: list[str] = []
    out.append(f"# {doc.title or 'Untitled'}")
    if not filtering:
        if doc.authors:
            out.append("**Authors:** " + ", ".join(escape_text(name) for name in doc.authors))
        out.append(_byline(doc))
    notes = document_warnings(doc)
    if notes:
        out.append("\n".join(warning_line(note) for note in notes))
    out.append(TOC_MARKER)
    if doc.abstract and (not filtering or _wants(options, PSEUDO_ABSTRACT)):
        out += ["## Abstract", doc.abstract]
    if not filtering:
        out.extend(block.markdown() for block in doc.body.blocks)
    for section in select_sections(doc, options):
        _section_md(section, options, out)
    if doc.references and options.references and (not filtering or _wants(options, PSEUDO_REFERENCES)):
        out += ["## References", references_md(doc)]

    text = "\n\n".join(part for part in out if part and part.strip())
    # Edits of the finished text leave code and math alone (map_text), and the final check
    # (sanitize_markdown) comes after all of them.
    text = place_images(text, options.images)
    used: set[int] = set()

    def marks(piece: str) -> str:
        used.update(int(n) for n in FOOTNOTE_MARK_RE.findall(piece))
        return piece if options.footnotes else FOOTNOTE_MARK_RE.sub("", piece)

    text = map_text(text, marks)
    local = _is_local(doc)
    text = sanitize_markdown(
        re.sub(r"\n{3,}", "\n\n", text).strip(), allow_file=local, allow_targets=frozenset(options.images.values())
    )
    if options.footnotes:
        notes = [_footnote_line(note, local) for note in doc.footnotes if note.number in used]
        if notes:
            text += "\n\n" + "\n".join(notes)
    text += "\n"
    head = ""
    if options.front_matter:  # YAML strings: control characters removed, no Markdown escaping
        head = strip_controls(front_matter(doc)) + "\n\n"
    return head + _place_contents(text, first_line + head.count("\n"), options.toc)


_IMAGE_AND_SPACE_RE = re.compile(IMAGE_RE.pattern + r"([ \t]*)")


def place_images(text: str, images: Mapping[str, str]) -> str:
    """Point each image at its saved copy, or put its description where it was.

    The stand-in is "[image: description]"; an image without a description leaves nothing
    behind, and neither does one that sat on a line of its own (the line goes with it).
    """
    if "![" not in text:
        return text

    def swap(match: re.Match) -> str:
        description, link, space = match.group(1), images.get(match.group(2)), match.group(3)
        if link:
            return f"![{description}]({link}){space}"
        if description:
            return f"[image: {description}]{space}"
        before = match.string[match.start() - 1] if match.start() else "\n"
        return "" if before.isspace() else space  # "a ![](x) b" becomes "a b", not "a  b"

    def edit(piece: str) -> str:
        piece = _IMAGE_AND_SPACE_RE.sub(swap, piece)
        return re.sub(r"(?<=\n)[ \t]+(?=\n)", "", piece)  # a line that held nothing but images

    return map_text(text, edit)


def _is_local(doc: Document) -> bool:
    """A page read from disk: its links to neighbouring files (file:) are kept."""
    return doc.source == "html" and doc.source_url.startswith("file:")


_PLAIN_TARGET_RE = re.compile(r"(?:https?://|mailto:)\S*")


def _footnote_line(note: Footnote, allow_file: bool = False) -> str:
    """`[^n]: text`.

    Where footnotes are not supported, that line is a link reference definition whenever the
    text is a bare target (with an optional title), and every `[^n]` mark then links to it.
    Only a target that can carry a scheme matters; unless it is a plain safe URL it is shown
    as code, which no renderer takes for a script link.
    """
    text = sanitize_markdown(note.text, allow_file=allow_file).strip()
    first, _, rest = text.partition(" ")
    bare_target = not rest.strip() or rest.lstrip()[0] in "\"'("
    may_have_scheme = (first[:1].isascii() and first[:1].isalpha() or first[:1] == "&") and re.search(r"[:&]", first)
    if bare_target and may_have_scheme and not _PLAIN_TARGET_RE.fullmatch(first):
        text = code_span(unescape_text(first)) + (f" {rest}" if rest else "")
    return f"[^{note.number}]: {text}"


def document_warnings(doc: Document) -> list[str]:
    """Warnings about the whole document, printed under the byline."""
    notes = list(doc.warnings)
    if doc.source in ("pdf", "arxiv-pdf"):
        notes.append(MATH_FROM_PDF)
        if doc.authors and not doc.meta.get("published"):  # no arXiv API metadata
            notes.append(AUTHORS_FROM_PDF)
    return notes


def _place_contents(text: str, first_line: int, enabled: bool) -> str:
    """Replace the marker line with a table of contents whose line numbers are exact."""
    lines = text.split("\n")
    at = lines.index(TOC_MARKER)
    del lines[at]
    toc = contents_lines(lines, at, first_line) if enabled else []
    if not toc:
        if at < len(lines) and not lines[at] and (at == 0 or not lines[at - 1]):
            del lines[at]  # the marker's paragraph left two blank lines
        return "\n".join(lines)
    return "\n".join(lines[:at] + toc + lines[at:])


def contents_lines(lines: list[str], at: int, first_line: int) -> list[str]:
    """Contents for `lines`, which will be printed with the result inserted before index `at`."""
    marks: list[tuple[int, int, str, str]] = []  # (index, level, kind, label)
    fence = math = False
    footnotes_seen = False
    for i, line in enumerate(lines):
        if line.startswith("```"):
            fence = not fence
            continue
        if line.strip() == "$$" and not fence:
            math = not math
            continue
        if fence or math or i < at:
            continue
        if match := HEADING_RE.match(line):
            marks.append((i, len(match.group(1)), "heading", unescape_text(match.group(2).strip())))
        elif match := FLOAT_RE.match(line):
            caption = unescape_text(match.group(2).strip())  # the listing is a code block: no escapes
            label = f"{match.group(1).strip()}: {_clip(caption, 70)}" if caption else match.group(1).strip()
            marks.append((i, 99, "float", label))
        elif not footnotes_seen and FOOTNOTE_DEF_RE.match(line):
            footnotes_seen = True
            marks.append((i, 2, "heading", "Footnote definitions"))
    if not any(kind == "heading" for _, _, kind, _ in marks):
        return []

    def last_content(stop: int) -> int:
        while stop > 0 and not lines[stop - 1].strip():
            stop -= 1
        return stop - 1

    headings = [(i, level) for i, level, kind, _ in marks if kind == "heading"]
    rows: list[tuple[str, int, str]] = []
    depth = 0
    for i, level, kind, label in marks:
        if kind == "heading":
            end = next((j for j, other in headings if j > i and other <= level), len(lines))
            last = max(i, last_content(end))
            depth = level - 2
            if label.lower() == "references":
                count = sum(1 for k in range(i, last + 1) if lines[k].startswith("- "))
                label += f" ({count} entries; each line starts with \"- [N]\")" if count else ""
            rows.append((f"{i}-{last}" if last > i else f"{i}", depth, _clip(label, 90)))
        else:
            rows.append((f"{i}", depth + 1, label))
    # The block is inserted between two blank lines; everything from `at` on moves down by its size.
    shift = len(rows) + 6  # "## Contents", blank, hint, blank, opening fence, rows, closing fence

    def number(index: str) -> str:
        return "-".join(str(first_line + int(part) + shift) for part in index.split("-"))

    numbered = [(number(index), depth, label) for index, depth, label in rows]
    width = max(len(n) for n, _, _ in numbered)
    example = next((n for n, _, _ in numbered if "-" in n), numbered[0][0])
    start, _, end = example.partition("-")
    hint = f"Line numbers refer to this file; read a range with e.g. `sed -n {start},{end or start}p`."
    body = [f"{n.ljust(width)}  {'  ' * max(depth, 0)}{label}" for n, depth, label in numbered]
    return ["## Contents", "", hint, "", "```text", *body, "```"]


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:.") + "…"


# -- plain text --------------------------------------------------------------
def _plain(segment: str) -> str:
    segment = re.sub(r"^#{1,6}[ \t]+", "", segment, flags=re.M)
    segment = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", segment)
    segment = re.sub(r"<(https?://[^>\s]+)>", r"\1", segment)
    segment = re.sub(r"(\*{1,3})(?=\S)([^*\n]+?)(?<=\S)\1", r"\2", segment)
    segment = re.sub(r"</?su[bp]>", "", segment)
    segment = re.sub(r"^\[\^(\d+)\]:", r"[\1]", segment, flags=re.M)
    segment = FOOTNOTE_MARK_RE.sub(r"[\1]", segment)
    return unescape_text(segment)  # plain text shows "<tag>", "$" and "`" as written


def to_text(doc: Document, options: RenderOptions | None = None) -> str:
    """Markdown with the markup removed. Math stays as LaTeX, tables stay as pipe rows."""
    options = replace(options or RenderOptions(), front_matter=False, images={}, toc=False)
    return "".join(_plain(piece) if kind == "text" else piece for kind, piece in segments(to_markdown(doc, options)))


# -- json ----------------------------------------------------------------------
def _section_dict(section: Section, options: RenderOptions) -> dict:
    return {
        "id": section.id,
        "number": section.number,
        "title": section.title,
        "level": section.level,
        "kind": section.kind,
        "text": "\n\n".join(block.text for block in section.blocks),
        "blocks": [{"kind": block.kind, "text": block.text, **block.data} for block in section.blocks],
        "subsections": [
            _section_dict(sub, options) for sub in section.subsections if options.appendix or sub.kind != "appendix"
        ],
    }


def to_dict(doc: Document, options: RenderOptions | None = None) -> dict:
    options = options or RenderOptions()
    floats = lambda kind: [{"text": b.text, **b.data} for b in doc.blocks(kind)]  # noqa: E731
    out = {
        "title": doc.title,
        "authors": doc.authors,
        "abstract": doc.abstract,
        "arxiv_id": doc.arxiv_id,
        "version": doc.version,
        "source": doc.source,
        "source_url": doc.source_url,
        "meta": doc.meta,
        "preamble": [{"kind": b.kind, "text": b.text, **b.data} for b in doc.body.blocks],
        "sections": [_section_dict(section, options) for section in select_sections(doc, options)],
        "figures": floats("figure"),
        "tables": floats("table"),
        "equations": [{"latex": b.data.get("latex", ""), "number": b.data.get("number", "")} for b in doc.blocks("equation")],
        "references": [asdict(ref) for ref in doc.references] if options.references else [],
        "footnotes": [asdict(note) for note in doc.footnotes] if options.footnotes else [],
        "stats": doc.stats(),
        "warnings": doc.warnings,
    }
    # Markdown fields get what to_markdown() does to the text; "images" lists the saved copies
    # when there are any, and otherwise where the images are (data: nothing fetches them).
    local, targets = _is_local(doc), frozenset(options.images.values())

    def check(text: str) -> str:
        return sanitize_markdown(place_images(text, options.images), allow_file=local, allow_targets=targets)

    if options.images:
        for item in [*out["preamble"], *out["figures"], *out["tables"], *_walk_blocks(out["sections"])]:
            if "images" in item:
                item["images"] = [options.images[url] for url in item["images"] if url in options.images]
    return sanitize_data(out, check)


def _walk_blocks(sections: list[dict]):
    for section in sections:
        yield from section["blocks"]
        yield from _walk_blocks(section["subsections"])


def to_json(doc: Document, options: RenderOptions | None = None) -> str:
    return json.dumps(to_dict(doc, options), ensure_ascii=False, indent=2) + "\n"


# -- outline -------------------------------------------------------------------
def outline(doc: Document) -> str:
    lines = [unescape_text(doc.title) or "Untitled"]
    if doc.abstract:
        lines.append(f"  Abstract  ({len(doc.abstract):,} chars)")
    for section in doc.sections():
        if section.heading:
            lines.append(f"{'  ' * (section.level - 1)}{unescape_text(section.heading)}  ({section.char_count():,} chars)")
    if doc.references:
        lines.append(f"  References  ({len(doc.references)} entries)")
    return strip_controls("\n".join(lines)) + "\n"
