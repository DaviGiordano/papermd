import re

import pytest

from papermd.pdf import PdfError, extract_pdf
from papermd.render import to_markdown


@pytest.fixture(scope="module")
def twocol(fixtures_dir):
    return extract_pdf(fixtures_dir / "twocol.pdf")


@pytest.fixture(scope="module")
def onecol(fixtures_dir):
    return extract_pdf(fixtures_dir / "onecol.pdf")


@pytest.fixture(scope="module")
def fixtures_dir():
    from pathlib import Path

    return Path(__file__).parent / "fixtures"


# -- two-column paper (Times, numbered references, pgfplots figure, booktabs table) ------------
def test_twocol_front_matter(twocol):
    assert twocol.title == "Sparse Routing for Tiny Transformers: A Study of Efficient Expert Selection"
    assert twocol.authors == ["Ada Lovelace", "Alan M. Turing", "Grace Hopper"]
    assert twocol.abstract.startswith("Mixture-of-experts layers promise large capacity")
    assert twocol.abstract.endswith("each component of the method.")
    assert twocol.meta["layout"] == "two-column" and twocol.meta["pages"] == 3
    assert twocol.meta["arxiv_stamp"] == "2403.01234v2"  # read from the rotated margin stamp


def test_twocol_headings(twocol):
    assert [(s.level, s.heading, s.kind) for s in twocol.sections() if s.kind != "footnotes"] == [
        (2, "1 Introduction", "section"),
        (2, "2 Related Work", "section"),
        (2, "3 Method", "section"),
        (3, "3.1 Problem Setup", "section"),
        (3, "3.2 Sparse Routing", "section"),
        (3, "3.3 Complexity", "section"),
        (2, "4 Experiments", "section"),
        (3, "4.1 Setup", "section"),
        (3, "4.2 Ablations", "section"),
        (2, "5 Conclusion", "section"),
        (2, "Acknowledgments", "section"),
        (2, "A Additional Results", "appendix"),
    ]


def test_twocol_reading_order_and_cleanup(twocol):
    md = to_markdown(twocol)
    order = ["## 1 Introduction", "Our contributions are as follows", "## 2 Related Work", "### 3.1 Problem Setup",
             "### 3.2 Sparse Routing", "### 3.3 Complexity", "### 4.1 Setup", "## 5 Conclusion", "## References"]  # fmt: skip
    positions = [md.index(marker) for marker in order]
    assert positions == sorted(positions)
    assert md.count("Sparse Routing for Tiny Transformers") == 1  # running header removed on all pages
    assert not re.search(r"^\d{1,2}$", md, flags=re.M)  # page numbers removed
    assert "Number of experts" not in md and "SQuAD\n" not in md  # axis label / legend of the plot dropped
    assert not re.search(r"[a-z]- [a-z]", md)  # line-end hyphenation repaired
    assert "arXiv:2403.01234v2 [cs.LG]" not in md


def test_twocol_blocks(twocol):
    md = to_markdown(twocol)
    assert "- We propose a routing rule whose cost is O(n log n) in the number of experts.\n- We prove" in md
    assert "**Mixture of experts.** Early work on expert mixtures" in md  # run-in heading
    assert "Let x ∈ R^d denote a token representation and let E_1, . . . , E_n be experts." in md
    assert "**Figure 1:** Accuracy as a function of the number of selected experts. Performance saturates quickly." in md
    assert (
        "**Table 1:** Main results on two benchmarks. Cost is relative to the dense baseline.\n\n"
        "| Model | GLUE | SQuAD | Cost |\n| --- | --- | --- | --- |\n| Dense baseline | 81.2 | 75.1 | 1.00 |\n"
        "| Random routing | 74.5 | 66.3 | 0.41 |\n| Sparse (ours) | 83.4 | 76.0 | 0.43 |"
    ) in md
    assert "quality and latency.[^1] In this paper" in md
    assert "[^1]: Code is available at the project page." in md


def test_twocol_references(twocol):
    assert [r.label for r in twocol.references] == ["1", "2", "3", "4", "5", "6"]
    assert twocol.references[0].text.startswith("A. Vaswani, N. Shazeer") and twocol.references[0].text.endswith("2017.")
    assert twocol.references[1].doi == "10.18653/v1/N19-1423"
    assert twocol.references[3].arxiv_id == "1701.06538"


