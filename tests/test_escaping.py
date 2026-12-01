"""Text from a paper must stay text, whatever Markdown or HTML it spells out.

Where markdown-it-py is installed (it is in the dev group) the output is also rendered with it
and the resulting HTML is searched for anything live: that is the claim the README makes.
"""
import base64
import html
import json
import re

import pytest
from bs4 import BeautifulSoup

from papermd.latexml import parse_latexml
from papermd.pdf import extract_pdf
from papermd.render import RenderOptions, to_dict, to_markdown, to_text
from papermd.safety import (
    code_fence, code_span, escape_text, map_text, md_target, safe_math, sanitize_markdown, segments, text_with_math,
    unescape_text,
)  # fmt: skip

URL = "https://arxiv.org/html/2403.01234v2"
IMG = "<img src=x onerror=alert(1)>"
JS = "javascript:alert(1)"
FILLER = "Filler text so the section has some length. " * 40
PICTURE = '<img class="ltx_graphics" src="x1.png" alt="pic"/>'


def page(body: str, title: str = "T") -> str:
    return (
        f'<html><head><title>t</title></head><body><article class="ltx_document">'
        f'<h1 class="ltx_title ltx_title_document">{title}</h1><section class="ltx_section" id="S1">'
        f'<h2 class="ltx_title ltx_title_section"><span class="ltx_tag ltx_tag_section">1 </span>Intro</h2>'
        f'{body}<div class="ltx_para"><p class="ltx_p">{FILLER}</p></div></section></article></body></html>'
    )


def para(*parts: str) -> str:
    return '<div class="ltx_para"><p class="ltx_p">' + "".join(parts) + "</p></div>"


def t(text: str) -> str:
    return html.escape(text)


def math(tex: str, display: bool = False) -> str:
    return f'<math alttext="{t(tex)}" display="{"block" if display else "inline"}"></math>'


def code(text: str) -> str:
    return f'<code class="ltx_verbatim ltx_font_typewriter">{t(text)}</code>'


def listing(text: str, language: str = "python") -> str:
    lines = "".join(f'<div class="ltx_listingline">{t(line)}</div>' for line in text.split("\n"))
    return f'<div class="ltx_listing ltx_lst_language_{language}">{lines}</div>'


def note(text: str) -> str:
    return (
        '<span class="ltx_note ltx_role_footnote"><sup class="ltx_note_mark">1</sup><span class="ltx_note_outer">'
        f'<span class="ltx_note_content"><sup class="ltx_note_mark">1</sup>{text}</span></span></span>'
    )


def cite(text: str) -> str:
    return f'<cite class="ltx_cite">{text}</cite>'


def body_of(md: str) -> str:
    return md.split("## 1 Intro")[-1].split("Filler text")[0].strip()


HARMLESS = set("p h1 h2 h3 h4 h5 h6 a img code pre em strong ul ol li blockquote table thead tbody tr th td sub sup hr br".split())


def live(rendered: str) -> list[str]:
    """What a browser would act on in `rendered` HTML beyond plain formatting."""
    found = []
    for element in BeautifulSoup(rendered, "html.parser").find_all(True):
        if element.name not in HARMLESS:
            found.append(f"<{element.name}>")
        for name, value in element.attrs.items():
            value = " ".join(value) if isinstance(value, list) else str(value)
            scheme = re.match(r"\s*([A-Za-z][A-Za-z0-9+.\-]*)\s*:", html.unescape(value))
            if name.startswith("on") or name == "style":
                found.append(f"{name}= on <{element.name}>")
            elif name in ("href", "src") and scheme and scheme.group(1).lower() not in ("http", "https", "mailto"):
                found.append(f"{name}={value[:40]}")
    return found


def render(md: str) -> str:
    """HTML from a CommonMark renderer that passes raw HTML and every link scheme through."""
    markdown_it = pytest.importorskip("markdown_it")
    renderer = markdown_it.MarkdownIt("commonmark").enable("table")
    renderer.validateLink = lambda url: True
    return renderer.render(md)


def test_the_check_sees_live_markup():
    assert live(render(IMG)) and live(render(f"[a]({JS})")) and live(render(f"<{JS}>"))
    assert not live(render("a **b** `c` [d](https://e.example) x<sup>2</sup>\n\n```\n<script>\n```"))


