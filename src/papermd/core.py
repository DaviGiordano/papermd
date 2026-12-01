"""The one entry point: `extract(source)` -> Document."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .arxiv import ExtractionError, extract_arxiv
from .fetch import Fetcher
from .latexml import NotLatexml, parse_latexml
from .model import Document
from .sources import ArxivRef, LocalFile, RemoteUrl, resolve


@dataclass
class ExtractOptions:
    strip_citations: bool = False  # drop inline citation markers such as [12] or (Smith et al., 2020)
    pages: tuple[int, int] | None = None  # PDF only: first and last page, 1-based, inclusive
    fetch_metadata: bool = True  # ask the arXiv API for title/authors/dates
    resolve_arxiv: bool = False  # local PDF carrying an arXiv stamp -> use arXiv's HTML instead
    pdf_timeout: float | None = 300.0  # seconds per PDF, parsed in a child process; None = no limit


def extract(
    source: str,
    *,
    prefer: str | None = None,
    options: ExtractOptions | None = None,
    fetcher: Fetcher | None = None,
    log: Callable[[str], None] = lambda _: None,
) -> Document:
    """Extract a research article.

    source: arXiv id or URL ("2401.12345", "https://arxiv.org/abs/..."), a path to a
            local PDF (or saved arXiv HTML), or a URL pointing at a PDF.
    prefer: for arXiv papers, which rendition to read: "html" (arXiv's own HTML), "ar5iv" or
            "pdf". There is no fallback; an unavailable rendition raises ExtractionError.
            Default: "ar5iv" for ar5iv URLs, otherwise "html".
    """
    options = options or ExtractOptions()
    target = resolve(source)

    if isinstance(target, ArxivRef):
        doc = extract_arxiv(
            target, fetcher=fetcher or Fetcher(), options=options, prefer=prefer or target.rendition or "html", log=log
        )
        return _note_ignored_pages(doc, options)

    if isinstance(target, LocalFile):
        if target.kind == "html":
            doc = _from_html(target.path.read_bytes(), target.path.as_uri(), options, source=str(target.path))
            return _note_ignored_pages(doc, options)
        return _note_ignored_pages(_from_local_pdf(target, options, fetcher, prefer or "html", log), options)

    assert isinstance(target, RemoteUrl)
    fetcher = fetcher or Fetcher()
    response = fetcher.get(target.url)
    if response.status != 200:
        raise ExtractionError(f"{target.url}: HTTP {response.status}")
    if response.is_pdf:
        from .pdf import extract_pdf_guarded

        doc = extract_pdf_guarded(
            response.path, pages=options.pages, strip_citations=options.strip_citations, timeout=options.pdf_timeout
        )
        doc.source, doc.source_url = "pdf", response.final_url
        return doc
    return _note_ignored_pages(_from_html(response.content, response.final_url, options, source=target.url), options)


def _note_ignored_pages(doc: Document, options: ExtractOptions) -> Document:
    if options.pages and doc.source not in ("pdf", "arxiv-pdf"):
        doc.warnings.append("--pages applies to PDFs only; it was ignored for this HTML source")
    return doc


def _from_html(content: bytes, base_url: str, options: ExtractOptions, source: str) -> Document:
    try:
        doc = parse_latexml(content, base_url, strip_citations=options.strip_citations)
    except NotLatexml as exc:
        raise ExtractionError(
            f"{source}: only arXiv/ar5iv (LaTeXML) HTML pages and PDFs are supported"
        ) from exc
    doc.source, doc.source_url = "html", base_url
    return doc


def _from_local_pdf(target: LocalFile, options: ExtractOptions, fetcher, prefer: str, log) -> Document:
    from .pdf import extract_pdf_guarded
    from .sources import parse_arxiv_id

    doc = extract_pdf_guarded(
        target.path, pages=options.pages, strip_citations=options.strip_citations, timeout=options.pdf_timeout
    )
    doc.source, doc.source_url = "pdf", str(target.path)
    stamp = doc.meta.get("arxiv_stamp")
    if not options.resolve_arxiv:
        return doc
    if not stamp or not (ref := parse_arxiv_id(stamp)):
        raise ExtractionError(f"{target.path}: --resolve-arxiv: no arXiv stamp found in this PDF")
    try:
        return extract_arxiv(ref, fetcher=fetcher or Fetcher(), options=options, prefer=prefer, log=log)
    except ExtractionError as exc:
        raise ExtractionError(f"{target.path}: --resolve-arxiv: {exc}; drop --resolve-arxiv to read the local PDF") from exc
