"""Local PDF -> Document.

PDFs carry no structure, so this module rebuilds it from geometry and typography:

1. words with font name/size (pdfplumber), rotated text such as the arXiv stamp dropped
2. baseline clustering into lines; sub/superscripts attached to their line
3. column gutter detection per page, then reading order (full-width bands, columns inside)
4. running headers/footers and page numbers removed
5. ruled tables rebuilt as grids; tick labels inside vector plots dropped
6. headings from numbering + font size/weight; paragraphs from spacing and indentation
7. title, authors, abstract, captions, footnotes, reference list

Math cannot be recovered as LaTeX from a PDF: it comes out as plain text with ^ and _
marking super/subscripts. Prefer the arXiv HTML route whenever a paper has one.
"""
from __future__ import annotations

import re
import statistics
import sys
from bisect import bisect
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber

from .latexml import grid_to_md
from .model import Block, Document, Footnote, Reference, Section
from .safety import code_fence, escape_text
from .textutil import LIGATURES, identifiers, split_names, squash


TABLE_REBUILT = "table rebuilt from PDF layout; columns may be misaligned"
TABLE_NOT_REBUILT = "table could not be rebuilt from the PDF; its cells may appear as loose lines nearby, or be missing"


class PdfError(RuntimeError):
    pass


BOLD_RE = re.compile(
    r"bold|black|heavy|semib|demi|medi(?!um)|cmbx|cmssbx|sfbx|[-_,.]bd?$|libertinet?b|biolinumt?b|ptmb|phvb", re.I
)
ITALIC_RE = re.compile(r"ital|obli|cmti|cmsl|slant|[-_,.]it$|ptmri|libertinet?i|biolinumt?i", re.I)
CID_RE = re.compile(r"\(cid:(\d+)\)")
# Ligature slots of the TeX text encodings (OT1: 11-15, T1: 27-31), for fonts without a Unicode map.
TEX_LIGATURES = {11: "ff", 12: "fi", 13: "fl", 14: "ffi", 15: "ffl", 27: "ff", 28: "fi", 29: "fl", 30: "ffi", 31: "ffl"}
ALGO_CAPTION_RE = re.compile(r"^(?P<kind>Algorithm|Listing)\s+(?P<num>\d+)\s+(?=[A-Z])")
STEP_RE = re.compile(r"^\d{1,2}:(?:\s|$)")
CAPTION_RE = re.compile(
    r"^(?P<kind>Figure|Fig\.?|Table|Tab\.|Algorithm|Listing|Scheme)\s*(?P<num>\d+[a-z]?|[IVXLC]+)\s*"
    r"(?P<sep>[:.|]|[-–—]\s|$)",
    re.I,
)
TERMINAL_RE = re.compile(r"[.!?:][\"'”’)\]]*(?:\s?\^\S{1,3})?$")
BULLET_RE = re.compile(r"^(?:[•∙◦▪■‣⁃]\s?\S|[–-]\s\S)")
ENUM_RE = re.compile(r"^(?:\(?\d{1,2}[.)]|\([a-z]\)|[a-z]\))\s\S")
PAGE_NO_RE = re.compile(
    r"(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?|[-–—]\s*\d{1,4}\s*[-–—]|[ivxlc]{1,6}", re.I
)
STAMP_RE = re.compile(r"arXiv:\s*(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?", re.I)
NUM_HEAD_RE = re.compile(r"^(?P<num>\d{1,2}(?:\.\d{1,2}){0,3})\.?\s+(?P<title>\S.*)$")
ROMAN_HEAD_RE = re.compile(r"^(?P<num>[IVX]{1,5})\.\s+(?P<title>\S.*)$")
LETTER_HEAD_RE = re.compile(r"^(?:Appendix\s+)?(?P<num>[A-Z](?:\.\d{1,2}){0,3})[.:]?\s+(?P<title>\S.*)$")
BARE_APPENDIX_RE = re.compile(r"^(?:Appendix|Appendices)(?:\s+(?P<num>[A-Z]))?$", re.I)
KEYWORDS_RE = re.compile(r"^(?:key\s?words?|index terms)\s*[:.—–-]+\s*", re.I)
ABSTRACT_RUNIN_RE = re.compile(r"^\**a\s?bstract\s*[:.—–-]*\**\s*[:.—–-]*\s*", re.I)
ABSTRACT_LABEL_RE = re.compile(r"^\**a\s?bstract\**\s*[:.—–-]+\**\s*", re.I)
KEYWORDS_INLINE_RE = re.compile(r"\s*\b(?:Index Terms|Key\s?words?)\s*[—:–-]+\s*", re.I)
FOOTNOTE_START_RE = re.compile(r"^(?:\^\d{1,3}|\^?[*†‡§¶∗])\s?\S")
LIST_ITEM_RE = re.compile(r"^[•∙◦▪■‣⁃]\s?")
NUMERIC_CITE_RE = re.compile(r"\s?\[\d{1,3}(?:\s?[,;–-]\s?\d{1,3})*\]")

REF_TITLES = {"references", "bibliography", "references and notes", "literature cited", "reference", "works cited"}
APPENDIX_TITLES = {"appendix", "appendices", "supplementary material", "supplementary materials", "supplemental material"}
STYLE_FREE = {"abstract", "acknowledgments", "acknowledgements", "acknowledgment", "acknowledgement"} | REF_TITLES | APPENDIX_TITLES
KNOWN_TOP = STYLE_FREE | {
    "introduction", "related work", "related works", "background", "preliminaries", "method", "methods",
    "methodology", "approach", "model", "experiments", "experimental setup", "experimental results", "results",
    "evaluation", "analysis", "discussion", "conclusion", "conclusions", "conclusion and future work",
    "limitations", "future work", "broader impact", "impact statement", "ethics statement",
    "reproducibility statement", "data availability", "author contributions", "funding", "overview",
    "problem formulation", "problem statement", "materials and methods", "results and discussion",
    "literature review", "notation", "summary", "concluding remarks", "motivation", "setup",
}  # fmt: skip
_FONT_FLAGS: dict[str, tuple[bool, bool]] = {}


def caption_match(text: str) -> re.Match | None:
    return CAPTION_RE.match(text) or ALGO_CAPTION_RE.match(text)


_SMALL_WORDS = {
    "a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into", "nor", "of", "on", "or",
    "per", "the", "to", "via", "vs", "vs.", "with",
}


def smart_title(text: str) -> str:
    """Title case for headings set in capitals: "COMPARISON TO STATE OF THE ART" -> "Comparison
    to State of the Art", "FINE-TUNING" -> "Fine-tuning"; short acronyms in parentheses and
    tokens with digits keep their capitals ("(VIT)", "3D")."""
    out = []
    for index, token in enumerate(text.split()):
        core = token.strip("()[]\"'“”,:;")
        if any(ch.isdigit() for ch in core) or (token.startswith("(") and len(core) <= 5):
            out.append(token)
        elif index > 0 and token.lower() in _SMALL_WORDS:
            out.append(token.lower())
        else:
            out.append("/".join(_cap_first(part) for part in token.lower().split("/")))
    return " ".join(out)


def _cap_first(text: str) -> str:
    pos = next((k for k, ch in enumerate(text) if ch.isalpha()), None)
    return text if pos is None else text[:pos] + text[pos].upper() + text[pos + 1 :]


def norm_title(text: str) -> str:
    return squash(re.sub(r"[^a-z ]", " ", text.lower()))


# ----------------------------------------------------------------------------
# Words, lines, pages
# ----------------------------------------------------------------------------
@dataclass(slots=True)
class Word:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    size: float
    bold: bool
    italic: bool
    family: str = ""  # font family without subset prefix and style, e.g. "NimbusRomNo9L"


