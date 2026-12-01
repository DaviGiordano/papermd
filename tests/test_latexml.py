import pytest

from papermd.latexml import NotLatexml, parse_latexml
from papermd.render import RenderOptions, to_dict, to_markdown, to_text

BASE = "https://arxiv.org/html/2403.01234v2"


@pytest.fixture(scope="module")
def doc():
    from pathlib import Path

    html = (Path(__file__).parent / "fixtures" / "latexml_sample.html").read_bytes()
    return parse_latexml(html, BASE)


@pytest.fixture(scope="module")
def md(doc):
    return to_markdown(doc)


def test_front_matter(doc):
    assert doc.title == "Sparse Routing for Tiny Transformers"  # the \thanks note is not part of the title
    assert doc.authors == ["Ada Lovelace", "Alan M. Turing"]
    assert doc.abstract == r"We study routing with $k$ experts and show it costs \$5 less."
    assert doc.meta["license"] == "CC BY 4.0"


def test_structure(doc):
    headings = [(s.level, s.heading) for s in doc.sections()]
    assert headings == [
        (2, "1 Introduction"),
        (2, "2 Method"),
        (3, r"2.1 Routing with $\alpha$-gates"),
        (2, "3 Experiments"),
        (2, "Acknowledgments"),
        (2, "Appendix A Extra Results"),
    ]
    assert [s.kind for s in doc.sections()][-1] == "appendix"
    assert doc.stats() | {"characters": 0} == {
        "sections": 6, "characters": 0, "equations": 3, "figures": 1, "tables": 1, "references": 2, "footnotes": 1,
    }  # fmt: skip


def test_math(md):
    assert "$O(n\\log n)$" in md
    # display equation: number kept as \tag, LaTeXML's "%\n" line wrap removed
    assert "$$\n\\mathcal{L}=\\sum_{i=1}^{n}\\ell(x_{i})+\\lambda\\|w\\|_{1}, \\tag{1}\n$$" in md
    # align rows with their own numbers, \displaystyle prefix dropped
    assert "$$\na =b+c, \\tag{2}\n$$" in md and "$$\nd =e. \\tag{3}\n$$" in md


def test_inline_markup(md):
    assert "Transformers [1, 2] are **large** and *slow*[^1]." in md
    assert "See Section 2 and the [project page](https://example.org/project)." in md  # internal ref unlinked
    assert "\\foo" not in md  # LaTeXML error marker dropped
    assert "[^1]: Code at <https://example.org/code>." in md
    assert "**Theorem 1.** *The router converges for all $|x|<1$.*" in md
    assert "*Proof.* Immediate from (1). ∎" in md


def test_lists_code_figures_tables(md, doc):
    assert "- A routing rule with cost" in md and "  1. Sparsity helps.\n  2. Depth hurts." in md
    assert "```python\ndef route(x):\n    return x * 2\n```" in md
    assert "![" not in md  # no image is linked unless it was saved: the caption stands in
    assert "**Figure 1:** Overview of the router. Tokens flow *left to right*." in md
    assert next(doc.blocks("figure")).text.startswith("![](https://arxiv.org/html/2403.01234v2/x1.png)\n\n**Figure 1:**")
    assert "| Model | GLUE | Cost $\\vert C\\vert$ |\n| --- | --- | --- |\n| Dense | 81.2 | 1.0 |" in md
    assert "| Sparse (ours) | **83.4** | 0.4 |" in md


def test_references(doc):
    first, second = doc.references
    assert first.label == "[1]" and first.arxiv_id == "1706.03762"
    assert first.text.endswith("In *NeurIPS*, 2017. arXiv:1706.03762.")
    assert second.doi == "10.18653/v1/N19-1423"


def test_page_chrome_is_gone(md):
    assert "Generated on" not in md and "License:" not in md and "ltx_" not in md


def test_strip_citations(doc):
    from pathlib import Path

    html = (Path(__file__).parent / "fixtures" / "latexml_sample.html").read_bytes()
    stripped = to_markdown(parse_latexml(html, BASE, strip_citations=True))
    assert "Transformers are **large**" in stripped and "following." in stripped


def test_render_options(doc):
    only = to_markdown(doc, RenderOptions(sections=("3",), images=False))
    assert "## 3 Experiments" in only and "## 1 Introduction" not in only and "## References" not in only
    by_title = to_markdown(doc, RenderOptions(sections=("routing",)))
    assert "### 2.1 Routing" in by_title and "## 2 Method" not in by_title
    plain = to_markdown(doc, RenderOptions(references=False, footnotes=False, images=False, appendix=False))
    assert "## References" not in plain and "[^1]" not in plain and "![" not in plain and "Appendix A" not in plain
    assert "**Figure 1:**" in plain  # the caption stands in for the image
    assert to_markdown(doc, RenderOptions(front_matter=True)).startswith('---\ntitle: "Sparse Routing')


def test_text_and_json(doc):
    text = to_text(doc)
    assert "**" not in text and "1 Introduction\n" in text and "$O(n\\log n)$" in text
    data = to_dict(doc)
    assert data["sections"][1]["subsections"][0]["number"] == "2.1"
    assert data["equations"][0] == {"latex": "\\mathcal{L}=\\sum_{i=1}^{n}\\ell(x_{i})+\\lambda\\|w\\|_{1},", "number": "1"}
    assert data["tables"][0]["rows"][1] == ["Dense", "81.2", "1.0"]
    assert data["figures"][0]["images"] == ["https://arxiv.org/html/2403.01234v2/x1.png"]


def test_rejects_other_html():
    with pytest.raises(NotLatexml):
        parse_latexml(b"<html><body><h1>No HTML for this paper</h1></body></html>", BASE)


@pytest.mark.parametrize(
    "src, expected",
    [
        # what arXiv actually serves: the path repeats the paper segment
        ("2403.01234v2/x1.png", "https://arxiv.org/html/2403.01234v2/x1.png"),
        ("2403.01234v2/Figures/a.png", "https://arxiv.org/html/2403.01234v2/Figures/a.png"),
        # bare file name, also below the paper's directory
        ("x1.png", "https://arxiv.org/html/2403.01234v2/x1.png"),
        ("/html/2403.01234v2/x1.png", "https://arxiv.org/html/2403.01234v2/x1.png"),
        # another host: not the paper's own image, so it is not kept
        ("https://cdn.example.org/a.png", None),
        ("//arxiv.org.evil.example/x1.png", None),
    ],
)
def test_arxiv_image_urls(fixtures, src, expected):
    html = (fixtures / "latexml_sample.html").read_text(encoding="utf-8").replace('src="x1.png"', f'src="{src}"')
    doc = parse_latexml(html, "https://arxiv.org/html/2403.01234v2")
    assert to_dict(doc)["figures"][0]["images"] == ([expected] if expected else [])
