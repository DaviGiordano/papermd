"""Images: left out by default, saved only on request, and then only what is safe to keep."""
import json
import os
import struct

import pytest
from click.testing import CliRunner

from papermd import images as images_module
from papermd.cli import main
from papermd.fetch import FetchError, Fetcher, Response
from papermd.images import image_urls, save_images, sniff
from papermd.latexml import parse_latexml
from papermd.render import RenderOptions, to_dict, to_markdown, to_text
from papermd.safety import same_origin

PAGE_URL = "https://arxiv.org/html/2403.01234v2"
FILLER = "Filler text so the section has some length. " * 40


def png(width: int = 640, height: int = 480) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0) + b"data"


JPEG = (
    b"\xff\xd8\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x00" * 9
    + b"\xff\xc0" + struct.pack(">HBHH", 11, 8, 300, 400) + b"\x00" * 8
)  # fmt: skip
GIF = b"GIF89a" + struct.pack("<HH", 10, 20) + b"\x00" * 8
WEBP = b"RIFF" + struct.pack("<I", 30) + b"WEBPVP8X" + struct.pack("<I", 10) + b"\x00" * 4 + b"\x1f\x00\x00\x0f\x00\x00"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(1)</script></svg>'


def page(body: str, head: str = "") -> str:
    return (
        f'<html><head><title>t</title>{head}</head><body><article class="ltx_document">'
        '<h1 class="ltx_title ltx_title_document">T</h1><section class="ltx_section" id="S1">'
        '<h2 class="ltx_title ltx_title_section"><span class="ltx_tag ltx_tag_section">1 </span>Intro</h2>'
        f'{body}<div class="ltx_para"><p class="ltx_p">{FILLER}</p></div></section></article></body></html>'
    )


def figure(src: str, alt: str = "Refer to caption", caption: str = "Overview.") -> str:
    tag = f'<figcaption class="ltx_caption"><span class="ltx_tag ltx_tag_figure">Figure 1: </span>{caption}</figcaption>'
    return f'<figure class="ltx_figure"><img class="ltx_graphics" src="{src}" alt="{alt}"/>{tag if caption else ""}</figure>'


def inline(src: str, alt: str = "") -> str:
    return f'<div class="ltx_para"><p class="ltx_p">Before <img src="{src}" alt="{alt}"/> after.</p></div>'


def parse(body: str, url: str = PAGE_URL, head: str = ""):
    doc = parse_latexml(page(body, head), url)
    doc.source, doc.source_url = "arxiv-html", url
    return doc


def intro(md: str) -> str:
    return md.split("## 1 Intro")[-1].split("Filler text")[0].strip()


class Fake:
    """A fetcher that serves `files` ({url: bytes | (status, bytes, final_url)}) and records what it was asked."""

    def __init__(self, files: dict, tmp_path) -> None:
        self.files, self.tmp_path, self.calls = files, tmp_path, []

    def get(self, url, **options):
        self.calls.append((url, options))
        answer = self.files.get(url, (404, b"", url))
        if isinstance(answer, Exception):
            raise answer
        status, body, final_url = answer if isinstance(answer, tuple) else (200, answer, url)
        path = self.tmp_path / f"body{len(self.calls)}"
        path.write_bytes(body)
        return Response(url, final_url, status, "image/png", path, False)


# -- default: nothing is linked --------------------------------------------------
def test_by_default_no_image_is_linked():
    doc = parse(figure("x1.png") + inline("x2.png", "A red square") + inline("x3.png", "[Uncaptioned image]"))
    md = to_markdown(doc)
    assert "![" not in md and "arxiv.org/html/2403.01234v2/x" not in md
    assert intro(md) == "**Figure 1:** Overview.\n\nBefore [image: A red square] after.\n\nBefore after."
    assert "![" not in to_text(doc) and "![" not in json.dumps(to_dict(doc)["sections"])
    assert to_dict(doc)["figures"][0]["images"] == [f"{PAGE_URL}/x1.png"]  # where they are stays available as data


def test_a_described_figure_gets_description_and_caption():
    doc = parse(figure("x1.png", alt="Bar chart of accuracy per model"))
    assert intro(to_markdown(doc)) == "[image: Bar chart of accuracy per model]\n\n**Figure 1:** Overview."
    assert intro(to_markdown(parse(figure("x1.png", caption="")))) == ""  # neither caption nor description: nothing


def test_an_image_the_paper_writes_out_in_markdown_is_not_one_either(tmp_path):
    text = "Read ![](https://tracker.example/pixel.png?id=reader) and ![chart](https://tracker.example/c.png) now."
    doc = parse(f'<div class="ltx_para"><p class="ltx_p">{text}</p></div>')
    assert intro(to_markdown(doc)) == "Read and [image: chart] now."
    fetcher = Fake({}, tmp_path)
    assert save_images(doc, tmp_path / "figs", fetcher) == {} and fetcher.calls == []  # another host: never requested
    assert "2 not served from where the paper is" in doc.warnings[0]


