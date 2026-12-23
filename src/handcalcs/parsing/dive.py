"""
``# hc: --dive``: render the bodies of the functions a line calls.

A line marked ``# hc: --dive`` (or ``-d``) shows, before itself, the calculation
inside each function it calls, with the values of that call. A function's own
``--dive`` lines open the functions they call, so the comments set the depth.

This module reads which lines dive, and into which functions, from the source
alone (``dive_targets``), and finds a function's body source from its code object
(``code_body``). The calls are recorded while the source runs (see
``line_values.recording``) and rendered by the parser as ``DiveBlock`` nodes.

Which calls a line dives into: the calls written on it, matched by the name
written (``f(x)``, ``beam.capacity()``) against the name of the function that
runs. ``--dive name ...`` narrows them to the named functions. A call that runs
no Python code of its own (a builtin, a numpy ufunc) has nothing to dive into.
"""

from __future__ import annotations

import ast
import inspect
import io
import textwrap
import tokenize
from types import CodeType
from typing import Optional, Union

from .commands import CommentCommandError, parse_commands
from .comment_parser import is_comment_command, parse_kwargs, split_commands

# The statements a dive applies to: their calls are the line's calls.
DIVE_STATEMENTS = (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Expr, ast.Return)

# Code that runs later than its call (or not as a calculation) is never dived into.
NOT_DIVABLE_FLAGS = (
    inspect.CO_GENERATOR | inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR
)

# A dive setting: None (not set), False (off), True (every call on the line) or
# the names of the functions to dive into.
DiveSetting = Optional[Union[bool, frozenset]]


def dive_setting(commands: Optional[dict]) -> DiveSetting:
    """
    The dive setting of a parsed ``# hc:`` command: ``--dive`` (or ``dive =
    True``) dives into every call, ``--dive f g`` (or ``dive = "f g"``) into
    those functions, ``dive = False`` ends a standalone dive. None if the
    command doesn't mention it.
    """
    if not commands:
        return None
    value = commands.get("dive")
    if value is None:
        return None
    if value is False:
        return False
    if value is True:
        return True
    if isinstance(value, str):
        value = value.split()
    names = frozenset(value)
    return names if names else True


def comment_commands(comment: str) -> Optional[dict]:
    """
    The commands of a ``# hc:`` comment (``comment`` as tokenized, ``#``
    included), or None if it isn't one or can't be parsed (the parser reports
    an invalid command when it reaches it).
    """
    stripped = comment.lstrip("# ")
    if not is_comment_command(stripped):
        return None
    try:
        try:
            return parse_kwargs(stripped)
        except (SyntaxError, NameError):
            return parse_commands(stripped, split_commands(stripped))
    except CommentCommandError:
        return None


def call_names(node: ast.AST) -> frozenset:
    """
    The names of the functions called in ``node``, as written: ``f`` for
    ``f(x)`` and ``capacity`` for ``beam.capacity()``. A call of something
    else (``fs[0](x)``) has no name and is never dived into.
    """
    names = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Name):
                names.add(sub.func.id)
            elif isinstance(sub.func, ast.Attribute):
                names.add(sub.func.attr)
    return frozenset(names)


def dive_statements(body: list) -> list:
    """The statements in ``body`` (at any depth) a dive applies to."""
    found = []
    for stmt in body:
        if isinstance(stmt, DIVE_STATEMENTS):
            found.append(stmt)
        for field in ("body", "orelse", "finalbody"):
            inner = getattr(stmt, field, None)
            if isinstance(inner, list) and inner and isinstance(inner[0], ast.stmt):
                found.extend(dive_statements(inner))
        for handler in getattr(stmt, "handlers", []):
            found.extend(dive_statements(handler.body))
        for case in getattr(stmt, "cases", []):
            found.extend(dive_statements(case.body))
    return found


def dive_requests(source: str, tree: Optional[ast.Module] = None) -> dict:
    """
    The dive setting of each statement that dives, by its first line: True or
    the names given to ``--dive``. An inline command applies to its own
    statement; a standalone one to the statements after it, in the source's
    order, until ``# hc: dive = False``. An inline setting wins over a
    standalone one for its line. A conditional dive (``--dive M_f > 0``) is
    requested here whatever its condition: see ``dive_conditions``.
    """
    return dive_scan(source, tree)[0]


def dive_conditions(source: str, tree: Optional[ast.Module] = None) -> dict:
    """
    The condition of each statement whose dive has one (``--dive M_f > 0``), by
    its first line: ``(condition, at)``. ``at`` is None for an inline command,
    decided with the values just after its statement ran; for a standalone one,
    the first line of the statement after the comment, decided with the values
    just before that statement ran (as ``-s M_f > 0`` is).
    """
    return dive_scan(source, tree)[1]


