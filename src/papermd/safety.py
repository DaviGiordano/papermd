"""Make extracted text safe to print and to render.

Papers are untrusted input: a PDF or an HTML page can carry terminal escape sequences, literal
HTML, or links with script URLs. Two layers keep them out of the output.

1. At the source. The extractors know which characters come from the paper and which are their
   own markup, so that is where paper text is made inert: `escape_text` for prose, `safe_math`
   for LaTeX, `code_span` / `code_fence` for code (which cannot be escaped, only delimited).
   After this step an unescaped backtick, `$` or `<` in a Block is always the converter's own.

2. At the end. `sanitize_markdown` re-checks the finished text and repairs anything that still
   looks like raw HTML, a link to an unsafe target, a link reference definition or a `~~~`
   fence. It is idempotent and runs after every other edit of the text, so it also covers
   content that never went through an extractor (a Document built by hand, API metadata).

Edits of finished Markdown must go through `map_text`, which leaves code and math alone:
deleting characters inside a code span can change where the span ends.
"""
from __future__ import annotations

import posixpath
import re
from bisect import bisect_left
from collections import defaultdict
from typing import Callable
from urllib.parse import unquote, urlparse

# C0/C1 control characters (keeping tab and newline) and bidi overrides that reorder what a
# terminal or editor shows.
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
SAFE_SCHEMES = {"http", "https", "mailto"}


def strip_controls(text: str) -> str:
    return CONTROL_RE.sub("", text)


# -- URLs ----------------------------------------------------------------------
def safe_url(url: str, *, allow_file: bool = False) -> str:
    """`url` if its scheme is harmless (http, https, mailto; file for local pages), else ""."""
    url = strip_controls(url).strip()
    scheme = urlparse(url).scheme.lower()
    if scheme in SAFE_SCHEMES or (allow_file and scheme == "file"):
        return md_target(url)
    return ""


def md_target(url: str) -> str:
    """Percent-encode what would end a Markdown link target early, open raw HTML, start an
    escape, or read as the start of code or math (a backtick or `$` in a URL is not markup)."""
    for char, code in (
        (" ", "%20"), ("(", "%28"), (")", "%29"), ("<", "%3C"), (">", "%3E"), ("\\", "%5C"), ("`", "%60"), ("$", "%24"),
        ("\n", ""), ("\t", ""),
    ):  # fmt: skip
        url = url.replace(char, code)
    return url


def same_origin(url: str, page: str) -> bool:
    """Is `url` served from where `page` came from?

    For http(s): the same scheme and the same host and port, written the same way, with no
    user name in front (the part of a URL that parsers disagree on). For a page read from
    disk: a file below the page's own folder.
    """
    target, source = urlparse(url), urlparse(page)
    if target.scheme.lower() != source.scheme.lower():
        return False
    if target.scheme.lower() in ("http", "https"):
        return bool(target.netloc) and "@" not in target.netloc and target.netloc.lower() == source.netloc.lower()
    if target.scheme.lower() == "file" and target.netloc == source.netloc:
        folder = posixpath.dirname(posixpath.normpath(unquote(source.path)))
        return posixpath.normpath(unquote(target.path)).startswith(folder.rstrip("/") + "/")
    return False


# -- paper text ------------------------------------------------------------------
_ESCAPE_RE = re.compile(r"[\\`$]")
_ENTITY_RE = re.compile(r"&(?=#?[A-Za-z0-9]+;)")
_TILDES_RE = re.compile(r"~{3,}")
_UNESCAPE_RE = re.compile(r"\\([\\`$~\[\]()])|&(lt|amp|#58);")
_ENTITIES = {"lt": "<", "amp": "&", "#58": ":"}