# Each entry is the body of a hostile page. The first block is the list from the security review.
HOSTILE = {
    "backslash before a tag": para(t("\\" + IMG), t("\\\\" + IMG)),
    "'<' in a quoted attribute": para(t('<img src=x alt="<" onerror=alert(1)>')),
    "backticks in three paragraphs": para(t("foo ``` bar")) + para(t(IMG)) + para(t("baz ``` qux")),
    "encoded and nested link targets": para(
        t(f"[a](javascript&colon;alert(1)) [b](javascript\\:alert(1)) [c](javascript:alert((1))) [d\\]e]({JS}) [f](<{JS}>) ![g]({JS})")
    ),
    "reference definition": para(t(f"[1]: {JS}")) + para(t("As shown in [1] and [x][1].")),
    "dollar signs around a link": para(t(f"$ [click]({JS}) $")),
    "listing language with a backtick": listing(IMG, "a`b"),
    # ... and what turned up while fixing those.
    "tag split over two elements": para("&lt;", "<span>img src=x onerror=alert(1)&gt;</span>"),
    "link split over two elements": para(t("[x]"), f"<span>({JS})</span>"),
    "autolinks": para(t(f"<{JS}> \\<{JS}> <data:text/html,x>")),
    "html block, comment, declaration": para(t("<div onmouseover=alert(1)")) + para(t("x> <!-- --> <!DOCTYPE x> <?x?>")),
    "definition with code in its label": para(t("[a "), code("b"), t(f" c]: {JS}")) + para(t("see [a `b` c]")),
    "fence opened by the text": para(t("```")) + para(t(IMG)) + para(t("```")),
    "tilde fence around a listing": para(t("~~~")) + listing("~~~\n" + IMG),
    "tilde fence split over elements": para("~~", "<span>~</span>") + listing("~~~\n" + IMG),
    "code with backticks": para(code("a`b``c " + IMG + " `"), t(" and "), code("`" + IMG + "`")),
    "touching code spans": para(code(IMG), code("a`b")) + para("<span>x" + code(IMG) + "</span>", code("c`d")),
    "code spans around a footnote, an image, a citation": para(
        code(IMG), note("n"), code("a`b"), " x ", code(IMG), PICTURE, code("c`d"), " y ", code(IMG), cite("[1]"), code("e`f")
    ),
    "footnote and image marks inside code": listing("``[^1]`\n" + IMG)
    + listing("``![a](b)`\n" + IMG)
    + para(code("a`[^1]`" + IMG), " w", note("n")),
    "listing that holds fences": listing("```\n" + IMG + "\n````\n~~~~\n" + IMG),
    "listing after a list label": f'<ul><li><span class="ltx_tag">{t(IMG)}</span>{listing(IMG)}</li></ul>'
    + f"<dl><dt>{t(IMG)}</dt><dd>{listing(IMG)}</dd></dl>",
    "image before a listing in the next item": f"<ul><li>{para('a', PICTURE)}</li><li>{listing(IMG)}</li></ul>"
    + para(t(f"[x]({JS})")),
    "base64 listing": '<div class="ltx_listing"><a href="data:text/plain;base64,'
    + base64.b64encode(f"```\n{IMG}\n~~~".encode()).decode()
    + '">x</a></div>',
    "footnote that is a bare target": para("a", note(t(JS)), " b", note(t(f'{JS} "title"')), " c", note("&amp;#106;avascript:alert(1)")),
    "footnote mark before a target": para("word", note("fine"), t(f"({JS})")),
    "math: tags and links": para(math(IMG), math(f"<{JS}>"), math(f"[x]({JS})"), math("a</b><script>alert(1)</script>")),
    "math: tag closed by the text after it": para(math('a<img src=x title="'), t('" onerror=alert(1)>')),
    "math: display equation as html block": para(math("<div onmouseover=alert(1)", True)) + para(t(">")),
    "math: backtick before code": para(math("a`b"), " ", code(IMG), " x"),
    "math: fences": para(math("```", True)) + listing(IMG, "") + para(math("~~~", True)) + listing("~~~\n" + IMG),
    "math: trailing backslash and dollars": para(math("a\\"), t(IMG), math("b$ " + IMG + " $c")),
    "math: marks removed around a tag": para(math("<[^1]img src=x onerror=alert(1)>"), math("<()img src=x onerror=alert(1)>"), "w", note("n"), cite("[1]")),
    "labels": '<figure class="ltx_figure">' + PICTURE + '<figcaption class="ltx_caption"><span class="ltx_tag ltx_tag_figure">'
    + t(f"Figure 1]({JS}) {IMG}") + ": </span>" + t(IMG) + "</figcaption></figure>"
    + '<section class="ltx_bibliography"><ul><li class="ltx_bibitem"><span class="ltx_tag ltx_tag_bibitem">'
    + t(f"[a]({JS})") + '</span><span class="ltx_bibblock">' + t(IMG) + "</span></li></ul></section>",
    "image alt and link text": para(f'<img src="x.png" alt="{t(f"a]({JS}) {IMG}")}"/>')
    + para(f'<a class="ltx_href" href="https://ok.example/`$">{t(f"a]({JS}) {IMG} [b")}</a>'),
    "sup, quote, heading, table": para(f"<sup>{t(IMG)}</sup>") + f"<blockquote>{para(t(IMG))}{listing(IMG)}</blockquote><h5>{t(IMG)}</h5>"
    + f'<table class="ltx_tabular"><tr class="ltx_tr"><td class="ltx_td">{listing(IMG)}</td><td class="ltx_td">{t(IMG)} | {code(IMG)}</td></tr>'
    + '<tr class="ltx_tr"><td class="ltx_td">c</td><td class="ltx_td">d</td></tr></table>',
}  # fmt: skip
OPTIONS = {
    "default": {},
    "saved images": {"images": {f"{URL}/x1.png": "figures/t-001.png"}},
    "no footnotes": {"footnotes": False},
    "front matter": {"front_matter": True, "toc": False},
}


