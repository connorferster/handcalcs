"""
Tests for the Jupyter interface (``%%render``, ``%render`` and ``%hc_default_renderer``), run in
a real IPython ``InteractiveShell``. The interface registers its magics on the
active shell at import, so the module is imported after the shell is created.
"""

import importlib
import re
import sys

import pytest

IPython = pytest.importorskip("IPython")
from IPython.core.interactiveshell import InteractiveShell
from IPython.utils.capture import capture_output

from handcalcs import config
from handcalcs.renderers import LatexRenderer, MarkdownRenderer

CELL = "a = 2\nb = 3\nif a < b:\n    c = a + b\n"
INPUT_CELL = "a = 2\nb = 3\nc = a + b\n"


@pytest.fixture(scope="module")
def shell():
    shell = InteractiveShell.instance()
    sys.modules.pop("handcalcs.interfaces.jupyter", None)
    jupyter = importlib.import_module("handcalcs.interfaces.jupyter")
    yield shell, jupyter
    sys.modules.pop("handcalcs.interfaces.jupyter", None)
    InteractiveShell.clear_instance()


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HANDCALCS_CONFIG", str(tmp_path / "config.json"))
    config.reset_config()
    yield
    config.reset_config()


def render_cell(shell, cell: str = CELL) -> dict:
    """Run ``%%render`` on a cell and return the data of its one display output."""
    with capture_output() as captured:
        shell.run_cell_magic("render", "", cell)
    assert len(captured.outputs) == 1
    return captured.outputs[0].data


def test_render_defaults_to_markdown(shell):
    ip, _ = shell
    data = render_cell(ip)
    assert set(data) >= {"text/markdown"}
    markdown = data["text/markdown"]
    assert "> $$\\begin{aligned} c &= a + b" in markdown
    assert "\\begin{list}" not in markdown
    # The cell still ran in the user namespace.
    assert ip.user_ns["c"] == 5


def test_hc_default_renderer_sets_jupyter_renderer_only(shell):
    ip, _ = shell
    ip.run_line_magic("hc_default_renderer", "latex")
    assert config.get_option("jupyter_renderer") == "latex"
    assert config.get_option("default_renderer") == "ascii"
    data = render_cell(ip)
    assert "text/latex" in data
    assert "\\begin{list}" in data["text/latex"]


def test_hc_default_renderer_rejects_unknown_name(shell):
    ip, _ = shell
    with pytest.raises(ValueError, match="No renderer named 'ghost'"):
        ip.run_line_magic("hc_default_renderer", "ghost")
    assert config.get_option("jupyter_renderer") == "markdown"


def test_display_class_follows_nearest_builtin_ancestor(shell):
    _, jupyter = shell

    class MyMarkdown(MarkdownRenderer):
        name = "my_markdown_for_display_test"

    class MyLatex(LatexRenderer):
        pass

    assert jupyter.display_class_for(MyMarkdown) is jupyter.Markdown
    assert jupyter.display_class_for(MyLatex) is jupyter.Latex
    assert jupyter.display_class_for(MarkdownRenderer) is jupyter.Markdown


def run_cell(shell, cell: str):
    """Run a cell and return its result and the data of each display output."""
    with capture_output() as captured:
        result = shell.run_cell(cell)
    return result, [output.data for output in captured.outputs]


def test_line_magic_renders_only_its_line(shell):
    ip, _ = shell
    result, outputs = run_cell(ip, "a = 2\nb = 3\n%render c = a * b\nd = c + 1\n")
    assert result.success
    assert len(outputs) == 1
    assert outputs[0]["text/markdown"] == (
        "$$\\begin{aligned} c &= a \\cdot b = 2 \\cdot 3 = 6 \\end{aligned}$$\n"
    )
    # The line ran in the user namespace, and so did the rest of the cell.
    assert ip.user_ns["c"] == 6
    assert ip.user_ns["d"] == 7


def test_line_magic_reads_trailing_comment_command(shell):
    ip, _ = shell
    _, outputs = run_cell(ip, "a = 2\nb = 3\n%render c = a * b  # hc: -f .2f\n")
    assert "= 6.00" in outputs[0]["text/markdown"]