def dive_scan(source: str, tree: Optional[ast.Module] = None) -> tuple[dict, dict]:
    """``dive_requests`` and ``dive_conditions`` of ``source``, in one pass."""
    if "hc:" not in source:
        return {}, {}
    if tree is None:
        tree = ast.parse(source)
    tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    trivia = {
        tokenize.COMMENT,
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.ENCODING,
        tokenize.ENDMARKER,
    }
    code_rows = {tok.start[0] for tok in tokens if tok.type not in trivia}
    # A command's setting and its condition (None if it has none).
    standalone: dict[int, tuple[DiveSetting, Optional[str]]] = {}
    inline: dict[int, tuple[DiveSetting, Optional[str]]] = {}
    for tok in tokens:
        if tok.type != tokenize.COMMENT or "hc:" not in tok.string:
            continue
        commands = comment_commands(tok.string)
        setting = dive_setting(commands)
        if setting is None:
            continue
        row = tok.start[0]
        condition = commands.get("dive_condition") if setting else None
        (inline if row in code_rows else standalone)[row] = (setting, condition)
    if not standalone and not inline:
        return {}, {}
    # Where a standalone command's condition is decided: the first statement after it.
    starts = sorted(
        node.lineno for node in ast.walk(tree) if isinstance(node, ast.stmt)
    )
    events = [
        (row, setting, condition, next((s for s in starts if s > row), None))
        for row, (setting, condition) in sorted(standalone.items())
    ]
    requests, conditions = {}, {}
    current: tuple = (False, None, None)
    next_event = 0
    for stmt in sorted(dive_statements(tree.body), key=lambda s: s.lineno):
        while next_event < len(events) and events[next_event][0] < stmt.lineno:
            current = events[next_event][1:]
            next_event += 1
        setting, condition, at = current
        for row in range(stmt.lineno, stmt.end_lineno + 1):
            if row in inline:
                (setting, condition), at = inline[row], None
        if setting:
            requests[stmt.lineno] = setting
            if condition is not None:
                conditions[stmt.lineno] = (condition, at)
    return requests, conditions


def dive_targets(requests: dict, tree: ast.Module) -> dict:
    """
    The names of the functions each diving statement dives into, by its first
    line: the calls written on it, narrowed to the names its ``--dive`` gave.
    """
    statements = {stmt.lineno: stmt for stmt in dive_statements(tree.body)}
    targets = {}
    for line, setting in requests.items():
        names = call_names(statements[line])
        if setting is not True:
            names &= setting
        if names:
            targets[line] = names
    return targets


def is_divable(code: CodeType) -> bool:
    """False for code that runs later than its call: generators and coroutines."""
    return not code.co_flags & NOT_DIVABLE_FLAGS


def code_body(
    code: CodeType, docstring: bool = True, drop_return: bool = True
) -> tuple[str, int]:
    """
    The source of the body of the function whose code is ``code``, dedented,
    without its decorators and ``def`` line, and the number to add to a line
    number of that source to give the line in the function's file.

    The comment lines directly above the first statement belong to the body (a
    heading or a note opening the calculation). A final ``return`` that only
    names values (``return M`` or ``return M, V``) is left out, since the body
    already shows them, unless ``drop_return=False``. ``inspect.getsource`` returns a nested function or a method
    still indented, so it is dedented before parsing.

    With ``docstring=False`` the docstring is left out too; the comment lines
    between it and the first statement are kept.

    Raises OSError or TypeError when the source can't be read.
    """
    source = textwrap.dedent(inspect.getsource(code))
    tree = ast.parse(source)
    node = next(
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == code.co_name
    )
    lines = source.splitlines()
    # ``getsource`` starts at the first line of the code object (its first
    # decorator, if any).
    file_offset = code.co_firstlineno - 1
    statements = node.body
    has_docstring = ast.get_docstring(node, clean=False) is not None
    if not docstring and has_docstring:
        statements = statements[1:]
    if not statements:
        # Nothing but a docstring.
        return "", file_offset + node.end_lineno
    first = statements[0]
    if first.lineno == node.lineno:
        # A one-line def (``def f(x): return x * 2``): the body shares the def line.
        body = "\n".join(ast.get_source_segment(source, stmt) for stmt in statements)
        return body, file_offset + node.lineno - 1
    # The comment lines directly above the first statement; the scan stops at the
    # def line, or at the end of a docstring that is left out.
    floor = node.body[0].end_lineno if statements is not node.body else node.lineno
    start = first.lineno - 1
    while start - 1 >= floor and lines[start - 1].lstrip().startswith("#"):
        start -= 1
    end = node.end_lineno
    last = statements[-1]
    if drop_return and len(statements) > 1 and returns_names_only(last):
        end = last.lineno - 1
    return textwrap.dedent("\n".join(lines[start:end])), file_offset + start


def returns_names_only(stmt: ast.stmt) -> bool:
    """True for ``return``, ``return M`` and ``return M, V``."""
    if not isinstance(stmt, ast.Return):
        return False
    if stmt.value is None:
        return True
    values = stmt.value.elts if isinstance(stmt.value, ast.Tuple) else [stmt.value]
    return all(isinstance(value, ast.Name) for value in values)


def returned_name(code: CodeType) -> Optional[str]:
    """
    The name the function of ``code`` returns at its end (``return M_r``), or
    None if it ends otherwise or its source can't be read.
    """
    try:
        source = textwrap.dedent(inspect.getsource(code))
        tree = ast.parse(source)
    except (OSError, TypeError, SyntaxError):
        return None
    for node in tree.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == code.co_name
        ):
            last = node.body[-1]
            if isinstance(last, ast.Return) and isinstance(last.value, ast.Name):
                return last.value.id
            return None
    return None


def parameters(code: CodeType) -> tuple[str, ...]:
    """The names of a function's parameters, in order (``*args``/``**kwargs`` last)."""
    count = code.co_argcount + code.co_kwonlyargcount
    if code.co_flags & inspect.CO_VARARGS:
        count += 1
    if code.co_flags & inspect.CO_VARKEYWORDS:
        count += 1
    return code.co_varnames[:count]
