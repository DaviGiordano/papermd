import json

from click.testing import CliRunner

from papermd.cli import main


def run(*args):
    return CliRunner().invoke(main, [str(a) for a in args])


def test_markdown_to_stdout(fixtures):
    result = run(fixtures / "twocol.pdf")
    assert result.exit_code == 0
    assert result.stdout.startswith("# Sparse Routing for Tiny Transformers")
    assert "## 1 Introduction" in result.stdout
    assert "✓" in result.stderr and "tip: this PDF is arXiv:2403.01234v2" in result.stderr


def test_quiet_keeps_stderr_empty(fixtures):
    result = run(fixtures / "twocol.pdf", "-q")
    assert result.exit_code == 0 and result.stderr == ""


def test_output_file_and_format_from_extension(fixtures, tmp_path):
    target = tmp_path / "nested" / "paper.json"
    result = run(fixtures / "latexml_sample.html", "-o", target)
    assert result.exit_code == 0 and result.stdout == ""
    data = json.loads(target.read_text("utf-8"))
    assert data["title"] == "Sparse Routing for Tiny Transformers" and data["source"] == "html"
    assert [s["title"] for s in data["sections"]][:2] == ["Introduction", "Method"]


def test_many_sources_into_directory(fixtures, tmp_path):
    result = run(fixtures / "twocol.pdf", fixtures / "onecol.pdf", "-o", tmp_path / "out", "-f", "text")
    assert result.exit_code == 0
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["onecol.txt", "twocol.txt"]
    assert "**" not in (tmp_path / "out" / "twocol.txt").read_text("utf-8")


def test_section_filter_and_outline(fixtures):
    result = run(fixtures / "onecol.pdf", "--section", "experiments", "--no-refs", "-q")
    assert "## 3 Experiments" in result.stdout and "## 1 Introduction" not in result.stdout
    assert "## References" not in result.stdout
    outline = run(fixtures / "onecol.pdf", "--outline", "-q").stdout
    assert "    2.1 Agreement Score" in outline and "References  (4 entries)" in outline


def test_unmatched_section_warns(fixtures):
    result = run(fixtures / "onecol.pdf", "--section", "nonexistent")
    assert result.exit_code == 0 and "no section matched" in result.stderr


def test_failures_set_exit_code_but_keep_going(fixtures, tmp_path):
    result = run(tmp_path / "missing.pdf", fixtures / "onecol.pdf")
    assert result.exit_code == 1
    assert "✗" in result.stderr and "# Calibrated Uncertainty" in result.stdout


def test_bad_page_range_is_a_usage_error(fixtures):
    result = run(fixtures / "onecol.pdf", "--pages", "x-y")
    assert result.exit_code == 2