def test_page_range(fixtures_dir):
    doc = extract_pdf(fixtures_dir / "twocol.pdf", pages=(2, 2))
    headings = [s.heading for s in doc.sections()]
    assert "1 Introduction" not in headings and "3.1 Problem Setup" in headings


def test_strip_citations(fixtures_dir):
    md = to_markdown(extract_pdf(fixtures_dir / "twocol.pdf", strip_citations=True))
    assert "sequence modelling. Their cost" in md


# -- single-column paper (Latin Modern, author-year references, algorithm, tcolorbox) ----------
def test_onecol_structure(onecol):
    assert onecol.title == "Calibrated Uncertainty for Retrieval-Augmented Generation"
    assert onecol.authors == ["Maria Skłodowska", "Niels Bohr"]
    assert onecol.abstract.startswith("Retrieval-augmented generators are often confidently wrong.")
    assert onecol.meta["layout"] == "single-column"
    assert [(s.level, s.heading, s.kind) for s in onecol.sections()] == [
        (2, "1 Introduction", "section"),
        (2, "2 Method", "section"),
        (3, "2.1 Agreement Score", "section"),
        (3, "2.2 Theoretical Motivation", "section"),
        (2, "3 Experiments", "section"),
        (2, "4 Conclusion", "section"),
        (2, "Broader Impact", "section"),
        (2, "A Proof of Proposition 1", "appendix"),
        (3, "A.1 Auxiliary Lemma", "appendix"),
    ]


def test_onecol_blocks(onecol):
    md = to_markdown(onecol)
    # a paragraph cut by a page break and a float is stitched back together
    assert "Morbi ac orci et nisl hendrerit mollis." in md
    assert "**Algorithm 1:** Post-hoc calibration with passage agreement\n\n```\n1: Retrieve m passages" in md
    assert "3: Compute the agreement score s(a)\n4: end for" in md
    assert "| Uncalibrated | 18.4 | 44.1 | 15.2 | 61.0 |" in md
    assert "the same holds for generators.[^1] This paper" in md
    assert "a straight-forward method" in md  # real hyphen kept
    assert "Agreement between independently retrieved passages is a strong and cheap predictor" in md  # boxed text kept


def test_onecol_author_year_references(onecol):
    assert len(onecol.references) == 4
    assert onecol.references[0].text.startswith("Chuan Guo, Geoff Pleiss, Yu Sun, and Kilian Q. Weinberger.")
    assert onecol.references[0].text.endswith("pages 1321–1330, 2017.")
    assert onecol.references[3].text.startswith("Patrick Lewis, Ethan Perez")


def test_bitmap_font_pdf(fixtures_dir):
    """Type 3 fonts: no font names, no Unicode map for ligatures. Structure must still come out."""
    doc = extract_pdf(fixtures_dir / "onecol_type3.pdf")
    assert "confidently wrong" in doc.abstract and "affirmative" in to_markdown(doc)
    assert [s.heading for s in doc.body.subsections][:4] == ["1 Introduction", "2 Method", "3 Experiments", "4 Conclusion"]
    assert len(doc.references) == 4


# -- IEEE-like paper (roman section numbers, small caps, full-width floats) -----------------------
def test_ieee_like(fixtures_dir):
    doc = extract_pdf(fixtures_dir / "ieee_like.pdf")
    assert doc.title == "Low-Latency Scheduling for Edge Inference Clusters"
    assert doc.authors == ["Katherine Johnson", "Dorothy Vaughan", "Mary Jackson"]
    assert doc.abstract.startswith("Edge clusters must serve inference requests")
    assert doc.abstract.endswith("at equal throughput.")
    assert doc.meta["keywords"] == "edge computing, scheduling, inference serving, batching"
    assert [(s.level, s.heading) for s in doc.sections() if s.kind == "section"] == [
        (2, "I Introduction"), (3, "A Contributions"), (2, "II System Model"), (3, "A Devices and Requests"),
        (3, "B Batching"), (2, "III Evaluation"), (2, "IV Conclusion"), (2, "Acknowledgment"),
    ]  # fmt: skip
    md = to_markdown(doc)
    assert "**Table I:** Testbed Devices\n\n| Device | Count | Memory (GB) |" in md
    assert "**Table II:** Latency And Throughput On The Testbed\n\n| Scheduler | p50 (ms) |" in md
    assert "| Ours | 17.5 | 33.2 | 71.4 | 414 | 1.2 |" in md  # full-width table across both columns
    assert "**Figure 1:** Tail latency under increasing load (left)" in md
    assert "Round robin\n" not in md and "Batch size\n" not in md  # legend and axis labels of the plots
    assert doc.stats()["tables"] == 2 and len(doc.references) == 3
    assert doc.references[2].text.startswith("D. Crankshaw et al., “Clipper")