@dataclass
class Line:
    words: list[Word]
    page: int
    col: int  # 0 / 1 inside a two-column band, -1 for full width
    x0: float
    x1: float
    top: float
    bottom: float
    size: float
    bold: bool = False
    italic: bool = False
    text: str = ""
    kind: str = "text"  # text | title | table
    payload: Block | None = None

    def render(self, start: int = 0, end: int | None = None) -> str:
        """Text of the line; ^ and _ mark raised / lowered small glyphs."""
        out: list[str] = []
        previous: Word | None = None
        previous_mark = ""
        for word in self.words[start:end]:
            mark = ""
            if word.size <= 0.85 * self.size:
                if word.bottom <= self.bottom - 0.25 * self.size:
                    mark = "^"
                elif word.bottom >= self.bottom + 0.04 * self.size and word.top >= self.top + 0.3 * self.size:
                    mark = "_"
            glue = ""
            if previous is not None:
                glue = "" if word.x0 - previous.x1 <= 0.16 * previous.size else " "
            text = word.text
            if mark and not (glue == "" and previous_mark == mark):
                text = mark + text
            out.append(glue + text)
            previous, previous_mark = word, mark
        return squash("".join(out))


@dataclass
class Page:
    index: int
    width: float
    height: float
    raws: list[list[Word]]
    rules: list[tuple[float, float, float]] = field(default_factory=list)  # x0, x1, y
    graphics: list[tuple[float, float, float, float]] = field(default_factory=list)  # x0, top, x1, bottom
    stamp: str = ""
    gutter: tuple[float, float] | None = None
    lines: list[Line] = field(default_factory=list)


def make_line(words: list[Word], page: int, col: int) -> Line | None:
    if not words:
        return None
    words = sorted(words, key=lambda w: (w.x0, w.top))
    weights: Counter = Counter()
    for word in words:
        weights[round(word.size * 2) / 2] += len(word.text)
    size = max(weights.items(), key=lambda item: (item[1], item[0]))[0]
    main = [w for w in words if w.size >= 0.85 * size] or words
    chars = sum(len(w.text) for w in main) or 1
    line = Line(
        words=words, page=page, col=col,
        x0=min(w.x0 for w in words), x1=max(w.x1 for w in words),
        top=min(w.top for w in main), bottom=max(w.bottom for w in main), size=size,
        bold=sum(len(w.text) for w in main if w.bold) >= 0.6 * chars,
        italic=sum(len(w.text) for w in main if w.italic) >= 0.6 * chars,
    )  # fmt: skip
    line.text = line.render()
    return line if line.text else None


MATH_FONT_RE = re.compile(r"^(cm|msbm|msam|eufm|eusm|rsfs|lmmath|stix|xits|txsy|txex|pxsy|esint|wasy|bbm|dsrom)|math|symbol", re.I)


def font_family(name: str) -> str:
    base = name.split("+", 1)[-1]
    return re.split(r"[-,]", base, maxsplit=1)[0]


def _font_flags(name: str) -> tuple[bool, bool]:
    flags = _FONT_FLAGS.get(name)
    if flags is None:
        base = name.split("+", 1)[-1]
        flags = _FONT_FLAGS[name] = (bool(BOLD_RE.search(base)), bool(ITALIC_RE.search(base)))
    return flags


def _is_upright(obj: dict) -> bool:
    return obj.get("object_type") != "char" or obj.get("upright", True)


def page_words(page) -> list[Word]:
    raw = page.filter(_is_upright).extract_words(
        x_tolerance_ratio=0.15, y_tolerance=2, keep_blank_chars=False, extra_attrs=["fontname", "size"]
    )
    words = []
    for item in raw:
        text = item["text"]
        if "(cid:" in text:
            if sum(ch.isalpha() for ch in CID_RE.sub("", text)) >= 2:
                text = CID_RE.sub(lambda m: TEX_LIGATURES.get(int(m.group(1)), ""), text)
            text = CID_RE.sub("", text)
        text = text.translate(LIGATURES).strip()
        if not text or item["x1"] <= 0 or item["x0"] >= page.width or item["bottom"] <= 0 or item["top"] >= page.height:
            continue
        bold, italic = _font_flags(item.get("fontname") or "")
        size = float(item.get("size") or (item["bottom"] - item["top"]) or 10.0)
        family = font_family(item.get("fontname") or "")
        words.append(Word(text, item["x0"], item["x1"], item["top"], item["bottom"], size, bold, italic, family))
    return words


class _Raw:
    __slots__ = ("words", "top", "bottom", "size")

    def __init__(self, word: Word) -> None:
        self.words, self.top, self.bottom, self.size = [word], word.top, word.bottom, word.size