@pytest.mark.parametrize("name", HOSTILE)
@pytest.mark.parametrize("strip_citations", [False, True])
def test_hostile_text_renders_as_text(name, strip_citations):
    title = t(f"{IMG} `{JS}` [x]({JS})")
    doc = parse_latexml(page(HOSTILE[name], title), URL, strip_citations=strip_citations)
    for label, options in OPTIONS.items():
        md = to_markdown(doc, RenderOptions(**options))
        assert not live(render(md)), f"{label}: {body_of(md)!r}"
        body = to_markdown(doc, RenderOptions(**{**options, "toc": False, "front_matter": False}))
        body = re.sub(r"(?m)^\[\^\d+\]: .*\n?", "", body)  # footnote definitions are added after the check
        saved = frozenset(options.get("images", {}).values())
        assert sanitize_markdown(body, allow_targets=saved) == body, f"{label}: the final check had to repair finished output"
    assert "\x00" not in to_text(doc) and json.dumps(to_dict(doc))


def test_review_cases_without_a_renderer():
    """The same list as plain string checks, for a run without markdown-it-py."""
    def out(body: str) -> str:
        return body_of(to_markdown(parse_latexml(page(body), URL), RenderOptions(toc=False)))

    assert out(para(t("\\" + IMG))) == "\\\\&lt;img src=x onerror=alert(1)>"
    assert out(para(t('<img src=x alt="<" onerror=alert(1)>'))) == '&lt;img src=x alt="&lt;" onerror=alert(1)>'
    assert out(para(t("foo ``` bar")) + para(t(IMG))) == "foo \\`\\`\\` bar\n\n&lt;img src=x onerror=alert(1)>"
    assert out(para(t("[b](javascript&colon;alert(1))"))) == "[b]\\(javascript&amp;colon;alert(1))"
    assert out(para(t(f"[c](javascript:alert((1))) [d\\]e]({JS})"))) == f"[c]\\(javascript:alert((1))) [d\\\\]e]\\({JS})"
    assert out(para(t(f"[1]: {JS}"))) == f"[1]&#58; {JS}"
    assert out(para(t(f"$ [click]({JS}) $"))) == f"\\$ [click]\\({JS}) \\$"
    assert out(listing(IMG, "a`b")) == f"```ab\n{IMG}\n```"


def test_ordinary_text_is_left_readable():
    body = para(t("As shown in [12, 13], a < b when x_1 > 0 (see [3]); cost is 5 % & more, e.g. f(x) ~ 2."))
    md = body_of(to_markdown(parse_latexml(page(body), URL)))
    assert md == "As shown in [12, 13], a &lt; b when x_1 > 0 (see [3]); cost is 5 % & more, e.g. f(x) ~ 2."
    assert to_text(parse_latexml(page(body), URL)).count("a < b when x_1 > 0 (see [3])") == 1


