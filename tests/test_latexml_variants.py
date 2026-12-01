"""LaTeXML constructs that the main fixture does not cover."""
from papermd.latexml import parse_latexml
from papermd.render import RenderOptions, to_markdown

BASE = "https://ar5iv.labs.arxiv.org/html/1706.03762"
PAGE = """<html><body><div class="ltx_page_main"><article class="ltx_document">
<h1 class="ltx_title ltx_title_document">Variants</h1>
<section class="ltx_section" id="S1"><h2 class="ltx_title ltx_title_section"><span class="ltx_tag ltx_tag_section">1 </span>Body</h2>
{body}
</section></article></div></body></html>"""


def render(body: str, **options) -> str:
    return to_markdown(parse_latexml(PAGE.format(body=body), BASE), RenderOptions(**options))


def test_multiline_equation_with_one_number():
    md = render(
        """<table class="ltx_equationgroup ltx_eqn_align ltx_eqn_table" id="S1.E1"><tbody>
<tr class="ltx_equation ltx_eqn_row"><td class="ltx_eqn_cell ltx_eqn_center_padleft"></td>
<td class="ltx_td ltx_align_right ltx_eqn_cell"><math alttext="\\displaystyle f(x)" display="inline"><mi>f</mi></math></td>
<td class="ltx_td ltx_align_left ltx_eqn_cell"><math alttext="\\displaystyle=a+b" display="inline"><mi>a</mi></math></td>
<td class="ltx_eqn_cell ltx_eqn_eqno" rowspan="2"><span class="ltx_tag ltx_tag_equationgroup ltx_align_right">(1)</span></td></tr>
<tr class="ltx_equation ltx_eqn_row"><td class="ltx_eqn_cell ltx_eqn_center_padleft"></td>
<td class="ltx_td ltx_align_right ltx_eqn_cell"></td>
<td class="ltx_td ltx_align_left ltx_eqn_cell"><math alttext="\\displaystyle=c" display="inline"><mi>c</mi></math></td></tr>
</tbody></table>"""
    )
    assert "$$\n\\begin{aligned}\nf(x) & =a+b \\\\\n& =c\n\\end{aligned} \\tag{1}\n$$" in md


def test_display_math_inside_a_paragraph_and_annotation_fallback():
    md = render(
        """<div class="ltx_para"><p class="ltx_p">We have <span class="ltx_text ltx_font_italic">this
<math display="block"><semantics><mi>x</mi><annotation encoding="application/x-tex">x^{2}=1</annotation></semantics></math>
result</span> here.</p></div>"""
    )
    assert "We have *this*\n\n$$\nx^{2}=1\n$$\n\n*result* here." in md or "We have this\n\n$$\nx^{2}=1\n$$\n\nresult here." in md


def test_subfigures_and_span_tabular():
    body = """<figure class="ltx_figure" id="S1.F1"><div class="ltx_flex_figure">
<div class="ltx_flex_cell ltx_flex_size_2"><figure class="ltx_figure ltx_figure_panel" id="S1.F1.sf1"><img alt="Refer to caption" class="ltx_graphics" src="/html/1706.03762/assets/a.png"/>
<figcaption class="ltx_caption"><span class="ltx_tag ltx_tag_figure">(a) </span>Left panel.</figcaption></figure></div>
<div class="ltx_flex_cell ltx_flex_size_2"><figure class="ltx_figure ltx_figure_panel" id="S1.F1.sf2"><img alt="Refer to caption" class="ltx_graphics" src="/html/1706.03762/assets/b.png"/>
<figcaption class="ltx_caption"><span class="ltx_tag ltx_tag_figure">(b) </span>Right panel.</figcaption></figure></div>
</div><figcaption class="ltx_caption"><span class="ltx_tag ltx_tag_figure">Figure 2: </span>Two panels.</figcaption></figure>
<figure class="ltx_table" id="S1.T1"><figcaption class="ltx_caption"><span class="ltx_tag ltx_tag_table">Table 3: </span>Spans.</figcaption>
<div class="ltx_inline-block ltx_transformed_outer"><span class="ltx_transformed_inner">
<span class="ltx_tabular ltx_align_middle">
<span class="ltx_tr"><span class="ltx_td ltx_align_left" rowspan="2">Model</span><span class="ltx_td ltx_align_center" colspan="2">Score</span></span>
<span class="ltx_tr"><span class="ltx_td">dev</span><span class="ltx_td">test</span></span>
<span class="ltx_tr"><span class="ltx_td">A | B</span><span class="ltx_td">1</span><span class="ltx_td">2</span></span>
</span></span></div></figure>"""
    md = render(body)
    assert "![" not in md  # images are only linked once they have been saved
    saved = {f"{BASE}/assets/a.png": "figs/a.png", f"{BASE}/assets/b.png": "figs/b.png"}
    assert "![](figs/a.png)\n![](figs/b.png)\n\n" in render(body, images=saved)
    assert "**(a):** Left panel." in md and "**(b):** Right panel." in md and "**Figure 2:** Two panels." in md
    # header spanning two rows and two columns is expanded into a single header row
    assert "**Table 3:** Spans.\n\n| Model | Score dev | Score test |\n| --- | --- | --- |\n| A \\| B | 1 | 2 |" in md


def test_description_list_quote_and_algorithm_float():
    md = render(
        """<dl class="ltx_description"><dt class="ltx_item"><span class="ltx_tag ltx_tag_item">Term</span></dt>
<dd class="ltx_item"><div class="ltx_para"><p class="ltx_p">Its meaning.</p></div></dd></dl>
<blockquote class="ltx_quote"><p class="ltx_p">Quoted words.</p></blockquote>
<figure class="ltx_float ltx_float_algorithm ltx_framed ltx_framed_top" id="alg1">
<figcaption class="ltx_caption"><span class="ltx_tag ltx_tag_float"><span class="ltx_text ltx_font_bold">Algorithm 1</span> </span>Search</figcaption>
<div class="ltx_listing ltx_listing"><div class="ltx_listingline">for <math alttext="i" display="inline"><mi>i</mi></math> in range</div>
<div class="ltx_listingline">\xa0\xa0step</div></div></figure>"""
    )
    assert "- **Term** Its meaning." in md and "> Quoted words." in md
    assert "**Algorithm 1:** Search\n\n```\nfor $i$ in range\n  step\n```" in md


def test_unsectioned_note_and_loose_content():
    doc = parse_latexml(
        """<html><body><article class="ltx_document"><h1 class="ltx_title ltx_title_document">Short Note</h1>
<span class="ltx_note ltx_role_institutetext"><sup class="ltx_note_mark">1</sup><span class="ltx_note_outer"><span class="ltx_note_content">institutetext: Somewhere</span></span></span>
<div class="ltx_para"><p class="ltx_p">Only one paragraph, no sections.</p></div>
</article></body></html>""",
        BASE,
    )
    assert doc.title == "Short Note" and [b.text for b in doc.body.blocks] == ["Only one paragraph, no sections."]
