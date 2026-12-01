"""arXiv papers: one chosen rendition (native HTML, ar5iv or PDF), plus metadata from the arXiv API."""
from __future__ import annotations

from typing import Callable
from urllib.parse import urlparse

from lxml import etree

from .fetch import DAY, FetchError, Fetcher
from .latexml import NotLatexml, parse_latexml
from .model import Document
from .safety import text_with_math
from .sources import AR5IV_HOSTS, ID_RE, ArxivRef
from .textutil import squash

ABS_URL = "https://arxiv.org/abs/{}"
HTML_URL = "https://arxiv.org/html/{}"
AR5IV_URL = "https://ar5iv.labs.arxiv.org/html/{}"
PDF_URL = "https://arxiv.org/pdf/{}"
API_URL = "https://export.arxiv.org/api/query?id_list={}"
ATOM = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
RENDITIONS = ("html", "ar5iv", "pdf")
LABELS = {"html": "arXiv HTML", "ar5iv": "ar5iv", "pdf": "arXiv PDF"}

Log = Callable[[str], None]


class ExtractionError(RuntimeError):
    pass


class Unavailable(Exception):
    """The requested rendition does not exist or cannot be used for this paper."""


def fetch_metadata(fetcher: Fetcher, ref: ArxivRef) -> dict:
    """Title, authors, abstract, dates and categories from the arXiv API ({} if unknown)."""
    response = fetcher.get(API_URL.format(ref.full), max_age=DAY)
    if response.status != 200:
        raise FetchError(f"arXiv API answered HTTP {response.status}")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True)
    root = etree.fromstring(response.content, parser)
    entry = root.find("a:entry", ATOM) if root is not None else None
    if entry is None:
        return {}
    entry_id = entry.findtext("a:id", "", ATOM)
    match = ID_RE.search(entry_id.split("/abs/")[-1])
    if "api/errors" in entry_id or not match:
        return {}
    text = lambda path: squash(entry.findtext(path, "", ATOM) or "")  # noqa: E731
    primary = entry.find("x:primary_category", ATOM)
    return {
        "version": (match.group("v") or "").lower(),
        "title": text("a:title"),
        "authors": [squash(node.text or "") for node in entry.findall("a:author/a:name", ATOM) if node.text],
        "abstract": text("a:summary"),
        "published": text("a:published")[:10],
        "updated": text("a:updated")[:10],
        "doi": text("x:doi"),
        "journal_ref": text("x:journal_ref"),
        "comment": text("x:comment"),
        "primary_category": primary.get("term", "") if primary is not None else "",
        "categories": [node.get("term", "") for node in entry.findall("a:category", ATOM)],
    }


def quality_problem(doc: Document) -> str | None:
    """Reject HTML conversions that are effectively empty (LaTeXML gave up)."""
    characters = doc.body.char_count()
    titled = sum(1 for section in doc.sections() if section.title)
    if characters < 1500 and titled < 2:
        return f"conversion looks empty ({characters} characters of body text)"
    return None


def _try_html(ref: ArxivRef, version: str, fetcher: Fetcher, options) -> Document:
    full = ref.id + version
    response = fetcher.get(HTML_URL.format(full), max_age=None if version else DAY)
    if response.status != 200:
        raise Unavailable("no HTML version" if response.status == 404 else f"HTTP {response.status}")
    try:
        doc = parse_latexml(response.content, response.final_url, strip_citations=options.strip_citations)
    except NotLatexml as exc:
        raise Unavailable(str(exc)) from exc
    if problem := quality_problem(doc):
        raise Unavailable(problem)
    doc.source, doc.source_url, doc.version = "arxiv-html", response.final_url, version
    return doc