def test_old_spelling_of_the_option_and_misuse():
    doc = parse(figure("x1.png"))
    assert "![" not in to_markdown(doc, RenderOptions(images=False)) and "![" not in doc.to_markdown(images=False)
    with pytest.raises(ValueError, match="save_images"):
        RenderOptions(images=True)


# -- only the page's own host ------------------------------------------------------
@pytest.mark.parametrize(
    "url, same",
    [
        ("https://arxiv.org/html/2403.01234v2/x1.png", True),
        ("https://ARXIV.org/other/x.png", True),
        ("http://arxiv.org/html/2403.01234v2/x1.png", False),  # another scheme
        ("https://arxiv.org:8443/x.png", False),  # another port
        ("https://www.arxiv.org/x.png", False),
        ("https://arxiv.org.evil.example/x.png", False),
        ("https://arxiv.org@evil.example/x.png", False),
        ("https://evil.example@arxiv.org/x.png", False),  # no user names at all
        ("https://evil.example/arxiv.org/x.png", False),
        ("file:///etc/passwd", False),
        ("javascript:alert(1)", False),
        ("", False),
    ],
)
def test_same_origin(url, same):
    assert same_origin(url, PAGE_URL) is same


def test_same_origin_for_a_page_on_disk():
    page_url = "file:///home/me/papers/saved/paper.html"
    assert same_origin("file:///home/me/papers/saved/x1.png", page_url)
    assert same_origin("file:///home/me/papers/saved/paper_files/x1.png", page_url)
    assert not same_origin("file:///home/me/papers/saved/../../.ssh/id_rsa", page_url)
    assert not same_origin("file:///home/me/papers/saved.png", page_url)
    assert not same_origin("file://server/home/me/papers/saved/x1.png", page_url)
    assert not same_origin("https://arxiv.org/x.png", page_url)


@pytest.mark.parametrize(
    "src, head",
    [
        ("https://tracker.example/pixel.png?id=reader", ""),
        ("//tracker.example/pixel.png", ""),
        ("http://arxiv.org/html/2403.01234v2/x1.png", ""),
        ("data:image/png;base64,iVBORw0KGgo=", ""),
        ("x1.png", '<base href="https://tracker.example/">'),
        ("/home/victim/.ssh/id_rsa", '<base href="file:///">'),
        ("javascript:alert(1)", ""),
    ],
)
def test_images_from_elsewhere_are_never_referenced(src, head, tmp_path):
    doc = parse(figure(src, alt="A chart") + inline(src, "An icon"), head=head)
    assert image_urls(doc) == [] and to_dict(doc)["figures"][0]["images"] == []
    assert intro(to_markdown(doc)) == "[image: A chart]\n\n**Figure 1:** Overview.\n\nBefore [image: An icon] after."
    fetcher = Fake({}, tmp_path)
    assert save_images(doc, tmp_path / "figs", fetcher) == {} and fetcher.calls == []
    assert not (tmp_path / "figs").exists()


# -- what counts as an image --------------------------------------------------------
def test_sniff_accepts_four_raster_formats_and_reads_their_size():
    assert sniff(png(640, 480)) == ("png", 640, 480)
    assert sniff(JPEG) == ("jpg", 400, 300)
    assert sniff(GIF) == ("gif", 10, 20)
    assert sniff(WEBP) == ("webp", 32, 16)


