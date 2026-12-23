"""
The values of a source's variables statement by statement, recorded while it runs.

handcalcs runs the source once and shows the values the variables had. Taken
from the namespace after the whole source ran, a name assigned more than once
would show its final value on every line, and an ``if`` test would be evaluated
with values from after its branch ran. ``LineValues`` instead records, while the
source runs, the values just before and just after each statement (for a
statement in a loop, during the last pass that ran it). The parser reads each
line's values from there (see ``AST_Parser``).

The recording watches the lines of the source's own frames run (with
``sys.monitoring``, or ``sys.settrace`` before Python 3.12): a new line marks the
end of one statement and the start of the next. Only the names those two
statements use are recorded, and values are not copied: an object that is
changed in place later (``xs.append(4)``) shows its final state.

A call made on a ``# hc: --dive`` line is recorded too, in its own
``LineValues`` (a ``CallRecord`` in the caller's ``children``), and so are the
calls on its own ``--dive`` lines, at any depth (see ``parsing/dive.py``).
"""

from __future__ import annotations

import ast
import copy
import io
import itertools
import linecache
import re
import sys
import tokenize
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import CodeType, FrameType
from typing import Any, Callable, Iterator, Optional

from .commands import split_condition
from . import dive

# Compound statements and the part of each that is its header line(s).
HEADER_END = {
    ast.If: lambda node: node.test,
    ast.While: lambda node: node.test,
    ast.For: lambda node: node.iter,
    ast.AsyncFor: lambda node: node.iter,
}

# ``{{ ... }}`` in a comment, and the names in it.
JINJA_EXPRESSION = re.compile(r"{{(.*?)}}")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# A ``# hc:`` comment command, and its flags.
HC_COMMAND = re.compile(r"#+\s*hc:(.*)$")


@dataclass(slots=True)
class StatementValues:
    """
    The values of the names one statement uses, just ``before`` and just
    ``after`` it ran (for a statement in a loop, in the last pass). None when
    the statement did not run.
    """

    before: Optional[dict] = None
    after: Optional[dict] = None


