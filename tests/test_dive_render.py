"""
``# hc: --dive``, phase 2: the body of each function a line calls, rendered
before the line, under a header mapping each argument to its parameter.
"""
import textwrap
import warnings

import pytest

from handcalcs import HandCalcs, handcalc, set_option, reset_option
from handcalcs.renderers import ASCIIRenderer, LatexRenderer, MarkdownRenderer
from handcalcs.renderers.excel import ExcelRenderer
from handcalcs.renderers.excel.compat import ExcelRendererIncompatibleError

IMPORTS = "from tests.dive_functions import *\n"


def ascii(source: str) -> str:
    return HandCalcs(ASCIIRenderer())(IMPORTS + textwrap.dedent(source))


def test_nested_dives():
    out = ascii(
        """
        Z_x = 1210e3
        F_y = 0.35
        M_r = flexural_capacity(Z_x, F_y)  # hc: --dive
        """
    )
    assert out.strip().endswith(
        textwrap.dedent(
            """\
            Calculating flexural_capacity(Z_x → Z, F_y → F_y, φ=0.9):
                Factored flexural resistance.

                CSA S16 13.5
                Calculating plastic_moment(Z → Z, F_y → F_y):
                    M_p = Z * F_y = 1.21e+06 * 0.35 = 4.235e+05
                M_p = plastic_moment(Z, F_y) = plastic_moment(1.21e+06, 0.35) = 4.235e+05
                M_r = φ * M_p = 0.9 * 4.235e+05 = 3.8115e+05
            M_r = flexural_capacity(Z_x, F_y) = flexural_capacity(1.21e+06, 0.35) = 3.8115e+05"""
        )
    )


def test_without_dive_the_line_is_as_before():
    out = ascii("M_r = flexural_capacity(1, 2)\n")
    assert "Calculating" not in out
    assert "CSA" not in out


def test_an_expression_argument_and_a_keyword():
    out = ascii("b_f = 150\nA = area(2 * b_f, h=10)  # hc: --dive\n")
    assert "Calculating area(2 * b_f → b, 10 → h):" in out
    assert "A = b * h = 300 * 10 = 3000" in out


def test_star_args_and_extra_keywords():
    out = ascii("T = total(1, 2, 3, factor=2, case=4)  # hc: --dive\n")
    assert "Calculating total((1, 2, 3) → loads, 2 → factor, 4 → case):" in out


def test_a_method_leaves_out_self():
    out = ascii("beam = Beam(4)\nM = beam.moment(2)  # hc: --dive\n")
    assert "Calculating beam.moment(2 → w):" in out
    assert "M = w * self.L² / 8 = 2 * 4² / 8 = 4" in out


def test_a_returned_expression_shows_its_value():
    out = ascii("p = product(3, 4)  # hc: --dive\n")
    assert "Calculating product(3 → a, 4 → b):" in out
    assert "    a * b = 12" in out


def test_each_call_on_a_line():
    out = ascii("t = area(1, 2) + area(3, 4)  # hc: --dive\n")
    assert out.count("Calculating area") == 2
    assert out.index("1 → b") < out.index("3 → b")


def test_named_dive():
    out = ascii("y = area(product(1, 2), 3)  # hc: --dive product\n")
    assert "Calculating product" in out
    assert "Calculating area" not in out


def test_a_named_function_with_nothing_to_show_is_reported():
    with pytest.warns(UserWarning, match="--dive max"):
        out = ascii("y = max(area(1, 2), 3)  # hc: --dive max area\n")
    assert "Calculating area" in out


def test_a_bare_dive_skips_builtins_quietly():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out = ascii("y = max(area(1, 2), 3)  # hc: --dive\n")
    assert out.count("Calculating") == 1


def test_standalone_dive():
    out = ascii(
        """
        # hc: --dive
        a = area(1, 2)
        # hc: dive = False
        b = area(3, 4)
        """
    )
    assert out.count("Calculating area") == 1


def test_commands_in_the_body_stay_in_it():
    out = ascii("y = formatted(10)  # hc: --dive\nz = 10 / 3\n")
    assert "y = x / 3 = 10.0 / 3 = 3.3\n" in out
    assert "z = 10 / 3 = 3.3333" in out


def test_hidden_lines_in_the_body():
    out = ascii("y = hidden_steps(5)  # hc: --dive\n")
    assert "k = 2" not in out
    assert "y = k * x = 2 * 5 = 10" in out


def test_hiding_the_line_hides_its_dive():
    out = ascii("a = 1\ny = area(1, 2)  # hc: --dive -i\n")
    assert "Calculating" not in out
    assert "y =" not in out


def test_a_dive_in_a_loop_shows_the_last_pass():
    out = ascii("for i in range(3):\n    y = area(i, 2)  # hc: --dive\n")
    assert "Calculating area(i → b, 2 → h):" in out
    assert "A = b * h = 2 * 2 = 4" in out


def test_functions_defined_in_the_source():
    out = HandCalcs(ASCIIRenderer())(
        textwrap.dedent(
            """
            def double(x):
                # Twice
                y = 2 * x
                return y
            d = double(4)  # hc: --dive
            """
        )
    )
    # The comment in the def is shown once: in the dive, not at the top.
    assert out.count("Twice") == 1
    assert out.index("Calculating double") < out.index("Twice")


def test_comments_in_a_definition_are_not_shown_without_a_dive():
    out = HandCalcs(ASCIIRenderer())("def f(x):\n    # inside\n    return x\na = 1\n")
    assert "inside" not in out


def test_recursion():
    out = HandCalcs(ASCIIRenderer())(
        textwrap.dedent(
            """
            def fact(n):
                if n <= 1:
                    return 1
                return n * fact(n - 1)  # hc: --dive
            y = fact(3)  # hc: --dive
            """
        )
    )
    assert out.count("Calculating fact") == 3


@handcalc(ASCIIRenderer())
def decorated(b):
    from tests.dive_functions import area

    A = area(b, 5)  # hc: --dive
    return A


def test_dive_in_a_decorated_function():
    value, out = decorated(2)
    assert value == 10
    assert "Calculating area(b → b, 5 → h):" in out
    assert "A = b * h = 2 * 5 = 10" in out


def test_needs_line_values():
    set_option("line_values", False)
    try:
        with pytest.warns(UserWarning, match="line_values"):
            out = ascii("y = area(1, 2)  # hc: --dive\n")
    finally:
        reset_option("line_values")
    assert "Calculating" not in out


@pytest.mark.parametrize("renderer", [LatexRenderer, MarkdownRenderer])
def test_latex_family_header(renderer):
    out = HandCalcs(renderer())(IMPORTS + "A = area(2, 3)  # hc: --dive\n")
    assert (
        "Calculating $\\operatorname{area}\\left(2 \\rightarrow b, 3 \\rightarrow h\\right)$:"
        in out
    )


def test_excel_refuses_a_dive():
    with pytest.raises(ExcelRendererIncompatibleError, match="--dive"):
        HandCalcs(ExcelRenderer())(
            "from tests.dive_functions import area  # hc: -i\n"
            "y = area(1, 2)  # hc: --dive\n"
        )
