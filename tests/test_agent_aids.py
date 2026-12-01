"""Table of contents with exact line numbers, and warnings placed where they apply."""
import json
import re

import pytest
from click.testing import CliRunner

from papermd.cli import main
from papermd.latexml import parse_latexml
from papermd.pdf import extract_pdf
from papermd.render import RenderOptions, to_dict, to_markdown, to_text

WARN = "> ⚠ papermd: "


def toc_problems(text):
    """Check every Contents block in `text`; return (entries checked, problems)."""
    lines = text.split("\n")
    problems, checked = [], 0
    for i, line in enumerate(lines):
        if line != "## Contents":
            continue
        j = lines.index("```text", i) + 1
        while lines[j] != "```":
            m = re.match(r"^(\d+)(?:-(\d+))?\s+(.*)$", lines[j])
            start, end, label = int(m.group(1)), int(m.group(2) or m.group(1)), m.group(3).strip()
            target = lines[start - 1]
            base = re.sub(r" \(\d+ entries;.*\)$", "", label).rstrip("…")
            if label == "Footnote definitions":
                ok = target.startswith("[^")
            elif target.startswith("#"):
                ok = target.lstrip("#").strip().startswith(base)
            else:
                ok = target.startswith("**" + base.split(":")[0] + ":**")
            if not (ok and end >= start and lines[end - 1].strip()):
                problems.append((start, end, label, target))
            checked += 1
            j += 1
    return checked, problems


@pytest.fixture
def sample(fixtures):
    return parse_latexml((fixtures / "latexml_sample.html").read_bytes(), "https://arxiv.org/html/2403.01234v2")


@pytest.mark.parametrize("name", ["twocol.pdf", "onecol.pdf", "ieee_like.pdf", "latexml_sample.html"])
def test_contents_line_numbers_are_exact(fixtures, name):
    path = fixtures / name
    doc = extract_pdf(path) if name.endswith(".pdf") else parse_latexml(path.read_bytes(), "https://arxiv.org/html/x")
    for options in (RenderOptions(), RenderOptions(front_matter=True), RenderOptions(sections=("1", "references"))):
        checked, problems = toc_problems(to_markdown(doc, options))
        assert checked and not problems, problems


def test_contents_lists_sections_floats_and_references(sample):
    md = to_markdown(sample)
    block = md.split("```text\n", 1)[1].split("\n```", 1)[0]
    assert "Abstract" in block and "1 Introduction" in block and "Figure 1:" in block and "Table 1:" in block
    assert re.search(r"References \(2 entries; each line starts with \"- \[N\]\"\)", block)
    assert md.index("## Contents") < md.index("## Abstract")
    assert md.count("## Contents") == 1


def test_contents_can_be_turned_off_and_stays_out_of_text_and_json(sample):
    assert "## Contents" not in to_markdown(sample, RenderOptions(toc=False))
    assert "\n\n\n" not in to_markdown(sample, RenderOptions(toc=False))
    assert "## Contents" not in to_text(sample) and "Contents" not in json.dumps(to_dict(sample))


def test_contents_offsets_when_papers_share_stdout(fixtures):
    result = CliRunner().invoke(main, [str(fixtures / "twocol.pdf"), str(fixtures / "latexml_sample.html"), "-q"])
    assert result.exit_code == 0 and result.stdout.count("## Contents") == 2
    checked, problems = toc_problems(result.stdout)
    assert checked > 20 and not problems, problems


def test_pdf_table_warning_sits_above_the_table(fixtures):
    md = to_markdown(extract_pdf(fixtures / "twocol.pdf"))
    lines = md.split("\n")
    at = lines.index(WARN + "table rebuilt from PDF layout; columns may be misaligned")
    assert lines[at + 1].startswith("**Table 1:**")


def test_pdf_document_warnings_under_the_byline(fixtures):
    md = to_markdown(extract_pdf(fixtures / "twocol.pdf"))
    head = md[: md.index("## Contents")]
    assert WARN + "extracted from a PDF: math is plain text, not LaTeX" in head
    assert WARN + "author names are a best guess" in head


def test_latexml_error_is_marked_on_its_paragraph(sample):
    md = to_markdown(sample)
    lines = md.split("\n")
    at = next(i for i, line in enumerate(lines) if "could not convert part of this paragraph" in line)
    assert "An undefined macro appears here." in lines[at + 1]
    assert "marked where they occur" in md[: md.index("## Contents")]


def test_warnings_are_data_in_json(fixtures):
    data = to_dict(extract_pdf(fixtures / "twocol.pdf"))
    assert any("columns may be misaligned" in w for t in data["tables"] for w in t.get("warnings", []))