class LineValues:
    """
    The values each statement of ``source`` ran with: ``statements`` maps the
    first line of each statement to its ``StatementValues``. ``line_offset`` is
    added to the source's line numbers to give the line numbers of the running
    code (for a function body taken from its file).
    """

    def __init__(self, source: str, line_offset: int = 0):
        tree = ast.parse(source)
        self.source = source
        self.line_offset = line_offset
        # Subtracted from a column of the running code to give the column in
        # 'source' (a dived function's body is dedented).
        self.column_offset = 0
        # For a dived function's body: the name its final ``return`` gives back
        # (left out of 'source'), or None.
        self.returns: Optional[str] = None
        # The line of the running code -> the first line (in 'source') of the
        # innermost statement on it.
        self.statement_of_line: dict[int, int] = {}
        self.loop_headers: set[int] = set()
        self._map_statements(tree.body)
        # The names the source assigns. Only these can change while it runs, so
        # only these are recorded: any other name has the same value on every
        # line as after the run.
        self.names, used = scan_names(tree)
        # The first line of each statement -> the names it uses that are recorded.
        self.statement_names: dict[int, frozenset] = {
            statement: frozenset() for statement in self.statement_of_line.values()
        }
        for line, name in used:
            statement = self.statement_of_line.get(line + line_offset)
            if statement is not None and name in self.names:
                self.statement_names[statement] |= {name}
        # Names in ``{{ }}`` in comments are recorded with every statement.
        self.comment_names = comment_names(source) & self.names
        self.statements: dict[int, StatementValues] = {}
        # ``# hc: --dive``: the setting of each statement that dives (True or the
        # names given), the condition of each one that has one (see
        # ``dive.dive_conditions``), and the names of the functions each one dives into.
        self.dive_requests, self.dive_conditions = dive.dive_scan(source, tree)
        self.dives: dict[int, frozenset] = dive.dive_targets(self.dive_requests, tree)
        # The first line of a diving statement -> the calls it made that were
        # dived into, in the order they started (for a statement in a loop, in
        # the last pass that made any).
        self.children: dict[int, list[CallRecord]] = {}
        self._child_entries: dict[int, int] = {}

    def fresh(self) -> "LineValues":
        """A copy with nothing recorded yet, for another call of the same body."""
        values = copy.copy(self)
        values.statements = {}
        values.children = {}
        values._child_entries = {}
        return values

    def add_call(self, statement: int, entry: int, record: "CallRecord") -> None:
        """
        Record a call that started while the statement on ``statement`` ran.
        ``entry`` numbers that run of the statement: the calls of an earlier
        run (an earlier pass of a loop) are replaced.
        """
        if self._child_entries.get(statement) != entry:
            self.children[statement] = []
            self._child_entries[statement] = entry
        self.children[statement].append(record)

    def calls(self, line: int) -> list:
        """The calls dived into by the statement starting on ``line``."""
        return self.children.get(line, [])

    def add_names(self, statement: int, names) -> None:
        """
        Also record ``names`` for the statement starting on ``statement``: a line
        rewritten before it runs (``# hc: -y``) uses names the source didn't show.
        Call it before the statement runs.
        """
        if statement in self.statement_names:
            self.statement_names[statement] |= frozenset(names) & self.names

    def values_before(self, line: int) -> Optional[dict]:
        """The values just before the statement starting on ``line`` ran."""
        values = self.statements.get(line)
        return values.before if values is not None else None

    def values_after(self, line: int) -> Optional[dict]:
        """The values just after the statement starting on ``line`` ran."""
        values = self.statements.get(line)
        return values.after if values is not None else None

    def _map_statements(self, body: list) -> None:
        for stmt in body:
            # A compound statement owns its header lines only; its body's lines
            # belong to the statements in it.
            header = HEADER_END.get(type(stmt))
            if header is not None:
                last = header(stmt).end_lineno
            elif hasattr(stmt, "body"):
                last = stmt.lineno
            else:
                last = stmt.end_lineno
            if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                self.loop_headers.add(stmt.lineno)
            for line in range(stmt.lineno, last + 1):
                self.statement_of_line.setdefault(line + self.line_offset, stmt.lineno)
            for field in ("body", "orelse", "finalbody"):
                inner = getattr(stmt, field, None)
                if isinstance(inner, list) and inner and isinstance(inner[0], ast.stmt):
                    self._map_statements(inner)
            for handler in getattr(stmt, "handlers", []):
                self._map_statements(handler.body)

    def recorder(self) -> tuple[Callable, Callable, list]:
        """
        The functions a recording calls, which run for every line of the source
        (so they keep their state in local variables):

        - ``on_line(code, line, frame=None)`` for a line event: a
          ``sys.monitoring`` LINE callback as it is, or called with the frame
          for a ``sys.settrace`` line event;
        - ``finish(frame)``, when a recorded frame returns;

        and the state they share, ``[statement, entry]``: the first line of the
        statement running and a number for this run of it.
        """
        statement_of_line = self.statement_of_line
        statement_names = self.statement_names
        comment_names = self.comment_names
        statements = self.statements
        loop_headers = self.loop_headers
        # The names recorded when one statement ends and the next starts: the
        # names of both (one snapshot is the end of one and the start of the other).
        transition_names: dict[tuple, tuple] = {}
        current = [None, 0]

        def on_line(code, line: int, frame: Optional[FrameType] = None) -> None:
            statement = statement_of_line.get(line)
            previous = current[0]
            if statement is None or statement == previous:
                # A line within the statement that is running records nothing.
                return
            if frame is None:
                # Called by sys.monitoring, from the source's frame.
                frame = sys._getframe(1)
            key = (previous, statement)
            names = transition_names.get(key)
            if names is None:
                names = statement_names[statement] | comment_names
                if previous is not None:
                    names |= statement_names[previous]
                names = transition_names[key] = tuple(names)
            f_locals = frame.f_locals
            snapshot = {name: f_locals[name] for name in names if name in f_locals}
            if len(snapshot) < len(names):
                # In a function, a name may be global; or it is not assigned yet.
                snapshot = snapshot_of(frame, names)
            if previous is not None:
                statements[previous].after = snapshot
            values = statements.get(statement)
            if values is None:
                statements[statement] = StatementValues(before=snapshot)
            elif statement not in loop_headers:
                # A loop's header runs again on every pass; it keeps the values
                # it started with.
                values.before = snapshot
            current[0] = statement
            current[1] += 1

        def finish(frame: FrameType) -> None:
            previous = current[0]
            if previous is not None:
                names = statement_names[previous] | comment_names
                statements[previous].after = snapshot_of(frame, names)
            current[0] = None

        return on_line, finish, current


