"""
A power of a value shown in scientific notation is bracketed (#417):
(2.4 × 10³)⁴, not 2.4 × 10³⁴; in LaTeX 10^{3}^{4} is a "double exponent"
error that stops MathJax and LaTeX from showing the whole block.
"""
import pytest

from handcalcs import HandCalcs
from handcalcs.renderers import ASCIIRenderer, HTMLRenderer, LatexRenderer, MarkdownRenderer

SOURCE = "x = 2400.0\n# hc: -f .3g\ny = x ** 4\n"


@pytest.mark.parametrize("renderer", [LatexRenderer, MarkdownRenderer])
def test_latex_brackets_a_scientific_base(renderer):
    out = HandCalcs(renderer())(SOURCE)
    assert "\\left(2.4 \\times 10^{3}\\right)^{4}" in out
    assert "10^{3}^{4}" not in out


def test_latex_brackets_a_power_of_ten_alone():
    out = HandCalcs(LatexRenderer())("x = 1000.0\n# hc: -f .1e\ny = x ** 2\n")
    assert "\\left(10^{3}\\right)^{2}" in out or "\\left(1.0 \\times 10^{3}\\right)^{2}" in out


def test_html_and_ascii_bracket_a_scientific_base():
    assert "(2.4e+03)<sup>4</sup>" in HandCalcs(HTMLRenderer())(SOURCE)
    assert "(2.4e+03)⁴" in HandCalcs(ASCIIRenderer())(SOURCE)


def test_word_brackets_a_scientific_base():
    from handcalcs.renderers.word import WordRenderer

    import re

    xml = re.sub(r">\s+<", "><", HandCalcs(WordRenderer())(SOURCE).element.xml)
    # The base, 2.4 × 10³, sits in brackets (m:d) as the power's base (m:e).
    assert re.search(r"<m:sSup><m:e><m:d>.*?2\.4.*?×.*?</m:d></m:e><m:sup>.*?4", xml)


def test_a_plain_value_is_not_bracketed():
    out = HandCalcs(LatexRenderer())("x = 6000\ny = x ** 4\n")
    assert "6000^{4}" in out and "\\left(6000\\right)" not in out


def test_a_power_inside_a_larger_expression_is_bracketed():
    out = HandCalcs(LatexRenderer())("w = 1.22\nl = 2400.0\nE = 12800\n# hc: -f .3g\nD = w * l ** 4 / (8 * E)\n")
    assert "\\left(2.4 \\times 10^{3}\\right)^{4}" in out