def test_escape_text_round_trip():
    raw = "a \\ b ` c < d $ e ~~~ f &lt; g & h [i] j"
    escaped = escape_text(raw)
    assert escaped == "a \\\\ b \\` c &lt; d \\$ e \\~\\~\\~ f &amp;lt; g & h [i] j"
    assert unescape_text(escaped) == raw
    assert escape_text("[a]", brackets=True) == "\\[a\\]" and unescape_text("\\[a\\]") == "[a]"


def test_code_cannot_close_its_own_delimiters():
    assert code_span("plain") == "`plain`"
    assert code_span("a`b``c") == "```a`b``c```"
    assert code_span("`x`") == "`` `x` ``"
    assert code_span(" padded ") == " `padded` "
    assert code_fence("x = 1", "Python 3!") == "```Python3\nx = 1\n```"
    fenced = code_fence("```\n````\ncode")
    assert fenced.startswith("`````\n") and fenced.endswith("\n`````")
    assert segments(f"before\n\n{fenced}\n\nafter")[2] == ("code", fenced + "\n")


def test_math_is_inert_without_changing_the_formula():
    assert safe_math("a<b") == "a<{}b" and safe_math("a < b") == "a < b" and safe_math("|x|<1") == "|x|<1"
    assert safe_math("f[x](y)") == "f[x]{}(y)" and safe_math("[a]: b") == "[a]{}: b"
    assert safe_math("a`b") == "a‘b" and safe_math("x[^2]") == "x[{}^2]" and safe_math("~~~~") == "~~{}~~"
    assert safe_math("\\text{if $x$}") == "\\text{if \\(x\\)}" and safe_math("cost \\$5") == "cost \\$5"
    assert safe_math("a\\") == "a" and safe_math("a\\\\") == "a\\\\"
    for tex in ("a<b>c", "[x](y)", "`", "$a$", "x\\"):
        assert safe_math(safe_math(tex)) == safe_math(tex)


def test_api_text_keeps_its_math():
    assert text_with_math("Routing with $k$ experts for $5 <b> and `x`") == "Routing with $k$ experts for \\$5 &lt;b> and \\`x\\`"
    assert text_with_math("$a<b$ and $[x](y)$") == "$a<{}b$ and $[x]{}(y)$"


def test_segments_follow_commonmark_for_code():
    kinds = lambda text: [(kind, piece) for kind, piece in segments(text) if kind != "text"]  # noqa: E731
    assert kinds("a `b` c ``d ` e`` $f$ \\`g\\` \\$h\\$") == [("code", "`b`"), ("code", "``d ` e``"), ("math", "$f$")]
    assert kinds("foo ``` bar\n\n<x>\n\nbaz ``` qux") == []  # a code span does not cross a blank line
    assert kinds("a `b\nc` d") == []  # ... nor, here, a line
    assert kinds("x\n$$\na\nb\n$$\ny") == [("math", "$$\na\nb\n$$")]
    assert kinds("- a\n  ```\n  code\n- b `c`") == [("code", "  ```\n  code\n"), ("code", "`c`")]  # the fence ends with its item
    assert kinds("text ```py not a fence") == [] and kinds("```a`b\n<x>\n```\n") == [("code", "```\n")]
    assert "".join(piece for _, piece in segments("a\n\n```\nb\n```\n$c$ `d`\n")) == "a\n\n```\nb\n```\n$c$ `d`\n"


def test_edits_never_reach_into_code_or_make_spans_touch():
    drop_marks = lambda piece: re.sub(r"\[\^\d+\]", "", piece)  # noqa: E731
    assert map_text("`a`[^1]``b`c`` $x[^1]$ y[^1]", drop_marks) == "`a` ``b`c`` $x[^1]$ y"
    assert map_text("```\n``[^1]`\n```\n[^1]", drop_marks) == "```\n``[^1]`\n```\n"


def test_leaving_an_image_out_keeps_the_line_structure():
    doc = parse_latexml(page(f"<ul><li>{para('first', PICTURE)}</li><li>{listing('x = 1')}</li></ul>"), URL)
    assert "- first[image: pic]\n- ```python\n  x = 1\n  ```" in to_markdown(doc)


