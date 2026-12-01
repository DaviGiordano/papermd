import pytest

from papermd import ExtractionError, ExtractOptions, extract

API = "https://export.arxiv.org/api/query?id_list=2403.01234"
HTML_V2 = "https://arxiv.org/html/2403.01234v2"
AR5IV = "https://ar5iv.labs.arxiv.org/html/2403.01234"
PDF_V2 = "https://arxiv.org/pdf/2403.01234v2"
META = {API: (200, "api_2403.01234.xml", None)}


def test_native_html_first(fake_fetcher):
    fetcher = fake_fetcher({**META, HTML_V2: (200, "latexml_sample.html", HTML_V2)})
    doc = extract("https://arxiv.org/abs/2403.01234", fetcher=fetcher)
    assert doc.source == "arxiv-html" and doc.arxiv_id == "2403.01234" and doc.version == "v2"
    # the API told us the latest version, so the immutable versioned URL was fetched
    assert fetcher.requested == [API, HTML_V2]
    # API metadata wins for title/authors; the HTML abstract (with LaTeX math) is kept
    assert doc.title == "Sparse Routing for Tiny Transformers: A Study of Efficient Expert Selection"
    assert doc.authors == ["Ada Lovelace", "Alan M. Turing", "Grace Hopper"]
    assert "$k$ experts" in doc.abstract
    assert doc.meta["published"] == "2024-03-02" and doc.meta["primary_category"] == "cs.LG"
    assert doc.meta["abs_url"] == "https://arxiv.org/abs/2403.01234v2"
    assert "tried" not in doc.meta


def test_no_fallback_when_html_is_missing(fake_fetcher):
    fetcher = fake_fetcher({**META, AR5IV: (200, "latexml_sample.html", AR5IV), PDF_V2: (200, "twocol.pdf", PDF_V2)})
    with pytest.raises(ExtractionError) as error:
        extract("2403.01234", fetcher=fetcher)
    assert fetcher.requested == [API, HTML_V2]  # neither ar5iv nor the PDF was touched
    message = str(error.value)
    assert "arXiv HTML: no HTML version" in message
    assert "--source ar5iv" in message and "--source pdf" in message


def test_ar5iv_on_request(fake_fetcher):
    fetcher = fake_fetcher({**META, AR5IV: (200, "latexml_sample.html", AR5IV)})
    doc = extract("2403.01234", prefer="ar5iv", fetcher=fetcher)
    assert doc.source == "ar5iv" and fetcher.requested == [API, AR5IV]
    assert any("single snapshot" in warning for warning in doc.warnings)
    figure = next(doc.blocks("figure"))  # images are looked for on the host that served the page
    assert figure.data["images"][0].startswith("https://ar5iv.labs.arxiv.org/html/")


def test_ar5iv_url_selects_ar5iv(fake_fetcher):
    fetcher = fake_fetcher({**META, AR5IV: (200, "latexml_sample.html", AR5IV)})
    doc = extract("https://ar5iv.labs.arxiv.org/html/2403.01234", fetcher=fetcher)
    assert doc.source == "ar5iv" and fetcher.requested == [API, AR5IV]


def test_ar5iv_redirect_is_an_error_not_a_fallback(fake_fetcher):
    routes = {**META, AR5IV: (200, "latexml_sample.html", "https://arxiv.org/abs/2403.01234"), PDF_V2: (200, "twocol.pdf", PDF_V2)}
    fetcher = fake_fetcher(routes)
    with pytest.raises(ExtractionError, match="redirected back"):
        extract("2403.01234", prefer="ar5iv", fetcher=fetcher)
    assert PDF_V2 not in fetcher.requested


def test_pdf_on_request(fake_fetcher):
    fetcher = fake_fetcher({**META, PDF_V2: (200, "twocol.pdf", PDF_V2)})
    doc = extract("2403.01234", prefer="pdf", fetcher=fetcher)
    assert doc.source == "arxiv-pdf" and doc.version == "v2" and fetcher.requested == [API, PDF_V2]
    assert [s.heading for s in doc.body.subsections][:3] == ["1 Introduction", "2 Related Work", "3 Method"]
    assert doc.authors == ["Ada Lovelace", "Alan M. Turing", "Grace Hopper"]


def test_empty_conversion_is_rejected(fake_fetcher):
    routes = {**META, AR5IV: (200, "ar5iv_empty.html", AR5IV)}
    with pytest.raises(ExtractionError, match="conversion looks empty"):
        extract("2403.01234", prefer="ar5iv", fetcher=fake_fetcher(routes))


def test_works_without_metadata(fake_fetcher):
    url = "https://arxiv.org/html/2403.01234"
    fetcher = fake_fetcher({url: (200, "latexml_sample.html", url)})
    doc = extract("2403.01234", fetcher=fetcher, options=ExtractOptions(fetch_metadata=False))
    assert fetcher.requested == [url]
    assert doc.source == "arxiv-html" and doc.version == ""
    assert doc.title == "Sparse Routing for Tiny Transformers" and doc.authors == ["Ada Lovelace", "Alan M. Turing"]


def test_explicit_version_and_forced_source(fake_fetcher):
    url = "https://arxiv.org/pdf/2403.01234v1"
    fetcher = fake_fetcher({url: (200, "twocol.pdf", url)})
    doc = extract("2403.01234v1", prefer="pdf", fetcher=fetcher, options=ExtractOptions(fetch_metadata=False))
    assert fetcher.requested == [url] and doc.source == "arxiv-pdf" and doc.version == "v1"


def test_version_beyond_latest_is_rejected(fake_fetcher):
    api = API.replace("2403.01234", "2403.01234v9")
    fetcher = fake_fetcher({api: META[API]})
    with pytest.raises(ExtractionError, match=r"no such version \(the latest is v2\)"):
        extract("2403.01234v9", fetcher=fetcher)
    assert fetcher.requested == [api]


def test_pages_warning_on_html(fake_fetcher):
    fetcher = fake_fetcher({**META, HTML_V2: (200, "latexml_sample.html", HTML_V2)})
    doc = extract("2403.01234", fetcher=fetcher, options=ExtractOptions(pages=(1, 2)))
    assert any("--pages applies to PDFs only" in warning for warning in doc.warnings)


def test_local_pdf_can_resolve_its_arxiv_stamp(fake_fetcher, fixtures):
    api_v2 = API.replace("2403.01234", "2403.01234v2")
    fetcher = fake_fetcher({api_v2: META[API], HTML_V2: (200, "latexml_sample.html", HTML_V2)})
    local = extract(str(fixtures / "twocol.pdf"), fetcher=fetcher)
    assert local.source == "pdf" and local.meta["arxiv_stamp"] == "2403.01234v2" and fetcher.requested == []
    online = extract(str(fixtures / "twocol.pdf"), fetcher=fetcher, options=ExtractOptions(resolve_arxiv=True))
    assert online.source == "arxiv-html" and "\\tag{1}" in online.to_markdown()


def test_resolve_arxiv_does_not_fall_back_to_the_local_pdf(fake_fetcher, fixtures):
    api_v2 = API.replace("2403.01234", "2403.01234v2")
    fetcher = fake_fetcher({api_v2: META[API]})
    with pytest.raises(ExtractionError, match="drop --resolve-arxiv"):
        extract(str(fixtures / "twocol.pdf"), fetcher=fetcher, options=ExtractOptions(resolve_arxiv=True))