def test_line_magic_in_a_loop_renders_each_pass(shell):
    ip, _ = shell
    _, outputs = run_cell(ip, "b = 3\nfor i in range(2):\n    %render e = i * b\n")
    assert [o["text/markdown"].count("= 0 \\cdot 3") for o in outputs] == [1, 0]
    assert "= 1 \\cdot 3 = 3" in outputs[1]["text/markdown"]


def test_line_magic_uses_jupyter_renderer(shell):
    ip, _ = shell
    ip.run_line_magic("hc_default_renderer", "latex")
    _, outputs = run_cell(ip, "a = 2\n%render c = a + 1\n")
    assert "text/latex" in outputs[0]


def test_line_magic_refuses_function_body(shell):
    ip, jupyter = shell
    with pytest.raises(jupyter.UsageError, match="inside a function"):
        jupyter.render_line("x = 1", {"a": 1})


def test_line_magic_needs_code(shell):
    ip, jupyter = shell
    with pytest.raises(jupyter.UsageError, match="needs a line of code"):
        ip.run_line_magic("render", "  ")


def test_bare_expression_shows_its_result(shell):
    # #54: a cell (or a %render line) that is just an expression shows its result.
    ip, _ = shell
    assert render_cell(ip, "2 + 2\n")["text/markdown"] == (
        "$$\\begin{aligned} 2 + 2 &= 4 \\end{aligned}$$\n"
    )
    _, outputs = run_cell(ip, "a = 2\n%render a * 3\n")
    assert "a \\cdot 3 &= 2 \\cdot 3 = 6" in outputs[0]["text/markdown"]


def render_cell_with(shell, line: str, cell: str) -> dict:
    """Run ``%%render <line>`` on a cell and return the data of its one display output."""
    with capture_output() as captured:
        shell.run_cell_magic("render", line, cell)
    assert len(captured.outputs) == 1
    return captured.outputs[0].data


def test_render_with_inputs(shell):
    ip, _ = shell
    ip.user_ns["case"] = {"a": 7}
    markdown = render_cell_with(ip, "inputs=case", INPUT_CELL)["text/markdown"]
    assert "a &= 7" in markdown
    assert "c &= a + b = 7 + 3 = 10" in markdown
    assert ip.user_ns["c"] == 10


def test_render_with_inputs_expression_and_options(shell):
    ip, _ = shell
    ip.user_ns["cases"] = [{"a": 1}, {"a": 4, "unused": 0}]
    markdown = render_cell_with(ip, "inputs=cases[1], strict=False", INPUT_CELL)[
        "text/markdown"
    ]
    assert "c &= a + b = 4 + 3 = 7" in markdown
    markdown = render_cell_with(
        ip, "inputs={'b': 5}, allow_computed=True", "a = 2\nb = a * 3\nc = a + b\n"
    )["text/markdown"]
    assert "c &= a + b = 2 + 5 = 7" in markdown


def test_render_with_quantity_input(shell):
    ip, _ = shell
    pint = pytest.importorskip("pint")
    ip.user_ns["case"] = {"L": pint.UnitRegistry().Quantity(8000, "mm")}
    cell = "import pint\nureg = pint.UnitRegistry()\nm = ureg.m\nL = 6 * m\nA = L**2\n"
    markdown = render_cell_with(ip, "inputs=case", cell)["text/markdown"]
    assert "L &= 8" in markdown
    assert ip.user_ns["A"].magnitude == 64
    assert "__hc_input__" not in ip.user_ns


def test_render_with_inputs_errors(shell):
    ip, jupyter = shell
    ip.user_ns["case"] = {"z": 1}
    with pytest.raises(KeyError, match="'z'"):
        ip.run_cell_magic("render", "inputs=case", CELL)
    with pytest.raises(jupyter.UsageError, match="does not take 'input'"):
        ip.run_cell_magic("render", "input=case", CELL)
    with pytest.raises(jupyter.UsageError, match="needs inputs="):
        ip.run_cell_magic("render", "strict=False", CELL)
    with pytest.raises(jupyter.UsageError, match="must be a dict"):
        ip.run_cell_magic("render", "inputs=[1]", CELL)
    with pytest.raises(jupyter.UsageError, match="keyword arguments"):
        ip.run_cell_magic("render", "inputs=case strict=False", CELL)


