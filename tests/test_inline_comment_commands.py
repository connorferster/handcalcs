"""
A line can have a comment and a comment command (#401): the comment comes first and
the command after it, ``x = 1  # Unbraced length  # hc: -f .2f``, as
``find_inputs(..., detail=True)`` already reads it. The comment is shown as the
line's comment and the command applies to the line.
"""

import pytest

from handcalcs import HandCalcs, ASCIIRenderer
from handcalcs.parsing.comment_parser import split_trailing_command
from handcalcs.renderers.excel import ExcelRenderer


def render(source: str) -> str:
    return HandCalcs(ASCIIRenderer())(source)


@pytest.mark.parametrize(
    "comment, expected",
    [
        ("Unbraced length  # hc: -f .2f", ("Unbraced length", "hc: -f .2f")),
        ("Unbraced length #hc: -i", ("Unbraced length", "hc: -i")),
        ('Note # hc: mode = "ass sym"', ("Note", 'hc: mode = "ass sym"')),
        ("Unbraced length", ("Unbraced length", None)),
        ("hc: -f .2f", ("hc: -f .2f", None)),
        ("Item # 3 of 4", ("Item # 3 of 4", None)),
    ],
)
def test_split_trailing_command(comment, expected):
    assert split_trailing_command(comment) == expected


def test_flag_command_after_comment():
    assert render("x = 1 / 3  # One third  # hc: -f .2f\n") == (
        "x = 1 / 3 = 0.33 (One third)\n"
    )


def test_kwarg_command_after_comment():
    rendered = render('y = 2\nx = y / 3  # One third  # hc: mode = "ass res"\n')
    assert rendered.splitlines()[-1] == "x = 0.66667 (One third)"


def test_comment_values_are_filled():
    rendered = render("y = 2\nx = y * 3  # Three times {{y}}  # hc: -f .1f\n")
    assert rendered.splitlines()[-1] == "x = y * 3 = 2.0 * 3 = 6.0 (Three times 2)"


def test_hidden_line_with_comment():
    rendered = render("y = 2\nx = y * 3  # Hidden  # hc: -i\nz = 1\n")
    assert rendered == "y = 2\nz = 1\n"


def test_conditional_command_after_comment():
    source = (
        "y = 2\nx = y * 3  # Shown  # hc: -s x > 1\nz = 1  # Hidden  # hc: -i z == 1\n"
    )
    assert render(source) == "y = 2\nx = y * 3 = 2 * 3 = 6 (Shown)\n"


def test_grid_cell_keeps_comment():
    rendered = render("# hc: -g\na = 1  # first  # hc: -f .2f\nb = 2  # second\n")
    assert rendered.split() == ["a", "=", "1.00", "(first)", "b", "=", "2", "(second)"]


def test_command_alone_shows_no_comment():
    assert render("x = 1 / 3  # hc: -f .2f\n") == "x = 1 / 3 = 0.33\n"


def test_excel_row_has_the_comment():
    rows = HandCalcs(renderer=ExcelRenderer())(
        "a = 2  # length  # hc: -f .2f\nb = a * 3  # area  # hc: -f .1f\n"
    ).rows
    assert [(row.name, row.comment) for row in rows] == [("a", "length"), ("b", "area")]


def test_excel_description_kept_as_written_like_a_plain_comment():
    rows = HandCalcs(renderer=ExcelRenderer())(
        "y = 2\nx = y * 3  # plain {{y}}\nz = y * 3  # desc {{y}}  # hc: -f .2f\n"
    ).rows
    assert [row.comment for row in rows[1:]] == ["plain {{y}}", "desc {{y}}"]


def test_multiline_comment_on_last_row():
    rendered = render("a = 2\nb = 3\nc = a * b + a / b - a ** 2  # Long  # hc: -m\n")
    assert rendered.splitlines()[-3:] == [
        "c = a * b + a / b - a²",
        "  = 2 * 3 + 2 / 3 - 2²",
        "  = 2.6667 (Long)",
    ]


def test_condition_on_a_name_from_another_line():
    # ``limit`` changes after the lines: each condition uses its value at its line.
    source = (
        "limit = 5\n"
        "x = 2  # Shown  # hc: -s limit > 1\n"
        "y = 3  # Hidden  # hc: -i limit > 1\n"
        "limit = 0\n"
    )
    lines = [line.strip() for line in render(source).splitlines()]
    assert lines == ["limit = 5", "x = 2 (Shown)", "limit = 0"]


def test_dive_after_comment():
    source = (
        "def grape(kiwi, lemon=2):\n"
        "    melon = kiwi * lemon\n"
        "    return melon\n"
        "apple = 3\n"
        "berry = grape(apple)  # The grape  # hc: --dive\n"
    )
    assert render(source).splitlines() == [
        "apple = 3",
        "Calculating grape(apple → kiwi, lemon=2):",
        "    melon = kiwi * lemon = 3 * 2 = 6",
        "berry = grape(apple) = grape(3) = 6 (The grape)",
    ]


def test_sympy_after_comment():
    sp = pytest.importorskip("sympy")
    source = (
        "import sympy as sp\n"
        "a_s, b_s = sp.symbols('a b')\n"
        "f = a_s * b_s\n"
        "a = 2\nb = 3\n"
        "x = f  # The product  # hc: -y\n"
    )
    assert render(source).splitlines()[-1].strip() == (
        "x = a * b = 2 * 3 = 6 (The product)"
    )
