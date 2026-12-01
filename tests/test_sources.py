import pytest

from papermd.sources import ArxivRef, LocalFile, RemoteUrl, SourceError, resolve


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2403.01234", ArxivRef("2403.01234")),
        ("2403.01234v3", ArxivRef("2403.01234", "v3")),
        ("arXiv:1706.03762", ArxivRef("1706.03762")),
        ("hep-th/9901001v2", ArxivRef("hep-th/9901001", "v2")),
        ("math.GT/0309136", ArxivRef("math.GT/0309136")),
        ("https://arxiv.org/abs/2403.01234v2", ArxivRef("2403.01234", "v2")),
        ("https://arxiv.org/pdf/2403.01234.pdf", ArxivRef("2403.01234")),
        ("https://arxiv.org/pdf/2403.01234v1", ArxivRef("2403.01234", "v1")),
        ("https://arxiv.org/html/2403.01234v2#S3", ArxivRef("2403.01234", "v2")),
        ("http://export.arxiv.org/abs/hep-th/9901001", ArxivRef("hep-th/9901001")),
        ("https://ar5iv.labs.arxiv.org/html/1706.03762", ArxivRef("1706.03762")),
        ("https://ar5iv.org/abs/1706.03762", ArxivRef("1706.03762")),
        ("https://www.alphaxiv.org/abs/2403.01234", ArxivRef("2403.01234")),
        ("https://huggingface.co/papers/2403.01234", ArxivRef("2403.01234")),
        ("https://doi.org/10.48550/arXiv.2403.01234", ArxivRef("2403.01234")),
    ],
)
def test_arxiv_forms(text, expected):
    assert resolve(text) == expected


def test_other_url_is_remote():
    assert resolve("https://example.org/papers/thing.pdf") == RemoteUrl("https://example.org/papers/thing.pdf")


def test_local_files(fixtures):
    pdf = resolve(str(fixtures / "twocol.pdf"))
    assert isinstance(pdf, LocalFile) and pdf.kind == "pdf"
    html = resolve(str(fixtures / "latexml_sample.html"))
    assert isinstance(html, LocalFile) and html.kind == "html"


def test_existing_file_wins_over_id(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "2403.01234").write_bytes(b"%PDF-1.5\n")
    assert isinstance(resolve("2403.01234"), LocalFile)


@pytest.mark.parametrize("text", ["", "not-a-paper", "missing.pdf", "ftp://example.org/x.pdf"])
def test_rejects(text):
    with pytest.raises(SourceError):
        resolve(text)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("arxiv.org/abs/1706.03762", ArxivRef("1706.03762")),
        ("arxiv.org/pdf/2403.01234v2", ArxivRef("2403.01234", "v2")),
        ("doi.org/10.48550/arXiv.1706.03762", ArxivRef("1706.03762")),
        ("huggingface.co/papers/2403.01234", ArxivRef("2403.01234")),
    ],
)
def test_known_hosts_without_scheme(text, expected):
    assert resolve(text) == expected


def test_ar5iv_url_carries_its_rendition():
    assert resolve("https://ar5iv.labs.arxiv.org/html/1706.03762").rendition == "ar5iv"
    assert resolve("https://arxiv.org/abs/1706.03762").rendition == ""