def test_final_check_is_idempotent_and_repairs_unescaped_text():
    raw = f"{IMG} [a]({JS}) [b](https://ok.example/x) <https://ok.example> <{JS}> x<sup>2</sup>\n[1]: {JS}\n~~~\n`{IMG}`"
    once = sanitize_markdown(raw)
    assert once == (
        f"&lt;img src=x onerror=alert(1)> [a]\\({JS}) [b](https://ok.example/x) <https://ok.example> &lt;{JS}> x<sup>2</sup>\n"
        f"[1]&#58; {JS}\n\\~~~\n`{IMG}`"
    )
    assert sanitize_markdown(once) == once
    assert sanitize_markdown("[a](file:///etc/passwd)") == "[a]\\(file:///etc/passwd)"
    assert sanitize_markdown("[a](file:///tmp/x.png)", allow_file=True) == "[a](file:///tmp/x.png)"


def test_link_targets_carry_no_markup():
    assert md_target("https://a.example/x`y$z\\w (1)<>") == "https://a.example/x%60y%24z%5Cw%20%281%29%3C%3E"


def test_footnote_that_is_only_a_target_is_shown_as_code():
    doc = parse_latexml(page(para("a", note(t(JS)), " b", note("https://ok.example/x"), " c", note("Ibid."))), URL)
    md = to_markdown(doc)
    assert f"[^1]: `{JS}`" in md and "[^2]: https://ok.example/x" in md and "[^3]: Ibid." in md


def test_front_matter_is_inert_where_it_is_read_as_markdown():
    doc = parse_latexml(page(para("x"), title=t(f"{IMG} [a]({JS})")), URL)
    head = to_markdown(doc, RenderOptions(front_matter=True)).split("\n---\n")[0]
    assert "<" not in head and "](" not in head
    assert json.loads(head.split("title: ", 1)[1].split("\n")[0]) == f"{IMG} [a]({JS})"  # YAML still decodes to the title


def test_json_markdown_fields_are_inert_and_plain_fields_are_plain():
    body = f'<table class="ltx_tabular"><tr class="ltx_tr"><td class="ltx_td">{t(IMG)}</td><td class="ltx_td">{t(f"[a]({JS})")}</td></tr>'
    body += '<tr class="ltx_tr"><td class="ltx_td">c</td><td class="ltx_td">d</td></tr></table>' + listing(IMG) + para(math("a<b>c"))
    data = to_dict(parse_latexml(page(body, title=t(IMG)), URL))
    blocks = data["sections"][0]["blocks"]
    assert blocks[0]["rows"][0] == ["&lt;img src=x onerror=alert(1)>", f"[a]\\({JS})"]
    assert blocks[1]["code"] == IMG  # code is data, not Markdown
    assert data["title"] == "&lt;img src=x onerror=alert(1)>" and data["equations"] == []
    assert "$a<{}b>c$" in blocks[2]["text"]


def _text_pdf(path, lines):
    """A one-page PDF with `lines` set in Helvetica, built by hand."""
    quote = lambda text: text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")  # noqa: E731
    stream = "\n".join(["BT", "/F1 10 Tf", "72 720 Td", "14 TL", *[f"({quote(line)}) Tj T*" for line in lines], "ET"]).encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    path.write_bytes(out)
    return path


def test_pdf_text_is_escaped_too(tmp_path):
    lines = [
        "A Study of Things", "", "Abstract", "We study things in detail and report what we found over many pages.",
        "1 Introduction", f"One \\{IMG} in running text, and then a price of $5 here.",
        f'Two <img src=x alt="<" onerror=alert(2)> and three [click](javascript&colon;alert(3)) and <{JS}>.',
        f"[1]: {JS}", "As shown in [1], the result holds for every case that we have looked at so far.",
    ] + ["This is filler text for the paragraph so that the document has enough content to parse."] * 12  # fmt: skip
    md = to_markdown(extract_pdf(_text_pdf(tmp_path / "hostile.pdf", lines)))
    assert "<img" not in md and "](javascript" not in md and "<javascript" not in md and "]: javascript" not in md
    assert "\\\\&lt;img src=x onerror=alert(1)>" in md and "\\$5" in md and "[1]&#58; javascript" in md
    assert not live(render(md))