def test_render_ignores_words_without_arguments(shell):
    # v1 options such as `%%render params` are ignored, as before.
    ip, _ = shell
    with capture_output() as captured:
        ip.run_cell_magic("render", "params", CELL)
    assert "c &= a + b" in captured.outputs[0].data["text/markdown"]


# -- errors in the cell -------------------------------------------------------
# The cell runs with its output captured (only the render is shown), so an error
# must be raised again; otherwise the cell shows nothing at all (B5).


@pytest.mark.parametrize(
    "cell, error",
    [
        ("g = undefined_name + 1\n", NameError),
        ("k = 1 / 0\n", ZeroDivisionError),
        ("k = = 1\n", SyntaxError),
    ],
)
def test_error_in_the_cell_is_raised(shell, cell, error):
    ip, _ = shell
    with capture_output() as captured:
        with pytest.raises(error):
            ip.run_cell_magic("render", "", cell)
    assert not captured.outputs  # nothing is rendered


def test_error_in_the_cell_fails_the_cell(shell):
    ip, _ = shell
    result, outputs = run_cell(ip, "%%render\ng = undefined_name + 1\n")
    assert not result.success
    assert isinstance(result.error_in_exec, NameError)
    assert not outputs


def test_error_with_inputs_is_raised(shell):
    ip, _ = shell
    ip.user_ns["case"] = {"a": 0}
    with pytest.raises(ZeroDivisionError):
        ip.run_cell_magic("render", "inputs=case", "a = 2\nc = 1 / a\n")
    assert "__hc_input__" not in ip.user_ns


# -- each line's own values (B2, B3) ------------------------------------------


def test_cell_lines_show_their_own_values(shell):
    ip, _ = shell
    markdown = render_cell(ip, "a = 2\nb = a * 3\na = 10\n")["text/markdown"]
    assert "a &= 2" in markdown
    assert "b &= a \\cdot 3 = 2 \\cdot 3 = 6" in markdown


def test_cell_shows_the_branch_that_ran(shell):
    ip, _ = shell
    cell = "x = 5\nif x > 3:\n    x = 1\n    y = 2\nelse:\n    y = 3\n"
    markdown = render_cell(ip, cell)["text/markdown"]
    assert "y &= 2" in markdown
    assert "Otherwise" not in markdown


def test_cell_calling_a_function_defined_in_it(shell):
    ip, _ = shell
    cell = "def f(v):\n    w = v * 100\n    return w\nr = f(2)\nr = r + 1\n"
    markdown = render_cell(ip, cell)["text/markdown"]
    assert "r &= \\operatorname{f}\\left(2\\right) = 200" in markdown
    assert "r &= r + 1 = 200 + 1 = 201" in markdown


def test_cell_with_inputs_shows_its_own_values(shell):
    ip, _ = shell
    ip.user_ns["case"] = {"a": 7}
    markdown = render_cell_with(ip, "inputs=case", "a = 2\nb = a + 1\na = 0\n")[
        "text/markdown"
    ]
    assert "a &= 7" in markdown
    assert "b &= a + 1 = 7 + 1 = 8" in markdown


def test_cell_without_line_values(shell):
    ip, _ = shell
    config.set_option("line_values", False)
    markdown = render_cell(ip, "a = 2\nb = a * 3\na = 10\n")["text/markdown"]
    assert "b &= a \\cdot 3 = 10 \\cdot 3 = 6" in markdown


# --- %%render destination= ---


def test_render_destination_writes_the_file_and_shows_its_path(shell, tmp_path):
    ip, _ = shell
    path = tmp_path / "calc.md"
    data = render_cell_with(ip, f"destination={str(path)!r}", INPUT_CELL)
    assert data == {"text/plain": f"Rendered to {path}"}
    assert "c &= a + b = 2 + 3 = 5" in path.read_text(encoding="utf-8")
    assert ip.user_ns["c"] == 5


