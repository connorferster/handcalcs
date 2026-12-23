"""
``if_header = False`` (#420): an if/elif/else shows only the lines of the branch
that ran, without its "Since (...) is True:" or "Otherwise:" line, flush with
the lines around it.
"""
import textwrap

import pytest

from handcalcs import HandCalcs, handcalc, reset_option, set_option
from handcalcs.renderers import (
    ASCIIRenderer,
    HTMLRenderer,
    LatexRenderer,
    MarkdownRenderer,
)

CALC = textwrap.dedent(
    """\
    a = 1
    b = 2
    c = None
    if c is None:
        ret = a + b
    elif c > 10:
        ret = a - b
    else:
        ret = a + b * c
    d = ret * 2
    """
)
OFF = "# hc: if_header = False\n"


def ascii(source: str) -> str:
    return HandCalcs(ASCIIRenderer())(source)


def test_by_default_the_header_is_shown():
    assert "Since (c is None) -> (None is None) is True:" in ascii(CALC)


def test_the_branch_that_ran_is_shown_flush():
    out = ascii(OFF + CALC)
    assert "Since" not in out
    assert "\nret = a + b = 1 + 2 = 3\n" in out
    assert "a - b" not in out and "a + b * c" not in out


@pytest.mark.parametrize("c, shown", [(20, "ret = a - b"), (3, "ret = a + b * c")])
def test_an_elif_or_else_branch(c, shown):
    out = ascii(OFF + CALC.replace("c = None", f"c = {c}"))
    assert f"\n{shown}" in out
    assert "Since" not in out and "Otherwise" not in out


def test_no_branch_ran():
    out = ascii(OFF + "a = 1\nif a > 5:\n    b = 2\nc = 3\n")
    assert "satisfied" not in out and "Since" not in out
    assert "b = 2" not in out
    assert "c = 3" in out


def test_nested_ifs_lose_every_header():
    out = ascii(
        OFF + "a = 1\nif a > 0:\n    if a < 5:\n        b = a * 2\n    else:\n        b = 0\n"
    )
    assert "Since" not in out
    assert "\nb = a * 2 = 1 * 2 = 2" in out


def test_a_standalone_setting_applies_until_changed():
    out = ascii(OFF + CALC + "# hc: if_header = True\nif d > 1:\n    e = d\n")
    assert out.count("Since") == 1
    assert "Since (d > 1) -> (6 > 1) is True:" in out


def test_inside_a_dived_function_only():
    out = ascii(
        textwrap.dedent(
            """\
            def my_function(a, b, c=None):
                # hc: if_header = False
                if c is None:
                    ret = a + b
                else:
                    ret = a + b * c
                return ret
            x = my_function(1, 2, 3)  # hc: --dive
            if x > 1:
                y = x
            """
        )
    )
    assert "Since (c is None)" not in out
    assert "    ret = a + b * c = 1 + 2 * 3 = 7" in out
    assert "Since (x > 1) -> (7 > 1) is True:" in out


@pytest.mark.parametrize("renderer", [LatexRenderer, MarkdownRenderer, HTMLRenderer])
def test_other_renderers(renderer):
    on = HandCalcs(renderer())(CALC)
    off = HandCalcs(renderer())(OFF + CALC)
    assert "Since" in on
    assert "Since" not in off
    assert "1 + 2" in off


def test_latex_branch_is_not_in_a_list():
    off = HandCalcs(LatexRenderer())(OFF + CALC)
    assert "\\begin{list}" not in off


def test_word():
    pytest.importorskip("docx")
    from handcalcs.renderers.word import WordRenderer

    document = HandCalcs(WordRenderer())(OFF + CALC)
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "Since" not in text


def test_set_option():
    set_option("if_header", False)
    try:
        assert "Since" not in ascii(CALC)
    finally:
        reset_option("if_header")
    assert "Since" in ascii(CALC)


def test_set_option_checks_the_type():
    with pytest.raises((TypeError, ValueError)):
        set_option("if_header", "no")


def test_decorator_render_context():
    @handcalc(ASCIIRenderer(), render_context={"if_header": False})
    def calc(a, b, c=None):
        if c is None:
            ret = a + b
        else:
            ret = a + b * c
        return ret

    value, out = calc(1, 2)
    assert value == 3
    assert "Since" not in out
    assert "ret = a + b = 1 + 2 = 3" in out


def test_command_line(tmp_path, capsys):
    from handcalcs.__main__ import main

    script = tmp_path / "calc.py"
    script.write_text(CALC)
    assert main([str(script), "--if-header", "False"]) == 0
    out = capsys.readouterr().out
    assert "Since" not in out
    assert "\nret = a + b" in out
