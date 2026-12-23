"""
``# hc: --dive``, phase 1: which lines dive (``parsing/dive.py``) and the calls
they make, recorded while the source runs (``line_values.CallRecord``).
"""
import sys
import textwrap

import pytest

from handcalcs import handcalc
from handcalcs.parsing import line_values
from handcalcs.parsing.commands import parse_commands
from handcalcs.parsing.dive import (
    call_names,
    code_body,
    dive_requests,
    dive_setting,
    parameters,
)
from handcalcs.parsing.line_values import run
from handcalcs.renderers import ASCIIRenderer


@pytest.fixture(params=["monitoring", "settrace"])
def backend(request, monkeypatch):
    """Run a test with sys.monitoring (3.12+) and with the sys.settrace fallback."""
    if request.param == "monitoring" and not hasattr(sys, "monitoring"):
        pytest.skip("sys.monitoring needs Python 3.12+")
    if request.param == "settrace":
        monkeypatch.setattr(line_values, "_free_tool_id", lambda monitoring: None)
    return request.param


def source(text: str) -> str:
    return textwrap.dedent(text).strip() + "\n"


# --- the command -----------------------------------------------------------------


@pytest.mark.parametrize(
    "comment, setting",
    [
        ("hc: --dive", True),
        ("hc: -d", True),
        ("hc: --dive capacity", frozenset({"capacity"})),
        ("hc: -d f g -m", frozenset({"f", "g"})),
        ("hc: -m", None),
    ],
)
def test_dive_flag(comment, setting):
    assert dive_setting(parse_commands(comment, comment[3:].split())) == setting


@pytest.mark.parametrize(
    "commands, setting",
    [({"dive": False}, False), ({"dive": True}, True), ({"dive": "f g"}, {"f", "g"})],
)
def test_dive_kwargs(commands, setting):
    assert dive_setting(commands) == setting


# --- which lines dive -------------------------------------------------------------


def test_inline_dive():
    src = source(
        """
        a = f(1)  # hc: --dive
        b = f(2)
        """
    )
    assert dive_requests(src) == {1: True}


def test_standalone_dive_until_turned_off():
    src = source(
        """
        a = f(1)
        # hc: --dive
        b = f(2)
        if b:
            c = f(3)
        # hc: dive = False
        d = f(4)
        """
    )
    assert dive_requests(src) == {3: True, 5: True}


def test_inline_setting_wins_over_standalone():
    src = source(
        """
        # hc: --dive
        a = f(1)  # hc: dive = False
        b = f(2)  # hc: --dive g
        """
    )
    assert dive_requests(src) == {3: frozenset({"g"})}


def test_dive_on_a_multiline_statement():
    src = source(
        """
        a = f(
            1,
        )  # hc: --dive
        """
    )
    assert dive_requests(src) == {1: True}


def test_call_names():
    import ast

    tree = ast.parse("M = beam.capacity(f(x), fs[0](y)) * g(z)")
    assert call_names(tree) == {"capacity", "f", "g"}


def test_dive_targets_narrowed_by_name():
    values = line_values.LineValues(
        source(
            """
            a = f(g(1))  # hc: --dive g
            b = f(g(1))  # hc: --dive
            c = 1 + 2  # hc: --dive
            """
        )
    )
    assert values.dives == {1: {"g"}, 2: {"f", "g"}}


# --- the body of a function ----------------------------------------------------------


def documented(a, b=2):
    """Adds."""
    # Sum
    c = a + b
    return c


def test_code_body_keeps_the_return_for_a_dive():
    body, offset = code_body(documented.__code__, drop_return=False)
    assert body == '"""Adds."""\n# Sum\nc = a + b\nreturn c'
    assert code_body(documented.__code__)[0] == '"""Adds."""\n# Sum\nc = a + b'


def star(a, *args, k=1, **kwargs):
    return a


def test_parameters():
    assert parameters(star.__code__) == ("a", "k", "args", "kwargs")


# --- recording ------------------------------------------------------------------------


def area(b, h):
    A = b * h
    return A


def stress(P, b, h=10):
    A = area(b, h)  # hc: --dive
    f = P / A
    return f


def counter():
    yield 1


def test_a_dived_call_is_recorded(backend):
    ns = {"area": area}
    values = run(source("x = 3\ny = area(x, 4)  # hc: --dive\nz = area(1, 1)"), ns)
    (call,) = values.calls(2)
    assert call.name == "area"
    assert call.arguments == {"b": 3, "h": 4}
    assert call.return_value == 12
    assert call.returned
    assert call.locals["A"] == 12
    # A final ``return A`` is left out: the body already shows A.
    assert call.source == "A = b * h"
    # The body's own lines, with the values of this call.
    assert call.values.values_after(1) == {"A": 12}
    assert values.calls(3) == []


def test_dives_nest(backend):
    ns = {"stress": stress}
    values = run("s = stress(100, 2)  # hc: --dive\n", ns)
    (outer,) = values.calls(1)
    assert outer.arguments == {"P": 100, "b": 2, "h": 10}
    (inner,) = outer.values.calls(1)
    assert inner.name == "area"
    assert inner.arguments == {"b": 2, "h": 10}
    assert inner.return_value == 20


def test_without_dive_the_callee_is_not_opened(backend):
    ns = {"stress": stress}
    values = run("s = stress(100, 2)\n", ns)
    assert values.children == {}