@dataclass(slots=True)
class CallRecord:
    """
    A call made on a ``# hc: --dive`` line, recorded while it ran: the function's
    body source (``source``, with ``line_offset`` to its file's lines), its
    values line by line (``values``, which has the calls of its own ``--dive``
    lines), the arguments its parameters started with, and, once it returned,
    its locals and return value. ``returned`` is False when it raised (recorded
    with ``sys.monitoring``; the ``sys.settrace`` fallback can't tell).
    """

    name: str
    code: CodeType
    source: str
    line_offset: int
    values: LineValues
    arguments: dict
    globals: dict
    # Where the call is written in the caller's source: (line, end line, column,
    # end column), as ``ast`` gives them; None if Python doesn't know.
    position: Optional[tuple] = None
    locals: dict = field(default_factory=dict)
    return_value: Any = None
    returned: bool = False

    @property
    def parameters(self) -> tuple[str, ...]:
        """The function's parameter names, in order."""
        return dive.parameters(self.code)


@dataclass(slots=True)
class _FrameEntry:
    """A frame being recorded: its values, its recorder and, for a dive, its call."""

    values: LineValues
    on_line: Callable
    finish: Callable
    current: list
    record: Optional[CallRecord] = None


class _Session:
    """
    One recording: the source's own frames (``accept`` picks them) and the
    frames of the calls they dive into. A frame is dived into when the frame
    that called it is recorded, is running a ``--dive`` statement and the
    statement names the function (``LineValues.dives``).
    """

    def __init__(self, values: LineValues, accept: Callable[[FrameType], bool]):
        self.accept = accept
        on_line, finish, current = values.recorder()
        self.root = (values, on_line, finish, current)
        self.frames: dict[FrameType, _FrameEntry] = {}
        # The code of each function dived into -> its body's values (None when
        # its source can't be read).
        self.bodies: dict[CodeType, Optional[LineValues]] = {}
        # The names of every function a recorded ``--dive`` line dives into: only
        # code with one of these names can be dived into.
        self.candidates: set = set().union(*values.dives.values())
        # Called when a dived body adds names to 'candidates'.
        self.on_new_candidates: Optional[Callable[[], None]] = None

    def start(self, frame: FrameType) -> Optional[_FrameEntry]:
        """The entry for a frame that starts, if it is recorded."""
        if self.accept(frame):
            entry = _FrameEntry(*self.root)
            self.frames[frame] = entry
            return entry
        code = frame.f_code
        if code.co_name not in self.candidates:
            return None
        parent = self.frames.get(frame.f_back)
        if parent is None:
            return None
        statement, run = parent.current
        names = parent.values.dives.get(statement)
        if not names or code.co_name not in names or not dive.is_divable(code):
            return None
        body = self.body(code)
        if body is None:
            return None
        values = body.fresh()
        f_locals = frame.f_locals
        record = CallRecord(
            name=code.co_name,
            code=code,
            source=body.source,
            line_offset=body.line_offset,
            values=values,
            arguments={
                name: f_locals[name]
                for name in dive.parameters(code)
                if name in f_locals
            },
            globals=frame.f_globals,
            position=call_position(frame.f_back, parent.values),
        )
        parent.values.add_call(statement, run, record)
        on_line, finish, current = values.recorder()
        entry = _FrameEntry(values, on_line, finish, current, record)
        self.frames[frame] = entry
        return entry

    def end(self, frame: FrameType, return_value: Any, returned: bool = True) -> None:
        """A recorded frame returns (or raises, with ``returned=False``)."""
        entry = self.frames.pop(frame, None)
        if entry is None:
            return
        entry.finish(frame)
        record = entry.record
        if record is not None:
            record.locals = dict(frame.f_locals)
            record.return_value = return_value
            record.returned = returned

    def body(self, code: CodeType) -> Optional[LineValues]:
        """The values to record a call of ``code`` in, or None if it has no source."""
        if code in self.bodies:
            return self.bodies[code]
        try:
            source, line_offset = dive.code_body(code)
            values = LineValues(source, line_offset)
        except (OSError, TypeError, SyntaxError, StopIteration):
            values = None
        else:
            values.column_offset = body_column_offset(code, values)
            values.returns = dive.returned_name(code)
            new = set().union(*values.dives.values()) - self.candidates
            if new:
                self.candidates |= new
                if self.on_new_candidates is not None:
                    self.on_new_candidates()
        self.bodies[code] = values
        return values


