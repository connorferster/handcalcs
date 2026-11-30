"""
Integration tests for the ``@handcalc`` decorator.

The decorator runs the wrapped function via ``innerscope`` (capturing its
locals), re-parses the function source, and renders it with the supplied
renderer. It returns ``(return_value, rendered)`` where the type of
``rendered`` is whatever the renderer's ``complete()`` produces: the raw
render tree (a list) for the ``BaseRenderer`` and a finished HTML string for
the ``HTMLRenderer``.
"""

import pytest

from handcalcs import handcalc
from handcalcs.renderers import BaseRenderer, HTMLRenderer


# A single 6-line calculation function, decorated once per renderer. The body
# is deliberately simple so the assertions focus on the decorator wiring and
# the renderer's output type, not on rendering minutiae.
@handcalc(BaseRenderer())
def calc_base():
    a = 2
    b = 3
    c = a + b
    d = c * 2
    e = d - 1
    return e


@handcalc(HTMLRenderer())
def calc_html():
    a = 2
    b = 3
    c = a + b
    d = c * 2
    e = d - 1
    return e


def test_decorator_returns_value_and_render():
    # The decorator returns a (return_value, rendered) tuple; the return value
    # is the function's actual result, evaluated normally.
    value, rendered = calc_base()
    assert value == 9  # ((2 + 3) * 2) - 1
    assert rendered is not None


def test_base_renderer_returns_render_tree_list():
    # BaseRenderer.complete() returns the raw render tree (a nested list), not
    # joined text, so a caller can post-process before joining.
    _value, rendered = calc_base()
    assert isinstance(rendered, list)
    assert rendered  # non-empty


def test_html_renderer_returns_html_string():
    # HTMLRenderer.complete() joins the tree and wraps it, returning a finished
    # HTML string.
    value, rendered = calc_html()
    assert value == 9
    assert isinstance(rendered, str)
    assert rendered.startswith('<div class="handcalcs">')


# -- rendered content ---------------------------------------------------------
# The decorator renders the function *body*: not its decorators or def line.

from handcalcs.renderers import LatexRenderer, ASCIIRenderer


@handcalc(ASCIIRenderer())
def calc_plain():
    a = 2
    b = 3
    c = a + b
    d = c * 2
    e = d - 1
    return e


def test_body_is_rendered():
    _value, rendered = calc_plain()
    lines = rendered.splitlines()
    assert lines[:5] == [
        "a = 2",
        "b = 3",
        "c = a + b = 2 + 3 = 5",
        "d = c * 2 = 5 * 2 = 10",
        "e = d - 1 = 10 - 1 = 9",
    ]
    assert "def" not in rendered and "handcalc" not in rendered


def test_base_render_tree_holds_the_calc_lines():
    _value, rendered = calc_base()
    assert ["c", "=", "a + b", "=", "2 + 3", "=", "5"] in rendered[0][1]


def test_html_render_holds_the_calc_lines():
    _value, rendered = calc_html()
    assert (
        '<div class="hc-line"><var>c</var> = <var>a</var> + <var>b</var> = 2 + 3 = '
        '<span class="hc-result">5</span></div>' in rendered
    )


@handcalc(LatexRenderer())
def beam(w, L):
    """Simply supported beam."""
    # Midspan moment
    M = w * L**2 / 8  # kN m
    return M


def test_arguments_docstring_and_leading_comments_are_rendered():
    value, rendered = beam(5, 6)
    assert value == 22.5
    assert "Simply supported beam." in rendered
    assert "Midspan moment" in rendered
    assert r"M &= \frac{w \cdot L^{2}}{8} = \frac{5 \cdot 6^{2}}{8} = 22.5" in rendered


def test_nested_function_and_closure():
    # inspect.getsource returns a nested function indented; it used to raise
    # IndentationError.
    def outer(k):
        @handcalc(ASCIIRenderer())
        def inner(a):
            b = a * k
            return b

        return inner(4)

    value, rendered = outer(10)
    assert value == 40
    assert "b = a * k = 4 * 10 = 40" in rendered


def test_method():
    class Calc:
        @handcalc(ASCIIRenderer())
        def double(self, x):
            y = x * 2
            return y

    value, rendered = Calc().double(3)
    assert value == 6
    assert "y = x * 2 = 3 * 2 = 6" in rendered


def test_multiline_signature_and_comment_commands():
    @handcalc(ASCIIRenderer())
    def calc(
        a,
        # a comment inside the signature is not part of the body
        b=2,
    ):
        c = a + b  # hc: -f .2f
        return c

    value, rendered = calc(1)
    assert value == 3
    assert "a comment inside the signature" not in rendered
    assert "c = a + b = 1.00 + 2.00 = 3.00" in rendered


def test_one_line_function():
    @handcalc(ASCIIRenderer())
    def double(x):
        return x * 2

    value, rendered = double(3)
    assert value == 6
    assert rendered.strip() == "x * 2"


