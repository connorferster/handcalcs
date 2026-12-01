"""
How a ``# hc: --dive`` is shown (#400): ``dive_fold`` (an argument passed under
its own name is the name alone), ``dive_header`` (the "Calculating f(...):" line)
and ``dive_dedent`` (without the header, the body flush with the lines around it).
"""
import io
import textwrap
import zipfile

import pytest

from handcalcs import HandCalcs, handcalc, reset_option, set_option
from handcalcs.renderers import ASCIIRenderer, LatexRenderer, MarkdownRenderer
from handcalcs.renderers.excel import ExcelRenderer
from handcalcs.renderers.html import HTMLRenderer
from handcalcs.renderers.word import WordRenderer

from tests.dive_functions import flexural_capacity

IMPORTS = "from tests.dive_functions import *\n"
CALC = "Z_x = 1210e3\nF_y = 0.35\nM_r = flexural_capacity(Z_x, F_y)  # hc: --dive\n"


def render(renderer, settings: str = "", calc: str = CALC):
    return HandCalcs(renderer)(IMPORTS + settings + calc)


def ascii(settings: str = "") -> str:
    return render(ASCIIRenderer(), settings)


def body(out: str) -> str:
    """``out`` from the first input on (the import line is left out)."""
    return out[out.index("Z_x") :]


# -- dive_fold ---------------------------------------------------------------------


def test_fold_shows_a_same_name_argument_as_the_name():
    out = ascii("# hc: dive_fold = True\n")
    # Z_x → Z is renamed and phi=0.9 is a default: both are kept.
    assert "Calculating flexural_capacity(Z_x → Z, F_y, φ=0.9):" in out
    assert "Calculating plastic_moment(Z, F_y):" in out


def test_fold_keeps_an_expression_argument():
    out = render(
        ASCIIRenderer(),
        "# hc: dive_fold = True\n",
        "b = 150\nA = area(2 * b, h=10)  # hc: --dive\n",
    )
    assert "Calculating area(2 * b → b, 10 → h):" in out


def test_without_fold_every_argument_maps():
    assert "Calculating plastic_moment(Z → Z, F_y → F_y):" in ascii()


@pytest.mark.parametrize("renderer", [LatexRenderer, MarkdownRenderer])
def test_fold_in_the_latex_family(renderer):
    out = render(renderer(), "# hc: dive_fold = True\n")
    assert (
        "\\operatorname{plastic\\_moment}\\left(Z, F_{y}\\right)$:" in out
    )


def test_fold_in_html():
    out = render(HTMLRenderer(), "# hc: dive_fold = True\n")
    header = out[out.index("plastic_moment") :].split("</div>")[0]
    assert "→" not in header


def test_fold_in_word():
    def arrows(settings):
        document = render(WordRenderer(), settings)
        buffer = io.BytesIO()
        document.save(buffer)
        xml = zipfile.ZipFile(buffer).read("word/document.xml").decode()
        return xml.count("→")

    # Z → Z and F_y → F_y in plastic_moment, F_y → F_y in flexural_capacity.
    assert arrows("") - arrows("# hc: dive_fold = True\n") == 3


# -- dive_header and dive_dedent ---------------------------------------------------


def test_no_header_keeps_the_body_indented():
    out = body(ascii("# hc: dive_header = False\n"))
    assert "Calculating" not in out
    assert out == textwrap.dedent(
        """\
        Z_x = 1210e3
        F_y = 0.35
            Factored flexural resistance.

            CSA S16 13.5
                M_p = Z * F_y = 1.21e+06 * 0.35 = 4.235e+05
            M_p = plastic_moment(Z, F_y) = plastic_moment(1.21e+06, 0.35) = 4.235e+05
            M_r = φ * M_p = 0.9 * 4.235e+05 = 3.8115e+05
        M_r = flexural_capacity(Z_x, F_y) = flexural_capacity(1.21e+06, 0.35) = 3.8115e+05
        """
    )


def test_dedent_sets_the_body_flush():
    out = body(ascii("# hc: dive_header = False; dive_dedent = True\n"))
    assert out == textwrap.dedent(
        """\
        Z_x = 1210e3
        F_y = 0.35
        Factored flexural resistance.

        CSA S16 13.5
        M_p = Z * F_y = 1.21e+06 * 0.35 = 4.235e+05
        M_p = plastic_moment(Z, F_y) = plastic_moment(1.21e+06, 0.35) = 4.235e+05
        M_r = φ * M_p = 0.9 * 4.235e+05 = 3.8115e+05
        M_r = flexural_capacity(Z_x, F_y) = flexural_capacity(1.21e+06, 0.35) = 3.8115e+05
        """
    )


def test_dedent_needs_the_header_off():
    assert ascii("# hc: dive_dedent = True\n") == ascii()