def _try_ar5iv(ref: ArxivRef, version: str, fetcher: Fetcher, options) -> Document:
    # ar5iv keeps one snapshot per paper and takes the id without a version.
    response = fetcher.get(AR5IV_URL.format(ref.id), max_age=30 * DAY)
    host = (urlparse(response.final_url).hostname or "").lower()
    if response.status != 200:
        raise Unavailable(f"HTTP {response.status}")
    if host not in AR5IV_HOSTS:
        raise Unavailable("no ar5iv conversion (redirected back to arxiv.org)")
    try:
        doc = parse_latexml(response.content, response.final_url, strip_citations=options.strip_citations)
    except NotLatexml as exc:
        raise Unavailable(str(exc)) from exc
    if problem := quality_problem(doc):
        raise Unavailable(problem)
    doc.source, doc.source_url = "ar5iv", response.final_url
    if version and version != "v1":
        doc.warnings.append(
            f"content comes from ar5iv, which keeps a single snapshot per paper; it may differ from {version}"
        )
    return doc


def _try_pdf(ref: ArxivRef, version: str, fetcher: Fetcher, options) -> Document:
    from .pdf import PdfError, extract_pdf_guarded

    full = ref.id + version
    response = fetcher.get(PDF_URL.format(full), max_age=None if version else DAY)
    if response.status != 200:
        raise Unavailable("not found on arXiv" if response.status == 404 else f"HTTP {response.status}")
    if not response.is_pdf:
        raise Unavailable("arXiv did not return a PDF")
    try:
        doc = extract_pdf_guarded(
            response.path, pages=options.pages, strip_citations=options.strip_citations,
            timeout=getattr(options, "pdf_timeout", 300.0),
        )
    except PdfError as exc:
        raise Unavailable(str(exc)) from exc
    doc.source, doc.source_url, doc.version = "arxiv-pdf", response.final_url, version
    return doc


_ATTEMPTS = {"html": _try_html, "ar5iv": _try_ar5iv, "pdf": _try_pdf}


def _version_number(version: str) -> int:
    return int(version[1:]) if version[1:].isdigit() else 0


def extract_arxiv(ref: ArxivRef, *, fetcher: Fetcher, options, prefer: str = "html", log: Log = lambda _: None) -> Document:
    """Read one rendition of an arXiv paper. There is no fallback: if the requested rendition
    is not available, ExtractionError says so and names the other renditions to try."""
    if prefer not in RENDITIONS:
        raise ValueError(f"unknown arXiv rendition: {prefer!r} (use one of {', '.join(RENDITIONS)})")
    meta: dict = {}
    if options.fetch_metadata:
        try:
            meta = fetch_metadata(fetcher, ref)
        except (FetchError, etree.LxmlError) as exc:
            log(f"metadata lookup skipped: {exc}")
    if ref.version and meta.get("version") and _version_number(ref.version) > _version_number(meta["version"]):
        raise ExtractionError(f"arXiv:{ref.full}: no such version (the latest is {meta['version']})")
    version = ref.version or meta.get("version", "")

    log(f"reading {LABELS[prefer]}")
    try:
        doc = _ATTEMPTS[prefer](ref, version, fetcher, options)
    except (Unavailable, FetchError) as exc:
        others = " or ".join(f"--source {name}" for name in RENDITIONS if name != prefer)
        raise ExtractionError(f"arXiv:{ref.full}: {LABELS[prefer]}: {exc} (try {others})") from exc

    doc.arxiv_id = ref.id
    doc.meta["abs_url"] = ABS_URL.format(ref.id + (doc.version or ""))
    doc.meta["pdf_url"] = PDF_URL.format(ref.id + (doc.version or ""))
    if meta:
        # The API gives plain text with TeX math; the Document holds Markdown.
        doc.title = text_with_math(meta["title"]) or doc.title
        doc.authors = meta["authors"] or doc.authors
        doc.abstract = doc.abstract or text_with_math(meta["abstract"])
        for key in ("published", "updated", "doi", "journal_ref", "comment", "primary_category", "categories"):
            if meta.get(key):
                doc.meta[key] = meta[key]
        doc.body.title = doc.title
    return doc