def cluster_lines(words: list[Word]) -> list[list[Word]]:
    """Group words that share a baseline. Largest glyphs seed the lines; smaller ones
    (sub/superscripts) attach to the line they overlap and touch."""
    raws: list[_Raw] = []
    buckets: dict[int, list[_Raw]] = defaultdict(list)
    for word in sorted(words, key=lambda w: (-round(w.size * 2), w.top, w.x0)):
        height = max(word.bottom - word.top, 1.0)
        key = int(word.top // 24)
        best, best_score = None, 0.0
        for bucket in (key - 1, key, key + 1):
            for raw in buckets.get(bucket, ()):
                if raw.bottom <= word.top or raw.top >= word.bottom:
                    continue
                if abs(word.size - raw.size) <= 0.1 * raw.size and abs(word.bottom - raw.bottom) <= 0.15 * raw.size:
                    score = 2.0
                else:
                    overlap = min(word.bottom, raw.bottom) - max(word.top, raw.top)
                    reach = 1.2 * raw.size
                    if overlap < 0.5 * height or not any(
                        other.x1 >= word.x0 - reach and other.x0 <= word.x1 + reach for other in raw.words
                    ):
                        continue
                    score = overlap / height
                if score > best_score:
                    best, best_score = raw, score
        if best is None:
            raw = _Raw(word)
            raws.append(raw)
            buckets[key].append(raw)
        else:
            best.words.append(word)
    # Glyphs from math fonts often have odd boxes and end up alone: put them back in their line.
    for raw in sorted(raws, key=lambda r: len(r.words)):
        if len(raw.words) > 3:
            break
        x0, x1 = min(w.x0 for w in raw.words), max(w.x1 for w in raw.words)
        height = raw.bottom - raw.top
        best, best_overlap = None, 0.0
        for host in raws:
            if host is raw or len(host.words) <= len(raw.words) or host.bottom <= raw.top or host.top >= raw.bottom:
                continue
            overlap = min(raw.bottom, host.bottom) - max(raw.top, host.top)
            if overlap < 0.5 * min(height, host.bottom - host.top) or overlap <= best_overlap:
                continue
            reach = 0.8 * host.size
            same_baseline = abs(raw.bottom - host.bottom) <= 0.12 * host.size  # e.g. small line numbers
            if same_baseline or any(other.x1 >= x0 - reach and other.x0 <= x1 + reach for other in host.words):
                best, best_overlap = host, overlap
        if best is not None:
            best.words.extend(raw.words)
            raw.words = []
    return [raw.words for raw in raws if raw.words]


def split_segments(words: list[Word]) -> list[list[Word]]:
    """Split one baseline cluster wherever there is a gap far wider than a space."""
    ordered = sorted(words, key=lambda w: w.x0)
    segments = [[ordered[0]]]
    reach = ordered[0].x1
    for word in ordered[1:]:
        if word.x0 - reach > max(8.0, 0.9 * max(word.size, segments[-1][-1].size)):
            segments.append([word])
        else:
            segments[-1].append(word)
        reach = max(reach, word.x1)
    return segments


def _span(words: list[Word]) -> tuple[float, float, float, float]:
    return (min(w.x0 for w in words), min(w.top for w in words), max(w.x1 for w in words), max(w.bottom for w in words))


# ----------------------------------------------------------------------------
# Page furniture: rules, graphics, gutters
# ----------------------------------------------------------------------------
def horizontal_rules(page) -> list[tuple[float, float, float]]:
    rules = []
    for obj in list(page.lines) + list(page.rects):
        if obj["bottom"] - obj["top"] <= 2.5 and obj["x1"] - obj["x0"] >= 40:
            rules.append((obj["x0"], obj["x1"], (obj["top"] + obj["bottom"]) / 2))
    rules.sort(key=lambda r: (r[2], r[0]))
    merged: list[tuple[float, float, float]] = []
    for rule in rules:
        if merged and abs(merged[-1][2] - rule[2]) < 1.5 and abs(merged[-1][0] - rule[0]) < 3 and abs(merged[-1][1] - rule[1]) < 3:
            continue
        merged.append(rule)
    return merged


def graphic_regions(page, cell: float = 12.0) -> list[tuple[float, float, float, float]]:
    """Bounding boxes of vector drawings made of curves (plots, diagrams)."""
    # Drawing marks: curves, plus what plots made only of straight pieces use instead —
    # diagonal lines (attention links, line charts) and heat-map cells. Table rules are thin
    # and axis-aligned, so they never count.
    marks = list(page.curves[:20000])
    marks += [ln for ln in page.lines[:20000] if abs(ln["x1"] - ln["x0"]) > 1 and abs(ln["bottom"] - ln["top"]) > 1]
    # Filled boxes count only as small, square-ish cells (heat maps). Bars are left out: PDFs
    # often draw them far past the chart and clip them, and pdfplumber reports the unclipped size.
    small = 0.015 * page.width * page.height
    marks += [
        r for r in page.rects[:20000]
        if r.get("fill") and (w := r["x1"] - r["x0"]) > 2 and (h := r["bottom"] - r["top"]) > 2
        and w * h < small and max(w, h) <= 3 * min(w, h)
    ]  # fmt: skip
    curves = [
        c for c in marks
        if not (c["x1"] - c["x0"] > 0.9 * page.width and c["bottom"] - c["top"] > 0.9 * page.height)
    ]  # fmt: skip
    if len(curves) < 6:
        return []
    marked: dict[tuple[int, int], int] = {}
    budget = 300_000
    for curve in curves:
        xs = range(int(max(curve["x0"], 0) // cell), int(min(curve["x1"], page.width) // cell) + 1)
        ys = range(int(max(curve["top"], 0) // cell), int(min(curve["bottom"], page.height) // cell) + 1)
        if len(xs) * len(ys) > budget:
            continue
        budget -= len(xs) * len(ys)
        for cx in xs:
            for cy in ys:
                marked.setdefault((cx, cy), -1)
    component = 0
    for start in list(marked):
        if marked[start] != -1:
            continue
        stack = [start]
        marked[start] = component
        while stack:
            cx, cy = stack.pop()
            for neighbour in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                if marked.get(neighbour) == -1:
                    marked[neighbour] = component
                    stack.append(neighbour)
        component += 1
    boxes: dict[int, list[float]] = {}
    counts: Counter = Counter()
    for curve in curves:
        label = marked.get((int(max(curve["x0"], 0) // cell), int(max(curve["top"], 0) // cell)))
        if label is None:
            continue
        counts[label] += 1
        box = boxes.setdefault(label, [curve["x0"], curve["top"], curve["x1"], curve["bottom"]])
        box[0], box[1] = min(box[0], curve["x0"]), min(box[1], curve["top"])
        box[2], box[3] = max(box[2], curve["x1"]), max(box[3], curve["bottom"])
    regions = []
    straight = list(page.lines) + list(page.rects)
    for label, box in boxes.items():
        if counts[label] < 6 or box[2] - box[0] < 40 or box[3] - box[1] < 40:
            continue
        for obj in straight:  # pull in the axes that frame the curves (thin lines, not bars or boxes)
            if min(obj["x1"] - obj["x0"], obj["bottom"] - obj["top"]) > 3:
                continue
            if obj["x0"] < box[2] + 4 and obj["x1"] > box[0] - 4 and obj["top"] < box[3] + 4 and obj["bottom"] > box[1] - 4:
                if obj["x1"] - obj["x0"] < 0.9 * page.width or obj["bottom"] - obj["top"] < 0.9 * page.height:
                    box[0], box[1] = min(box[0], obj["x0"]), min(box[1], obj["top"])
                    box[2], box[3] = max(box[2], obj["x1"]), max(box[3], obj["bottom"])
        regions.append((max(box[0], 0.0), max(box[1], 0.0), min(box[2], page.width), min(box[3], page.height)))
    for image in page.images:
        if (image["x1"] - image["x0"]) * (image["bottom"] - image["top"]) < 0.5 * page.width * page.height:
            regions.append((image["x0"], image["top"], image["x1"], image["bottom"]))
    return regions


def read_page(page, index: int) -> Page:
    stamp = ""
    if index == 0:
        rotated = "".join(c["text"] for c in page.chars if not c.get("upright", True))
        if match := STAMP_RE.search(rotated):
            stamp = match.group(1) + (match.group(2) or "")
    data = Page(index, float(page.width), float(page.height), cluster_lines(page_words(page)), stamp=stamp)
    try:
        data.rules = horizontal_rules(page)
        data.graphics = graphic_regions(page)
    except Exception:  # odd drawing objects must never cost us the text
        pass
    return data


def find_gutter(page: Page, need: int, near: float | None = None) -> tuple[float, float] | None:
    """Locate the empty band between two text columns, or None for single-column pages."""
    boxes = []
    for raw in page.raws:
        for segment in split_segments(raw):
            if sum(len(w.text) for w in segment) >= 3:
                boxes.append((min(w.x0 for w in segment), max(w.x1 for w in segment)))
    if len(boxes) < 2 * need:
        return None
    left_edge, right_edge = min(b[0] for b in boxes), max(b[1] for b in boxes)
    width = right_edge - left_edge
    if width < 200:
        return None
    wide = [b for b in boxes if b[1] - b[0] >= 0.25 * width]
    low, high = left_edge + 0.35 * width, left_edge + 0.65 * width
    if near is not None:
        low, high = near - 12, near + 12
    positions = list(range(int(low), int(high) + 1))
    if not positions:
        return None
    crossing = [sum(1 for a, b in wide if a < x < b) for x in positions]
    fewest = min(crossing)
    best_start = best_len = run_start = run_len = 0
    for i, value in enumerate(crossing + [fewest + 1]):
        if value == fewest:
            if run_len == 0:
                run_start = i
            run_len += 1
        else:
            if run_len > best_len:
                best_start, best_len = run_start, run_len
            run_len = 0
    x = positions[best_start + best_len // 2]
    left = sorted(b[1] for b in wide if b[1] <= x + 1)
    right = sorted(b[0] for b in wide if b[0] >= x - 1)
    if len(left) < need or len(right) < need:
        return None
    gutter_left = left[min(len(left) - 1, int(0.95 * len(left)))]
    gutter_right = right[int(0.05 * len(right))]
    if gutter_right - gutter_left < 3:
        return None
    return gutter_left, gutter_right


def assign_gutters(pages: list[Page]) -> None:
    for page in pages:
        page.gutter = find_gutter(page, need=5)
    found = [p.gutter for p in pages if p.gutter]
    busy = [p for p in pages if sum(len(r) for r in p.raws) > 80]
    if found and len(found) >= 0.4 * max(len(busy), 1):
        centre = statistics.median((g[0] + g[1]) / 2 for g in found)
        for page in pages:
            if page.gutter is None:
                page.gutter = find_gutter(page, need=2, near=centre)


# ----------------------------------------------------------------------------
# Tables and figure text
# ----------------------------------------------------------------------------
def _table_grid(rows: list[list[Word]]) -> list[list[str]] | None:
    cells_per_row = []
    for words in rows:
        cells: list[list] = []
        for word in sorted(words, key=lambda w: w.x0):
            if cells and word.x0 - cells[-1][1] <= 0.6 * max(word.size, 5.0):
                cells[-1][1] = max(cells[-1][1], word.x1)
                cells[-1][2].append(word)
            else:
                cells.append([word.x0, word.x1, [word]])
        cells_per_row.append(cells)
    low = int(min(c[0] for cells in cells_per_row for c in cells))
    high = int(max(c[1] for cells in cells_per_row for c in cells)) + 1
    cover = [0] * (high - low + 2)
    for cells in cells_per_row:
        for x0, x1, _ in cells:
            for x in range(int(x0) - low, int(x1) - low + 1):
                cover[x] += 1
    allow = max(len(rows) // 5, 1 if len(rows) >= 4 else 0)  # multi-column headers may cross a boundary
    separators: list[float] = []
    start = None
    for i, value in enumerate(cover):
        if value <= allow:
            start = i if start is None else start
        else:
            if start is not None and start > 0 and i - start >= 3:
                separators.append(low + (start + i) / 2)
            start = None
    if not separators:
        return None
    grid = []
    for cells in cells_per_row:
        row = [""] * (len(separators) + 1)
        for x0, x1, words in cells:
            line = make_line(words, 0, -1)
            column = bisect(separators, (x0 + x1) / 2)
            row[column] = f"{row[column]} {line.text if line else ''}".strip()
        grid.append(row)
    return grid


def detect_tables(page: Page) -> None:
    """Rebuild booktabs-style tables: a 'Table N' caption next to a stack of horizontal rules."""
    if len(page.rules) < 2:
        return
    captions = []
    for raw in page.raws:
        for segment in split_segments(raw):
            line = make_line(segment, page.index, -1)
            if line and caption_match(line.text):
                captions.append(line)
    used: set[tuple] = set()

    def run_from(candidates: list[tuple], limit_ok, caption: Line) -> list[tuple]:
        candidates = [r for r in candidates if r not in used]
        if not candidates or not limit_ok(candidates[0]):
            return []
        first = candidates[0]
        low, high = sorted((caption.top, first[2]))
        if any(other is not caption and low < other.top < high for other in captions):
            return []
        run = [first]
        for rule in candidates[1:]:
            low, high = sorted((run[-1][2], rule[2]))
            if high - low > 320 or any(low < other.top < high for other in captions):
                break
            if abs(rule[0] - first[0]) <= 6 and abs(rule[1] - first[1]) <= 6:
                run.append(rule)
        return run if len(run) >= 2 else []

    for caption in sorted(captions, key=lambda l: l.top):
        if not caption.text.lower().startswith("tab"):
            continue
        near = [
            r for r in page.rules
            if min(caption.x1, r[1]) - max(caption.x0, r[0]) > 0.3 * min(caption.x1 - caption.x0, r[1] - r[0])
        ]  # fmt: skip
        below = sorted((r for r in near if r[2] > caption.top), key=lambda r: r[2])
        above = sorted((r for r in near if r[2] < caption.top), key=lambda r: -r[2])
        run = run_from(below, lambda r: r[2] - caption.top <= 90, caption) or run_from(
            above, lambda r: caption.top - r[2] <= 30, caption
        )
        if not run:
            continue
        ys = sorted(r[2] for r in run)
        x0, x1, top, bottom = run[0][0] - 3, run[0][1] + 3, ys[0] - 1, ys[-1] + 1
        rows, taken = [], set()
        for raw in page.raws:
            inside = [w for w in raw if x0 <= (w.x0 + w.x1) / 2 <= x1 and top <= (w.top + w.bottom) / 2 <= bottom]
            if inside:
                rows.append(inside)
                taken.update(id(w) for w in inside)
        rows.sort(key=lambda words: min(w.top for w in words))
        if len(rows) < 2:
            continue
        grid = _table_grid(rows)
        if not grid:
            continue
        header_rows = sum(1 for words in rows if min(w.top for w in words) < ys[1]) if len(ys) >= 3 else 1
        grid = [[escape_text(cell) for cell in row] for row in grid]
        text, clean, header_count = grid_to_md([(i < header_rows, row) for i, row in enumerate(grid)])
        if not text or header_count is None or len(clean) < 2:
            continue
        used.update(run)
        page.raws = [[w for w in raw if id(w) not in taken] for raw in page.raws]
        page.raws = [raw for raw in page.raws if raw]
        block = Block("table", text, {"rows": clean, "header_rows": header_count, "page": page.index + 1}).warn(TABLE_REBUILT)
        page.lines.append(
            Line([], page.index, -1, x0, x1, top, bottom, size=0.0, kind="table", payload=block, text="[table]")
        )


def _dominant_size(words: list[Word]) -> float:
    weights: Counter = Counter()
    for word in words:
        weights[round(word.size * 2) / 2] += len(word.text)
    return max(weights.items(), key=lambda item: (item[1], item[0]))[0] if weights else 0.0


def drop_figure_text(page: Page) -> None:
    """Remove tick labels, legends and diagram labels that sit inside vector plots or images."""
    if not page.graphics:
        return
    all_words = [w for raw in page.raws for w in raw]
    body = _dominant_size(all_words)
    families: Counter = Counter()
    for word in all_words:
        families[word.family] += len(word.text)
    body_family = families.most_common(1)[0][0] if families else ""

    def foreign(word: Word) -> bool:  # figure lettering: neither the body font nor a math font
        return bool(body_family and word.family) and word.family != body_family and not MATH_FONT_RE.search(word.family)

    segments = [segment for raw in page.raws for segment in split_segments(raw)]
    spans = [_span(segment) for segment in segments]
    texts = [(make_line(segment, 0, -1) or Line([], 0, -1, 0, 0, 0, 0, 0)).text for segment in segments]
    # Count real words, not extraction fragments: letter-spaced diagram labels come out of the
    # PDF as "O", "n", "e", "-", "ho", "t" ... which make_line glues back into "One-hot".
    word_counts = [len(text.split()) for text in texts]
    smaller = [bool(body) and _dominant_size(segment) < body - 0.9 for segment in segments]
    drop: set[int] = set()
    for gx0, gtop, gx1, gbottom in page.graphics:
        x0, top, x1, bottom = gx0 - 40, gtop - 8, gx1 + 12, gbottom + 34
        for span, text in zip(spans, texts):  # never reach past the caption underneath
            if caption_match(text) and gbottom - 4 <= span[1] < bottom and span[0] < gx1 and span[2] > gx0:
                bottom = span[1] - 1
        inside = [
            i for i, span in enumerate(spans)
            if x0 <= (span[0] + span[2]) / 2 <= x1
            and (top <= (span[1] + span[3]) / 2 <= bottom or gtop - 6 <= span[3] <= gtop + 6)  # or a label on its top edge
            and not caption_match(texts[i]) and not NUM_HEAD_RE.match(texts[i])
        ]  # fmt: skip
        if not inside:
            continue
        normal = []
        for i in inside:
            # Text in a figure's own font, or set smaller than the body, is part of the figure.
            drop.update(id(w) for w in segments[i] if smaller[i] or foreign(w))
            rest = [w for w in segments[i] if id(w) not in drop]
            heading_like = rest and all(w.bold or w.size >= body + 0.9 for w in rest)
            if rest and not heading_like:
                normal.append(i)
        if not normal:
            continue
        counts = sorted(word_counts[i] for i in normal)
        if counts[len(counts) // 2] > 3:
            continue  # reads like prose (e.g. a framed text box or a caption), keep it
        for i in normal:
            if word_counts[i] <= 4:
                drop.update(id(w) for w in segments[i])
    if drop:
        page.raws = [[w for w in raw if id(w) not in drop] for raw in page.raws]
        page.raws = [raw for raw in page.raws if raw]


def _side(page: Page, x0: float, x1: float) -> int:
    if page.gutter is None:
        return -1
    left, right = page.gutter
    if x0 < left - 5 and x1 > right + 5:
        return -1
    return 0 if (x0 + x1) / 2 < (left + right) / 2 else 1


def build_lines(page: Page) -> None:
    lines: list[Line] = []
    for table in page.lines:  # table placeholders created by detect_tables
        table.col = _side(page, table.x0, table.x1)
        lines.append(table)
    for raw in page.raws:
        if page.gutter is None:
            groups = [(-1, raw)]
        else:
            if any(_side(page, *(_span(seg)[0], _span(seg)[2])) == -1 for seg in split_segments(raw)):
                groups = [(-1, raw)]
            else:
                middle = sum(page.gutter) / 2
                groups = [
                    (0, [w for w in raw if (w.x0 + w.x1) / 2 < middle]),
                    (1, [w for w in raw if (w.x0 + w.x1) / 2 >= middle]),
                ]
        for col, words in groups:
            line = make_line(words, page.index, col)
            if line:
                lines.append(line)
    # Reading order: full-width lines cut the page into bands; inside a band, left column first.
    lines.sort(key=lambda l: (l.top, l.x0))
    ordered: list[Line] = []
    band: dict[int, list[Line]] = {0: [], 1: []}
    for line in lines:
        if line.col < 0:
            ordered += band[0] + band[1]
            band = {0: [], 1: []}
            ordered.append(line)
        else:
            band[line.col].append(line)
    page.lines = ordered + band[0] + band[1]


def strip_furniture(pages: list[Page]) -> None:
    """Drop running headers/footers (repeated across pages) and page numbers."""
    candidates = []
    seen: Counter = Counter()
    for page in pages:
        signatures = set()
        for line in page.lines:
            if line.kind != "text":
                continue
            zone = "top" if line.bottom < 0.085 * page.height else "bottom" if line.top > 0.915 * page.height else ""
            if zone:
                signature = (zone, re.sub(r"\d+", "#", line.text.lower()))
                candidates.append((page, line, signature))
                signatures.add(signature)
        seen.update(signatures)
    repeat = 2 if len(pages) < 6 else 3
    for page, line, signature in candidates:
        texts = [l for l in page.lines if l.kind == "text"]
        extreme = line.top <= min(l.top for l in texts) + 1 or line.top >= max(l.top for l in texts) - 1
        if (len(pages) > 1 and seen[signature] >= repeat) or (extreme and PAGE_NO_RE.fullmatch(line.text.strip())):
            page.lines = [l for l in page.lines if l is not line]


# ----------------------------------------------------------------------------
# Structure
# ----------------------------------------------------------------------------
@dataclass
class Heading:
    title: str
    number: str = ""
    level: int = 2
    style: str = ""  # arabic | roman | letter | ""
    size: float = 0.0
    lines: int = 1


@dataclass
class Para:
    kind: str  # body | heading | caption | footnote | table
    lines: list[Line]
    text: str = ""
    head: Heading | None = None
    block: Block | None = None


def join_lines(lines: list[Line], texts: list[str] | None = None) -> str:
    parts: list[str] = []
    for text in texts if texts is not None else [line.text for line in lines]:
        if parts and parts[-1].endswith("-") and len(parts[-1]) > 2 and parts[-1][-2].isalpha() and text[:1].islower():
            last_word = parts[-1].rsplit(" ", 1)[-1]
            if "-" in last_word[:-1]:  # "state-of-the-" + "art": a real compound, keep the hyphen
                parts[-1] += text
            else:
                parts[-1] = parts[-1][:-1] + text
        else:
            parts.append(text)
    return squash(" ".join(parts))


class Analyzer:
    def __init__(self, pages: list[Page], strip_citations: bool = False) -> None:
        self.pages = pages
        self.strip_citations = strip_citations
        self.lines: list[Line] = [line for page in pages for line in page.lines]
        self.heights = {page.index: page.height for page in pages}
        sizes: Counter = Counter()
        for line in self.lines:
            if line.kind == "text":
                sizes[line.size] += len(line.text)
        self.body = sizes.most_common(1)[0][0] if sizes else 10.0
        steps = [
            b.top - a.top
            for a, b in zip(self.lines, self.lines[1:])
            if a.page == b.page and a.col == b.col and a.size == b.size == self.body and 0 < b.top - a.top < 3 * self.body
        ]
        self.leading = statistics.median(steps) if steps else 1.2 * self.body
        rights: dict[tuple[int, int], list[float]] = defaultdict(list)
        for line in self.lines:
            if line.kind == "text" and abs(line.size - self.body) < 0.6:
                rights[(line.page, line.col)].append(line.x1)
        self.col_right = {key: sorted(values)[int(0.9 * (len(values) - 1))] for key, values in rights.items()}
        self.title = ""
        self.uses_roman = False
        self.heads: dict[int, Heading] = {}
        self.continuations: set[int] = set()

    # -- title ----------------------------------------------------------------
    def find_title(self) -> None:
        if not self.pages or self.pages[0].index != 0:
            return
        height = self.pages[0].height
        first = [l for l in self.lines if l.page == 0 and l.kind == "text" and l.top < 0.6 * height]
        biggest = max((l.size for l in first if len(l.text) >= 4), default=0.0)
        if biggest < self.body + 1.4:
            return
        chosen: list[Line] = []
        for line in first:
            if line.size >= biggest - 0.6:
                if chosen and line.top - chosen[-1].bottom > 2.5 * biggest:
                    break
                chosen.append(line)
            elif chosen:
                break
        if norm_title(join_lines(chosen)) in KNOWN_TOP:
            return  # the biggest text is a section heading (excerpt without a title page)
        for line in chosen:
            line.kind = "title"
        self.title = join_lines(chosen)

    # -- headings -------------------------------------------------------------
    def _gap_above(self, i: int) -> bool:
        line = self.lines[i]
        if i == 0:
            return True
        previous = self.lines[i - 1]
        if previous.page != line.page or previous.col != line.col or previous.kind != "text":
            return True
        return line.top - previous.top > 1.25 * self.leading * max(previous.size, 1.0) / self.body

    def _heading(self, i: int) -> Heading | None:
        line = self.lines[i]
        text = line.text.strip()
        if line.kind != "text" or not 2 <= len(text) <= 110 or caption_match(text):
            return None
        words = text.split()
        letters = [ch for ch in text if ch.isalpha()]
        if len(words) > 14 or len(letters) < 3 or text[-1] in ",;":
            return None
        bigger = line.size >= self.body + 0.9
        caps = len(letters) >= 4 and sum(ch.isupper() for ch in letters) >= 0.9 * len(letters)
        number, title, style = "", text, ""
        if bare := BARE_APPENDIX_RE.match(text):
            number, title, style = (f"Appendix {bare['num']}" if bare["num"] else ""), "Appendix" if not bare["num"] else "", "bare"
        elif match := NUM_HEAD_RE.match(text):
            number, title, style = match["num"], match["title"], "arabic"
        elif (match := ROMAN_HEAD_RE.match(text)) and (caps or line.bold or bigger):
            number, title, style = match["num"], match["title"], "roman"
        elif (match := LETTER_HEAD_RE.match(text)) and (
            line.bold or bigger or (line.italic and text[1:2] == ".") or (caps and self._gap_above(i))
        ):
            number, title, style = match["num"], match["title"], "letter"
        name = norm_title(title)
        known = name in KNOWN_TOP
        if style and style != "bare" and not (title[:1].isupper() or title[:1].isdigit() or title[:1] in "“\"'$("):
            return None
        alpha_share = len(letters) / max(len(text.replace(" ", "")), 1)
        if alpha_share < 0.6:
            return None
        alone = self._gap_above(i)
        if name in STYLE_FREE and len(words) <= 4 and alone and not style == "letter":
            strong = True  # "References", "Abstract", ... are headings however they are typeset
        elif style == "bare":
            strong = alone and (bigger or line.bold or caps)
        elif style == "arabic":
            strong = bigger or line.bold or (line.italic and "." in number) or (caps and alone)
            if text.endswith(".") and len(words) > 7:
                strong = False
        elif style in ("roman", "letter"):
            strong = True
        else:
            if text.endswith((".", ":", "?", "!")) or not (text[0].isupper() or text[0].isdigit()):
                return None
            next_line = self.lines[i + 1] if i + 1 < len(self.lines) else None
            lone_bold = line.bold and alone and len(words) <= 10 and not (
                next_line is not None and next_line.page == line.page and next_line.col == line.col
                and next_line.bold and next_line.top - line.top < 1.5 * self.leading
            )  # fmt: skip
            strong = (bigger and alone and len(words) <= 12) or lone_bold or (caps and known and alone)
        if not strong:
            return None
        if style == "arabic":
            level = 2 + number.count(".")
        elif style == "letter":
            level = 3 if self.uses_roman else 2 + number.count(".")
        elif style in ("roman", "bare") or known:
            level = 2
        else:
            level = 0  # decided later from the font size
        if style == "roman":
            self.uses_roman = True
        if caps and len(title) > 3:
            title = smart_title(title) if title.isupper() else title
        return Heading(title=title, number=number, level=level, style=style, size=line.size)

    def find_headings(self) -> None:
        for i, line in enumerate(self.lines):
            if i in self.continuations:
                continue
            head = self._heading(i)
            if head is None:
                continue
            # A heading wrapped over two lines keeps its typography on the second line.
            j = i + 1
            while j < len(self.lines) and j - i <= 2:
                nxt = self.lines[j]
                same_style = abs(nxt.size - line.size) < 0.3 and nxt.bold == line.bold and (line.bold or line.size >= self.body + 0.9)
                close = nxt.page == line.page and nxt.col == line.col and 0 < nxt.top - self.lines[j - 1].top < 1.6 * line.size
                if not (same_style and close and len(nxt.text) < 80) or NUM_HEAD_RE.match(nxt.text):
                    break
                if nxt.text.endswith(".") or head.style == "bare":
                    break
                head.title = join_lines([], [head.title, nxt.text])
                head.lines += 1
                self.continuations.add(j)
                j += 1
            self.heads[i] = head
        # Unnumbered headings get their level from the font-size ranking.
        sizes = sorted({round(h.size * 2) / 2 for h in self.heads.values() if h.size >= self.body + 0.9}, reverse=True)
        for head in self.heads.values():
            if head.level == 0:
                rounded = round(head.size * 2) / 2
                head.level = min(2 + sizes.index(rounded), 4) if rounded in sizes else 3

    # -- paragraphs -----------------------------------------------------------
    def _breaks(self, a: Line, b: Line) -> bool:
        if caption_match(b.text) or BULLET_RE.match(b.text) or STEP_RE.match(b.text):
            return True
        if abs(a.size - b.size) > 0.6:
            return True
        if b.size <= 0.93 * self.body and FOOTNOTE_START_RE.match(b.text):
            return True
        ends = TERMINAL_RE.search(a.text) is not None
        opener = b.text[:1].isupper() or b.text[:1].isdigit() or b.text[:1] in "“\"‘'(["
        if a.page == b.page and a.col == b.col:
            step = b.top - a.top
            if step < -2 or step > 1.4 * self.leading * max(a.size, 1.0) / self.body:
                return True
            indent = b.x0 - a.x0
            if ends and opener and indent > 0.7 * b.size:
                return True  # first-line indent
            if ends and ENUM_RE.match(b.text):
                return True
            right = self.col_right.get((a.page, a.col), a.x1)
            if ends and opener and a.x1 < right - 2.5 * a.size and indent > -0.7 * b.size:
                return True  # previous line stopped short: its paragraph is over
            return False
        return ends and not b.text[:1].islower()  # across columns/pages: keep unfinished sentences together

    def _body_text(self, lines: list[Line]) -> str:
        texts = [line.text for line in lines]
        first = lines[0]
        run = 0
        while run < len(first.words) and first.words[run].bold:
            run += 1
        if 0 < run <= 8 and (run < len(first.words) or len(lines) > 1) and not first.bold:
            lead, rest = first.render(0, run), first.render(run)
            if len(lead) >= 3 and any(ch.isalpha() for ch in lead):
                texts[0] = f"**{lead}** {rest}".strip()  # run-in heading such as "Datasets."
        return join_lines(lines, texts)

    def paragraphs(self) -> list[Para]:
        paras: list[Para] = []
        current: list[Line] = []

        def close() -> None:
            if current:
                paras.append(Para("body", list(current)))
                current.clear()

        for i, line in enumerate(self.lines):
            if line.kind == "title" or i in self.continuations:
                close()
                continue
            if line.kind == "table":
                close()
                paras.append(Para("table", [line], block=line.payload))
                continue
            if i in self.heads:
                close()
                paras.append(Para("heading", [line], head=self.heads[i], text=self.heads[i].title))
                continue
            if current and self._breaks(current[-1], line):
                close()
            current.append(line)
        close()

        for para in paras:
            if para.kind != "body":
                continue
            first = para.lines[0]
            height = self.heights.get(first.page, 792.0)
            if caption_match(first.text):
                para.kind = "caption"
                para.text = join_lines(para.lines)
            elif (
                first.size <= 0.93 * self.body
                and first.top > 0.55 * height
                and re.match(r"^(?:\^?\d{1,3}|\^?[*†‡§¶∗])\s?\S", first.text)
            ):
                para.kind = "footnote"
                para.text = join_lines(para.lines)
            else:
                para.text = self._body_text(para.lines)
        return self._stitch(paras)

    def _stitch(self, paras: list[Para]) -> list[Para]:
        """Re-join a paragraph that a float, footnote or page break cut in two."""
        out: list[Para] = []
        skip: set[int] = set()
        for i, para in enumerate(paras):
            if i in skip:
                continue
            out.append(para)
            if para.kind != "body" or TERMINAL_RE.search(para.text) or STEP_RE.match(para.text):
                continue
            end = para.lines[-1]
            for j in range(i + 1, min(i + 14, len(paras))):
                other = paras[j]
                if other.kind == "heading":
                    break
                if j in skip or other.kind != "body":
                    continue  # captions, tables and footnotes may sit in between
                start = other.lines[0]
                if start.page == end.page and start.col == end.col:
                    break  # the text simply goes on below: not a cut
                if (other.text[:1].islower() or para.text.endswith("-")) and abs(start.size - end.size) < 0.6:
                    para.lines = para.lines + other.lines
                    para.text = join_lines([], [para.text, other.text])
                    skip.add(j)
                    break
        return out

    # -- assembly -------------------------------------------------------------
    def build(self) -> Document:
        self.find_title()
        self.find_headings()
        paras = self.paragraphs()
        # The layout analysis works on the text as it is in the PDF. It becomes Markdown here,
        # where it leaves for the Document: escape_text on everything that came from the page.
        doc = Document(title=escape_text(self.title))
        paras = self._front_matter(paras, doc)
        doc.abstract = escape_text(doc.abstract)

        paras = self._join_split_captions(paras)
        loose_notes = self._link_footnotes(paras, doc)
        paras = [p for p in paras if p.kind != "footnote"]

        root = Section(title=doc.title, level=1)
        stack = [root]
        mode = "body"
        appendix = False
        seen_refs = False
        reference_lines: list[Line] = []
        last_block: Block | None = None
        algorithm: Block | None = None
        for para in paras:
            if para.kind != "body":
                algorithm = algorithm if para.kind == "caption" else None
            if para.kind == "heading":
                head = para.head
                name = norm_title(head.title)
                if name in REF_TITLES:
                    mode, seen_refs = "refs", True
                    continue
                mode = "body"
                if name in APPENDIX_TITLES or head.style == "bare" or (head.style == "letter" and not self.uses_roman):
                    appendix = True
                section = Section(
                    title=escape_text(head.title), level=head.level, number=escape_text(head.number),
                    kind="appendix" if appendix else "section",
                )
                while len(stack) > 1 and stack[-1].level >= section.level:
                    stack.pop()
                stack[-1].subsections.append(section)
                stack.append(section)
            elif mode == "refs" and para.kind == "body":
                reference_lines.extend(para.lines)
            elif para.kind == "caption":
                match = caption_match(para.text)
                word = match["kind"].lower()
                kind = "table" if word.startswith("tab") else "algorithm" if word.startswith("alg") else "figure"
                names = {"fig": "Figure", "fig.": "Figure", "tab.": "Table"}
                label = f"{names.get(word, match['kind'].capitalize())} {match['num']}"
                caption = escape_text(para.text[match.end():].strip())
                text = f"**{label}:** {caption}" if caption else f"**{label}**"
                data = {"label": label, "caption": caption, "page": para.lines[0].page + 1}
                stack[-1].blocks.append(Block("caption" if kind == "table" else kind, text, data))
                algorithm = stack[-1].blocks[-1] if kind == "algorithm" else None
                continue
            elif para.kind == "table":
                stack[-1].blocks.append(para.block)
            else:
                if (match := KEYWORDS_RE.match(para.text)) and len(para.text) < 400:
                    doc.meta["keywords"] = para.text[match.end():].strip()
                    continue
                text = para.text
                if algorithm is not None and STEP_RE.match(text):  # numbered pseudo-code lines
                    steps = algorithm.data.setdefault("steps", [])
                    steps.append(text)
                    head = algorithm.text.split("\n\n```", 1)[0]
                    algorithm.text = head + "\n\n" + code_fence("\n".join(steps))
                    continue
                if self.strip_citations:
                    text = re.sub(r"\s+([,.;:])", r"\1", NUMERIC_CITE_RE.sub("", text))
                text = escape_text(text)
                if item := LIST_ITEM_RE.match(text):
                    text = "- " + text[item.end():]
                    previous = stack[-1].blocks[-1] if stack[-1].blocks else None
                    if previous is not None and previous.kind == "list" and previous is last_block:
                        previous.text += "\n" + text
                        continue
                    para.block = Block("list", text)
                else:
                    para.block = Block("paragraph", text)
                stack[-1].blocks.append(para.block)
                last_block = para.block
                algorithm = None
        _merge_table_captions(root)
        if loose_notes:
            root.subsections.append(
                Section(title="Footnotes", level=2, kind="footnotes", blocks=[Block("list", "\n".join(f"- {escape_text(n)}" for n in loose_notes))])
            )
        doc.body = root
        doc.references = split_references(reference_lines, self.leading)
        if seen_refs and not doc.references:
            doc.warnings.append("found a References heading but could not split the entries")
        return doc

    @staticmethod
    def _join_split_captions(paras: list[Para]) -> list[Para]:
        """IEEE style puts "TABLE I" on one line and the title on the next: make it one caption."""
        out: list[Para] = []
        i = 0
        while i < len(paras):
            para = paras[i]
            if para.kind == "caption" and i + 1 < len(paras):
                match, following = caption_match(para.text), paras[i + 1]
                if (
                    not para.text[match.end():].strip()
                    and following.kind == "body"
                    and len(following.text) <= 160
                    and following.lines[0].page == para.lines[0].page
                ):
                    title = following.text.title() if following.text.isupper() else following.text
                    para.text = f"{para.text.strip().rstrip(':.')}: {title}"
                    para.lines = para.lines + following.lines
                    i += 1
            out.append(para)
            i += 1
        return out

    def _link_footnotes(self, paras: list[Para], doc: Document) -> list[str]:
        """Turn "word^3" + a footnote "3 ..." on the same page into a Markdown footnote."""
        loose: list[str] = []
        for para in paras:
            if para.kind != "footnote":
                continue
            match = re.match(r"^\^?(\d{1,3}|[*†‡§¶∗])\s?", para.text)
            marker, text = match.group(1), para.text[match.end():]
            linked = False
            if marker.isdigit():
                pattern = re.compile(rf"(?<=[^\s\d^])\^{marker}(?!\d)")
                page = para.lines[0].page
                for other in paras:
                    if other.kind == "body" and any(l.page == page for l in other.lines) and pattern.search(other.text):
                        number = len(doc.footnotes) + 1
                        other.text = pattern.sub(f"[^{number}]", other.text, count=1)
                        doc.footnotes.append(Footnote(number, escape_text(text)))
                        linked = True
                        break
            if not linked:
                loose.append(text if marker.isdigit() else f"{marker} {text}")
        return loose

    def _front_matter(self, paras: list[Para], doc: Document) -> list[Para]:
        """Peel title block, authors and abstract off the first page."""
        if not self.pages or self.pages[0].index != 0:
            return paras
        early = [i for i, p in enumerate(paras) if p.lines[0].page <= 1]
        start = abstract_end = None
        runin = False
        for i in early:
            para = paras[i]
            if para.kind == "heading" and norm_title(para.head.title) == "abstract":
                start = i
                break
            if para.kind == "heading" and para.head.style:
                break  # reached "1 Introduction" without meeting an abstract
            if para.kind == "body" and ABSTRACT_RUNIN_RE.match(para.text) and len(para.text) > 150:
                start, runin = i, True
                break
        author_paras: list[Para] = []
        if start is not None:
            author_paras = [p for p in paras[:start] if p.kind in ("body", "heading")]
            if runin:
                doc.abstract = ABSTRACT_RUNIN_RE.sub("", paras[start].text, count=1)
                abstract_end = start + 1
            else:
                abstract_end = start + 1
                chunks = []
                while abstract_end < len(paras) and paras[abstract_end].kind != "heading":
                    if paras[abstract_end].kind == "body":
                        if KEYWORDS_RE.match(paras[abstract_end].text):
                            break
                        chunks.append(paras[abstract_end].text)
                    abstract_end += 1
                doc.abstract = "\n\n".join(chunks)
            rest = [p for p in paras[:start] if p.kind not in ("body", "heading")] + paras[abstract_end:]
        else:
            first_head = next(
                (
                    i for i in early
                    if paras[i].kind == "heading" and paras[i].lines[0].page == 0
                    and (paras[i].head.style or norm_title(paras[i].head.title) in KNOWN_TOP)
                ),
                None,
            )  # fmt: skip
            if first_head is None or not self.title:
                return paras
            before = paras[:first_head]
            longest = max((p for p in before if p.kind == "body"), key=lambda p: len(p.text), default=None)
            if longest is not None and len(longest.text) >= 300:
                doc.abstract = longest.text
            else:
                longest = None
            author_paras = [p for p in before if p.kind in ("body", "heading") and p is not longest and len(p.text) < 300]
            rest = [p for p in before if p.kind not in ("body", "heading")] + paras[first_head:]
        doc.abstract = ABSTRACT_LABEL_RE.sub("", doc.abstract, count=1)
        if match := KEYWORDS_INLINE_RE.search(doc.abstract):
            doc.meta["keywords"] = doc.abstract[match.end():].strip().rstrip(".")
            doc.abstract = doc.abstract[: match.start()].strip()
        names: list[str] = []
        for para in author_paras:
            for line in para.lines:
                found = []
                for segment in split_segments(line.words):
                    piece = make_line(segment, line.page, -1)
                    if piece:
                        found.extend(split_names(piece.text))
                if not found and names:
                    break  # affiliations and e-mails start here
                names.extend(n for n in found if n not in names)
            else:
                continue
            break
        doc.authors = names
        return rest


def _merge_table_captions(root: Section) -> None:
    """Glue 'Table N: ...' captions to the table grid that sits next to them."""
    for section in root.walk():
        blocks: list[Block] = []
        for block in section.blocks:
            if block.kind == "table" and blocks and blocks[-1].kind == "caption":
                caption = blocks.pop()
                block = Block("table", f"{caption.text}\n\n{block.text}", {**caption.data, **block.data})
            elif block.kind == "caption" and blocks and blocks[-1].kind == "table" and "label" not in blocks[-1].data:
                table = blocks.pop()
                block = Block("table", f"{block.text}\n\n{table.text}", {**block.data, **table.data})
            blocks.append(block)
        for block in blocks:
            if block.kind == "caption":  # caption whose grid could not be rebuilt
                block.kind = "table"
                block.warn(TABLE_NOT_REBUILT)
        section.blocks = blocks


def split_references(lines: list[Line], leading: float) -> list[Reference]:
    if not lines:
        return []
    texts = [line.text for line in lines]
    bracket = re.compile(r"^\[([^\]]{1,24})\]\s*")
    numbered = re.compile(r"^(\d{1,3})\.\s+(?=\S)")
    n_bracket = sum(1 for t in texts if bracket.match(t))
    n_numbered = sum(1 for t in texts if numbered.match(t))
    starts: list[bool]
    if n_bracket >= 2 and n_bracket >= n_numbered:
        starts = [bool(bracket.match(t)) for t in texts]
        marker = bracket
    elif n_numbered >= 3:
        starts = [bool(numbered.match(t)) for t in texts]
        marker = numbered
    else:
        marker = None
        lefts: dict[tuple[int, int], float] = {}
        for line in lines:
            key = (line.page, line.col)
            lefts[key] = min(lefts.get(key, line.x0), line.x0)
        indented = [line.x0 > lefts[(line.page, line.col)] + 0.5 * line.size for line in lines]
        hanging = sum(indented) >= 0.25 * len(lines)
        starts = []
        for i, line in enumerate(lines):
            if i == 0:
                starts.append(True)
                continue
            previous = lines[i - 1]
            same = previous.page == line.page and previous.col == line.col
            if hanging:
                starts.append(not indented[i])
            elif same and line.top - previous.top > 1.3 * leading * max(line.size, 1.0) / max(previous.size, 1.0) and line.top - previous.top > 1.25 * (previous.bottom - previous.top):
                starts.append(True)
            else:
                starts.append(same is False and TERMINAL_RE.search(previous.text) is not None and line.text[:1].isupper())
    starts[0] = True
    entries: list[list[Line]] = []
    for line, is_start in zip(lines, starts):
        if is_start or not entries:
            entries.append([])
        entries[-1].append(line)
    references = []
    for entry in entries:
        text = join_lines(entry)
        label = ""
        if marker is not None and (match := marker.match(text)):
            label, text = match.group(1), text[match.end():]
        if len(text) < 12:
            continue
        references.append(
            Reference(id=f"ref{len(references) + 1}", label=label, text=escape_text(text), **identifiers(text))
        )
    return references


# ----------------------------------------------------------------------------
# Entry point
# ----------------------------------------------------------------------------
def extract_pdf(path: str | Path, *, pages: tuple[int, int] | None = None, strip_citations: bool = False) -> Document:
    path = Path(path)
    try:
        pdf = pdfplumber.open(path)
    except Exception as exc:
        raise PdfError(f"{path.name}: cannot open PDF ({type(exc).__name__}: {exc})") from exc
    with pdf:
        try:
            total = len(pdf.pages)
        except Exception as exc:
            raise PdfError(f"{path.name}: cannot read PDF ({type(exc).__name__}: {exc})") from exc
        first, last = pages or (1, total)
        first, last = max(1, first), min(total, last)
        if first > last:
            raise PdfError(f"{path.name}: page range is empty (document has {total} pages)")
        layout: list[Page] = []
        for index in range(first - 1, last):
            page = pdf.pages[index]
            try:
                layout.append(read_page(page, index))
            except Exception as exc:
                raise PdfError(f"{path.name}: page {index + 1} could not be parsed ({type(exc).__name__}: {exc})") from exc
            finally:
                page.flush_cache()
        info = dict(pdf.metadata or {})

    if sum(len(raw) for page in layout for raw in page.raws) < 3:
        raise PdfError(f"{path.name}: no text layer found (scanned PDF?). OCR is not supported")

    assign_gutters(layout)
    for page in layout:
        detect_tables(page)
        drop_figure_text(page)
        build_lines(page)
    strip_furniture(layout)

    doc = Analyzer(layout, strip_citations).build()
    doc.source = "pdf"
    doc.meta["pages"] = total
    two_column = sum(1 for page in layout if page.gutter)
    doc.meta["layout"] = "two-column" if two_column >= 0.5 * len(layout) else "single-column"
    meta_title = squash(str(info.get("Title") or ""))
    if not doc.title and meta_title and not re.search(r"\.(tex|dvi|docx?|pdf)$|^untitled|^microsoft word", meta_title, re.I):
        doc.title = escape_text(meta_title)
    if not doc.title:
        doc.title = escape_text(path.stem)
    meta_authors = squash(str(info.get("Author") or ""))
    if meta_authors and "@" not in meta_authors and len(meta_authors) < 400:
        listed = [squash(a) for a in re.split(r";|,|\band\b|&", meta_authors) if squash(a)]
        if listed and (not doc.authors or len(listed) >= len(doc.authors)):
            doc.authors = listed
    doc.body.title = doc.title
    if layout and layout[0].stamp:
        doc.meta["arxiv_stamp"] = layout[0].stamp
    return doc


# ----------------------------------------------------------------------------
# Guarded entry point: a hostile PDF must not hang or exhaust the machine
# ----------------------------------------------------------------------------
PDF_TIMEOUT = 300.0  # seconds for one PDF; real papers take a few seconds
PDF_MEMORY_MB = 4096  # address-space cap for the parsing process (Linux only)


def _guarded_child(conn, path: str, pages, strip_citations: bool, memory_mb: int) -> None:
    try:
        if memory_mb and sys.platform == "linux":
            import resource

            limit = memory_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        doc = extract_pdf(path, pages=pages, strip_citations=strip_citations)
        conn.send(("ok", doc))
    except PdfError as exc:
        conn.send(("pdf-error", str(exc)))
    except MemoryError:
        conn.send(("pdf-error", f"{Path(path).name}: ran out of memory (limit {memory_mb} MB); the PDF may be malformed or hostile"))
    except BaseException as exc:  # noqa: BLE001 - report anything to the parent
        conn.send(("pdf-error", f"{Path(path).name}: could not be parsed ({type(exc).__name__}: {exc})"))
    finally:
        conn.close()


def extract_pdf_guarded(
    path: str | Path,
    *,
    pages: tuple[int, int] | None = None,
    strip_citations: bool = False,
    timeout: float | None = PDF_TIMEOUT,
    memory_mb: int = PDF_MEMORY_MB,
) -> Document:
    """extract_pdf in a child process with a wall-clock limit (and a memory cap on Linux).

    pdfminer has no limits of its own: a few hundred kilobytes of compressed drawing operators
    can keep it busy for hours. A thread cannot be stopped from outside; a process can.
    `timeout=None` runs in this process with no limits.
    """
    if timeout is None:
        return extract_pdf(path, pages=pages, strip_citations=strip_citations)
    import multiprocessing

    name = Path(path).name
    context = multiprocessing.get_context("fork" if sys.platform == "linux" else "spawn")
    parent, child = context.Pipe(duplex=False)
    process = context.Process(
        target=_guarded_child, args=(child, str(path), pages, strip_citations, memory_mb), daemon=True
    )
    process.start()
    child.close()
    try:
        if not parent.poll(timeout):
            raise PdfError(f"{name}: parsing took longer than {timeout:.0f} s, giving up (malformed or hostile PDF?)")
        try:
            kind, payload = parent.recv()
        except EOFError:
            process.join(5)
            raise PdfError(f"{name}: the PDF parser crashed (exit code {process.exitcode})") from None
    finally:
        parent.close()
        process.join(2)  # a child that answered is about to exit
        if process.is_alive():
            process.terminate()
            process.join(5)
            if process.is_alive():
                process.kill()
                process.join()
    if kind != "ok":
        raise PdfError(payload)
    return payload