def test_render_destination_with_inputs(shell, tmp_path):
    ip, _ = shell
    ip.user_ns["case"] = {"a": 7}
    ip.user_ns["out"] = tmp_path / "case.md"
    data = render_cell_with(ip, "inputs=case, destination=out", INPUT_CELL)
    assert data == {"text/plain": f"Rendered to {tmp_path / 'case.md'}"}
    assert "c &= a + b = 7 + 3 = 10" in (tmp_path / "case.md").read_text("utf-8")


def test_render_destination_uses_the_jupyter_renderer(shell, tmp_path):
    ip, _ = shell
    ip.run_line_magic("hc_default_renderer", "latex")
    path = tmp_path / "calc.tex"
    render_cell_with(ip, f"destination={str(path)!r}", INPUT_CELL)
    assert path.read_text(encoding="utf-8").startswith(LatexRenderer.preamble)


# --- %%source: print the rendered text instead of displaying it ---


def source_cell(shell, line: str, cell: str = INPUT_CELL) -> str:
    """Run ``%%source <line>`` on a cell; return what it printed (no display)."""
    with capture_output() as captured:
        shell.run_cell_magic("source", line, cell)
    assert captured.outputs == []
    return captured.stdout


def test_source_prints_the_session_renderers_text(shell):
    ip, _ = shell
    assert source_cell(ip, "") == (
        "$$\\begin{aligned} a &= 2 \\\\ b &= 3 \\\\ "
        "c &= a + b = 2 + 3 = 5 \\end{aligned}$$\n"
    )
    assert ip.user_ns["c"] == 5


def test_source_latex_is_v1_tex(shell):
    ip, _ = shell
    out = source_cell(ip, "latex")
    assert out.startswith("\\providecommand{\\hcfit}") and "c &= a + b = 2 + 3 = 5" in out
    # The session's renderer is unchanged.
    assert config.get_option("jupyter_renderer") == "markdown"


def test_source_with_inputs_and_a_renderer(shell):
    ip, _ = shell
    ip.user_ns["case"] = {"a": 10}
    assert "c = a + b = 10 + 3 = 13" in source_cell(ip, "ascii, inputs=case")
    out = source_cell(ip, 'renderer="ascii", inputs=case, strict=False')
    assert "c = a + b = 10 + 3 = 13" in out


def test_source_line_magic(shell):
    ip, _ = shell
    with capture_output() as captured:
        result = ip.run_cell("a = 2\n%source c = a * 4\n")
    assert result.success and captured.outputs == []
    assert "c &= a \\cdot 4 = 2 \\cdot 4 = 8" in captured.stdout


@pytest.mark.parametrize(
    "line, message",
    [
        ("ghost", "No renderer named 'ghost'"),
        ('destination="c.tex"', "use %%render to write a file"),
        ("excel", "produces a ExcelWorkbook"),
    ],
)
def test_source_errors(shell, line, message):
    ip, jupyter = shell
    with pytest.raises(jupyter.UsageError, match=re.escape(message)):
        ip.run_cell_magic("source", line, INPUT_CELL)


# --- # hc: -y (SymPy substitution) in %%render ---


def test_render_substitutes_a_sympy_expression(shell):
    sp = pytest.importorskip("sympy")
    ip, _ = shell
    ip.user_ns.update(f=sp.integrate(sp.Symbol("a") ** 2, sp.Symbol("a")))
    data = render_cell(ip, "a = 3\nx = f  # hc: -y\ny = x + 1\n")
    markdown = data["text/markdown"]
    assert "x &= \\frac{a^{3}}{3} = \\frac{3^{3}}{3} = 9" in markdown
    assert ip.user_ns["x"] == 9 and ip.user_ns["y"] == 10


def test_render_sympy_errors_are_usage_errors(shell):
    sp = pytest.importorskip("sympy")
    ip, jupyter = shell
    ip.user_ns.update(f=sp.Symbol("a") + sp.Symbol("q"))
    with pytest.raises(jupyter.UsageError, match="'q', which has no value"):
        ip.run_cell_magic("render", "", "a = 3\nx = f  # hc: -y\n")
    with pytest.raises(jupyter.UsageError, match="inputs="):
        ip.run_cell_magic("render", "inputs={'a': 1}", "a = 3\nx = f  # hc: -y\n")