def escape_text(text: str, *, brackets: bool = False) -> str:
    """Paper text as inert Markdown.

    `<` becomes `&lt;`, so nothing can start a tag or an autolink: the entity works in every
    Markdown dialect, while `\\<` is an escape only in CommonMark. A backslash goes in front of
    `\\` itself, a backtick (code, inside which nothing is escaped) and `$` (math), and of runs
    of `~` that could open a fence; `&` is written `&amp;` where it would read as an entity.
    Brackets stay readable ("[12]") unless `brackets` is set, which is for text placed inside
    the converter's own `[...]`.
    """
    text = _ENTITY_RE.sub("&amp;", text)
    text = _ESCAPE_RE.sub(r"\\\g<0>", text).replace("<", "&lt;")
    text = _TILDES_RE.sub(lambda match: "\\~" * len(match.group(0)), text)
    if brackets:
        text = text.replace("[", "\\[").replace("]", "\\]")
    return text


def unescape_text(text: str) -> str:
    """Undo `escape_text` and the escapes `sanitize_markdown` adds: for plain-text output."""
    return _UNESCAPE_RE.sub(lambda match: match.group(1) or _ENTITIES[match.group(2)], text)


def alt_text(text: str) -> str:
    """Text for an image's `![...]`: escaped, and with no bracket that could close it."""
    return escape_text(text).replace("[", "(").replace("]", ")")


_MATH_IN_TEXT_RE = re.compile(r"(?<![\\$])\$(?!\s)([^$\n]*[^$\s\\])\$(?!\$)")


def text_with_math(text: str) -> str:
    """Plain text that may hold TeX math between dollar signs (arXiv titles and abstracts)."""
    out: list[str] = []
    position = 0
    for match in _MATH_IN_TEXT_RE.finditer(text):
        out.append(escape_text(text[position : match.start()]))
        out.append(f"${safe_math(match.group(1))}$")
        position = match.end()
    out.append(escape_text(text[position:]))
    return "".join(out)


# An image as the converters write it: the description has no "]" (alt_text), the target no
# ")" or space (md_target). Group 1 is the description, group 2 the target, which may be empty.
IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]*)\)")


# -- code ------------------------------------------------------------------------
_BACKTICKS_RE = re.compile(r"`+")


def _longest_backticks(text: str) -> int:
    return max((len(run) for run in _BACKTICKS_RE.findall(text)), default=0)


def code_span(text: str) -> str:
    """`text` (raw, not escaped) as an inline code span that its content cannot close."""
    core = " ".join(text.split())
    if not core:
        return text
    delimiter = "`" * (_longest_backticks(core) + 1)
    pad = " " if core.startswith("`") or core.endswith("`") else ""
    lead = text[: len(text) - len(text.lstrip())]
    trail = text[len(text.rstrip()) :]
    return f"{lead}{delimiter}{pad}{core}{pad}{delimiter}{trail}"


def code_fence(text: str, language: str = "") -> str:
    """`text` (raw, not escaped) as a fenced code block that its content cannot close."""
    fence = "`" * max(3, _longest_backticks(text) + 1)
    info = re.sub(r"[^A-Za-z0-9_+.#-]", "", language)
    return f"{fence}{info}\n{text}\n{fence}"


# -- math ------------------------------------------------------------------------
_TEX_TOKEN_RE = re.compile(r"\\.|\$", re.S)


def safe_math(tex: str) -> str:
    """LaTeX that stays inert where math is not rendered, without changing what it typesets.

    A renderer without math support reads `$...$` as ordinary Markdown, so the source must not
    be able to form a tag, a link, a code span or a fence there. Backslash escapes would change
    the LaTeX; an empty group `{}` between the two characters does not.
    """
    tex = tex.replace("`", "‘")  # what a backtick typesets as; it would open a code span
    while tex.endswith("\\") and (len(tex) - len(tex.rstrip("\\"))) % 2:
        tex = tex[:-1]  # a lone trailing backslash would escape the closing delimiter
    opened = False

    def dollar(match: re.Match) -> str:  # "$" inside \text{...}: same meaning as \( ... \)
        nonlocal opened
        if match.group(0) != "$":
            return match.group(0)
        opened = not opened
        return "\\(" if opened else "\\)"

    tex = _TEX_TOKEN_RE.sub(dollar, tex)
    tex = re.sub(r"<(?=[A-Za-z/!?])", "<{}", tex)  # tag, comment or autolink
    tex = re.sub(r"\](?=\s*\(|:)", "]{}", tex)  # [text](target), and "[label]: target" on a line
    tex = re.sub(r"\[(?=\^)", "[{}", tex)  # never mistaken for a footnote mark
    return re.sub(r"~~(?=~)", "~~{}", tex)  # a line of ~~~ opens a fence