def call_position(frame: FrameType, values: LineValues) -> Optional[tuple]:
    """
    The position in ``values``' source of the call ``frame`` is making: (line,
    end line, column, end column), or None if Python doesn't know it.
    """
    try:
        positions = frame.f_code.co_positions()
        line, end_line, column, end_column = next(
            itertools.islice(positions, frame.f_lasti // 2, None)
        )
    except (AttributeError, StopIteration):
        return None
    if None in (line, end_line, column, end_column):
        return None
    return (
        line - values.line_offset,
        end_line - values.line_offset,
        column - values.column_offset,
        end_column - values.column_offset,
    )


def body_column_offset(code: CodeType, values: LineValues) -> int:
    """How far the body of ``code`` in its file is indented beyond ``values.source``."""
    if not values.statement_of_line:
        return 0
    first = min(values.statement_of_line.values())
    source_line = values.source.splitlines()[first - 1]
    file_line = linecache.getline(code.co_filename, first + values.line_offset)
    stripped = source_line.lstrip()
    found = file_line.find(stripped) if stripped else -1
    if found < 0:
        return 0
    return found - (len(source_line) - len(stripped))


def scan_names(tree: ast.Module) -> tuple[frozenset, list]:
    """
    In one pass over ``tree``: the names it assigns anywhere (assignment, loop
    and ``with`` targets, imports, ``def`` and ``class`` names; after ``from
    module import *``, every name it uses), and each use of a name with its
    line, as ``(line, name)``. A name belongs to the statement on its line, so
    a name in a compound statement's header belongs to that statement and a
    name in its body to the statement there.
    """
    assigned = set()
    used = []
    star_import = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used.append((node.lineno, node.id))
            if not isinstance(node.ctx, ast.Load):
                assigned.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    star_import = True
                else:
                    assigned.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assigned.add(node.name)
        elif isinstance(node, ast.arg):
            assigned.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            assigned.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            assigned.add(node.name)
    if star_import:
        assigned.update(name for _, name in used)
    return frozenset(assigned), used


def comment_names(source: str) -> set:
    """
    The identifiers inside ``{{ }}`` in the source's comments, and in the
    condition of a ``# hc: -i``/``-s`` command (``# hc: -s M_f > 0``).
    """
    if "{{" not in source and "hc:" not in source:
        return set()
    names = set()
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    for token in tokens:
        if token.type == tokenize.COMMENT:
            for expression in JINJA_EXPRESSION.findall(token.string):
                names.update(IDENTIFIER.findall(expression))
            command = HC_COMMAND.match(token.string)
            if command is not None:
                _, condition = split_condition(command.group(1).split())
                if condition is not None:
                    names.update(IDENTIFIER.findall(condition))
    return names


def snapshot_of(frame: FrameType, names: tuple) -> dict:
    """The values of ``names`` in ``frame`` (a name not defined there is left out)."""
    f_locals = frame.f_locals
    snapshot = {name: f_locals[name] for name in names if name in f_locals}
    if len(snapshot) < len(names):
        # A function's frame: its globals (and a module's builtins) are elsewhere.
        f_globals = frame.f_globals
        for name in names:
            if name not in snapshot and name in f_globals:
                snapshot[name] = f_globals[name]
    return snapshot


@contextmanager
def recording(
    values: LineValues, accept: Callable[[FrameType], bool]
) -> Iterator[LineValues]:
    """
    Record ``values`` while the block runs, from the frames ``accept`` picks
    (the frames that run the source).

    On Python 3.12+ this uses ``sys.monitoring``, which reports the lines of the
    accepted code only, so the libraries the source calls run at full speed.
    Otherwise (or if no monitoring tool id is free) it uses ``sys.settrace``,
    and restores a trace function set before (a debugger's) afterwards.
    """
    monitoring = getattr(sys, "monitoring", None)
    tool = _free_tool_id(monitoring) if monitoring is not None else None
    if tool is None:
        with _settrace_recording(values, accept):
            yield values
    else:
        with _monitoring_recording(values, accept, monitoring, tool):
            yield values


def _free_tool_id(monitoring) -> Optional[int]:
    # Ids 3 and 4 are not assigned to a kind of tool; 2 (profiler) and 5
    # (optimizer) are tried when they are taken.
    for tool in (3, 4, 2, 5):
        if monitoring.get_tool(tool) is None:
            return tool
    return None


@contextmanager
def _monitoring_recording(values, accept, monitoring, tool: int):
    events = monitoring.events
    session = _Session(values, accept)
    frames = session.frames
    traced = set()

    def on_start(code, offset):
        frame = sys._getframe(1)
        if session.start(frame) is not None:
            if code not in traced:
                monitoring.set_local_events(tool, code, events.LINE | events.PY_RETURN)
                traced.add(code)
            return None
        if code.co_name in session.candidates:
            # A later call of this code may be on a ``--dive`` line.
            return None
        # Not recorded: this code is not reported again (until a dived body
        # names it, see 'on_new_candidates').
        return monitoring.DISABLE

    def on_line(code, line):
        frame = sys._getframe(1)
        entry = frames.get(frame)
        if entry is not None:
            entry.on_line(code, line, frame)

    def on_return(code, offset, retval):
        session.end(sys._getframe(1), retval)

    session.on_new_candidates = monitoring.restart_events
    monitoring.use_tool_id(tool, "handcalcs")
    # Code that an earlier recording left out may be the source this time.
    monitoring.restart_events()
    monitoring.register_callback(tool, events.PY_START, on_start)
    monitoring.register_callback(tool, events.LINE, on_line)
    monitoring.register_callback(tool, events.PY_RETURN, on_return)
    monitoring.set_events(tool, events.PY_START)
    try:
        yield
    finally:
        monitoring.set_events(tool, 0)
        for code in traced:
            monitoring.set_local_events(tool, code, 0)
        for event in (events.PY_START, events.LINE, events.PY_RETURN):
            monitoring.register_callback(tool, event, None)
        monitoring.free_tool_id(tool)


@contextmanager
def _settrace_recording(values, accept):
    session = _Session(values, accept)

    def trace_calls(frame: FrameType, event: str, arg) -> Optional[Callable]:
        if event != "call":
            return None
        entry = session.start(frame)
        if entry is None:
            return None
        on_line = entry.on_line

        def trace_lines(frame: FrameType, event: str, arg) -> Callable:
            if event == "line":
                on_line(frame.f_code, frame.f_lineno, frame)
            elif event == "return":
                session.end(frame, arg)
            return trace_lines

        return trace_lines

    previous = sys.gettrace()
    sys.settrace(trace_calls)
    try:
        yield
    finally:
        sys.settrace(previous)


_SOURCE_NUMBERS = itertools.count(1)


def source_filename(source: str) -> str:
    """
    A new file name for ``source`` (``<handcalcs-N>``), registered with
    ``linecache`` so that ``inspect.getsource`` can read the functions defined
    in it: ``@handcalc`` reads the source of the function it decorates, so a
    decorated function in a rendered script would otherwise raise "could not
    get source code" when it is called.
    """
    filename = f"<handcalcs-{next(_SOURCE_NUMBERS)}>"
    lines = source.splitlines(keepends=True)
    linecache.cache[filename] = (len(source), None, lines, filename)
    return filename


def run(source: str, namespace: dict, filename: Optional[str] = None) -> LineValues:
    """Run ``source`` in ``namespace``, recording its values line by line."""
    values = LineValues(source)
    code = compile(source, filename or source_filename(source), "exec")
    with recording(values, lambda frame: frame.f_code is code):
        exec(code, namespace)
    return values