# -- failure modes --------------------------------------------------------------------------------
def test_not_a_pdf(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4\nthis is not really a pdf")
    with pytest.raises(PdfError):
        extract_pdf(bad)


def test_empty_page_range(fixtures_dir):
    with pytest.raises(PdfError):
        extract_pdf(fixtures_dir / "twocol.pdf", pages=(9, 12))


def test_letter_spaced_diagram_labels_are_dropped():
    """Labels inside a vector diagram, extracted as letter fragments, must not survive as text."""
    from papermd.pdf import Page, Word, drop_figure_text

    def fragments(text, x, top, size, family, bold=False, gap=0.5):
        words = []
        for piece in text:
            width = 0.5 * size
            words.append(Word(piece, x, x + width, top, top + size, size, bold, False, family))
            x += width + gap
        return words

    body = [
        Word(w, 72 + 40 * i, 72 + 40 * i + 35, 500, 512, 12.0, False, False, "Times")
        for i, w in enumerate("plain prose words here and more of it".split())
    ]
    label_body_font = fragments("Derive", 200, 150, 12.0, "Times")  # one word in six fragments
    label_figure_font = fragments("Select", 200, 180, 12.0, "Arial", bold=True)  # bold, but the figure's font
    label_small = fragments("Gaussian", 300, 200, 7.0, "Times")
    heading = [Word("Results", 160, 105, 200, 117, 14.0, True, False, "Times")]  # just above the drawing
    page = Page(0, 612, 792, [heading, label_body_font, label_figure_font, label_small, body])
    page.graphics = [(150, 120, 450, 260)]
    drop_figure_text(page)
    remaining = ["".join(w.text for w in raw) for raw in page.raws]
    assert remaining == ["Results", "plainprosewordshereandmoreofit"]


@pytest.mark.parametrize(
    "caps, expected",
    [
        ("COMPARISON TO STATE OF THE ART", "Comparison to State of the Art"),
        ("FINE-TUNING AND HIGHER RESOLUTION", "Fine-tuning and Higher Resolution"),
        ("VISION TRANSFORMER (VIT)", "Vision Transformer (VIT)"),
        ("ROBERTA BASE/LARGE", "Roberta Base/Large"),
        ("SCALING UP TO GPT-3 175B", "Scaling Up to GPT-3 175B"),
    ],
)
def test_smart_title(caps, expected):
    from papermd.pdf import smart_title

    assert smart_title(caps) == expected


def _operator_bomb(path, megabytes):
    """A tiny PDF whose one page holds `megabytes` MB of (compressed) drawing operators."""
    import zlib

    packer = zlib.compressobj(9)
    stream = b"".join(packer.compress(b"0 0 m\n" * (1 << 20 // 6 * 6)) for _ in range(megabytes)) + packer.flush()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>",
        b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 5\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref
    path.write_bytes(out)
    return path


def test_guard_stops_a_pdf_that_never_finishes(tmp_path):
    import time

    from papermd.pdf import extract_pdf_guarded

    bomb = _operator_bomb(tmp_path / "bomb.pdf", 60)
    assert bomb.stat().st_size < 200_000
    started = time.monotonic()
    with pytest.raises(PdfError, match="longer than 2 s"):
        extract_pdf_guarded(bomb, timeout=2)
    assert time.monotonic() - started < 15


@pytest.mark.skipif(__import__("sys").platform != "linux", reason="memory cap uses RLIMIT_AS")
def test_guard_caps_memory(tmp_path):
    from papermd.pdf import extract_pdf_guarded

    bomb = _operator_bomb(tmp_path / "bomb.pdf", 400)
    with pytest.raises(PdfError):
        extract_pdf_guarded(bomb, timeout=60, memory_mb=300)


def test_guard_returns_the_same_document(fixtures_dir):
    from papermd.pdf import extract_pdf_guarded

    guarded = extract_pdf_guarded(fixtures_dir / "twocol.pdf")
    assert to_markdown(guarded) == to_markdown(extract_pdf(fixtures_dir / "twocol.pdf"))