def test_a_return_that_only_names_values_is_not_rendered():
    # ``return e`` would add a bare ``e`` line under ``e = d - 1 = ... = 9``.
    _value, rendered = calc_plain()
    assert rendered.splitlines()[-1] == "e = d - 1 = 10 - 1 = 9"


def test_a_return_that_computes_is_rendered():
    @handcalc(ASCIIRenderer())
    def area(b, h):
        A = b * h
        return A / 2

    value, rendered = area(4, 3)
    assert value == 6
    # A return expression is shown symbolically (it has no single runtime value).
    assert rendered.splitlines() == ["A = b * h = 4 * 3 = 12", "A / 2"]


# -- early return (B6) --------------------------------------------------------
# The lines after a ``return`` that ran did not run, so they are not rendered
# (they used to render with empty results, e.g. ``c = a * 2 = 3 * 2 = ``).


@handcalc(ASCIIRenderer())
def calc_early_return(a):
    if a > 1:
        return a
    c = a * 2
    return c


def test_early_return_ends_the_render():
    value, rendered = calc_early_return(3)
    assert value == 3
    assert "Since (a > 1) -> (3 > 1) is True:" in rendered
    assert "c = " not in rendered


def test_lines_after_a_return_that_did_not_run_are_kept():
    value, rendered = calc_early_return(0)
    assert value == 0
    assert "c = a * 2 = 0 * 2 = 0" in rendered


@handcalc(ASCIIRenderer())
def calc_branches(a):
    if a > 5:
        b = 1
        return b
    elif a > 2:
        b = 2
    else:
        return 0
    c = b * 10
    return c


def test_return_in_the_branch_that_ran():
    assert "c = " not in calc_branches(6)[1]
    assert "c = b * 10 = 2 * 10 = 20" in calc_branches(3)[1]
    _, rendered = calc_branches(1)
    assert "Otherwise:" in rendered and "c = " not in rendered


@handcalc(ASCIIRenderer())
def calc_loop_return(xs):
    t = 0
    for x in xs:
        t = t + x
        if t > 3:
            return t
    d = t * 2
    return d


def test_return_inside_a_loop():
    value, rendered = calc_loop_return([1, 1, 5, 9])
    assert value == 7
    assert "d = " not in rendered
    value, rendered = calc_loop_return([1, 1])
    assert value == 4
    assert "d = t * 2 = 2 * 2 = 4" in rendered


@handcalc(ASCIIRenderer())
def calc_nested_return(a):
    if a > 0:
        if a > 10:
            return 100
        b = a
    else:
        b = -a
    c = b + 1
    return c


def test_return_in_a_nested_branch():
    _, rendered = calc_nested_return(20)
    assert "b = " not in rendered and "c = " not in rendered
    assert "c = b + 1 = 5 + 1 = 6" in calc_nested_return(5)[1]


# --- docstring=False (#339) ---------------------------------------------------


@handcalc(ASCIIRenderer(), docstring=False)
def my_add(a, b):
    """Return sum of a and b"""
    c = a + b
    return c


@handcalc(LatexRenderer(), docstring=False)
def beam_no_doc(w, L):
    """
    Simply supported beam.

    A docstring over several lines.
    """
    # Midspan moment
    M = w * L**2 / 8  # kN m
    return M


@handcalc(ASCIIRenderer(), docstring=False)
def only_docstring():
    """Nothing to show."""


@handcalc(ASCIIRenderer(), docstring=False)
def one_line_with_docstring(x):
    "Twice x."
    y = x * 2
    return y


@handcalc(ASCIIRenderer(), docstring=False)
def no_docstring(a):
    # Heading note
    b = a + 1
    return b


@handcalc(ASCIIRenderer(), docstring=False)
def docstring_then_note(a):
    """Doc."""
    "A note in the body is still shown."
    b = a + 1
    return b


def test_docstring_false_leaves_out_the_docstring():
    value, rendered = my_add(7, 8)
    assert value == 15
    assert rendered == "c = a + b = 7 + 8 = 15\n"


def test_docstring_false_keeps_the_leading_comments():
    value, rendered = beam_no_doc(5, 6)
    assert value == 22.5
    assert "Simply supported" not in rendered and "several lines" not in rendered
    assert "Midspan moment" in rendered
    assert r"M &= \frac{w \cdot L^{2}}{8} = \frac{5 \cdot 6^{2}}{8} = 22.5" in rendered


def test_docstring_false_with_nothing_else():
    value, rendered = only_docstring()
    assert value is None
    assert rendered == ""


def test_docstring_false_on_a_one_line_def():
    value, rendered = one_line_with_docstring(3)
    assert value == 6
    assert "Twice" not in rendered
    assert "y = x * 2 = 3 * 2 = 6" in rendered