@pytest.mark.parametrize(
    "data",
    [SVG, b"<html><script>alert(1)</script></html>", b"%PDF-1.4", b"#!/bin/sh\nrm -rf ~\n", b"MZ\x90\x00", b"", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff" + b"\xff" * 50000],
)  # fmt: skip
def test_sniff_rejects_everything_else(data):
    assert sniff(data) is None


# -- saving ---------------------------------------------------------------------------
def test_saved_images_are_linked_by_generated_names(tmp_path):
    doc = parse(figure("x1.png") + inline("Figures/../../evil name.png", "A red square") + inline("x1.png"))
    first, second = f"{PAGE_URL}/x1.png", "https://arxiv.org/html/evil%20name.png"
    fetcher = Fake({first: png(), second: JPEG}, tmp_path)
    out = tmp_path / "out"
    links = save_images(doc, out / "figs", fetcher, stem="2403.01234v2", relative_to=out)
    assert links == {first: "figs/2403.01234v2-001.png", second: "figs/2403.01234v2-002.jpg"}
    assert sorted(os.listdir(out / "figs")) == ["2403.01234v2-001.png", "2403.01234v2-002.jpg"]  # nothing named by the page
    assert (out / "figs" / "2403.01234v2-001.png").read_bytes() == png()
    assert os.stat(out / "figs" / "2403.01234v2-001.png").st_mode & 0o111 == 0
    for url, options in fetcher.calls:  # each image once, capped, and without leaving the host
        assert options["follow_redirects"] is False and options["max_bytes"] == images_module.MAX_IMAGE_BYTES
    assert [url for url, _ in fetcher.calls] == [first, second] and not doc.warnings
    md = to_markdown(doc, RenderOptions(images=links))
    assert intro(md) == (
        "![](figs/2403.01234v2-001.png)\n\n**Figure 1:** Overview.\n\n"
        "Before ![A red square](figs/2403.01234v2-002.jpg) after.\n\nBefore ![](figs/2403.01234v2-001.png) after."
    )
    data = to_dict(doc, RenderOptions(images=links))
    assert data["figures"][0]["images"] == ["figs/2403.01234v2-001.png"]
    assert data["figures"][0]["text"].startswith("![](figs/2403.01234v2-001.png)")


@pytest.mark.parametrize(
    "answer, reason",
    [
        (SVG, "not a PNG, JPEG, GIF or WebP file"),
        (b"<html>login</html>", "not a PNG, JPEG, GIF or WebP file"),
        (png(60000, 60000), "implausible picture size"),
        (png(0, 10), "implausible picture size"),
        ((404, b"", None), "HTTP 404"),
        ((302, b"", None), "redirected elsewhere"),
        ((200, png(), "https://evil.example/x1.png"), "redirected elsewhere"),
        ((200, png(), "http://arxiv.org/html/2403.01234v2/x1.png"), "redirected elsewhere"),
        (FetchError("https://arxiv.org/…: response larger than 25 MB, giving up"), "too large"),
        (FetchError("could not reach arxiv.org: DNS lookup failed"), "could not be fetched"),
    ],
)
def test_what_is_not_saved_and_why(answer, reason, tmp_path):
    url = f"{PAGE_URL}/x1.png"
    if isinstance(answer, tuple):
        answer = (answer[0], answer[1], answer[2] or url)
    doc = parse(figure("x1.png", alt="A chart"))
    links = save_images(doc, tmp_path / "figs", Fake({url: answer}, tmp_path))
    assert links == {} and os.listdir(tmp_path / "figs") == []
    assert doc.warnings == [f"1 of 1 images were not saved (1 {reason}); their caption or description stands in"]
    assert intro(to_markdown(doc, RenderOptions(images=links))) == "[image: A chart]\n\n**Figure 1:** Overview."


def test_limits_on_number_and_total_size(tmp_path, monkeypatch):
    doc = parse("".join(inline(f"x{n}.png") for n in range(5)))
    files = {f"{PAGE_URL}/x{n}.png": png() for n in range(5)}
    monkeypatch.setattr(images_module, "MAX_IMAGES", 3)
    fetcher = Fake(files, tmp_path)
    assert len(save_images(doc, tmp_path / "a", fetcher)) == 3 and len(fetcher.calls) == 3
    assert "2 more than 3 images" in doc.warnings[-1]
    monkeypatch.setattr(images_module, "MAX_TOTAL_BYTES", len(png()) + 1)
    fetcher = Fake(files, tmp_path)
    assert len(save_images(doc, tmp_path / "b", fetcher)) == 2 and len(fetcher.calls) == 2


def test_a_link_planted_at_the_target_is_replaced_not_followed(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    figs = tmp_path / "figs"
    figs.mkdir()
    (figs / "paper-001.png").symlink_to(victim)
    doc = parse(figure("x1.png"))
    links = save_images(doc, figs, Fake({f"{PAGE_URL}/x1.png": png()}, tmp_path), relative_to=tmp_path)
    assert links == {f"{PAGE_URL}/x1.png": "figs/paper-001.png"}
    assert victim.read_text() == "precious" and not (figs / "paper-001.png").is_symlink()
    assert sorted(os.listdir(figs)) == ["paper-001.png"]  # no temporary file left behind


def test_image_syntax_inside_code_is_not_an_image(tmp_path):
    listing = '<div class="ltx_listing"><div class="ltx_listingline">![x](https://arxiv.org/html/2403.01234v2/secret.png)</div></div>'
    doc = parse(listing + figure("x1.png"))
    assert image_urls(doc) == [f"{PAGE_URL}/x1.png"]
    assert "![x](https://arxiv.org/html/2403.01234v2/secret.png)" in to_markdown(doc)  # code is shown as it is


def test_link_to_a_folder_whose_name_looks_like_a_scheme(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    doc = parse(figure("x1.png"))
    links = save_images(doc, "javascript:alert(1)", Fake({f"{PAGE_URL}/x1.png": png()}, tmp_path))
    assert list(links.values()) == ["./javascript:alert%281%29/paper-001.png"]
    assert "![](./javascript:alert%281%29/paper-001.png)" in to_markdown(doc, RenderOptions(images=links))


def test_only_saved_links_survive_the_final_check():
    doc = parse(figure("x1.png"))
    forged = {f"{PAGE_URL}/x1.png": "javascript:alert(1)"}
    assert "]\\(javascript:alert(1))" in to_markdown(doc, RenderOptions(images=forged))  # allowed, yet a plain path only


# -- a page saved on disk ---------------------------------------------------------------
def test_local_page_copies_only_images_from_its_own_folder(tmp_path):
    saved = tmp_path / "saved"
    (saved / "paper_files").mkdir(parents=True)
    (saved / "paper_files" / "x1.png").write_bytes(png())
    (saved / "notes.txt").write_text("not an image")
    (tmp_path / "secret.png").write_bytes(png())
    (saved / "way_out.png").symlink_to(tmp_path / "secret.png")
    body = figure("paper_files/x1.png") + inline("notes.txt") + inline("way_out.png") + inline("../secret.png") + inline("/etc/hostname")
    html = saved / "paper.html"
    html.write_text(page(body), encoding="utf-8")
    doc = parse_latexml(html.read_bytes(), html.as_uri())
    doc.source, doc.source_url = "html", html.as_uri()
    assert len(image_urls(doc)) == 3  # the two that point outside the folder were dropped while reading the page
    links = save_images(doc, tmp_path / "figs", Fake({}, tmp_path), relative_to=tmp_path)
    assert list(links.values()) == ["figs/paper-001.png"]
    assert "1 not a PNG, JPEG, GIF or WebP file" in doc.warnings[0] and "1 outside the page's folder" in doc.warnings[0]


# -- command line ---------------------------------------------------------------------------
def run(*args):
    return CliRunner().invoke(main, [str(a) for a in args])


def test_cli_fetches_images_only_when_given_a_folder(tmp_path):
    saved = tmp_path / "saved"
    saved.mkdir()
    (saved / "x1.png").write_bytes(png())
    (saved / "paper.html").write_text(page(figure("x1.png")), encoding="utf-8")

    plain = run(saved / "paper.html", "-o", tmp_path / "out" / "paper.md")
    assert plain.exit_code == 0 and "![" not in (tmp_path / "out" / "paper.md").read_text("utf-8")
    assert os.listdir(tmp_path / "out") == ["paper.md"]
    assert run(saved / "paper.html", "--no-images").exit_code == 2  # gone: leaving images out is what happens anyway

    result = run(saved / "paper.html", "-o", tmp_path / "out" / "paper.md", "--images", tmp_path / "out" / "figs")
    assert result.exit_code == 0 and "1 image saved to" in result.stderr
    assert "![](figs/paper-001.png)\n\n**Figure 1:** Overview." in (tmp_path / "out" / "paper.md").read_text("utf-8")
    assert (tmp_path / "out" / "figs" / "paper-001.png").read_bytes() == png()

    as_json = run(saved / "paper.html", "-f", "json", "--images", tmp_path / "elsewhere")
    assert json.loads(as_json.stdout)["figures"][0]["images"][0].endswith("elsewhere/paper-001.png")

    as_text = run(saved / "paper.html", "-f", "text", "--images", tmp_path / "never")
    assert as_text.exit_code == 0 and "--images has no effect" in as_text.stderr and not (tmp_path / "never").exists()

    assert run(saved / "paper.html", "--images").exit_code != 0  # the folder is not optional


def test_cli_images_with_a_pdf(fixtures, tmp_path):
    result = run(fixtures / "onecol.pdf", "--images", tmp_path / "figs")
    assert result.exit_code == 0 and "figures cannot be taken out of a PDF" in result.stderr and not (tmp_path / "figs").exists()


# -- the fetcher's part ------------------------------------------------------------------------
class _Session:
    def __init__(self, body: bytes) -> None:
        self.body, self.options = body, None

    def get(self, url, **options):
        self.options = options
        session = self

        class Answer:
            status_code, headers = 200, {"Content-Type": "image/png"}

            def __init__(self):
                self.url = url

            def iter_content(self, chunk_size=1):
                yield from (session.body[i : i + 1000] for i in range(0, len(session.body), 1000))

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        return Answer()


def test_fetcher_can_refuse_redirects_and_cap_one_download(tmp_path):
    fetcher = Fetcher(tmp_path / "cache")
    fetcher._session = _Session(b"x" * 5000)
    with pytest.raises(FetchError, match="larger than"):
        fetcher.get("https://arxiv.org/html/1/x.png", max_bytes=3000, follow_redirects=False)
    assert fetcher._session.options["allow_redirects"] is False
    assert fetcher.get("https://arxiv.org/html/1/y.png", max_bytes=6000).content == b"x" * 5000
    assert fetcher._session.options["allow_redirects"] is True