# -- where code and math are -------------------------------------------------------
# What may come before a block on its line: indentation, block-quote marks and list markers.
_PREFIX = r"(?:[ \t>]|[-+*][ \t]|\d{1,9}[.)][ \t])*"
_FENCE_OPEN_RE = re.compile(rf"({_PREFIX})(`{{3,}})[^`\n]*\n?")
_MARKER_RE = re.compile(r"[-+*]|\d+[.)]")
_BLANK_RE = re.compile(r"[ \t>]*\n?")
_SPECIAL_RE = re.compile(r"[\\`$]")
_LINE_RE = re.compile(r"[^\n]*\n|[^\n]+")


def segments(text: str) -> list[tuple[str, str]]:
    """Split Markdown into ("text" | "code" | "math", piece); the pieces join back to `text`.

    Follows CommonMark for code, erring towards "text" (text is checked, code is not): a fence
    runs from a line of backticks to a line of at least as many, or to the end of the list item
    or quote it is in; a code span runs from a backtick string to the next one of the same
    length on the same line, and backslash escapes do not count inside it. Math is what lies
    between unescaped `$` on one line, or `$$` in one paragraph.
    """
    out: list[tuple[str, str]] = []
    paragraph: list[str] = []
    lines = _LINE_RE.findall(text)
    index = 0
    while index < len(lines):
        line = lines[index]
        if opener := _FENCE_OPEN_RE.fullmatch(line):
            _inline("".join(paragraph), out)
            paragraph.clear()
            closer = re.compile(rf"[ \t>]*`{{{len(opener.group(2))},}}[ \t]*\n?")
            inside = _MARKER_RE.sub(lambda marker: " " * len(marker.group(0)), opener.group(1))
            end = index + 1
            while end < len(lines) and (lines[end].startswith(inside) or _BLANK_RE.fullmatch(lines[end])):
                end += 1
                if closer.fullmatch(lines[end - 1]):
                    break
            out.append(("code", "".join(lines[index:end])))
            index = end
            continue
        if _BLANK_RE.fullmatch(line):
            _inline("".join(paragraph), out)
            paragraph.clear()
            out.append(("text", line))
        else:
            paragraph.append(line)
        index += 1
    _inline("".join(paragraph), out)
    return out


def _inline(text: str, out: list[tuple[str, str]]) -> None:
    if not text:
        return
    by_length: dict[int, list[int]] = defaultdict(list)  # backtick strings: length -> starts
    for run in _BACKTICKS_RE.finditer(text):
        by_length[len(run.group(0))].append(run.start())
    start = position = 0
    while match := _SPECIAL_RE.search(text, position):
        at, char = match.start(), match.group(0)
        if char == "\\":
            position = at + 2
            continue
        end = at + 1
        while end < len(text) and text[end] == char:
            end += 1
        if char == "`":
            starts = by_length[end - at]
            nearest = bisect_left(starts, end)
            close = starts[nearest] + (end - at) if nearest < len(starts) else -1
            kind = "code"
        else:
            end = min(end, at + 2)
            close = _closing_dollars(text, end, end - at)
            kind = "math"
        if close > 0 and (char == "`" or end - at == 1) and "\n" in text[end:close]:
            close = -1  # only a display equation ($$) spans lines
        if close < 0:
            position = end
            continue
        if start < at:
            out.append(("text", text[start:at]))
        out.append((kind, text[at:close]))
        start = position = close
    if start < len(text):
        out.append(("text", text[start:]))