def test_a_function_called_before_on_a_plain_line(backend):
    # With sys.monitoring, the first (unrecorded) call must not switch off
    # the function for good.
    ns = {"area": area}
    values = run("a = area(1, 2)\nb = area(3, 4)  # hc: --dive\n", ns)
    assert [call.arguments for call in values.calls(2)] == [{"b": 3, "h": 4}]


def test_a_nested_dive_target_called_before_its_dive(backend):
    # 'area' is first named by a dive inside 'stress', after it already ran.
    ns = {"area": area, "stress": stress}
    values = run("a = area(1, 2)\ns = stress(100, 2)  # hc: --dive\n", ns)
    (outer,) = values.calls(2)
    assert [call.arguments for call in outer.values.calls(1)] == [{"b": 2, "h": 10}]


def test_each_call_on_a_line_in_order(backend):
    ns = {"area": area}
    values = run("t = area(1, 2) + area(3, 4)  # hc: --dive\n", ns)
    assert [call.return_value for call in values.calls(1)] == [2, 12]


def test_a_loop_keeps_the_last_pass(backend):
    ns = {"area": area}
    values = run("for i in range(3):\n    y = area(i, 2)  # hc: --dive\n", ns)
    assert [call.arguments for call in values.calls(2)] == [{"b": 2, "h": 2}]


def test_named_dive_only_opens_that_function(backend):
    ns = {"area": area, "stress": stress}
    values = run("y = stress(area(1, 2), 2)  # hc: --dive area\n", ns)
    assert [call.name for call in values.calls(1)] == ["area"]


def test_operators_are_not_dived_into(backend):
    class Scaled:
        def __init__(self, v):
            self.v = v

        def __mul__(self, other):
            return self.v * other

    ns = {"Scaled": Scaled, "area": area}
    values = run("y = Scaled(2) * area(3, 4)  # hc: --dive\n", ns)
    assert [call.name for call in values.calls(1)] == ["area"]


def test_builtins_and_generators_have_nothing_to_dive_into(backend):
    ns = {"counter": counter}
    values = run("y = max(1, 2)  # hc: --dive\nz = list(counter())  # hc: --dive\n", ns)
    assert values.children == {}


def test_recursion(backend):
    src = source(
        """
        def fact(n):
            if n <= 1:
                return 1
            return n * fact(n - 1)  # hc: --dive
        y = fact(3)  # hc: --dive
        """
    )
    values = run(src, {})
    (three,) = values.calls(5)
    (two,) = three.values.calls(3)
    (one,) = two.values.calls(3)
    assert (three.arguments, two.arguments, one.arguments) == (
        {"n": 3},
        {"n": 2},
        {"n": 1},
    )
    assert one.values.calls(3) == []
    assert three.return_value == 6


def test_a_function_defined_in_the_source(backend):
    src = source(
        """
        def double(x):
            y = 2 * x
            return y
        d = double(4)  # hc: --dive
        """
    )
    (call,) = run(src, {}).calls(4)
    assert call.source == "y = 2 * x"
    assert call.return_value == 8


def test_a_method(backend):
    class Beam:
        def __init__(self, L):
            self.L = L

        def moment(self, w):
            M = w * self.L**2 / 8
            return M

    ns = {"beam": Beam(4)}
    (call,) = run("M = beam.moment(2)  # hc: --dive\n", ns).calls(1)
    assert call.arguments == {"self": ns["beam"], "w": 2}
    assert call.return_value == 4


def test_a_raising_call_is_kept(backend):
    def boom(x):
        y = x / 0
        return y

    ns = {"boom": boom}
    values = line_values.LineValues("try:\n    z = boom(1)  # hc: --dive\nexcept ZeroDivisionError:\n    z = 0\n")
    code = compile(values.source, line_values.source_filename(values.source), "exec")
    with line_values.recording(values, lambda frame: frame.f_code is code):
        exec(code, ns)
    (call,) = values.calls(2)
    assert call.arguments == {"x": 1}
    if backend == "monitoring":
        assert not call.returned


@handcalc(ASCIIRenderer())
def decorated_stress(P, b):
    f = P / area(b, 5)  # hc: --dive
    return f


def test_dive_in_a_decorated_function(backend, monkeypatch):
    seen = []
    original = line_values._Session.start

    def start(self, frame):
        entry = original(self, frame)
        if entry is not None and entry.record is not None:
            seen.append(entry.record)
        return entry

    monkeypatch.setattr(line_values._Session, "start", start)
    value, _ = decorated_stress(100, 2)
    assert value == 10
    assert [(call.name, call.arguments) for call in seen] == [
        ("area", {"b": 2, "h": 5})
    ]


def test_recording_twice(backend):
    ns = {"area": area}
    run("a = area(1, 2)\n", ns)
    values = run("b = area(3, 4)  # hc: --dive\n", ns)
    assert len(values.calls(1)) == 1


def test_conditional_dives_are_requested_and_their_conditions_kept():
    from handcalcs.parsing.dive import dive_conditions

    src = source(
        """
        a = f(1)  # hc: --dive a > 1
        # hc: --dive x == 2
        b = f(2)
        c = f(3)  # hc: --dive
        d = f(4)
        """
    )
    assert dive_requests(src) == {1: True, 3: True, 4: True, 5: True}
    assert dive_conditions(src) == {1: ("a > 1", None), 3: ("x == 2", 3), 5: ("x == 2", 3)}