def test_docstring_false_without_a_docstring():
    assert no_docstring(1)[1] == "Heading note\nb = a + 1 = 1 + 1 = 2\n"


def test_docstring_false_keeps_a_later_string():
    rendered = docstring_then_note(1)[1]
    assert "Doc." not in rendered
    assert "A note in the body is still shown." in rendered


def test_docstring_is_rendered_by_default():
    @handcalc(ASCIIRenderer())
    def add(a, b):
        """Return sum of a and b"""
        c = a + b
        return c

    assert add(1, 2)[1].startswith("Return sum of a and b\n")


# display=: show the render, return only the value.


def calc_display_body(a):
    b = a * 2
    return b


def test_display_true_prints_outside_jupyter(capsys):
    calc = handcalc(ASCIIRenderer(), display=True)(calc_display_body)
    assert calc(3) == 6
    assert capsys.readouterr().out == "b = a * 2 = 3 * 2 = 6\n"


def test_display_function_receives_the_render():
    shown = []
    calc = handcalc(ASCIIRenderer(), display=shown.append)(calc_display_body)
    assert calc(3) == 6
    assert shown == ["b = a * 2 = 3 * 2 = 6\n"]


def test_display_false_returns_the_tuple():
    calc = handcalc(ASCIIRenderer(), display=False)(calc_display_body)
    assert calc(3) == (6, "b = a * 2 = 3 * 2 = 6\n")


def test_display_in_a_kernel_uses_the_renderer_display_class(monkeypatch):
    IPython = pytest.importorskip("IPython")
    from IPython.display import Markdown
    from handcalcs.interfaces import display as display_module
    from handcalcs.renderers import MarkdownRenderer

    shown = []
    monkeypatch.setattr(display_module, "in_kernel", lambda: True)
    monkeypatch.setattr(IPython.display, "display", shown.append)
    calc = handcalc(MarkdownRenderer(), display=True)(calc_display_body)
    assert calc(3) == 6
    [output] = shown
    assert isinstance(output, Markdown) and "3 \\cdot 2" in output.data


def test_display_with_destination_shows_the_path(tmp_path, capsys):
    path = tmp_path / "calc.txt"
    calc = handcalc(ASCIIRenderer(), destination=path, display=True)(calc_display_body)
    assert calc(3) == 6
    assert capsys.readouterr().out == f"Rendered to {path}\n"
    assert "3 * 2" in path.read_text(encoding="utf-8")


def test_display_needs_text_output():
    calc = handcalc(BaseRenderer(), display=True)(calc_display_body)
    with pytest.raises(TypeError, match="give a destination"):
        calc(3)


def test_display_rejects_other_values():
    with pytest.raises(TypeError, match="True, False or a function"):
        handcalc(ASCIIRenderer(), display="yes")


def test_jupyter_display_is_a_deprecated_alias(capsys):
    with pytest.warns(DeprecationWarning, match="use display=True"):
        decorate = handcalc(ASCIIRenderer(), jupyter_display=True)
    assert decorate(calc_display_body)(3) == 6
    assert "3 * 2" in capsys.readouterr().out
    with pytest.raises(TypeError, match="not both"):
        handcalc(ASCIIRenderer(), display=True, jupyter_display=True)


# --- A decorated function in a rendered script -----------------------------------

SCRIPT_WITH_DECORATOR = """\
from handcalcs import handcalc
from handcalcs.renderers import ASCIIRenderer

@handcalc(ASCIIRenderer())
def area(b, h):
    A = b * h
    return A

value, rendered = area(2, 3)
"""


@pytest.mark.parametrize(
    "line_values, prefix",
    [(True, ""), (False, ""), (True, "# hc: -y\n")],
    ids=["recorded", "plain-exec", "staged"],
)
def test_decorated_function_in_a_rendered_script(line_values, prefix):
    # @handcalc reads its function's source; HandCalcs registers the script's
    # source so it can (it raised "could not get source code").
    from handcalcs import HandCalcs, set_option

    set_option("line_values", line_values)
    try:
        out = HandCalcs(ASCIIRenderer())(prefix + SCRIPT_WITH_DECORATOR)
    finally:
        set_option("line_values", True)
    assert "A = b * h = 2 * 3 = 6" in out


def test_source_filenames_are_unique():
    from handcalcs.parsing.line_values import source_filename

    import linecache

    first, second = source_filename("a = 1\n"), source_filename("b = 2\n")
    assert first != second
    assert linecache.getlines(first) == ["a = 1\n"]


def test_docstring_is_prose_in_markdown():
    from handcalcs.renderers import MarkdownRenderer

    @handcalc(MarkdownRenderer())
    def area(b, h):
        """Area of a rectangle."""
        A = b * h
        return A

    _, out = area(2, 3)
    first = out.strip().split("\n\n")[0]
    assert first == "Area of a rectangle."
    assert "aligned} Area" not in out