def _closing_dollars(text: str, position: int, count: int) -> int:
    """Index just after the next unescaped run of `count` dollar signs, or -1."""
    while match := _TEX_TOKEN_RE.search(text, position):
        if match.group(0) != "$":
            position = match.end()
        elif text.startswith("$" * count, match.start()):
            return match.start() + count
        else:
            position = match.end()
    return -1


def map_text(text: str, edit: Callable[[str], str]) -> str:
    """Apply `edit` to the parts of Markdown `text` that are neither code nor math.

    If an edit removes everything between two code spans, a space keeps them apart: touching
    backtick strings would merge into one of another length and no longer close the spans.
    """
    parts = segments(text)
    out: list[str] = []
    for index, (kind, piece) in enumerate(parts):
        if kind == "text":
            edited = edit(piece)
            if piece and not edited and out and out[-1].endswith("`"):
                if index + 1 < len(parts) and parts[index + 1][1].startswith("`"):
                    edited = " "
            piece = edited
        out.append(piece)
    return "".join(out)


# -- the final check -----------------------------------------------------------------
_OWN_TAGS = r"/?su[bp]>"  # the converter's own <sub>/<sup>
_TILDE_FENCE_RE = re.compile(rf"^({_PREFIX})~~~", re.M)


_TARGET_RE = re.compile(r"\]\((?:([^\s()<>\\]*)\))?")  # "](", with the target when it is a plain one


def _text_rules(allow_file: bool) -> tuple[list[tuple[re.Pattern, str]], re.Pattern]:
    schemes = r"https?://|mailto:" + (r"|file:" if allow_file else "")
    rules = [
        # "<" starts HTML unless it is the converter's own tag or a link to a safe target.
        (re.compile(rf"<(?!{_OWN_TAGS}|(?:{schemes})[^\s<>]*>)"), "&lt;"),
        # "]:" can make a line a link reference definition, which would turn "[12]" into a link.
        (re.compile(r"\]:"), "]&#58;"),
        (_TILDE_FENCE_RE, r"\1\\~~~"),
    ]
    return rules, re.compile(rf"(?:{schemes})[^\s()<>\\]*")


_RULES = {False: _text_rules(False), True: _text_rules(True)}


def sanitize_markdown(text: str, *, allow_file: bool = False, allow_targets: frozenset[str] = frozenset()) -> str:
    """Strip control characters and neutralise whatever could still act as HTML or a script link.

    Finished Markdown goes in; the same Markdown comes out if it was built from escaped text.
    `allow_file` keeps links to `file:` targets, for a page that was read from disk.
    `allow_targets` are further link targets to keep, spelled exactly as they appear: the
    paths of image files that were saved next to the output.
    """
    rules, safe_target = _RULES[bool(allow_file)]

    def link(match: re.Match) -> str:  # "](" starts a link target: only a known safe one may follow
        target = match.group(1)
        if target is not None and (safe_target.fullmatch(target) or target in allow_targets):
            return match.group(0)
        return "]\\(" + match.group(0)[2:]

    out: list[str] = []
    for kind, piece in segments(strip_controls(text)):
        if kind == "math":
            mark = "$$" if piece.startswith("$$") else "$"
            piece = mark + safe_math(piece[len(mark) : -len(mark)]) + mark
        elif kind == "text":
            piece = _TARGET_RE.sub(link, piece)
            for pattern, replacement in rules:
                piece = pattern.sub(replacement, piece)
        out.append(piece)
    return "".join(out)


MARKDOWN_KEYS = frozenset({"text", "abstract", "title", "caption", "caption_md", "rows"})


def sanitize_data(value, check: Callable[[str], str] = sanitize_markdown, *, markdown: bool = False):
    """Recursively clean a JSON-ready structure: controls everywhere, `check` (the Markdown
    rules) for the text fields named in MARKDOWN_KEYS and everything below them."""
    if isinstance(value, dict):
        return {key: sanitize_data(item, check, markdown=markdown or key in MARKDOWN_KEYS) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize_data(item, check, markdown=markdown) for item in value]
    if isinstance(value, str):
        return check(value) if markdown else strip_controls(value)
    return value