def test_render_sympy_error_in_the_cell_is_raised(shell):
    sp = pytest.importorskip("sympy")
    ip, _ = shell
    ip.user_ns.update(f=sp.Symbol("a") * 2)
    with pytest.raises(ZeroDivisionError):
        ip.run_cell_magic("render", "", "a = 1 / 0\nx = f  # hc: -y\n")


def test_line_magic_substitutes_a_sympy_expression(shell):
    sp = pytest.importorskip("sympy")
    ip, _ = shell
    ip.user_ns.update(f=sp.Symbol("a") * 3)
    _, outputs = run_cell(ip, "a = 2\n%render x = f  # hc: -y\n")
    assert "x &= 3 \\cdot a = 3 \\cdot 2 = 6" in outputs[0]["text/markdown"]
    assert ip.user_ns["x"] == 6


# --- IPython syntax inside a %%render cell ------------------------------------


def test_line_magic_in_render_cell_runs_but_is_not_rendered(shell):
    ip, _ = shell
    result, outputs = run_cell(ip, "%%render\na = 2\n%time b = a * 3\nc = b + 1\n")
    assert result.success
    assert ip.user_ns["b"] == 6
    assert outputs[-1]["text/markdown"] == (
        "$$\\begin{aligned} a &= 2 \\\\ c &= b + 1 = 6 + 1 = 7 \\end{aligned}$$\n"
    )


def test_shell_command_in_render_cell_is_not_rendered(shell):
    ip, _ = shell
    result, outputs = run_cell(ip, "%%render\na = 2\n!true\nc = a + 1\n")
    assert result.success
    assert "c &= a + 1" in outputs[-1]["text/markdown"]
    assert "true" not in outputs[-1]["text/markdown"]


def test_line_magic_as_a_block_body(shell):
    # An empty line would leave the 'if' with no body; it becomes 'pass'.
    ip, jupyter = shell
    cell = "a = 2\nif a > 1:\n    %who\nc = a + 1\n"
    assert jupyter.without_ipython_lines(cell) == (
        "a = 2\nif a > 1:\n    pass\nc = a + 1\n"
    )
    result, outputs = run_cell(ip, "%%render\n" + cell)
    assert result.success
    assert "c &= a + 1" in outputs[-1]["text/markdown"]


def test_plain_python_cell_is_unchanged(shell):
    _, jupyter = shell
    assert jupyter.without_ipython_lines(CELL) == CELL
    indented = "    a = 1\n    b = 2\n"
    assert jupyter.without_ipython_lines(indented) == indented


def test_line_magic_with_inputs_is_refused(shell):
    ip, _ = shell
    ip.user_ns["case"] = {"a": 5}
    result, _ = run_cell(ip, "%%render inputs=case\na = 2\n%who\nc = a + 1\n")
    assert not result.success
    assert "can't be combined with inputs=" in str(result.error_in_exec)


def test_source_magic_skips_line_magics(shell):
    ip, _ = shell
    with capture_output() as captured:
        ip.run_cell("%%source\na = 2\n%who\nc = a + 1\n")
    assert "c &= a + 1" in captured.stdout
    assert "who" not in captured.stdout


def test_dive_into_a_function_from_an_earlier_cell(shell):
    ip, _ = shell
    ip.run_cell("def area(b, h):\n    A = b * h\n    return A\n")
    markdown = render_cell(ip, "x = 3\ny = area(x, 4)  # hc: --dive\n")["text/markdown"]
    assert "Calculating $\\operatorname{area}\\left(x \\rightarrow b, 4 \\rightarrow h\\right)$:" in markdown
    assert "A &= b \\cdot h" in markdown


def test_dive_into_a_function_defined_in_the_cell(shell):
    ip, _ = shell
    markdown = render_cell(
        ip, "def double(z):\n    w = 2 * z\n    return w\nv = double(5)  # hc: --dive\n"
    )["text/markdown"]
    assert "Calculating $\\operatorname{double}" in markdown
    assert "w &= 2 \\cdot z" in markdown
