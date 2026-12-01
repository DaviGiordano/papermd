"""Command line interface: `papermd SOURCE... [options]`."""
from __future__ import annotations

import json
import sys
import traceback
from dataclasses import replace
from pathlib import Path

import click

from ._version import __version__
from .arxiv import ExtractionError
from .core import ExtractOptions, extract
from .fetch import FetchError, Fetcher
from .images import save_images
from .model import Document
from .render import SOURCE_NAMES, RenderOptions, outline, to_dict, to_markdown, to_text
from .sources import ArxivRef, SourceError, resolve
from .safety import strip_controls, unescape_text
from .textutil import slugify

EXTENSIONS = {"md": ".md", "json": ".json", "text": ".txt"}
BY_SUFFIX = {".md": "md", ".markdown": "md", ".json": "json", ".txt": "text", ".text": "text"}

EPILOG = """
\b
Examples:
  papermd 1706.03762                          Markdown on stdout
  papermd https://arxiv.org/abs/2403.01234v2 -o paper.md
  papermd ~/papers/attention.pdf -f json -o attention.json
  papermd 2403.01234 --section method --section 4.2
  papermd 2403.01234 -o paper.md --images figures/        download the figures too
  papermd 2403.01234 hep-th/9901001 ~/x.pdf -o out/       one file per paper
  papermd 2403.01234 --outline                            just the section tree

For arXiv papers the tool reads arXiv's own HTML (--source html, the default), or the
rendition you pick with --source ar5iv / --source pdf. There is no automatic fallback:
if the rendition does not exist the paper fails and the message names the alternatives.
Everything runs on your machine; the only network traffic is fetching the paper.
"""


def _parse_pages(value: str | None) -> tuple[int, int] | None:
    if not value:
        return None
    try:
        if "-" in value:
            first, last = value.split("-", 1)
            return (int(first) if first.strip() else 1, int(last) if last.strip() else 10**9)
        return (int(value), int(value))
    except ValueError:
        raise click.BadParameter("use N or A-B, for example 1-12", param_hint="--pages") from None


def _slug(source: str, doc: Document) -> str:
    if doc.arxiv_id:
        return slugify(f"{doc.arxiv_id}{doc.version}".replace("/", "_"))
    try:
        target = resolve(source)
    except SourceError:
        target = None
    if isinstance(target, ArxivRef):
        return slugify(target.full.replace("/", "_"))
    return slugify(Path(source.split("?")[0].rstrip("/")).stem or doc.title)


def _render(doc: Document, fmt: str, options: RenderOptions, want_outline: bool, first_line: int = 1) -> str:
    if want_outline:
        return outline(doc)
    if fmt == "json":
        return json.dumps(to_dict(doc, options), ensure_ascii=False, indent=2) + "\n"
    if fmt == "text":
        return to_text(doc, options)
    return to_markdown(doc, options, first_line=first_line)


def _shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-") + "…"


def _summary(doc: Document) -> str:
    stats = doc.stats()
    name = f"arXiv:{doc.arxiv_id}{doc.version}" if doc.arxiv_id else (_shorten(unescape_text(doc.title), 60) or "document")
    bits = [SOURCE_NAMES.get(doc.source, doc.source), f"{stats['sections']} sections"]
    for key, label in (("equations", "equations"), ("figures", "figures"), ("tables", "tables"), ("references", "references")):
        if stats[key]:
            bits.append(f"{stats[key]} {label}")
    return f"{name} · " + " · ".join(bits)


