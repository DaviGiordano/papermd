"""Hostile input must not turn into terminal escapes, live HTML or script links in the output."""
import json
import re

import pytest

from papermd.latexml import parse_latexml
from papermd.render import RenderOptions, outline, to_dict, to_markdown, to_text
from papermd.safety import safe_url, sanitize_markdown, strip_controls


@pytest.fixture
def hostile(fixtures):
    return parse_latexml((fixtures / "hostile.html").read_bytes(), "https://arxiv.org/html/2403.01234v2")


def test_no_control_characters_anywhere(hostile):
    outputs = [to_markdown(hostile), to_text(hostile), outline(hostile), json.dumps(to_dict(hostile), ensure_ascii=False)]
    outputs.append(to_markdown(hostile, RenderOptions(front_matter=True)))
    for out in outputs:
        assert "\x1b" not in out and "\x07" not in out


def test_raw_html_is_escaped_in_markdown(hostile):
    md = to_markdown(hostile)
    assert "<img" not in md and "<script>" not in md
    assert "&lt;script>alert(2)&lt;/script>" in md  # an entity: "\\<" is an escape only in CommonMark
    assert "$a<{}b$" in md  # math: the empty group keeps "<b" from reading as a tag, and typesets the same


def test_plain_text_shows_the_literal_text(hostile):
    assert "<script>alert(2)</script>" in to_text(hostile)


def test_script_links_are_inert_and_script_images_are_dropped(hostile):
    md = to_markdown(hostile)
    assert "](javascript:" not in md and "<javascript:" not in md
    assert "See this link and data." in md  # real links to script URLs keep only their text
    assert "Literal md link: [click me]\\(javascript:alert(3))." in md  # the paper's own text, as text
    assert "![Figure 1]" not in md and to_dict(hostile)["figures"][0]["images"] == []


def test_href_cannot_break_out_of_its_link(fixtures):
    html = (fixtures / "hostile.html").read_text(encoding="utf-8")
    html = re.sub(r'href="data:[^"]*"', 'href="https://ok.example/x)[pwn](javascript:alert(9)"', html)
    md = to_markdown(parse_latexml(html, "https://arxiv.org/html/2403.01234v2"))
    assert "](javascript:" not in md and "x%29[pwn]%28javascript" in md


@pytest.mark.parametrize("url", ["javascript:alert(1)", "JaVaScRiPt:alert(1)", " vbscript:x", "data:text/html,x", "file:///etc/passwd"])
def test_unsafe_urls(url):
    assert safe_url(url) == ""


def test_safe_urls():
    assert safe_url("https://arxiv.org/html/1/x (1).png") == "https://arxiv.org/html/1/x%20%281%29.png"
    assert safe_url("file:///tmp/x.png", allow_file=True) == "file:///tmp/x.png"


def test_sanitize_keeps_code_and_allowed_tags():
    md = "x<sup>2</sup> and `<b>code</b>` and <b>bold</b>"
    assert sanitize_markdown(md) == "x<sup>2</sup> and `<b>code</b>` and &lt;b>bold&lt;/b>"


def test_strip_controls_removes_bidi_overrides():
    assert strip_controls("abc‮dcba\x1b[31m\tok\n") == "abcdcba[31m\tok\n"