def test_a_standalone_setting_applies_until_changed():
    out = render(
        ASCIIRenderer(),
        "# hc: dive_header = False\n",
        CALC + "# hc: dive_header = True\nM_2 = flexural_capacity(Z_x, F_y)  # hc: --dive\n",
    )
    assert out.count("Calculating flexural_capacity") == 1
    assert out.index("Calculating flexural_capacity") > out.index("M_r = flexural_capacity")


def test_no_header_in_a_loop():
    out = render(
        ASCIIRenderer(),
        "# hc: dive_header = False\n",
        "for b in [1, 2]:\n    A = area(b, 3)  # hc: --dive\n",
    )
    assert "Calculating" not in out
    assert "A = b * h = 2 * 3 = 6" in out


def test_no_header_in_markdown_is_still_quoted():
    out = render(MarkdownRenderer(), "# hc: dive_header = False\n")
    assert "Calculating" not in out
    assert "> Factored flexural resistance." in out
    assert "> > $$" in out  # the dive in the dive, quoted twice
    flush = render(MarkdownRenderer(), "# hc: dive_header = False; dive_dedent = True\n")
    assert "> " not in flush


def test_no_header_in_latex_is_still_a_list():
    out = render(LatexRenderer(), "# hc: dive_header = False\n")
    assert "Calculating" not in out
    assert out.count("\\begin{list}") == 2
    flush = render(LatexRenderer(), "# hc: dive_header = False; dive_dedent = True\n")
    assert "\\begin{list}" not in flush


def test_no_header_in_html():
    def count(out, name):
        return out.count(f'class="{name}"')

    shown = render(HTMLRenderer())
    hidden = render(HTMLRenderer(), "# hc: dive_header = False\n")
    flush = render(HTMLRenderer(), "# hc: dive_header = False; dive_dedent = True\n")
    assert (count(shown, "hc-header"), count(shown, "hc-body")) == (2, 2)
    assert (count(hidden, "hc-header"), count(hidden, "hc-body")) == (0, 2)
    assert (count(flush, "hc-header"), count(flush, "hc-body")) == (0, 0)
    assert "Calculating" not in hidden


def test_no_header_in_word():
    document = render(WordRenderer(), "# hc: dive_header = False\n")
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "Calculating" not in text
    assert "Factored flexural resistance." in text


# -- Excel -------------------------------------------------------------------------


def excel_rows(settings: str = "") -> list:
    """(outline level, symbol, value cell) for each row of the rendered sheet."""
    openpyxl = pytest.importorskip("openpyxl")
    workbook = HandCalcs(ExcelRenderer())(
        "from tests.dive_functions import flexural_capacity  # hc: -i\n" + settings + CALC
    )
    sheet = openpyxl.load_workbook(io.BytesIO(workbook.to_bytes())).active
    return [
        (sheet.row_dimensions[row[0].row].outlineLevel, row[0].value, row[4].value)
        for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row)
    ]


def test_excel_fold():
    rows = excel_rows("# hc: dive_fold = True\n")
    assert (1, "Calculating flexural_capacity(Z_x → Z, F_y, phi=0.9):", None) in rows
    # The parameter rows stay: formulas read them.
    assert (1, "Fy", "=F_y") in rows


def test_excel_no_header():
    rows = excel_rows("# hc: dive_header = False\n")
    assert not any(str(symbol).startswith("Calculating") for _, symbol, _ in rows)
    # Still grouped, so the dive folds away.
    assert (1, "Z", "=Z_x") in rows
    assert rows[-1] == (0, "Mr", "=flexural_capacity.M_r")


def test_excel_dedent():
    rows = excel_rows("# hc: dive_header = False; dive_dedent = True\n")
    assert (0, "Z", "=Z_x") in rows
    assert {level for level, _, _ in rows} == {0}
    assert rows[-1] == (0, "Mr", "=flexural_capacity.M_r")


# -- Where the settings come from --------------------------------------------------


def test_set_option():
    set_option("dive_header", False)
    try:
        assert "Calculating" not in ascii()
    finally:
        reset_option("dive_header")
    assert "Calculating" in ascii()


def test_set_option_checks_the_type():
    with pytest.raises((TypeError, ValueError)):
        set_option("dive_fold", "yes")


def test_decorator_render_context():
    @handcalc(ASCIIRenderer(), render_context={"dive_fold": True})
    def capacity(Z_x, F_y):
        M_r = flexural_capacity(Z_x, F_y)  # hc: --dive
        return M_r

    value, out = capacity(1210e3, 0.35)
    assert "Calculating flexural_capacity(Z_x → Z, F_y, φ=0.9):" in out


def test_command_line(tmp_path, capsys, monkeypatch):
    from handcalcs.__main__ import main

    monkeypatch.syspath_prepend(str(__import__("pathlib").Path(__file__).parent.parent))
    script = tmp_path / "calc.py"
    script.write_text(IMPORTS + CALC)
    assert main([str(script), "--dive-header", "False", "--dive-dedent"]) == 0
    out = capsys.readouterr().out
    assert "Calculating" not in out
    assert "\nM_p = Z * F_y" in out