@click.command(context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100}, epilog=EPILOG)
@click.argument("sources", nargs=-1, required=True, metavar="SOURCE...")
@click.option("-o", "--output", type=click.Path(), help="Output file, or a directory when several sources are given. Default: stdout.")
@click.option("-f", "--format", "fmt", type=click.Choice(["md", "json", "text"]), help="Output format. Default: md, or guessed from the -o extension.")
@click.option("--source", "prefer", type=click.Choice(["html", "ar5iv", "pdf"]), default=None, help="Which arXiv rendition to read; no fallback. Default: html (ar5iv for ar5iv URLs).")
@click.option("-s", "--section", "sections", multiple=True, metavar="NAME", help="Only this section (number such as 3.1, or part of its title; also 'abstract', 'references'). Repeatable.")
@click.option("--outline", "want_outline", is_flag=True, help="Print the section tree instead of the content.")
@click.option("--front-matter", is_flag=True, help="Start the Markdown with a YAML metadata block.")
@click.option("--no-toc", is_flag=True, help="Leave out the '## Contents' block with line numbers (Markdown).")
@click.option("--no-references", "--no-refs", "no_references", is_flag=True, help="Leave out the reference list.")
@click.option("--no-appendix", is_flag=True, help="Leave out appendices.")
@click.option("--no-footnotes", is_flag=True, help="Leave out footnotes.")
@click.option("--images", "images_dir", type=click.Path(file_okay=False), metavar="DIR", help="Download the paper's images into DIR and link to the copies. Without this no image is fetched or linked: the caption or description stands in.")
@click.option("--strip-citations", is_flag=True, help="Remove inline citation markers like [12] or (Smith et al., 2020). In PDFs only numeric ones.")
@click.option("--pages", metavar="A-B", help="PDF only: restrict to a page range, e.g. 1-12.")
@click.option("--resolve-arxiv", is_flag=True, help="Local PDF with an arXiv stamp: fetch arXiv's HTML for it instead (better math and tables).")
@click.option("--no-meta", is_flag=True, help="Do not query the arXiv API for title/authors/dates.")
@click.option("--cache-dir", type=click.Path(file_okay=False), help="Where downloads are cached. Default: the user cache directory.")
@click.option("--no-cache", is_flag=True, help="Do not read or keep cached downloads.")
@click.option("--refresh", is_flag=True, help="Re-download even if cached.")
@click.option("--timeout", type=float, default=30.0, show_default=True, help="Network timeout in seconds.")
@click.option("--pdf-timeout", type=float, default=300.0, show_default=True, help="Give up on a PDF that takes longer than this to parse (0 = no limit).")
@click.option("-q", "--quiet", is_flag=True, help="No status messages on stderr.")
@click.option("-v", "--verbose", is_flag=True, help="Explain each step (and show tracebacks on errors).")
@click.version_option(__version__, "-V", "--version", prog_name="papermd")
def main(
    sources, output, fmt, prefer, sections, want_outline, front_matter, no_toc, no_references, no_appendix, no_footnotes,
    images_dir, strip_citations, pages, resolve_arxiv, no_meta, cache_dir, no_cache, refresh, timeout, pdf_timeout,
    quiet, verbose,
):  # fmt: skip
    """Extract clean, structured content from research articles.

    SOURCE is an arXiv id (2403.01234, hep-th/9901001), an arXiv/ar5iv URL, a path to a
    PDF on this machine, or a URL of a PDF.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    def say(message: str) -> None:
        if not quiet:  # titles and errors can carry text from the paper: no terminal escapes
            click.echo(strip_controls(message), err=True)

    out_path = Path(output).expanduser() if output else None
    to_directory = bool(out_path) and (len(sources) > 1 or out_path.is_dir() or str(output).endswith(("/", "\\")))
    if fmt is None:
        fmt = BY_SUFFIX.get(out_path.suffix.lower(), "md") if out_path and not to_directory else "md"

    extract_options = ExtractOptions(
        strip_citations=strip_citations, pages=_parse_pages(pages), fetch_metadata=not no_meta, resolve_arxiv=resolve_arxiv,
        pdf_timeout=pdf_timeout or None,
    )
    render_options = RenderOptions(
        front_matter=front_matter, references=not no_references, footnotes=not no_footnotes,
        appendix=not no_appendix, sections=tuple(sections), toc=not no_toc,
    )  # fmt: skip
    fetcher = Fetcher(cache_dir, use_cache=not no_cache, refresh=refresh, timeout=timeout)
    if images_dir and (fmt == "text" or want_outline):
        say("! --images has no effect on text output or --outline: no image is downloaded")
        images_dir = None
    # Links to saved images are relative to where the Markdown or JSON goes.
    link_base = (out_path if to_directory else out_path.parent) if out_path else Path.cwd()

    rendered: list[tuple[str, Document, str, RenderOptions]] = []
    failed = 0
    for source in sources:
        log = (lambda message: say(f"  · {message}")) if verbose else (lambda message: None)
        try:
            doc = extract(source, prefer=prefer, options=extract_options, fetcher=fetcher, log=log)
        except (SourceError, ExtractionError, FetchError) as exc:
            failed += 1
            say(f"✗ {exc}" if str(exc).startswith(source) or "arXiv:" in str(exc) else f"✗ {source}: {exc}")
            continue
        except Exception as exc:  # PdfError and anything unforeseen
            failed += 1
            say(f"✗ {source}: {exc}" if type(exc).__name__ == "PdfError" else f"✗ {source}: unexpected {type(exc).__name__}: {exc}")
            if verbose:
                say(traceback.format_exc())
            continue
        options = render_options
        if images_dir and doc.source in ("pdf", "arxiv-pdf"):
            say(f"  · {source}: --images needs the HTML rendition; figures cannot be taken out of a PDF")
        elif images_dir:
            links = save_images(doc, images_dir, fetcher, stem=_slug(source, doc), relative_to=link_base, log=log)
            options = replace(render_options, images=links)
            if links:
                say(f"  · {len(links)} image{'s' if len(links) != 1 else ''} saved to {images_dir}")
        say(f"✓ {_summary(doc)}")
        for warning in doc.warnings:
            say(f"  ! {warning}")
        if doc.source == "pdf" and doc.meta.get("arxiv_stamp") and not resolve_arxiv:
            say(f"  · tip: this PDF is arXiv:{doc.meta['arxiv_stamp']}; `papermd {doc.meta['arxiv_stamp']}` reads arXiv's HTML, which keeps math as LaTeX")
        if sections and not want_outline and not _has_match(doc, render_options):
            say(f"  ! no section matched {', '.join(sections)}; try --outline to list them")
        rendered.append((source, doc, _render(doc, fmt, options, want_outline), options))

    if out_path is None:
        if fmt == "json" and len(rendered) > 1 and not want_outline:
            click.echo("[\n" + ",\n".join(text.rstrip("\n") for _, _, text, _ in rendered) + "\n]")
        elif fmt == "md" and not want_outline:
            # Papers follow one another on stdout: each table of contents counts from where its
            # paper starts ("\n---\n\n" between papers adds three lines).
            pieces, line = [], 1
            for _, doc, _, options in rendered:
                text = _render(doc, fmt, options, want_outline, first_line=line)
                pieces.append(text)
                line += text.count("\n") + 3
            click.echo("\n---\n\n".join(pieces), nl=False)
        else:
            click.echo("\n\n".join(text for _, _, text, _ in rendered), nl=False)
    elif to_directory:
        out_path.mkdir(parents=True, exist_ok=True)
        used: set[str] = set()
        for source, doc, text, _ in rendered:
            stem = base = _slug(source, doc)
            counter = 2
            while stem in used:
                stem, counter = f"{base}-{counter}", counter + 1
            used.add(stem)
            target = out_path / f"{stem}{'.txt' if want_outline else EXTENSIONS[fmt]}"
            target.write_text(text, encoding="utf-8")
            say(f"  → {target}")
    elif rendered:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered[0][2], encoding="utf-8")
        say(f"  → {out_path}")
    if failed:
        sys.exit(1)


def _has_match(doc: Document, options: RenderOptions) -> bool:
    from .render import PSEUDO_ABSTRACT, PSEUDO_REFERENCES, select_sections

    names = {p.strip().lower() for p in options.sections}
    return bool(select_sections(doc, options)) or bool(names & (PSEUDO_ABSTRACT | PSEUDO_REFERENCES))


if __name__ == "__main__":
    main()
