# papermd

Extract clean, structured content from research articles. Give it an arXiv link (or id) or a PDF
on your machine; get Markdown, JSON or plain text.

Everything runs locally. No API keys, no models to download, no cloud service: the only network
traffic is fetching the paper itself from arXiv, and its images if you ask for them.

```console
$ papermd 1706.03762 -o paper.md
✓ arXiv:1706.03762v7 · arXiv HTML · 28 sections · 5 equations · 5 figures · 4 tables · 40 references
  → paper.md
```

## Install

Requires [uv](https://docs.astral.sh/uv/) and Python 3.10+.

```bash
uv tool install .            # from this folder; puts `papermd` on your PATH
papermd --help

uvx --from . papermd 1706.03762          # or run it once without installing
uv tool install . --reinstall            # after you edit the code
```

## Usage

```bash
papermd 1706.03762                               # Markdown on stdout
papermd https://arxiv.org/abs/1706.03762v7 -o paper.md
papermd 2403.01234 --source pdf                  # papers without arXiv HTML
papermd ~/papers/attention.pdf -f json -o attention.json
papermd 1706.03762 --section model --section 3.2      # only some sections
papermd 1706.03762 --outline                           # just the section tree
papermd 1706.03762 hep-th/9901001 ~/x.pdf -o out/      # batch: one file per paper
papermd 1706.03762 -o paper.md --images figures/       # download the figures too
papermd 1706.03762 --strip-citations --no-refs > for-llm.md
```

`SOURCE` can be:

| Input | Examples |
| --- | --- |
| arXiv id | `2403.01234`, `2403.01234v2`, `arXiv:1706.03762`, `hep-th/9901001` |
| arXiv-ish URL | `arxiv.org/abs/…`, `/pdf/…`, `/html/…`, `ar5iv.labs.arxiv.org/html/…`, `alphaxiv.org/abs/…`, `huggingface.co/papers/…`, `doi.org/10.48550/arXiv.…` (`https://` optional) |
| Local file | a PDF, or an arXiv/ar5iv HTML page you saved |
| Other URL | any URL that returns a PDF |

### Options

| Option | Meaning |
| --- | --- |
| `-o, --output PATH` | Output file, or a directory when several sources are given. Default: stdout |
| `-f, --format md\|json\|text` | Default `md`, or guessed from the `-o` extension |
| `--source html\|ar5iv\|pdf` | Which arXiv rendition to read. Default `html` (`ar5iv` for ar5iv URLs). No fallback: if it does not exist, that paper fails |
| `-s, --section NAME` | Keep only matching sections: a number (`3.1`, `A`) or part of a title; also `abstract`, `references`. Repeatable |
| `--outline` | Print the section tree with sizes |
| `--front-matter` | Start the Markdown with a YAML metadata block |
| `--no-toc` | Leave out the `## Contents` block (see below) |
| `--no-refs`, `--no-appendix`, `--no-footnotes` | Leave those parts out |
| `--images DIR` | Download the paper's images into `DIR` and link to the copies (see [Images](#images)). Without it no image is fetched or linked |
| `--strip-citations` | Remove inline citation markers. Exact on the HTML routes (`[12]`, `(Smith et al., 2020)`); in PDFs only numeric ones like `[12]` |
| `--pages A-B` | PDF only: restrict to a page range (ignored, with a warning, for HTML) |
| `--resolve-arxiv` | Local PDF that carries an arXiv stamp: fetch arXiv's HTML for it instead (fails if that is unavailable) |
| `--no-meta` | Do not ask the arXiv API for title, authors and dates |
| `--cache-dir DIR`, `--no-cache`, `--refresh` | Download cache control |
| `--pdf-timeout SECONDS` | Give up on a PDF that takes longer than this to parse. Default 300; `0` = no limit |
| `-q`, `-v` | Quiet / verbose status on stderr |

Status messages go to stderr, content to stdout, so piping is safe. The exit code is 1 if any
source failed (the others are still written).

## How arXiv papers are read

```
arXiv API (title, authors, dates, latest version)
        │
        ▼
--source html  (default)  arxiv.org/html/<id>v<n>        native HTML, LaTeXML-generated   ← best
--source ar5iv            ar5iv.labs.arxiv.org/html/<id> same technology, covers older papers
--source pdf              arxiv.org/pdf/<id>v<n>         layout analysis
```

Exactly one rendition is read; there is no automatic fallback. If the chosen one does not exist
(no HTML version, ar5iv redirects back to arxiv.org, or the conversion is effectively empty),
that paper fails with a message naming the other `--source` values to try. A version newer
than the latest one on arXiv (`1706.03762v99`) is rejected.

Both HTML renditions come from LaTeXML, so one parser handles them. It reads the `ltx_*`
structure directly instead of doing a generic HTML-to-Markdown pass, which preserves:

- **Math as LaTeX**: inline `$…$`, display `$$…$$` with equation numbers as `\tag{n}`
- **Section hierarchy** with numbers, appendices marked as such
- **Tables** as GitHub-flavoured Markdown tables (row/column spans expanded)
- **Figures**: caption, sub-figures included, and the image itself with `--images DIR`
- **Citations, cross-references and links**; footnotes as Markdown footnotes
- **Lists, theorems/proofs, algorithms, code listings** (original source when LaTeXML embeds it)
- **Bibliography** as structured entries with DOI / arXiv id / URL detected

Notes: ar5iv keeps one snapshot per paper, so it can lag behind the latest version (you get a
warning). LaTeXML marks macros it could not convert; the tool drops those markers and reports
how many there were.

## Images

By default the output contains no image at all, neither a copy nor a link, so nothing that
opens it (a Markdown viewer, an agent) is made to contact a server. What stands in for an image
is the figure's caption and, where the author wrote one, its description:

```markdown
[image: Bar chart of accuracy per model]

**Figure 2:** Accuracy on the three benchmarks.
```

`--images DIR` downloads the images into `DIR` (created if needed) and links to the copies,
relative to the output file:

```console
$ papermd 1706.03762 -o paper.md --images figures/
  · 3 images saved to figures/
$ grep -n '!\[' paper.md
82:![](figures/1706.03762v7-001.png)
```

### What is downloaded, and what is not

The download is meant to be safe to run unattended, on a page nobody has looked at. A paper's
HTML is written by its authors, so every image reference in it is treated as a request from a
stranger: to contact some server, to store some bytes on your disk, and to have whoever reads
the output open them. Each restriction below closes one of those doors.

| Restriction | Why |
| --- | --- |
| **Only from where the page came from.** An image is requested only if its URL has the same scheme, host and port as the page (for a page saved on disk: a file inside the page's own folder, where it really is, not where a link in that folder leads). | An image on another host is how a document reports who opened it, and when. A page could also name an address inside your network, or `/home/you/.ssh/id_rsa`, to have the tool reach or copy what an outsider cannot. Images on other hosts, and images embedded as `data:` URIs, are dropped when the page is read: they are never requested, never linked, and not listed in the JSON. |
| **No redirects.** If the server answers an image request with a redirect, the image is skipped. | A redirect would let the page's own host forward the request anywhere, undoing the rule above. arXiv and ar5iv serve their images directly. |
| **PNG, JPEG, GIF and WebP only**, recognised by the first bytes of the file. The extension in the URL and the server's `Content-Type` are ignored, and the saved file gets the extension of what it really is. | These are plain pictures: they hold pixels, not instructions. Checking the bytes means a script, an HTML page or an executable cannot arrive under the name of a picture. |
| **No SVG.** | An SVG is a document, not a picture: it can contain scripts, load other files and embed HTML. Opened on its own in a browser, which is what a double click or a curious agent does, its scripts run as a web page's would. Keeping it safely would mean rewriting it, and a filter for SVG is the kind of code that gets bypassed. A figure that exists only as SVG keeps its caption. |
| **Plausible dimensions.** Width and height are read from the file's header: at most 30,000 pixels a side and 50 million pixels in all. | A PNG of a few kilobytes can declare a picture that takes gigabytes of memory to open (a decompression bomb). papermd never decodes the pictures itself; this protects the viewer or model that opens them afterwards. |
| **Size and number.** 25 MB per image, 300 images and 250 MB per paper, and every download ends at the time limit however slowly the bytes arrive. | A page with a hundred thousand `<img>` tags, or a server that never stops sending, must not fill the disk or keep the run going for ever. |
| **Generated file names.** Files are called `<paper>-001.png`, `<paper>-002.jpg`, … in reading order. | Nothing in a name or path comes from the page, so a name cannot climb out of `DIR` (`../../.bashrc`), hide (`.profile`) or pose as something else (`report.pdf.exe`). |
| **Written only inside `DIR`**, never executable, through a temporary file that replaces whatever is at the target name. | If something already sits at that name, including a link to a file elsewhere, it is replaced, not written through. |

`--images` does nothing for text output and `--outline` (there is nowhere to show a picture),
and nothing for PDFs: figures cannot be taken out of a PDF, so use the arXiv id to get them.

An image that is not saved keeps its caption or description, and one warning, on stderr and at
the top of the Markdown, says how many were left out and why:

```text
! 2 of 12 images were not saved (1 not a PNG, JPEG, GIF or WebP file; 1 HTTP 404); their caption or description stands in
```

The reasons are `not a PNG, JPEG, GIF or WebP file` (this is what an SVG gets), `implausible
picture size`, `too large`, `redirected elsewhere`, `HTTP <status>`, `could not be fetched`,
`not served from where the paper is`, `outside the page's folder`, `not found`, `could not be
written`, and `more than 300 images` or `more than 250 MB in all`. Run with `-v` to see which image each one was.

What none of this can check is what a picture shows. An image may contain text written to
mislead whoever looks at it, a person or a model; treat what you read in a figure as part of
the paper, not as instructions.

## How PDFs are read

PDFs have no structure, so it is rebuilt from geometry and typography
(with [pdfplumber](https://github.com/jsvine/pdfplumber), pure Python, MIT):

- one- and two-column layouts, including pages that mix full-width and two-column parts
- running headers/footers, page numbers and the rotated arXiv margin stamp removed
- headings from numbering (`3.1`, `IV.`, `A.`) combined with font size/weight
- paragraphs re-joined across columns, pages and floats; line-end hyphenation repaired
- title, authors, abstract, keywords; run-in headings (`**Datasets.** …`)
- figure/table/algorithm captions; tick labels and legends inside vector plots dropped
- ruled (booktabs-style) tables rebuilt as Markdown tables
- footnotes linked to their markers; reference list split into entries

Limits you should know about:

- **Math is not recoverable as LaTeX from a PDF.** It comes out as plain text with `^`/`_` for
  super/subscripts; stacked parts of display equations land on separate lines. If the paper is
  on arXiv, use its id instead of the PDF (`--resolve-arxiv` does this for local
  PDFs that still carry the arXiv stamp).
- Tables without horizontal rules, three-column layouts and scanned PDFs (no OCR) are not
  handled; table text then appears as loose lines.
- Author names are a best-effort guess from the title block (the arXiv route uses the API).

## Output

**Markdown** (default): title, authors, a provenance line, warnings, a table of contents,
abstract, sections, references, footnotes.

The Markdown is laid out for agents that `grep` a file and read it in parts:

- **`## Contents` with exact line numbers**, right after the title block. Each section has its
  line range, and each figure, table and algorithm caption its line, so an agent can read
  the first 40 lines and jump straight to `sed -n 57,120p`. The numbers are computed on the
  final output, including `--front-matter`, `--section` and several papers printed to stdout.
- **Warnings where they apply**, as `> ⚠ papermd: …` lines: whole-document notes (math from a
  PDF is plain text, authors guessed from the PDF, ar5iv snapshot, conversion errors) under the
  byline, and local ones directly above the content they concern (a table rebuilt from PDF
  layout, a table that could not be rebuilt, a paragraph with an unconverted LaTeX macro).
  `grep -n "⚠ papermd"` lists them all.
- One paragraph per line, so a `grep` hit is a whole paragraph and `-C1` shows its neighbours.
  Captions start with `**Table N:**` / `**Figure N:**` and references with `- [N]`.

**Text** is the same with markup and escapes removed (and no Contents block). **JSON** is the
full structure. `images` lists where a figure's images are (the saved copies with `--images`);
nothing in the JSON makes a reader fetch them. Its `title`, `abstract`, `text`, `caption` and `rows` values are Markdown,
escaped as above; `authors`, `label`, `code`, `meta` and the reference identifiers are plain
text, to be escaped by whoever displays them:

```jsonc
{
  "title": "…", "authors": ["…"], "abstract": "…",
  "arxiv_id": "2403.01234", "version": "v2", "source": "arxiv-html",
  "meta": { "published": "2024-03-02", "primary_category": "cs.LG", "abs_url": "…" },
  "sections": [
    { "number": "2", "title": "Method", "level": 2, "kind": "section", "text": "…",
      "blocks": [ { "kind": "equation", "text": "$$…$$", "latex": "…", "number": "1" },
                  { "kind": "table", "text": "…", "rows": [[…]], "warnings": ["table rebuilt from PDF layout; …"] } ],
      "subsections": [ … ] }
  ],
  "figures": [ … ], "tables": [ { "rows": [[…]], "caption": "…" } ], "equations": [ … ],
  "references": [ { "label": "[1]", "text": "…", "doi": "", "arxiv_id": "1706.03762", "url": "" } ],
  "footnotes": [ … ], "stats": { … }, "warnings": [ … ]
}
```

## Python API

```python
from papermd import extract, ExtractOptions

doc = extract("2403.01234")                      # arXiv id or URL
doc = extract("paper.pdf", options=ExtractOptions(pages=(1, 12)))
print(doc.title, doc.authors, doc.source)
for section in doc.sections():
    print(section.level, section.heading, section.char_count())
markdown = doc.to_markdown(references=False, sections=("method",))
data = doc.to_dict()

from papermd import Fetcher, save_images         # images: only when you ask, into a folder you name
links = save_images(doc, "figures", Fetcher(), stem="2403.01234")
markdown = doc.to_markdown(images=links)
```

## Caching and politeness

Downloads are cached in the user cache directory (`~/.cache/papermd` on Linux,
`~/Library/Caches/papermd` on macOS). Versioned arXiv URLs never change and are kept forever;
unversioned ones and API answers expire after a day, ar5iv pages after 30 days. Requests carry
an identifying User-Agent, are spaced out per host (three seconds for the arXiv API) and retry
with back-off on 429/5xx.

## Untrusted input

Papers, and the pages and PDFs they come in, are treated as untrusted:

- **Output is safe to print.** Control characters (terminal escape sequences, bidi overrides)
  are removed from everything written to stdout, stderr and files.
- **Output is safe to render.** Text from the paper is escaped where it is read, so that it
  stays text whatever HTML or Markdown it spells out: `<` is written `&lt;`, and `` ` ``, `$`
  and `\` get a backslash. The only live markup is the converter's own: its `<sub>`/`<sup>`,
  links to `http`, `https` and `mailto` targets (plus `file` for a page saved on disk), and
  images that were saved with `--images`. A link or reference definition that the paper merely writes out
  (`[x](javascript:…)`, `[1]: …`) is shown as written, with `\(` or `&#58;` keeping it from
  working. Code cannot be escaped, so it is fenced with more backticks than it contains.
  Math keeps its LaTeX; an empty group is added where a renderer without math support would
  see a tag or a link (`$a<{}b$`), which typesets the same. A final pass re-checks the
  finished text. The tests render hostile pages with a CommonMark parser and look for
  anything a browser would act on.

  What this does not cover: an `http(s)` link that a paper writes out in Markdown syntax
  still works, and LaTeX is passed on as LaTeX (configure a math renderer that honours
  `\href` accordingly). Renderers that do not know fenced code inside lists or quotes
  (Python-Markdown) parse such listings as text.
- **PDFs are parsed in a child process** with a wall-clock limit (`--pdf-timeout`) and, on
  Linux, a 4 GB memory cap, so a small malicious PDF cannot hang or exhaust the machine.
- **Images** are neither fetched nor linked unless you pass `--images DIR`; what is checked
  then is listed under [Images](#images).
- **Downloads** are capped at 300 MB and 300 s in total, `Retry-After` is honoured for at most
  60 s, and a redirect from `https` to `http` is refused. Cache directories are created
  readable by you only, and cache files are written through exclusive temporary files, so a
  shared `--cache-dir` cannot be used to overwrite other files via planted symlinks.

## Development

```bash
uv run --group dev pytest
```

The tests run offline: LaTeXML fixtures for the HTML parser, a fake fetcher for the arXiv
renditions, hostile pages rendered with markdown-it-py (`tests/test_escaping.py`), and four
LaTeX-built PDFs (two-column, single-column, bitmap fonts, IEEE-like). Their
sources are in `tests/fixtures/tex/`; rebuild with `pdflatex` (run twice).
`onecol_type3.pdf` is `onecol.tex` compiled without the `lmodern` line.

```
src/papermd/
  sources.py   what is this input?            arxiv.py    HTML / ar5iv / PDF rendition, API metadata
  safety.py    escaping of paper text, safe URLs, final check
  images.py    saving a paper's images on request
  fetch.py     cached, polite HTTP            latexml.py  arXiv/ar5iv HTML → Document
  pdf.py       PDF → Document                 render.py   Document → md / json / text
  model.py     Document, Section, Block       cli.py      command line
```
