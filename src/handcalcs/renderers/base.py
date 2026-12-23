from __future__ import annotations
import datetime
import itertools
import math
import numbers
import re
import os
import pathlib
from collections import deque, ChainMap
from dataclasses import dataclass, field
from typing import ClassVar, Callable, Optional, Any
from jinja2 import Template, Environment, DebugUndefined
from handcalcs.parsing.nodes import HcNode
from handcalcs.parsing.sequence import HcSequence

jinja_env = Environment(undefined=DebugUndefined)

# Node type imports only used for typing
from handcalcs.parsing.nodes import (
    HcNode,
    Name,
    Constant,
    Attribute,
    List,
    Dictionary,
    Tuple,
    Set,
    Subscript,
    Slice,
    Matrix,
    ArrayQuantity,
)
from handcalcs.parsing.null_values import NoValue
from handcalcs.parsing.operator_nodes import (
    AddOp,
    MultOp,
    SubOp,
    DivOp,
    ModuloOp,
    MatMultOp,
    FloorOp,
    PowOp,
    HcBinOp,
    EqOp,
    GtOp,
    GtEOp,
    LtOp,
    LtEOp,
    NeqOp,
    IsOp,
    IsNotOp,
    InOp,
    NotInOp,
    HcCompOp,
    AndOp,
    OrOp,
    HcBoolOp,
    HcUnaryOp,
)
from handcalcs.parsing.inline_nodes import (
    Binding,
    InlineComment,
    FunctionCall,
    Keyword,
    Compare,
    InlineCommand,
    Comprehension,
    ComprehensionChain,
    IfExp,
    Lambda,
)
from handcalcs.parsing.line_nodes import (
    CalcLine,
    ExprLine,
    Import,
    CommentCommand,
    Heading,
    CommentLine,
)
from handcalcs.units import displays_bare, is_units_input
from handcalcs.parsing.sympy_substitution import is_sympy
from handcalcs.parsing.block_nodes import (
    DiveBlock,
    IfBlock,
    ElseBlock,
    ElifBlock,
    ForBlock,
    ParamsBlock,
    CommentsBlock,
    CalcsBlock,
)

RenderHandler = Callable

# The rule sub-categories that may be registered against a particular node type,
# in the order they execute within ``render_node``:
#   pre  -> transform the node before it is rendered (any mode)
#   sym  -> transform the node while ``context.current_mode == 'sym'``
#   num  -> transform the node while ``context.current_mode == 'num'``
#   post -> transform the rendered result (string or list of strings)
RULE_CATEGORIES = ("pre", "sym", "num", "post")

# Operator precedence, shared by ``infix_binop`` (binary operands) and
# ``render_unary_op`` (parenthesizing a unary operator's operand). Unary
# arithmetic operators bind tighter than the binary arithmetic operators but
# looser than exponentiation, hence the 2.5 slot between MultOp (2) and PowOp (3).
UNARY_PRECEDENCE = 2.5
OP_PRECEDENCE = {
    # A conditional expression binds loosest of all, so it is parenthesized as
    # the operand of any operator: ``2 * (a if c else b)``.
    IfExp: -3,
    # Boolean operators bind looser than everything else, with ``or`` looser than
    # ``and`` (Python's precedence). An operand of a bool op is parenthesized only
    # when it binds *looser* than the op itself, so an ``or`` nested inside an
    # ``and`` is parenthesized (``a and (b or c)``) while an ``and`` inside an
    # ``or`` is not (``a and b or c``). Comparisons are absent from this table and
    # so are treated as infinitely tight -- never parenthesized inside a bool op.
    OrOp: -2,
    AndOp: -1,
    AddOp: 1,
    SubOp: 1,
    MultOp: 2,
    DivOp: 2,
    FloorOp: 2,
    ModuloOp: 2,
    MatMultOp: 2,
    HcUnaryOp: UNARY_PRECEDENCE,
    PowOp: 3,
}


def operand_precedence(node, base_context: Optional["BaseRenderContext"]) -> float:
    """
    How tightly ``node`` binds as an operand (``OP_PRECEDENCE``, infinitely
    tight for a name or a number). In the numeric column a name stands for its
    value, so a value that is itself a sum binds as one: a complex number with a
    real and an imaginary part (``3+4j``), or a SymPy sum, product or power. It
    is bracketed where a sum would be: ``2 · (3+4j)``, ``(3+4j)²``, ``-(3+4j)``.
    """
    precedence = OP_PRECEDENCE.get(type(node))
    if precedence is not None:
        return precedence
    if (
        base_context is not None
        and getattr(base_context.current, "current_mode", None) == "num"
        and isinstance(node, (Name, Attribute, Subscript))
    ):
        return value_precedence(getattr(node, "value", None))
    return float("inf")


def value_precedence(value) -> float:
    """How tightly a substituted value binds (see ``operand_precedence``)."""
    if isinstance(value, complex):
        return OP_PRECEDENCE[AddOp] if value.real and value.imag else float("inf")
    if is_sympy(value):
        if getattr(value, "is_Add", False):
            return OP_PRECEDENCE[AddOp]
        if getattr(value, "is_Mul", False):
            return OP_PRECEDENCE[MultOp]
        if getattr(value, "is_Pow", False):
            return OP_PRECEDENCE[PowOp]
    return float("inf")


# Marks a source line continuation inside a rendered column. ``infix_binop`` emits
# it in place of the space beside an operator that is followed (or preceded) by a
# ``\`` or bracketed line break in the source; ``render_calcline`` splits the
# column on it. It never reaches the final output.
# The global context field holding the format code each name was calculated with
# (see ``record_name_formats``).
NAME_FORMATS = "name_formats"
CONTINUATION_MARK = "\x00"

# The rendered form of a ``# hc: --pagebreak`` command: a form feed, which is a
# page break in plain text. Each renderer's join step turns it into its own
# page break (LaTeX ``\newpage``, a CSS ``break-after`` div, a Word page break).
PAGE_BREAK = "\f"

# Comment-command options that act once, where they appear, rather than
# setting the render context for the lines that follow.
ONE_SHOT_COMMANDS = ("line_break", "params_block", "page_break")
# The blocks that only group consecutive lines; one is hidden when all its lines are.
GROUP_BLOCKS = frozenset({"params_block", "comments_block", "calcs_block"})


def breakable_ops(tree) -> frozenset[int]:
    """
    The ids of the operators in an expression tree whose source line break is
    kept in the rendered output: the ``+``, ``-`` and ``*`` operators on the top
    level of the expression, where a break cannot fall inside a fraction, a power,
    a function call or brackets. A continuation anywhere else renders as one line.
    """
    found: set[int] = set()

    def walk(node) -> None:
        if not isinstance(node, (AddOp, SubOp, MultOp)):
            return
        if node.line_break:
            found.add(id(node))
        pre = OP_PRECEDENCE[type(node)]
        for child, is_right in ((node.left, False), (node.right, True)):
            child_pre = OP_PRECEDENCE.get(type(child), float("inf"))
            # Skip an operand that ``infix_binop`` puts in brackets.
            if child_pre < pre or (
                is_right and child_pre == pre and type(node) is SubOp
            ):
                continue
            walk(child)

    if len(tree) == 1:
        walk(tree[0])
    return frozenset(found)


def is_array(value) -> bool:
    """True for a numpy array (or a numpy scalar, which has ``ndim`` 0)."""
    return type(value).__module__.split(".")[0] == "numpy" and hasattr(value, "ndim")


def is_array_quantity(value) -> bool:
    """True for a pint quantity whose magnitude is a numpy array."""
    return pint_default_format(value) is not None and is_array(
        getattr(value, "magnitude", None)
    )


def _reify(value):
    """
    Wrap a raw runtime Python value in the matching HcNode so it renders through
    the existing node handlers (and their format-code logic). A scalar becomes a
    ``Constant`` marked ``calculated`` (so the format code applies to it);
    ``list``/``tuple``/``set``/``dict`` become the corresponding collection
    node, recursively. An existing HcNode is returned unchanged. This
    keeps all value formatting in one place (``render_constant`` and the
    collection handlers) rather than duplicating it.
    """
    if isinstance(value, HcNode):
        return value
    if is_array_quantity(value):
        # A pint quantity of a numpy array: its array is drawn like any other
        # (the format code, max_items) and its units follow, as for a scalar.
        return ArrayQuantity(
            magnitude=_reify(value.magnitude),
            units=Constant(value=value.units, calculated=True),
        )
    if is_array(value):
        # A numpy array: its elements take the format code. A 2-D array is a
        # matrix; any other is a list (nested for more dimensions).
        if value.ndim == 0:
            return _reify(value.item())
        if value.ndim == 2:
            return Matrix(rows=deque(deque(map(_reify, row)) for row in value.tolist()))
        return _reify(value.tolist())
    if isinstance(value, list):
        return List(elems=deque(_reify(v) for v in value))
    if isinstance(value, tuple):
        return Tuple(elems=deque(_reify(v) for v in value))
    if isinstance(value, set):
        return Set(elems=deque(_reify(v) for v in value))
    if isinstance(value, dict):
        return Dictionary(
            keys=deque(_reify(k) for k in value.keys()),
            values=deque(_reify(v) for v in value.values()),
        )
    return Constant(value=value, calculated=True)


def _copy_rule_handlers(
    src: dict[str, dict[str, list[Callable]]],
) -> dict[str, dict[str, list[Callable]]]:
    """Deep-ish copy of the ``{node_type: {category: [fn, ...]}}`` rule store."""
    return {
        node_type: {category: list(fns) for category, fns in categories.items()}
        for node_type, categories in src.items()
    }


class ContextValueError(Exception):
    pass


# The columns a calc line can show, in order: assignment target, symbolic,
# numeric substitution and result. ``context.mode`` is ``'full'`` (all of them),
# a string naming the columns to keep (e.g. ``'ass sym res'``), or one or more
# drop aliases naming the columns to remove (e.g. ``'no_num'``).
MODE_COLUMNS = ("ass", "sym", "num", "res")
MODE_DROP_ALIASES = {
    "no_num": "num",
    "drop_numeric": "num",
    "no_sym": "sym",
    "drop_symbolic": "sym",
}


def mode_columns(mode: str) -> set[str]:
    """
    Return the set of calc-line columns shown under ``mode``.

    ``'full'`` shows every column. If the mode contains a drop alias
    (``no_num``/``drop_numeric``, ``no_sym``/``drop_symbolic``), every column
    except the dropped ones is shown, e.g. ``'no_num'`` -> ``{'ass', 'sym',
    'res'}``. Otherwise the mode names the columns to keep, matched as
    substrings (``'ass sym res'``). The aliases are checked first because they
    contain ``num``/``sym`` themselves.
    """
    if mode == "full":
        return set(MODE_COLUMNS)
    tokens = mode.replace(",", " ").split()
    dropped = {
        MODE_DROP_ALIASES[token] for token in tokens if token in MODE_DROP_ALIASES
    }
    if dropped:
        return set(MODE_COLUMNS) - dropped
    return {column for column in MODE_COLUMNS if column in mode}


class ContextKeyError(Exception):
    pass


class HiddenHeader(str):
    """
    The header of a block whose header line is left out (a dive with
    ``dive_header = False``): the join step writes no line for it, but still
    indents the block's body, unlike an empty header, whose body is flush.
    """


HIDDEN_HEADER = HiddenHeader("")


class RenderContext:
    def __init__(
        self,
        space: str = " ",
        newline: str = "\n",
        indent: str = "    ",
        assign: str = "=",
        mode: str = "full",
        format_code: str = ".5g",
        param_line: bool = False,
        lpar="(",
        rpar=")",
        greek_prefixes: bool = True,
        subscripts: str = "comma",
        max_items: Optional[int] = 10,
        edge_items: int = 3,
        **kwargs,
    ):
        self.space = space
        self.newline = newline
        self.indent = indent
        self.assign = assign
        self.mode = mode
        self.format_code = format_code
        self.param_line = param_line
        self.lpar = lpar
        self.rpar = rpar
        # How identifiers are parsed (see ``identifiers.identifier_options``).
        self.greek_prefixes = greek_prefixes
        self.subscripts = subscripts
        # A collection with more than ``max_items`` items shows only its first
        # and last ``edge_items`` (see ``elide_items``); 0 shows every item.
        self.max_items = max_items
        self.edge_items = edge_items

        for k, v in kwargs.items():
            setattr(self, k, v)

    @classmethod
    def sparse(cls, **kwargs) -> "RenderContext":
        """
        Build a context that carries *only* the given attributes, with no defaults.

        This is the line-scoped layer of a ``BaseRenderContext``: because it holds
        only explicitly-set overrides, ``BaseRenderContext.current`` (a ChainMap of
        line over global) falls through to the global context for every key the
        line does not override. A full ``RenderContext()`` here would instead
        shadow the global context with its own defaults.
        """
        obj = cls.__new__(cls)
        for k, v in kwargs.items():
            setattr(obj, k, v)
        return obj

    def __repr__(self):
        attrs = [
            f"{k}={v}"
            for k, v in self.__dict__.items()
            if not k.startswith("_") and k.islower()
        ]
        repr_attrs = ", ".join(attrs)
        return f"{__class__.__name__}({repr_attrs})"

    def __or__(self, other):
        if not isinstance(other, self.__class__):
            raise ValueError(
                f"Can only union between two RenderContexts, not {type(other)}."
            )
        else:
            return RenderContext(**(self.__dict__ | other.__dict__))


class BaseRenderContext:
    def __init__(self, global_context: RenderContext, line_context: RenderContext):

        self.global_context = global_context
        self.line_context = line_context

    @property
    def current(self):
        return RenderContext(
            **ChainMap(self.line_context.__dict__, self.global_context.__dict__)
        )


# Registry mapping a renderer's 'name' to its class. Populated automatically as
# renderer subclasses are defined (see BaseRenderer.__init_subclass__) and used to
# resolve the 'default_renderer' global config option to a class.
_RENDERER_REGISTRY: dict[str, "type[BaseRenderer]"] = {}


def get_renderer(name: str) -> "Optional[type[BaseRenderer]]":
    """
    Return the renderer class registered under 'name', or None if no renderer
    with that name has been defined/imported.
    """
    return _RENDERER_REGISTRY.get(name)


class BaseRenderer:
    name: ClassVar[str] = "base"
    node_handlers: ClassVar[dict[str, Callable]] = {}
    header_handlers: ClassVar[dict[str, Callable]] = {}
    # Rules keyed by node type, then by category ('pre'/'sym'/'num'/'post'),
    # each an ordered list executed in registration order. The node type is the
    # master category and the pre/sym/num/post are the sub-categories (mirroring
    # the 'header:{node_type}' block-header registration). The pseudo node type
    # 'root' carries the sequence-level pre/post renderers.
    rule_handlers: ClassVar[dict[str, dict[str, list[Callable]]]] = {}
    # Leads the value of a continuation row (a line continued from the source) in
    # a calc grid, indenting it past the start of the expression above.
    CONTINUATION_INDENT: ClassVar[str] = "  "
    # Written before and after the completed render by ``to_file``, so the file
    # is a complete document on its own (e.g. LaTeX's \documentclass ... and
    # \end{document}). Set either on an instance to change one renderer's files.
    preamble: str = ""
    postamble: str = ""
    # The keywords of a conditional expression (``a if test else b``), with
    # their surrounding spaces; see ``render_if_exp``.
    IF_EXP_KEYWORDS: ClassVar[tuple[str, str]] = (" if ", " else ")
    # The keywords of a comprehension clause (``for t in ts``), with their
    # surrounding spaces; see ``render_comprehension``.
    COMPREHENSION_KEYWORDS: ClassVar[tuple[str, str]] = (" for ", " in ")
    # The pass and fail marks a ``# hc: --check`` line shows in place of a
    # boolean result, each with the gap before it; see ``check_mark``.
    CHECK_MARKS: ClassVar[tuple[str, str]] = (" ✓", " ✗")
    # What a ``# hc: --boxed`` line draws on either side of its result; see
    # ``box_result``.
    BOX: ClassVar[tuple[str, str]] = ("[", "]")
    # The nodes ``# hc: -i`` can hide: each line of the calculation and each
    # block of lines. ``render_node`` hides them for every renderer.
    HIDEABLE: ClassVar[frozenset[str]] = frozenset(
        {
            "calc_line",
            "expr_line",
            "import",
            "heading",
            "comment_line",
            "no_value",
            "not_implemented",
        }
        | GROUP_BLOCKS
        | {"if_block", "elif_block", "else_block", "for_block", "dive_block"}
    )
    # What a ``# hc: --dive`` header puts between an argument and the parameter
    # it is passed as (``Z_x → Z``); see ``render_binding``.
    DIVE_ARROW: ClassVar[str] = "→"

    def __init__(self) -> None:
        self._handlers: dict[str, Callable] = dict(self.node_handlers)
        self._header_handlers: dict[str, Callable] = dict(self.header_handlers)
        self._rule_handlers: dict[str, dict[str, list[Callable]]] = _copy_rule_handlers(
            self.rule_handlers
        )

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        cls.node_handlers = dict(cls.node_handlers)
        cls.header_handlers = dict(cls.header_handlers)
        cls.rule_handlers = _copy_rule_handlers(cls.rule_handlers)
        # Auto-register the renderer under its 'name' so that a renderer can be
        # looked up by name (e.g. the 'default_renderer' global config option).
        # Only register when the subclass declares its own 'name' -- an inherited
        # name must not clobber the parent's registry entry (e.g. an anonymous
        # BaseRenderer subclass would otherwise overwrite 'base').
        name = cls.__dict__.get("name")
        if name:
            _RENDERER_REGISTRY[name] = cls

    def create_context(self, **kwargs) -> RenderContext:
        return BaseRenderContext(RenderContext(**kwargs), RenderContext.sparse())

    def render(
        self, node: HcNode, base_context: Optional[BaseRenderContext] = None
    ) -> str:
        """
        Render a node.

        If 'context' is None, a new context is created.
        """
        if base_context is None:
            base_context = self.create_context()
        if node.type == "root":
            return self.render_root(node, base_context)
        return self.render_node(node, base_context)

    def render_root(self, root: HcSequence, base_context: BaseRenderContext) -> list:
        """
        Render an HcSequence (root node) into the master list.

        The sequence-level pre/post renderers are registered against the pseudo
        node type 'root' (i.e. 'root:pre' and 'root:post'); they run before and
        after the sequence body and contribute leading/trailing items.
        """
        root_rules = self._rule_handlers.get("root", {})
        parts = [pre(self, root, base_context) for pre in root_rules.get("pre", [])]
        for node in root.sequence:
            parts.append(self.render(node, base_context))
        parts.extend(
            post(self, root, base_context) for post in root_rules.get("post", [])
        )
        return parts

    def complete(self, tree: list, base_context: BaseRenderContext) -> Any:
        """
        A function called at the completion of every render. This function is intended
        to be over-ridden by individual renderers in order to "complete" the rendering.

        The BaseRenderer that all renderers inherit from includes a special ".join" method
        with the same function signature as this one. For many renderers that return a str,
        calling the .join() method will be sufficient as the implementation for this function.
        """
        # Example implementation:
        # completed = self.join(tree, base_context)
        # return completed
        # BaseRenderer intentionally returns just `tree`; text renderers
        # (ASCIIRenderer, HTMLRenderer) override this to join into a str.
        return tree

    def to_file(self, rendered: Any, path: str | os.PathLike) -> pathlib.Path:
        """
        Write ``rendered``, the result of ``complete()``, to the file at ``path``
        and return the path. Text is written as UTF-8 between ``preamble`` and
        ``postamble``. A renderer whose ``complete()`` returns another kind of
        object (a workbook, a document) overrides this to save it.
        """
        if not isinstance(rendered, str):
            raise TypeError(
                f"{type(self).__name__} cannot write {type(rendered).__name__} to a "
                "file; to_file() writes the text a renderer's complete() returns. "
                "Override to_file() to save other kinds of output."
            )
        path = pathlib.Path(path)
        with open(path, "w", encoding="utf-8", newline="") as file:
            file.write(self.preamble + rendered + self.postamble)
        return path

    def join(self, tree: list, base_context: Optional[BaseRenderContext] = None) -> str:
        """
        Join a rendered nested-list structure into final text.

        This is the post-render pass that inserts the spacing, indentation and
        newlines that the node handlers deliberately leave out:

        - a string item is a whole line (heading, comment, block header);
        - an all-string list is a rendered line whose components are joined by a
          single space;
        - a ``[header_string, body_list]`` list is a block: the header is a line
          at the current depth and the body lines are rendered one level deeper.

        Falsy items (``None``, ``""``, ``[]``) render nothing (they are
        command/ignored lines), so they never produce a stray blank line.

        ``base_context`` is optional: callers that just want text from a tree
        (tests, ``demo()`` post-processing) can omit it and get a default context.
        """
        if base_context is None:
            base_context = self.create_context()
        return "".join(self.join_items(tree, 0, base_context))

    def join_items(
        self, items: list, depth: int, base_context: BaseRenderContext
    ) -> list[str]:
        lines: list[str] = []
        for item in items:
            lines.extend(self.join_item(item, depth, base_context))
        return lines

    def join_item(self, item, depth: int, base_context: BaseRenderContext) -> list[str]:
        if not item:
            return []
        context = base_context.current
        indent = context.indent * depth
        nl = context.newline
        if isinstance(item, str):
            # A one-shot line-break directive renders as a bare newline; it is
            # already a complete blank line, so don't append another newline
            # (which would produce a double blank line).
            if item and not item.strip("\n"):
                return [item]
            # A multi-line string (e.g. a rendered params grid) is indented line
            # by line so it sits at the correct depth inside a nested block.
            if nl in item:
                return [f"{indent}{line}{nl}" for line in item.split(nl)]
            return [f"{indent}{item}{nl}"]
        # A block is ``[header_string, body_list]`` -- detected by its body being
        # a list. An all-string list is a rendered line.
        if isinstance(item[-1], list):
            header, body = item[0], item[-1]
            if isinstance(header, HiddenHeader):
                return self.join_items(body, depth + 1, base_context)
            # A headerless (flat) block -- e.g. a CommentsBlock/CalcsBlock, which
            # only groups consecutive lines and introduces no intro line -- emits
            # no header and keeps its body at the current depth rather than
            # indenting it one level deeper.
            if not (isinstance(header, str) and header.strip()):
                return self.join_items(body, depth, base_context)
            lines = [f"{indent}{header}{nl}"]
            lines.extend(self.join_items(body, depth + 1, base_context))
            return lines
        joined = context.space.join(item)
        # An all-string line whose columns are all empty carries no content --
        # e.g. an ignored (`# hc: -i`) line renders to '' and is wrapped as
        # [''] by the block body. Emitting it would add a stray blank line, so
        # it renders nothing (like the falsy items filtered at the top).
        if not joined:
            return []
        return [f"{indent}{joined}{nl}"]

    def render_node(self, node: HcNode, base_context: BaseRenderContext) -> str:
        """
        Render one node with an existing context.

        Rules registered against this node type run in category order: 'pre'
        (always), then 'sym' or 'num' gated on ``context.current_mode``, then the
        node handler, then 'post' on the rendered result. Multiple rules in a
        category run in registration order.
        """
        # A raw runtime value (e.g. a Name/Attribute's captured value) has no
        # ``type`` discriminant, so it is wrapped in the matching HcNode and
        # rendered through the existing handlers, picking up the format code
        # (scalars and collection elements alike). Anything already carrying a
        # ``type`` (any node instance) passes through unchanged.
        if not hasattr(node, "type"):
            node = _reify(node)
        if node.type in self.HIDEABLE and self.is_hidden(node, base_context):
            return self.render_hidden(node, base_context)
        return self.render_shown(node, base_context)

    def render_shown(self, node: HcNode, base_context: BaseRenderContext) -> Any:
        """Render ``node`` with its rules and handler (``render_node`` less hiding)."""
        node_rules = self._rule_handlers.get(node.type, {})
        current_mode = getattr(base_context.current, "current_mode", None)

        for rule in node_rules.get("pre", []):
            node = rule(self, node, base_context)
        if current_mode == "sym":
            for rule in node_rules.get("sym", []):
                node = rule(self, node, base_context)
        elif current_mode == "num":
            for rule in node_rules.get("num", []):
                node = rule(self, node, base_context)

        handler = self._handlers.get(node.type)
        if handler is None:
            raise NotImplementedError(
                f"A handler for node type = '{node.type}' has not been registered in this renderer."
            )
        rendered = handler(self, node, base_context)

        for rule in node_rules.get("post", []):
            rendered = rule(self, rendered, node, base_context)
        return rendered

    def is_hidden(self, node: HcNode, base_context: BaseRenderContext) -> bool:
        """
        True if ``# hc: -i`` hides ``node``: its own inline ``-i``/``-s`` if it
        has one, otherwise the ``ignore`` setting of the lines around it (a
        standalone ``-i``/``-s`` above, or else the ``hidden_by_default``
        option). A group of lines is hidden when all of its lines are.
        """
        if node.type in GROUP_BLOCKS:
            return bool(node.lines) and all(
                self.is_hidden(line, base_context) for line in node.lines
            )
        commands = getattr(getattr(node, "comment", None), "commands", None) or {}
        ignore = commands.get("ignore")
        if ignore is None:
            ignore = getattr(base_context.current, "ignore", None)
        if ignore is None:
            # Before any -i or -s: the 'hidden_by_default' option.
            ignore = getattr(base_context.current, "hidden_by_default", False)
        return bool(ignore)

    def render_hidden(self, node: HcNode, base_context: BaseRenderContext) -> Any:
        """
        What a hidden node renders: nothing (the ``ignored_line`` handler). A
        hidden block is still rendered, and the result discarded, so that the
        commands in it (``# hc: -s``, ``-f``) still apply to the lines after it.
        A renderer that must keep hidden lines (Excel, whose formulas refer to
        them) overrides this.
        """
        if getattr(node, "lines", None) is not None:
            self.render_shown(node, base_context)
        # As a rendered line does, leave no line settings behind for the next.
        base_context.line_context = RenderContext.sparse()
        return self._handlers["ignored_line"](self, node, base_context)

    def render_header(self, node: HcNode, base_context: BaseRenderContext) -> str:
        """
        Render the introductory/context-establishing header line for a block node.

        Dispatches to the handler registered under 'header:{node.type}'. Block
        nodes with no registered header handler render no header (empty string),
        letting a renderer opt in per block type.
        """
        handler = self._header_handlers.get(node.type)
        if handler is None:
            return ""
        return handler(self, node, base_context)

    @staticmethod
    def _route_registration(
        node_classifier: str,
        handler: Callable,
        node_handlers: dict,
        header_handlers: dict,
        rule_handlers: dict,
    ) -> None:
        """
        Route a registration to the right store based on its classifier:

        - ``header:{node_type}`` -> the block-header handler for that node type;
        - ``{node_type}:{category}`` where category is one of pre/sym/num/post ->
          appended to that node type's ordered rule list for that category
          (the pseudo node type 'root' carries the sequence pre/post renderers);
        - a bare name -> the node handler for that node type.
        """
        if ":" in node_classifier and node_classifier.count(":") == 1:
            left, right = node_classifier.split(":")
            if left == "header":
                # 'header:{node_type}' registers the header handler for a block
                # node, keyed by the node's type (e.g. 'if_block').
                header_handlers[right] = handler
            elif right in RULE_CATEGORIES:
                rule_handlers.setdefault(left, {}).setdefault(right, []).append(handler)
            else:
                raise NotImplementedError(
                    f"Cannot register a method for {node_classifier}.\n"
                    "Node classifiers must be either in the form of "
                    "'{node_type}:{category}' where {category} is one of: "
                    f"{', '.join(RULE_CATEGORIES)}, or 'header:{{node_type}}'\n-or-\n"
                    "the node classifier must be the name of a recognized HcNode (in snake_case)."
                )
        else:
            node_handlers[node_classifier] = handler

    @classmethod
    def register(cls, node_classifier: str) -> Callable[[Callable], Callable]:
        """
        Register a render handler (or a pre/sym/num/post/header rule) for a given
        node classifier, at the class level. See ``_route_registration``.
        """

        def decorator(handler: Callable) -> Callable:
            cls._route_registration(
                node_classifier,
                handler,
                cls.node_handlers,
                cls.header_handlers,
                cls.rule_handlers,
            )
            return handler

        return decorator

    def register_handler(self, node_classifier: str, handler: RenderHandler) -> None:
        """Instance-scoped counterpart of ``register``. See ``_route_registration``."""
        self._route_registration(
            node_classifier,
            handler,
            self._handlers,
            self._header_handlers,
            self._rule_handlers,
        )

    def render_unknown(self, node: HcNode, base_context: BaseRenderContext) -> str:
        return str(node)

    def same_column(self, column: str, other: str) -> bool:
        """
        True if two rendered columns of a line read the same, so the second is
        dropped (``q = y = 3``, not ``q = y = 3 = 3``). A renderer that marks up
        one column differently (the HTML renderer's ``<var>`` names) overrides
        this to look past the markup.
        """
        return column == other

    def leading_sign(self, rendered: str) -> bool:
        """
        True if a rendered operand starts with a ``-`` or ``+`` sign (e.g. a
        negative value substituted in the numeric column), so the operator
        handlers parenthesize it: ``7·(-3)``, ``(-10.423)²``, ``-(-3)``.

        A renderer whose output wraps the text in markup (e.g. the Word
        renderer's OMML runs) overrides this to look past the markup.
        """
        return rendered.lstrip().startswith(("-", "+"))

    def scientific(self, rendered: str) -> bool:
        """
        True if a rendered value is in scientific notation (``2.4e+03``), so a
        power of it is bracketed: ``(2.4e+03)⁴``, not ``2.4e+03⁴``. Renderers
        that typeset the exponent (LaTeX's ``2.4 \\times 10^{3}``, Word's
        × 10ⁿ) override this to recognise their own.
        """
        return SCIENTIFIC_TEXT.search(rendered) is not None

    def join_quantity(
        self, magnitude: Any, units: Any, base_context: BaseRenderContext
    ) -> Any:
        """
        A quantity of an array from its rendered array and units (see
        ``render_array_quantity``): ``[20, 40] kN``. A renderer that sets units
        apart in its own way (LaTeX's ``\\ ``) overrides this.
        """
        return f"{magnitude} {units}"

    def format_param_grid(self, rows: list, base_context: BaseRenderContext) -> str:
        """
        Format a params grid (``rows`` of cells, each cell already rendered to a
        list of components like ``["f", "=", "1"]``, or ``None`` for padding) into
        the final text block.

        The base implementation is plain-text oriented: cell components are joined
        by the context space, columns are left-justified to a shared per-column
        width, columns are separated by a gap and rows by the context newline.
        Renderers that emit tabular markup (LaTeX array, HTML table) override this.
        """
        context = base_context.current
        _ = context.space
        nl = context.newline

        def parts(cell) -> list[str]:
            # [id, eq, value, comment]; a missing component is an empty string.
            if cell is None:
                return ["", "", "", ""]
            if isinstance(cell, (list, tuple, deque)):
                return ([str(part) for part in cell] + ["", "", "", ""])[:4]
            return [str(cell), "", "", ""]

        grid = [[parts(cell) for cell in row] for row in rows]
        ncols = max((len(row) for row in grid), default=0)
        # One width per (cell column, component) so identifiers right-align and the
        # ``=`` signs line up down each column, as in the LaTeX ``aligned`` grid.
        widths = [
            [
                max((len(row[c][k]) for row in grid if c < len(row)), default=0)
                for k in range(4)
            ]
            for c in range(ncols)
        ]
        gap = _ * 4  # between cells; wider than the single space before a comment
        lines = []
        for row in grid:
            texts = []
            for c, (ident, eq, val, comment) in enumerate(row):
                w = widths[c]
                text = f"{ident.rjust(w[0])}{_}{eq}{_}{val.ljust(w[2])}"
                if w[3]:
                    text += f"{_}{comment.ljust(w[3])}"
                texts.append(text)
            lines.append(gap.join(texts).rstrip())
        return nl.join(lines)

    def format_calc_grid(self, rows: list, base_context: BaseRenderContext) -> str:
        """
        Format a multi-line ("long") calc. ``rows`` are ``[id, eq, value]`` triples:
        the first carries the assignment target, the rest an empty id so every row
        aligns on ``eq``. A row with an empty ``eq`` continues the value of the row
        above (a line continuation in the source) and is indented by
        ``CONTINUATION_INDENT``.

        The base implementation is plain-text oriented: the id column is padded to a
        common width so the ``=`` signs line up, and rows are joined by the context
        newline. Renderers that emit tabular markup (HTML table, LaTeX aligned)
        override this.
        """
        context = base_context.current
        _ = context.space
        nl = context.newline
        id_width = max((len(str(ident)) for ident, _eq, _val in rows), default=0)
        lines = []
        for ident, eq, val in rows:
            padded_id = str(ident).ljust(id_width)
            if not eq:
                eq = " " * len(context.assign)
                val = f"{self.CONTINUATION_INDENT}{val}"
            lines.append(f"{padded_id}{_}{eq}{_}{val}".rstrip())
        return nl.join(lines)


## Register BaseRenderer basic node implementations

BR = BaseRenderer
BRC = RenderContext


@BaseRenderer.register("no_value")
def render_novalue(
    renderer: BaseRenderer, node: Constant, base_context: BaseRenderContext
) -> str:
    return ""


def is_source_number(node: Constant) -> bool:
    """True if ``node`` is a number literal written in the source."""
    return (
        not node.calculated
        and bool(node.source_text)
        and isinstance(node.value, (int, float, complex))
        and not isinstance(node.value, bool)
    )


def literal_text(node: Constant) -> str:
    """A number literal's source text without digit-grouping underscores."""
    return node.source_text.replace("_", "")


def pint_default_format(value) -> Optional[str]:
    """
    The registry's default format (e.g. ``"~P"``) of a pint quantity or unit,
    ``""`` if none is set, or None if ``value`` is not from pint.
    """
    registry = getattr(value, "_REGISTRY", None)
    if registry is None or isinstance(value, type):
        return None
    formatter = getattr(registry, "formatter", registry)
    return getattr(formatter, "default_format", "") or ""


def pint_text_format(default_format: str) -> str:
    """
    The unit part of a format spec for showing a pint quantity as text: the
    registry default's abbreviation (``~``) and its text style (pretty,
    compact or default), with pretty in place of a LaTeX or HTML style.
    """
    abbreviate = "~" if "~" in default_format else ""
    style = next((c for c in default_format if c in "PCD"), "P")
    return f"{abbreviate}{style}"


def is_quantity(value) -> bool:
    """True for a value with units: a pint quantity or a forallpeople Physical."""
    if isinstance(value, (int, float, complex)):
        return False
    return pint_default_format(value) is not None or callable(
        getattr(value, "_repr_latex_", None)
    )


# A number written in scientific notation, as Python formats it (2.4e+03).
SCIENTIFIC_TEXT = re.compile(r"\d[eE][-+]?\d")


def scientific_power_base(renderer: "BaseRenderer", node, rendered_base: str) -> bool:
    """
    True if the base of a power is a single value (a name, an attribute or a
    literal) shown in scientific notation, which must be bracketed:
    ``(2.4 × 10³)⁴``, not ``2.4 × 10³⁴`` (in LaTeX, ``10^{3}^{4}`` is an error).
    """
    return isinstance(node.left, (Name, Attribute, Constant)) and renderer.scientific(
        rendered_base
    )


def quantity_power_base(node, base_context: BaseRenderContext) -> bool:
    """
    True if the base of a power substitutes a quantity in the numeric column,
    which must be bracketed: ``(6 m)²``, not ``6 m²``. A unit that displays as
    its unit alone (forallpeople 4's ``mm``) is not: ``mm²``.
    """
    current_mode = getattr(base_context.current, "current_mode", None)
    return (
        current_mode == "num"
        and isinstance(node.left, (Name, Attribute))
        and is_quantity(node.left.value)
        and not displays_bare(node.left.value)
    )


# A general format code ('.5g', ',.3g', '>10g', 'n'): its precision and type.
GENERAL_FORMAT = re.compile(r"(?P<head>[^.]*?)(?:\.\d+)?(?P<type>[gGn]?)")


def value_format_code(value: Any, format_code: str) -> str:
    """
    The format code to show ``value`` with. Under a general format code (type
    ``g``, ``n`` or none, such as the default ``.5g``), an integer, or a
    quantity with an integer magnitude, keeps all its digits: ``200000``, not
    ``2e+05``. Other format codes (``.2f``, ``.3e``) apply as they are.
    """
    magnitude = getattr(value, "magnitude", value)
    if isinstance(magnitude, bool) or not isinstance(magnitude, numbers.Integral):
        return format_code
    match = GENERAL_FORMAT.fullmatch(format_code)
    if match is None or (format_code and match["head"] == format_code):
        return format_code
    return f"{match['head']}{'n' if match['type'] == 'n' else 'd'}"


@BaseRenderer.register("constant")
def render_constant(
    renderer: BaseRenderer, node: Constant, base_context: BaseRenderContext
) -> Any:
    context = base_context.current
    fc = value_format_code(node.value, context.format_code)
    # bool is an int subclass, so a numeric format code would render True as 1.
    if isinstance(node.value, bool):
        return f"{node.value}"
    # Dates and times pass a format spec to strftime, so a number format code
    # such as '.5g' would render literally instead of the value.
    if isinstance(node.value, (datetime.date, datetime.time)):
        return f"{node.value}"
    # A string value (a literal from the source, or a calculated value) is shown
    # in quotes, so it doesn't read as names or an expression: .to("kN*m"), not
    # .to(kN*m). A string a renderer built as markup (neither) is shown as it is.
    if isinstance(node.value, str):
        if node.calculated or node.source_text:
            return f'"{node.value}"'
        return node.value
    # A number literal from the source is shown as written: the format code is
    # for calculated values (substitutions and results), not the formula's own
    # coefficients and exponents.
    if is_source_number(node):
        return literal_text(node)
    if isinstance(node.value, float) and math.isinf(node.value):
        return "-∞" if node.value < 0 else "∞"
    # A format spec replaces a pint registry's default format, so its unit
    # modifiers (e.g. "~P") are added back.
    default_format = pint_default_format(node.value)
    if default_format:
        # A unit (ureg.m) has no number to format.
        number = fc if hasattr(node.value, "magnitude") else ""
        fc = f"{number}{pint_text_format(default_format)}"
    try:
        return f"{node.value:{fc}}"
    except (ValueError, TypeError):  # Format code not implemented / not a scalar
        return f"{node.value}"


def elide_items(items: list, base_context: BaseRenderContext, ellipsis: Any) -> list:
    """
    A collection's rendered items, shortened when there are more than the
    ``max_items`` render-context field allows: the first and last ``edge_items``
    around ``ellipsis``. ``max_items = 0`` (or None) keeps every item.
    """
    context = base_context.current
    max_items = getattr(context, "max_items", None)
    edge = getattr(context, "edge_items", 3)
    if max_items and len(items) > max_items and 2 * edge < len(items):
        return [*items[:edge], ellipsis, *items[-edge:]]
    return items


@BaseRenderer.register("list")
def render_list(
    renderer: BaseRenderer, node: List, base_context: BaseRenderContext
) -> Any:
    context = base_context.current
    _ = context.space
    rendered_elems = [renderer.render(elem, base_context) for elem in node.elems]
    rendered_elems = elide_items(rendered_elems, base_context, "…")
    return f"[{f',{_}'.join(rendered_elems)}]"


@BaseRenderer.register("set")
def render_list(
    renderer: BaseRenderer, node: Set, base_context: BaseRenderContext
) -> Any:
    context = base_context.current
    _ = context.space
    rendered_elems = [renderer.render(elem, base_context) for elem in node.elems]
    rendered_elems = elide_items(rendered_elems, base_context, "…")
    return f"{{{f',{_}'.join(rendered_elems)}}}"


@BaseRenderer.register("dictionary")
def render_list(
    renderer: BaseRenderer, node: Dictionary, base_context: BaseRenderContext
) -> Any:
    rendered_keys = [renderer.render(elem, base_context) for elem in node.keys]
    rendered_values = [renderer.render(elem, base_context) for elem in node.values]
    context = base_context.current
    _ = context.space
    rkv = zip(rendered_keys, rendered_values)
    items = elide_items([f":{_}".join(item) for item in rkv], base_context, "…")
    return f"{{{f',{_}'.join(items)}}}"


@BaseRenderer.register("tuple")
def render_list(
    renderer: BaseRenderer, node: Tuple, base_context: BaseRenderContext
) -> Any:
    context = base_context.current
    _ = context.space
    rendered_elems = [renderer.render(elem, base_context) for elem in node.elems]
    if node.bare:
        return f",{_}".join(rendered_elems)
    rendered_elems = elide_items(rendered_elems, base_context, "…")
    return f"({f',{_}'.join(rendered_elems)})"


@BaseRenderer.register("array_quantity")
def render_array_quantity(
    renderer: BaseRenderer, node: ArrayQuantity, base_context: BaseRenderContext
) -> Any:
    """
    A quantity of an array: the array, then its units as a scalar quantity
    shows them (``[20, 40] kN·mm``). A dimensionless quantity is its array.
    """
    magnitude = renderer.render(node.magnitude, base_context)
    units = renderer.render(node.units, base_context)
    if not units:
        return magnitude
    return renderer.join_quantity(magnitude, units, base_context)


def elide_matrix(
    rows: list, base_context: BaseRenderContext, cell_gap: Any, row_gap: Any
) -> list[list]:
    """
    A matrix's rendered rows, each shortened like a collection (``max_items``,
    ``edge_items``) around ``cell_gap``, and the rows themselves around a row
    of ``row_gap`` cells.
    """
    rows = [elide_items(list(row), base_context, cell_gap) for row in rows]
    width = len(rows[0]) if rows else 0
    return elide_items(rows, base_context, [row_gap] * width)


@BaseRenderer.register("matrix")
def render_matrix(
    renderer: BaseRenderer, node: Matrix, base_context: BaseRenderContext
) -> str:
    """A 2-D array on one line, as nested lists: ``[[1, 2], [3, 4]]``."""
    _ = base_context.current.space
    rows = [[renderer.render(cell, base_context) for cell in row] for row in node.rows]
    rows = elide_matrix(rows, base_context, "…", "…")
    return "[" + f",{_}".join("[" + f",{_}".join(row) + "]" for row in rows) + "]"


@BaseRenderer.register("inline_comment:pre")
@BaseRenderer.register("comment_line:pre")
@BaseRenderer.register("heading:pre")
def interpolate_jinja_strings(
    renderer: BaseRenderer,
    node: Union[InlineComment, CommentLine, Heading],
    base_context: BaseRenderContext,
) -> str:
    context = base_context.current
    namespace = getattr(node, "namespace", None)
    if namespace is None:
        namespace = getattr(context, "global_ns", None)
    if namespace is not None:
        template = jinja_env.from_string(node.content)
        node.content = template.render(dict(namespace))
    return node


@BaseRenderer.register("inline_comment")
def render_inline_comment(
    renderer: BaseRenderer, node: InlineComment, base_context: BaseRenderContext
) -> str:
    context = base_context.current
    return f"{context.lpar}{node.content}{context.rpar}"


def name_format_code(node: Name, base_context: BaseRenderContext) -> Optional[str]:
    """
    The format code to substitute the name ``node`` with, if it is not the
    current one: the ``# hc: -f`` of the line that assigned it (``DCR = C_f / C_r
    # hc: -f .3f``), unless the line being rendered has an ``-f`` of its own. So
    a value is shown the same way on the lines that use it as where it is
    calculated. See ``record_name_formats``.
    """
    if "format_code" in vars(base_context.line_context):
        return None
    formats = vars(base_context.global_context).get(NAME_FORMATS)
    return formats.get(node.source_identifier) if formats else None


def record_name_formats(node: CalcLine, base_context: BaseRenderContext) -> None:
    """
    Remember the format code of a line with an inline ``# hc: -f`` for each name
    it assigns, for the lines that substitute them (``name_format_code``). A
    name assigned again by a line without one is forgotten.
    """
    line_format = vars(base_context.line_context).get("format_code")
    formats = vars(base_context.global_context).setdefault(NAME_FORMATS, {})
    for target in node.assigns:
        if not isinstance(target, Name):
            continue
        if line_format is None:
            formats.pop(target.source_identifier, None)
        else:
            formats[target.source_identifier] = line_format


@BaseRenderer.register("name")
def render_name(
    renderer: BaseRenderer, node: Name, base_context: BaseRenderContext
) -> str:
    context = base_context.current
    if not hasattr(context, "current_mode"):
        raise ContextKeyError(
            f"Attempting to render the Name node while context does not have a 'current_mode' key.\n"
            f"{context=}"
        )
    if context.current_mode == "sym":
        return node.identifier
    elif context.current_mode == "num":
        # The value may be a raw scalar or a collection; render_node reifies it
        # into the matching node so each element picks up the format code.
        name_format = name_format_code(node, base_context)
        if name_format is None:
            return renderer.render_node(node.value, base_context)
        line_context = base_context.line_context
        line_context.format_code = name_format
        try:
            return renderer.render_node(node.value, base_context)
        finally:
            del line_context.format_code
    else:
        raise ContextValueError(
            f"The context.current_mode has an unrecognized value: {context.current_mode}"
        )


@BaseRenderer.register("attribute")
def render_attribute(
    renderer: BaseRenderer, node: Attribute, base_context: BaseRenderContext
) -> str:
    """
    Render an attribute access (e.g. ``math.pi``).

    Mirrors ``render_name``: the symbolic form is ``namespace.identifier`` (the
    ``__main__`` namespace is suppressed); the numeric form renders the captured
    value, falling back to the symbolic form when no value was captured.
    """
    context = base_context.current
    if not hasattr(context, "current_mode"):
        raise ContextKeyError(
            f"Attempting to render the Attribute node while context does not have a 'current_mode' key.\n"
            f"{context=}"
        )
    if node.receiver is not None:
        return f"{render_receiver(renderer, node.receiver, base_context)}.{node.identifier}"
    namespace = node.namespace
    if namespace in ("", "__main__", None):
        symbolic = node.identifier
    else:
        symbolic = f"{namespace}.{node.identifier}"
    if context.current_mode == "sym":
        return symbolic
    elif context.current_mode == "num":
        if isinstance(node.value, NoValue):
            # No runtime value was captured; fall back to the symbolic form.
            return symbolic
        # The value may be a raw scalar or a collection; render_node reifies it
        # into the matching node so each element picks up the format code.
        return renderer.render_node(node.value, base_context)
    else:
        raise ContextValueError(
            f"The context.current_mode has an unrecognized value: {context.current_mode}"
        )


def render_symbolic(renderer: BR, node: Any, base_context: BaseRenderContext) -> Any:
    """Render ``node`` in the symbolic mode, whatever the current mode is."""
    prev_mode = getattr(base_context.line_context, "current_mode", None)
    base_context.line_context.current_mode = "sym"
    try:
        return renderer.render(node, base_context)
    finally:
        base_context.line_context.current_mode = prev_mode


def render_numeric(renderer: BR, node: Any, base_context: BaseRenderContext) -> Any:
    """Render ``node`` (a node or a value) in the numeric mode, whatever the current mode is."""
    prev_mode = getattr(base_context.line_context, "current_mode", None)
    base_context.line_context.current_mode = "num"
    try:
        return renderer.render(node, base_context)
    finally:
        base_context.line_context.current_mode = prev_mode


def subscript_value(
    renderer: BR, node: Subscript, base_context: BaseRenderContext
) -> Optional[Any]:
    """
    The numeric column of a subscript: its element when one was looked up,
    else None (the handler then shows the subscript itself).
    """
    if base_context.current.current_mode == "num" and not isinstance(
        node.value, NoValue
    ):
        return renderer.render_node(node.value, base_context)
    return None


@BaseRenderer.register("subscript")
def render_subscript(
    renderer: BaseRenderer, node: Subscript, base_context: BaseRenderContext
) -> str:
    """
    An index or key lookup. The symbolic column shows it as written,
    ``xs[0]``; the numeric column shows the element. When there is no element
    (see ``Subscript.value``), the numeric column keeps the container and
    substitutes the index: ``xs[i + 1]`` -> ``xs[2 + 1]``.
    """
    value = subscript_value(renderer, node, base_context)
    if value is not None:
        return value
    _ = base_context.current.space
    container = render_symbolic(renderer, node.container, base_context)
    index = f",{_}".join(renderer.render(item, base_context) for item in node.index)
    return f"{container}[{index}]"


@BaseRenderer.register("slice")
def render_slice(
    renderer: BaseRenderer, node: Slice, base_context: BaseRenderContext
) -> str:
    """A slice in a subscript: ``1:3``, ``:n``, ``::2``."""
    parts = [
        "" if part is None else renderer.render(part, base_context)
        for part in (node.lower, node.upper, node.step)
    ]
    if node.step is None:
        parts.pop()
    return ":".join(parts)


@BaseRenderer.register("add_op")
def render_add_op(renderer: BR, node: AddOp, base_context: BaseRenderContext) -> str:
    as_infix = infix_binop(node, renderer, True, base_context)
    return f"{node.pre}{as_infix}{node.post}"


@BaseRenderer.register("sub_op")
def render_sub_op(renderer: BR, node: SubOp, base_context: BaseRenderContext) -> str:
    as_infix = infix_binop(node, renderer, True, base_context)
    return f"{node.pre}{as_infix}{node.post}"


@BaseRenderer.register("mult_op")
def render_mult_op(renderer: BR, node: AddOp, base_context: BaseRenderContext) -> str:
    as_infix = infix_binop(node, renderer, True, base_context)
    return f"{node.pre}{as_infix}{node.post}"


@BaseRenderer.register("div_op")
def render_div_op(renderer: BR, node: AddOp, base_context: BaseRenderContext) -> str:
    as_infix = infix_binop(node, renderer, True, base_context)
    return f"{node.pre}{as_infix}{node.post}"


@BaseRenderer.register("floor_op")
def render_floor_op(
    renderer: BR, node: FloorOp, base_context: BaseRenderContext
) -> str:
    as_infix = infix_binop(node, renderer, True, base_context)
    return f"{node.pre}{as_infix}{node.post}"


@BaseRenderer.register("mat_mult_op")
@BaseRenderer.register("modulo_op")
def render_modulo_op(
    renderer: BR, node: ModuloOp, base_context: BaseRenderContext
) -> str:
    as_infix = infix_binop(node, renderer, True, base_context)
    return f"{node.pre}{as_infix}{node.post}"


@BaseRenderer.register("pow_op")
def render_pow_op(renderer: BR, node: AddOp, base_context: BaseRenderContext) -> str:
    as_infix = infix_binop(node, renderer, True, base_context)
    return f"{node.pre}{as_infix}{node.post}"


@BaseRenderer.register("unary_op")
def render_unary_op(
    renderer: BR, node: HcUnaryOp, base_context: BaseRenderContext
) -> str:
    context = base_context.current
    rendered = renderer.render_node(node.operand, base_context)
    # Parenthesize the operand when it is a binary operator that binds looser
    # than the unary operator (e.g. -(a + b)); tighter operands such as a name, a
    # constant or a power (-a**b) need no parentheses. Also parenthesize a +/-
    # operand that renders with a leading sign so a numeric substitution reads as
    # -(-10.423) rather than the ambiguous --10.423.
    operand_pre = operand_precedence(node.operand, base_context)
    needs_parens = operand_pre < UNARY_PRECEDENCE
    # Python's `not` binds looser than a comparison, so `not (a < b)` parses with
    # no parens in the AST. Re-add them: `not a < b` reads as `(not a) < b`.
    if isinstance(node.operand, (Compare, HcBoolOp)):
        needs_parens = True
    if node.symbol in ("-", "+") and renderer.leading_sign(rendered):
        needs_parens = True
    if needs_parens:
        rendered = f"{context.lpar}{rendered}{context.rpar}"
    return f"{node.pre}{node.symbol}{rendered}{node.post}"


@BaseRenderer.register("gt_op")
def render_gt_op(renderer: BR, node: GtOp, base_context: BaseRenderContext) -> str:
    return f"{node.symbol}"


@BaseRenderer.register("gte_op")
def render_gte_op(renderer: BR, node: GtEOp, base_context: BaseRenderContext) -> str:
    return f"{node.symbol}"


@BaseRenderer.register("lt_op")
def render_lt_op(renderer: BR, node: LtOp, base_context: BaseRenderContext) -> str:
    return f"{node.symbol}"


@BaseRenderer.register("lte_op")
def render_lte_op(renderer: BR, node: LtEOp, base_context: BaseRenderContext) -> str:
    return f"{node.symbol}"


@BaseRenderer.register("eq_op")
def render_eq_op(renderer: BR, node: EqOp, base_context: BaseRenderContext) -> str:
    return f"{node.symbol}"


@BaseRenderer.register("neq_op")
def render_neq_op(renderer: BR, node: NeqOp, base_context: BaseRenderContext) -> str:
    return f"{node.symbol}"


@BaseRenderer.register("is_op")
def render_is_op(renderer: BR, node: IsOp, base_context: BaseRenderContext) -> str:
    return f"{node.symbol}"


@BaseRenderer.register("is_not_op")
def render_is_not_op(
    renderer: BR, node: IsNotOp, base_context: BaseRenderContext
) -> str:
    return f"{node.symbol}"


@BaseRenderer.register("in_op")
def render_in_op(renderer: BR, node: InOp, base_context: BaseRenderContext) -> str:
    return f"{node.symbol}"


@BaseRenderer.register("not_in_op")
def render_not_in_op(
    renderer: BR, node: NotInOp, base_context: BaseRenderContext
) -> str:
    return f"{node.symbol}"


@BaseRenderer.register("and_op")
def render_and_op(renderer: BR, node: AndOp, base_context: BaseRenderContext) -> str:
    return infix_boolop(node, renderer, base_context)


@BaseRenderer.register("or_op")
def render_or_op(renderer: BR, node: OrOp, base_context: BaseRenderContext) -> str:
    return infix_boolop(node, renderer, base_context)


@BaseRenderer.register("compare")
def render_compare(renderer: BR, node: Compare, base_context: BaseRenderContext) -> str:
    acc = [renderer.render(elem, base_context) for elem in node.comparison]
    return f"".join(acc)


@BaseRenderer.register("function_call:pre")
def set_function_call_parens(
    renderer: BR, node: FunctionCall, base_context: BaseRenderContext
) -> FunctionCall:
    """
    Default a function call's argument delimiters to the context's lpar/rpar.

    Only fills in a delimiter that is still empty, so a renderer's own
    'function_call:pre' rule (which runs after this one) remains free to set
    something else (e.g. LaTeX's ``\\sqrt{...}``).
    """
    context = base_context.current
    # An emptied function name marks a call a renderer rule has already set
    # in its own notation (e.g. a postfix factorial, ``n!``, with no ``pre``).
    if getattr(node.function_name, "identifier", None) == "":
        return node
    if not node.pre:
        node.pre = context.lpar
    if not node.post:
        node.post = context.rpar
    return node


# The radical sign of each root function, for the text renderers.
ROOT_SYMBOLS = {"sqrt": "√", "cbrt": "∛"}

# The namespaces of a call whose function name is read as a maths function
# (``cbrt``, ``factorial``): none, or a maths module.
MATH_CALL_NAMESPACES = ("", "__main__", "math", "cmath", "numpy", "np", "scipy.special")


def math_call_name(node: FunctionCall) -> Optional[str]:
    """
    The function name of a call to a bare or maths-module function
    (``cbrt(x)``, ``math.factorial(n)``), or None for a method or another
    module's function.
    """
    namespace = node.namespace
    if namespace and not isinstance(namespace, Name):
        return None
    identifier = getattr(namespace, "identifier", "") if namespace else ""
    if identifier not in MATH_CALL_NAMESPACES:
        return None
    return getattr(node.function_name, "identifier", None)


def is_atom(node) -> bool:
    """True if ``node`` needs no brackets before a postfix operator (``n!``)."""
    return isinstance(node, (Name, Constant, Attribute, FunctionCall))


def postfix_factorial(node: FunctionCall, lpar: str, rpar: str, bang: str = "!"):
    """
    Set a ``factorial(n)`` call as the postfix ``n!``, bracketing an argument
    that is not an atom: ``(n + 1)!``. The function name and namespace are
    emptied, which keeps the rule from applying twice.
    """
    wrap = not (len(node.args) == 1 and is_atom(node.args[0]))
    node.namespace = deque()
    node.function_name = Name(identifier="", value="")
    node.pre = lpar if wrap else ""
    node.post = f"{rpar}{bang}" if wrap else bang
    return node


@BaseRenderer.register("function_call")
def render_function_call(
    renderer: BR, node: FunctionCall, base_context: BaseRenderContext
) -> str:
    context = base_context.current
    # A function's name, and a module or object it is called on, are symbols,
    # not values: they render symbolically in both columns.
    function_name = render_symbolic(renderer, node.function_name, base_context)
    # Check for the '__main__' namespace before rendering it: a renderer's
    # 'name:sym' rules (e.g. subscript swaps) would otherwise mangle the
    # identifier and the suppression would never match. An empty namespace
    # (e.g. one a renderer rule has cleared) also renders nothing.
    if not node.namespace or getattr(node.namespace, "identifier", None) == "__main__":
        namespace = ""
    elif isinstance(node.namespace, Name):
        namespace = render_symbolic(renderer, node.namespace, base_context)
    else:
        # A method of an expression: the receiver is substituted like an operand.
        namespace = render_receiver(renderer, node.namespace, base_context)
    args = [renderer.render(arg, base_context) for arg in node.args]
    arg_str = f",{context.space}".join(args)
    if namespace:
        rendered = f"{namespace}.{function_name}{node.pre}{arg_str}{node.post}"
    else:
        rendered = f"{function_name}{node.pre}{arg_str}{node.post}"
    return rendered


def render_receiver(
    renderer: BR, receiver: Any, base_context: BaseRenderContext
) -> str:
    """
    The expression before the ``.`` of an attribute or a method of an
    expression, rendered like an operand (substituted in the numeric column)
    and parenthesized when it needs it: ``(a * b).magnitude``.
    """
    context = base_context.current
    rendered = renderer.render(receiver, base_context)
    if receiver_needs_parens(receiver):
        return f"{context.lpar}{rendered}{context.rpar}"
    return rendered


def receiver_needs_parens(namespace) -> bool:
    """
    True if the receiver of a method call is an expression that must be
    parenthesized before the ``.``, as in ``(a * b).to("mm")``. A name, call or
    collection is not.
    """
    return isinstance(namespace, (HcBinOp, HcBoolOp, HcUnaryOp, Compare, IfExp))


@BaseRenderer.register("if_exp")
def render_if_exp(renderer: BR, node: IfExp, base_context: BaseRenderContext) -> str:
    """
    A conditional expression, ``body if test else orelse``, with the keywords
    from the renderer's ``IF_EXP_KEYWORDS``. A conditional expression as the
    body or test is parenthesized; one as the ``orelse`` chains without them,
    as in Python.
    """
    context = base_context.current
    if_kw, else_kw = renderer.IF_EXP_KEYWORDS

    def part(child, wrap: bool) -> str:
        rendered = renderer.render_node(child, base_context)
        if wrap and isinstance(child, IfExp):
            return f"{context.lpar}{rendered}{context.rpar}"
        return rendered

    body = part(node.body, True)
    test = part(node.test, True)
    orelse = part(node.orelse, False)
    return f"{body}{if_kw}{test}{else_kw}{orelse}"


@BaseRenderer.register("keyword")
def render_keyword(renderer: BR, node: Keyword, base_context: BaseRenderContext) -> str:
    """A keyword argument, ``arg=value``, or ``**value`` for a mapping unpacking."""
    value = renderer.render(node.value, base_context)
    if node.arg is None:
        return f"**{value}"
    return f"{node.arg}={value}"


@BaseRenderer.register("comprehension")
def render_comprehension(
    renderer: BR, node: Comprehension, base_context: BaseRenderContext
) -> str:
    """
    Render a single ``for ... in ...`` clause of a comprehension, with the
    keywords (and their spaces) from the renderer's ``COMPREHENSION_KEYWORDS``,
    followed by its ``if`` filters (the ``if`` keyword of ``IF_EXP_KEYWORDS``).
    """
    for_kw, in_kw = renderer.COMPREHENSION_KEYWORDS
    if_kw = renderer.IF_EXP_KEYWORDS[0]
    targets = "".join(renderer.render(target, base_context) for target in node.assigns)
    iterator = "".join(renderer.render(part, base_context) for part in node.iterator)
    if node.is_async:
        for_kw = for_kw.replace("for", "async for")
    conditions = "".join(
        f"{if_kw}{renderer.render(test, base_context)}" for test in node.conditions
    )
    return f"{for_kw}{targets}{in_kw}{iterator}{conditions}"


@BaseRenderer.register("comprehension_chain")
def render_comprehension_chain(
    renderer: BR, node: ComprehensionChain, base_context: BaseRenderContext
) -> str:
    """
    Render a list/set/dict/generator comprehension (best-guess).

    Comprehension internals are loop-scoped and have no substitutable runtime
    value, so they are rendered symbolically in both the symbolic and numeric
    columns; the surrounding brackets follow the comprehension kind.
    """
    prev_mode = getattr(base_context.line_context, "current_mode", None)
    base_context.line_context.current_mode = "sym"
    context = base_context.current
    _ = context.space
    try:
        if node.comp_type == "dict":
            key = "".join(renderer.render(part, base_context) for part in node.key)
            value = "".join(renderer.render(part, base_context) for part in node.value)
            head = f"{key}: {value}"
        else:
            head = "".join(renderer.render(part, base_context) for part in node.assign)
        # Each clause starts with its own spaced ``for`` keyword.
        clauses = "".join(
            renderer.render(comp, base_context) for comp in node.comprehensions
        )
        inner = f"{head}{clauses}".strip()
    finally:
        base_context.line_context.current_mode = prev_mode
    brackets = {
        "list": ("[", "]"),
        "set": ("{", "}"),
        "dict": ("{", "}"),
        "generator": ("(", ")"),
    }
    if node.bare:
        return inner
    opener, closer = brackets.get(node.comp_type, ("[", "]"))
    return f"{opener}{inner}{closer}"


@BaseRenderer.register("lambda")
def render_lambda(renderer: BR, node: Lambda, base_context: BaseRenderContext) -> str:
    """
    A lambda as written, ``lambda x, y: x * y``, in the symbolic form in both
    columns: its names are parameters, not variables with values.
    """
    _ = base_context.current.space
    params = f",{_}".join(
        render_symbolic(renderer, p, base_context) for p in node.params
    )
    body = render_symbolic(renderer, node.body, base_context)
    return f"lambda{_}{params}:{_}{body}"


def is_lambda_line(node: CalcLine) -> bool:
    """True for an assignment of a lambda, ``f = lambda x: x * 2``."""
    tree = node.expression_tree
    return len(tree) == 1 and getattr(tree[0], "type", None) == "lambda"


@BaseRenderer.register("comment_command")
def render_comment_command(
    renderer: BR, node: CommentCommand, base_context: BaseRenderContext
) -> str:
    context = base_context.current
    nl = context.newline
    # A standalone comment command updates the *global* render context with its
    # options so they persist to the following lines. 'line_break' is a one-shot
    # directive (insert a blank line here), so it is applied locally and never
    # merged into the global context. 'None' values are argparse defaults for
    # unset flags (e.g. an unset -f) and must not clobber the current context.
    line_break = node.commands.get("line_break", False)
    for key, value in node.commands.items():
        if key in ONE_SHOT_COMMANDS or value is None:
            continue
        setattr(base_context.global_context, key, value)
    if node.commands.get("page_break", False):
        return PAGE_BREAK
    if line_break:
        return f"{nl}"
    return ""


@BaseRenderer.register("comment_line")
def render_comment_line(
    renderer: BR, node: CommentLine, base_context: BaseRenderContext
) -> str:
    return node.content


@BaseRenderer.register("heading")
def render_heading(renderer: BR, node: Heading, base_context: BaseRenderContext) -> str:
    # A heading renders as a single markdown string in the master list, its
    # markdown level reproduced from the node's ``heading_level``.
    return f"{'#' * node.heading_level} {node.content}"


@BaseRenderer.register("inline_command")
def render_inline_command(
    renderer: BR, node: InlineCommand, base_context: BaseRenderContext
) -> str:
    # Only explicitly-set command options become line overrides; 'None' values are
    # argparse defaults for unset flags and must fall through to the global context.
    overrides = {k: v for k, v in node.commands.items() if v is not None}
    base_context.line_context = RenderContext.sparse(**overrides)
    return ""


@BaseRenderer.register("ignored_line")
def render_ignored_line(renderer: BR, node, base_context: BaseRenderContext) -> str:
    return ""


@BaseRenderer.register("import")
def render_import(
    renderer: BR, node: Import, base_context: BaseRenderContext
) -> list[str]:
    # An import renders as a list of string components; the join step supplies
    # the single spaces between them.
    names = [
        (
            f"{name.identifier} as {name.value}"
            if name.value is not None
            else f"{name.identifier}"
        )
        for name in node.names
    ]
    rendered_names = ", ".join(names)
    components = ["[Python import]:"]
    if node.import_from:
        module = node.import_from_module
        dots = "." * (node.import_from_level or 0)
        components.append("from")
        if module is not None:
            components.append(f"{dots}{module}")
        elif dots:
            components.append(dots)
        components.append("import")
        components.append(rendered_names)
    else:
        components.append("import")
        components.append(rendered_names)
    return components


@BaseRenderer.register("calc_line")
def render_calcline(
    renderer: BaseRenderer, node: CalcLine, base_context: BaseRenderContext
) -> list[str] | str:
    """
    Render a CalcLine as a list of string components (columns interleaved with
    the equality symbol), e.g. ``["c", "=", "a+2", "=", "3+2", "=", "5"]``.

    Spaces, indent and the trailing newline are NOT embedded here; the join step
    inserts them. The columns present depend on ``context.mode``:
    ``ass`` (assignment target), ``sym`` (symbolic), ``num`` (numeric
    substitution) and ``res`` (result); ``full`` shows all of them. A param line
    (a bare value assignment) collapses to ``target = value``.
    """
    comment_render = None
    # The comment is rendered first because a command comment (e.g. ``# hc: -f``)
    # mutates the context that the expression columns below are rendered under.
    context = base_context.current
    param_line_pre_comment = getattr(context, "param_line", False)
    if node.comment is not None:
        comment_render = renderer.render(node.comment, base_context)
    record_name_formats(node, base_context)
    context = base_context.current
    _ = context.space
    param_line_post_comment = getattr(context, "param_line", False)
    param_line = param_line_pre_comment or param_line_post_comment

    shown = mode_columns(context.mode)
    if is_lambda_line(node):
        # A function has no value to substitute or show: only the lambda.
        shown = shown & {"ass", "sym"}
    if param_line and shown & {"sym", "num"}:
        # A param line's value is its only value column: a mode that shows any
        # of them (``ass sym``) shows ``w = 5``, not the bare ``w``.
        shown = shown | {"res"}
    base_context.line_context.break_nodes = breakable_ops(node.expression_tree)
    columns: deque = deque([])
    if "ass" in shown:
        # A chained assignment (``a = b = 3``) shows each target in turn.
        base_context.line_context.current_mode = "sym"
        columns.extend(
            renderer.render(subnode, base_context) for subnode in node.assigns
        )
    if not param_line:
        if "sym" in shown:
            base_context.line_context.current_mode = "sym"
            symbolic = "".join(
                renderer.render(subnode, base_context)
                for subnode in node.expression_tree
            )
            columns.append(symbolic)
        if "num" in shown:
            base_context.line_context.current_mode = "num"
            numeric = "".join(
                renderer.render(subnode, base_context)
                for subnode in node.expression_tree
            )
            columns.append(numeric)
    mark = ""
    if "res" in shown:
        if len(node.assigns) == 1:
            target_value = getattr(node.assigns[0], "value", NoValue())
            mark = check_mark(renderer, target_value, context)
        if not mark:
            # Every target of a chained assignment holds the same value.
            base_context.line_context.current_mode = "num"
            if param_line and is_scientific_literal(node.expression_tree):
                # A param written in scientific notation (``E = 200e3``) is
                # shown as written, not reformatted from its value (2e+05).
                columns.append(
                    "".join(
                        renderer.render(subnode, base_context)
                        for subnode in node.expression_tree
                    )
                )
            else:
                columns.append(renderer.render(node.assigns[0], base_context))

    # Drop a value column that repeats the one before it: a bare reference
    # (``q = y``, ``z = math.inf``) or a literal-only expression renders the same
    # in more than one column, which would otherwise show as ``= 3 = 3``.
    has_target = "ass" in shown
    n_targets = len(node.assigns) if has_target else 0
    head = [columns.popleft() for _target in range(min(n_targets, len(columns)))]
    values: list = []
    for column in columns:
        if not values or not renderer.same_column(column, values[-1]):
            values.append(column)
    columns = deque(head + values)
    if "res" in shown and len(columns) > len(head):
        box_result(renderer, columns, context)
    if mark and columns:
        columns[-1] = f"{columns[-1]}{mark}"

    # Multi-line ("long") mode: break the one-liner into a grid of rows that all
    # align on the equality sign -- ``target = symbolic`` on the first row, then
    # ``= numeric`` and ``= result`` on their own rows (empty id cell). Only calcs
    # with an expression to substitute qualify (a param line, or a line reduced to
    # a single column, stays a one-liner). The trailing comment rides the last
    # (result) row, which is typically the shortest.
    #
    # A line continuation in the source (``\`` or a bracketed break, #259) also
    # lays the calc out as a grid: every column starts a row of its own and each
    # continued segment of a column gets a continuation row (with no ``=``).
    multiline = getattr(context, "multiline", False)
    broken = has_target and any(CONTINUATION_MARK in column for column in columns)
    if not broken:
        columns = deque(column.replace(CONTINUATION_MARK, _) for column in columns)
    if (multiline and not param_line and len(columns) > 2) or broken:
        eq = context.assign
        target, *value_cols = columns
        rows = []
        for column in value_cols:
            first, *rest = (seg.strip() for seg in column.split(CONTINUATION_MARK))
            rows.append(["" if rows else target, eq, first])
            rows += [["", "", seg] for seg in rest]
        if comment_render:
            rows[-1][2] = f"{rows[-1][2]}{_}{comment_render}"
        base_context.line_context = RenderContext.sparse()
        return renderer.format_calc_grid(rows, base_context)

    components: deque = deque([])
    for idx, column in enumerate(columns):
        if idx > 0:
            components.append(context.assign)
        components.append(column)
    if comment_render:
        components.append(comment_render)

    base_context.line_context = (
        RenderContext.sparse()
    )  # Clear any line-specific context
    return list(components)


def is_boolean(value) -> bool:
    """True for a ``bool`` or a numpy boolean scalar."""
    return isinstance(value, bool) or type(value).__name__ == "bool_"


def is_scientific_literal(expression_tree) -> bool:
    """
    True if an expression is a single real number literal written with an
    exponent (``10E6``, ``-2.5e3``), optionally signed.
    """
    if len(expression_tree) != 1:
        return False
    node = expression_tree[0]
    if isinstance(node, HcUnaryOp) and node.symbol.strip() in ("-", "+"):
        node = node.operand
    return (
        isinstance(node, Constant)
        and is_source_number(node)
        and not isinstance(node.value, complex)
        and "e" in literal_text(node).lower()
        and not literal_text(node).lower().startswith("0x")
    )


def box_result(renderer: BaseRenderer, columns: deque, context: RenderContext) -> None:
    """
    Draw ``renderer.BOX`` around the last column of a ``# hc: --boxed`` line: its
    result, or on a ``--check`` line the substitution before the mark. Only the
    last row of a column broken by a line continuation is boxed.
    """
    if not getattr(context, "boxed", False):
        return
    head, sep, last = columns[-1].rpartition(CONTINUATION_MARK)
    box_open, box_close = renderer.BOX
    columns[-1] = f"{head}{sep}{box_open}{last}{box_close}"


def check_mark(renderer: BaseRenderer, value, context: RenderContext) -> str:
    """
    The pass or fail mark (from ``renderer.CHECK_MARKS``) that a line under
    ``# hc: --check`` shows in place of its boolean result (#251), or ``""``
    when the line is not a check or its result is not a boolean.
    """
    if not getattr(context, "check", False) or not is_boolean(value):
        return ""
    passed, failed = renderer.CHECK_MARKS
    return passed if value else failed


@BaseRenderer.register("params_block")
def render_params_block(
    renderer: BaseRenderer, node: ParamsBlock, base_context: BaseRenderContext
) -> str:
    """
    Render a ParamsBlock as a grid of ``identifier = value`` cells.

    Each child line is rendered as a param line (forced ``param_line=True``), so it
    collapses to a ``["id", "=", "value"]`` cell via the existing ``render_calcline``
    handler. A ``;`` block keeps the rows of its source: each source line is a row
    of the grid, so its layout is the one written (``node.row_sizes``), and any
    trailing comment on a line is dropped. A ``# hc: -g`` block keeps each line's
    comment and reflows its cells into ``param_cols`` columns (default 3, min 1,
    ``# hc: -c N``). Short rows are padded with ``None`` so the grid stays
    rectangular; ``format_param_grid`` turns the cell grid into the final text.
    """
    context = base_context.current
    cols = max(1, int(getattr(context, "param_cols", 3)))
    sizes = node.row_sizes or [len(node.lines)]
    source_rows: list[list] = []
    lines = iter(node.lines)
    for size in sizes:
        row = []
        for line in itertools.islice(lines, size):
            base_context.line_context.param_line = True
            rendered = renderer.render(line, base_context)
            if not rendered:
                continue  # a line hidden by ``# hc: -i``
            # Keep the id / equality / value components, plus the line comment
            # for a ``# hc: -g`` block; a ``;`` block has no place for a comment.
            if isinstance(rendered, list):
                rendered = rendered[: 4 if node.with_comments else 3]
            row.append(rendered)
        if row:
            source_rows.append(row)
    if node.row_sizes:
        rows = source_rows
        width = max((len(row) for row in rows), default=0)
    else:
        cells = [cell for row in source_rows for cell in row]
        rows = [cells[k : k + cols] for k in range(0, len(cells), cols)]
        width = cols
    for row in rows:
        row.extend([None] * (width - len(row)))
    return renderer.format_param_grid(rows, base_context)


@BaseRenderer.register("expr_line")
def render_exprline(
    renderer: BaseRenderer, node: ExprLine, base_context: BaseRenderContext
) -> str:
    """
    Render a bare expression statement (an ExprLine).

    An ExprLine has no assignment target. The three kinds of ExprLine are
    classified and rendered honestly (no dangling equals, no fabricated result):

    - *docstring / bare string*: the expression tree is a single ``str`` (built
      by the parser for a string-literal statement); render it as a plain line.
    - *return statement* (``return_expr``): lives inside a symbolic function
      definition whose names have no runtime value, so render the symbolic form
      only -- no numeric substitution.
    - *ordinary expression statement* (e.g. ``print(x)``, ``x + y``): render the
      symbolic form and its numeric substitution joined by the equality, then the
      result if the parser could evaluate the expression (``node.value``, e.g.
      ``x + y = 1 + 2 = 3``). A column that repeats the one before it is dropped,
      as in a calc line (``2 + 2 = 4``).
    """

    # A bare string-literal statement (e.g. a module or block docstring) is a
    # single Constant holding a str; render it as a plain line, not a calc.
    tree = node.expression_tree
    if (
        len(tree) == 1
        and isinstance(tree[0], Constant)
        and isinstance(tree[0].value, str)
    ):
        line = [tree[0].value]
        if node.comment is not None:
            comment_render = renderer.render(node.comment, base_context)
            if comment_render:
                line.append(comment_render)
        return line

    # The comment is rendered first because a command comment (e.g. ``# hc: -f``)
    # mutates the context that the columns below are rendered under.
    comment_render = None
    if node.comment is not None:
        comment_render = renderer.render(node.comment, base_context)
    context = base_context.current

    def render_tree(mode: str) -> str:
        base_context.line_context.current_mode = mode
        return "".join(
            renderer.render(subnode, base_context) for subnode in node.expression_tree
        )

    shown = mode_columns(context.mode)
    columns = deque([])
    if "sym" in shown:
        columns.append(render_tree("sym"))
    # A return statement has no single runtime value; omit numeric substitution.
    # So does a line marked as a param line (``# hc: -p``), which shows its result.
    param_line = getattr(context, "param_line", False)
    if not node.return_expr and not param_line and "num" in shown:
        columns.append(render_tree("num"))
    mark = check_mark(renderer, node.value, context) if "res" in shown else ""
    has_value = not isinstance(node.value, NoValue)
    if has_value and "res" in shown and not mark:
        base_context.line_context.current_mode = "num"
        columns.append(renderer.render_node(node.value, base_context))

    # A column that repeats the one before it is dropped (``2 + 2 = 4``).
    values: deque = deque([])
    for column in columns:
        if not values or column != values[-1]:
            values.append(column)
    if has_value and "res" in shown and values:
        box_result(renderer, values, context)
    if mark and values:
        values[-1] = f"{values[-1]}{mark}"

    components = deque([])
    for column in values:
        if components:
            components.append(context.assign)
        components.append(column)

    if comment_render:
        components.append(comment_render)

    base_context.line_context = RenderContext.sparse()
    return list(components)


@BaseRenderer.register("elif_block")
def render_elifblock(
    renderer: BaseRenderer, node: ElifBlock, base_context: BaseRenderContext
) -> str:
    true_clause = node.taken_branch()
    if node.branch_unknown():
        return "Which branch of the if-elif block ran is unknown: its test has no value"
    if true_clause is None:
        if not shows_if_header(base_context):
            # No branch ran: without its headers the tree shows nothing.
            return renderer._handlers["ignored_line"](renderer, node, base_context)
        return "No conditions were satisfied within the if-elif block"
    else:
        block_text = renderer.render(true_clause, base_context)
        return block_text


def render_condition(
    renderer: BaseRenderer,
    condition,
    base_context: BaseRenderContext,
    mode: str,
) -> str:
    """
    Render an if/elif condition in the given mode ('sym' or 'num') and return the
    joined string. Shared by the if/elif header handlers.

    ``condition`` may be the whole test node or a bare deque of comparison
    components. A ``Compare`` is unwrapped to its ``comparison`` deque (whose
    elements are joined tightly, matching the relational-operator symbols); any
    other test node (e.g. a boolean ``and``/``or`` op, or a lone ``Name``) is
    rendered directly.
    """
    base_context.line_context.current_mode = mode
    if isinstance(condition, Compare):
        condition = condition.comparison
    if isinstance(condition, (deque, list)):
        acc = [renderer.render(elem, base_context) for elem in condition]
        return "".join(acc)
    return renderer.render(condition, base_context)


def render_block_body(
    renderer: BaseRenderer,
    node: HcNode,
    base_context: BaseRenderContext,
) -> list[str, list]:
    """
    Render a block as ``[header_string, body_list]``: the header line as a
    string (the first element), followed by the block's body lines gathered
    into their own nested sublist. Indentation is applied by the join step,
    according to nesting depth, not embedded here.

    The header is produced by the handler registered under 'header:{node.type}'
    (empty string if none is registered), so a renderer customizes a block's
    intro line simply by registering its own 'header:...' handler.
    """
    header = renderer.render_header(node, base_context)
    body = [renderer.render(line, base_context) for line in node.lines]
    # The lines of a comments block are one line of prose: wrap them so the join
    # step reads them as a single all-string line. Only a comments block: a calc
    # renders as a string too when it is a multi-line grid (``# hc: -m``), and a
    # calcs block of such grids must keep one grid per line. A body that merely
    # *starts* with a string (an ignored ``# hc: -i`` line, or a comment before a
    # calc) must not be wrapped either, or the join step would read the string as
    # a block header and split the next line into its components.
    if (
        body
        and node.type == "comments_block"
        and all(isinstance(line, str) for line in body)
    ):
        body = [body]
    header = f"{node.header_pre}{header}{node.header_post}"
    if node.body_pre:
        body.insert(0, node.body_pre)
    if node.body_post:
        body.append(node.body_post)
    return [header, body]


@BaseRenderer.register("comments_block")
@BaseRenderer.register("calcs_block")
@BaseRenderer.register("for_block")
def render_generic_block(
    renderer: BaseRenderer, node: CommentsBlock, base_context: BaseRenderContext
) -> str:
    return render_block_body(renderer, node, base_context)


def shows_if_header(base_context: BaseRenderContext) -> bool:
    """False with ``if_header = False``: an if/elif/else shows no header lines."""
    return bool(getattr(base_context.current, "if_header", True))


@BaseRenderer.register("if_block")
@BaseRenderer.register("else_block")
def render_branch(
    renderer: BaseRenderer, node: IfBlock, base_context: BaseRenderContext
) -> list:
    """
    The branch of an if/elif/else that ran, under its header ("Since ... is
    True:", "Otherwise:"). With ``if_header = False`` the header is left out and
    the branch's lines are flush with the lines around it, as if the ``if`` were
    not there.
    """
    show_header = shows_if_header(base_context)
    block = render_block_body(renderer, node, base_context)
    if not show_header:
        block[0] = ""
    return block


@BaseRenderer.register("dive_block")
def render_dive_block(
    renderer: BaseRenderer, node: DiveBlock, base_context: BaseRenderContext
) -> list:
    """
    The body of a function a ``# hc: --dive`` line called, under a header naming
    the call. The ``# hc:`` commands in the body apply inside it only: the
    settings of the lines around it are restored after it.

    ``dive_header = False`` leaves the header out; the body then stays one level
    in (a ``HIDDEN_HEADER``), or is flush with the lines around it with
    ``dive_dedent = True``.
    """
    global_settings = dict(vars(base_context.global_context))
    base_context.line_context = RenderContext.sparse()
    context = base_context.current
    show_header = getattr(context, "dive_header", True)
    dedent = getattr(context, "dive_dedent", False)
    try:
        block = render_block_body(renderer, node, base_context)
        if not show_header:
            # No header line: the body is flush with the lines around it
            # (``dive_dedent``) or, by default, still one level in.
            block[0] = "" if dedent else HIDDEN_HEADER
        return block
    finally:
        vars(base_context.global_context).clear()
        vars(base_context.global_context).update(global_settings)
        base_context.line_context = RenderContext.sparse()


def dive_call(node: DiveBlock) -> FunctionCall:
    """The call of a dive with its bindings as arguments: ``f(a → x, b → y)``."""
    return FunctionCall(
        namespace=node.call.namespace,
        function_name=node.call.function_name,
        args=deque(node.bindings),
    )


@BaseRenderer.register("header:dive_block")
def dive_block_header(
    renderer: BaseRenderer, node: DiveBlock, base_context: BaseRenderContext
) -> str:
    _ = base_context.current.space
    call = render_symbolic(renderer, dive_call(node), base_context)
    return f"Calculating{_}{call}:"


def folds(node: Binding, base_context: BaseRenderContext) -> bool:
    """
    True if ``dive_fold`` is on and ``node`` passes a name as the parameter of
    the same name (``F_y → F_y``), which is then shown as the name alone.
    """
    return (
        bool(getattr(base_context.current, "dive_fold", False))
        and node.parameter is not None
        and not node.is_default
        and isinstance(node.argument, Name)
        and node.argument.source_identifier == node.parameter.source_identifier
    )


@BaseRenderer.register("binding")
def render_binding(
    renderer: BaseRenderer, node: Binding, base_context: BaseRenderContext
) -> str:
    """
    An argument of a dived call and its parameter: ``argument → parameter``, both
    symbolic, or ``parameter=value`` for a parameter left at its default. With
    ``dive_fold = True``, an argument passed under its own name is the name alone.
    """
    if node.parameter is None:
        return render_symbolic(renderer, node.argument, base_context)
    parameter = render_symbolic(renderer, node.parameter, base_context)
    if node.is_default:
        default = render_numeric(renderer, _reify(node.default), base_context)
        return f"{parameter}={default}"
    if folds(node, base_context):
        return parameter
    _ = base_context.current.space
    argument = render_symbolic(renderer, node.argument, base_context)
    return f"{argument}{_}{renderer.DIVE_ARROW}{_}{parameter}"


@BaseRenderer.register("header:comments_block")
def comments_block_header(
    renderer: BaseRenderer, node: CommentsBlock, base_context: BaseRenderContext
) -> Optional[str]:
    return ""


@BaseRenderer.register("header:calcs_block")
def calcs_block_header(
    renderer: BaseRenderer, node: CalcsBlock, base_context: BaseRenderContext
) -> Optional[str]:
    return ""


@BaseRenderer.register("header:else_block")
def else_block_header(
    renderer: BaseRenderer, node: ElseBlock, base_context: BaseRenderContext
) -> str:
    return "Otherwise:"


@BaseRenderer.register("header:if_block")
def if_block_header(
    renderer: BaseRenderer, node: IfBlock, base_context: BaseRenderContext
) -> str:
    context = base_context.current
    _ = context.space
    sym_expr = render_condition(renderer, node.test, base_context, "sym")
    num_expr = render_condition(renderer, node.test, base_context, "num")
    return f"Since{_}({sym_expr}){_}->{_}({num_expr}){_}is{_}True:"


@BaseRenderer.register("header:for_block")
def for_block_header(
    renderer: BaseRenderer, node: ForBlock, base_context: BaseRenderContext
) -> str:
    context = base_context.current
    _ = context.space
    base_context.line_context.current_mode = "sym"
    target = renderer.render(node.assigns[0], base_context)
    iterable = renderer.render(node.iterator[0], base_context)
    return f"Iterating{_}over{_}each{_}{target}{_}in{_}{iterable}:"


def is_literal_expr(node) -> bool:
    """
    True if ``node`` is a compile-time literal: a constant, a unary op or binary
    op whose operands are literals (e.g. ``-5``, ``3 + 4j``), or a collection
    whose elements are all literals. Used to decide whether a collection
    assignment is a param line.
    """
    if isinstance(node, Constant):
        return True
    if isinstance(node, HcUnaryOp):
        return is_literal_expr(node.operand)
    if isinstance(node, HcBinOp):
        return is_literal_expr(node.left) and is_literal_expr(node.right)
    if isinstance(node, (List, Tuple, Set)):
        return all(is_literal_expr(el) for el in node.elems)
    if isinstance(node, Dictionary):
        return all(is_literal_expr(el) for el in node.keys) and all(
            is_literal_expr(el) for el in node.values
        )
    return False


def _is_scalar_literal(node) -> bool:
    """
    A bare scalar literal, or a unary op applied to one (e.g. ``2``, ``-10.423``).
    Deliberately excludes bare binary ops so an ordinary calc like ``y = 2 + 3``
    still shows its symbolic/numeric substitution.
    """
    if isinstance(node, Constant):
        return True
    if isinstance(node, HcUnaryOp):
        return _is_scalar_literal(node.operand)
    return False


def units_input_line(node: CalcLine, context) -> bool:
    """True if ``# hc: -u`` applies to ``node`` and it is a number times units."""
    inline = node.comment.commands if isinstance(node.comment, InlineCommand) else {}
    units = inline.get("units")
    if units is None:
        units = getattr(context, "units", False)
    return (
        bool(units)
        and len(node.expression_tree) == 1
        and "res" in mode_columns(inline.get("mode") or context.mode)
        and is_units_input(node.expression_tree[0])
    )


@BaseRenderer.register("calc_line:pre")
def toggle_param_line(
    renderer: BaseRenderer, node: CalcLine, base_context: BRC
) -> CalcLine:
    """
    A 'pre' rule on calc_line: decide whether the line is a "param line" (a bare
    value assignment that collapses to ``target = value``, hiding the symbolic
    and numeric-substitution columns). Runs before the calc_line handler reads
    ``context.param_line``.

    A line is a param line when its RHS is a single scalar literal (a constant or
    a unary-negated constant, e.g. ``-10.423``) or a literal collection (a
    ``list``/``tuple``/``set``/``dict`` whose every element is itself a literal).
    A collection containing a variable name still shows its substitution.

    Under ``# hc: -u`` (``context.units``, or the line's own inline command), a
    number times units (``P = 5 * kN``, see ``units.is_units_input``) is a
    param line too, unless the mode hides the result: the collapsed line shows
    only the value, so it would show nothing but the name.
    """
    context = base_context.current
    if getattr(context, "param_line", False) == True:
        return node
    if units_input_line(node, context):
        base_context.line_context.param_line = True
        return node
    rhs = node.expression_tree[0] if len(node.expression_tree) == 1 else None
    is_literal_collection = isinstance(
        rhs, (List, Tuple, Set, Dictionary)
    ) and is_literal_expr(rhs)
    if rhs is not None and (_is_scalar_literal(rhs) or is_literal_collection):
        base_context.line_context.param_line = True
    else:
        base_context.line_context.param_line = node.pars_nesting
    return node


def infix_boolop(
    node: HcBoolOp,
    renderer: BaseRenderer,
    base_context: BRC = None,
) -> str:
    """
    Render an n-ary boolean operator (``and``/``or``) by joining its operands
    with the operator symbol, surrounded by the context space (``a and b``).

    An operand that binds looser than this operator is parenthesized -- in
    practice an ``or`` nested inside an ``and`` (``a and (b or c)``). Comparisons
    and arithmetic bind tighter, so they are never wrapped. Precedence and
    parenthesization mirror ``infix_binop``.
    """
    context = base_context.current
    _ = context.space
    lpar = context.lpar
    rpar = context.rpar
    this_pre = OP_PRECEDENCE.get(type(node), float("-inf"))
    parts = []
    for value in node.values:
        rendered = renderer.render_node(value, base_context)
        vpre = OP_PRECEDENCE.get(type(value), float("inf"))
        if vpre < this_pre:
            rendered = f"{lpar}{rendered}{rpar}"
        parts.append(rendered)
    joined = f"{_}{node.symbol}{_}".join(parts)
    return f"{node.pre}{joined}{node.post}"


def infix_binop(
    node: BinOp,
    renderer: BaseRenderer,
    allow_spaces=True,
    base_context: BRC = None,
) -> str:
    precedence = OP_PRECEDENCE
    associativity = {
        AddOp: "left",
        SubOp: "left",
        MultOp: "left",
        DivOp: "left",
        FloorOp: "left",
        ModuloOp: "left",
        MatMultOp: "left",
        PowOp: "right",
    }
    commutativity = {
        AddOp: 1,
        SubOp: 0,
        MultOp: 1,
        DivOp: 0,
        FloorOp: 0,
        ModuloOp: 0,
        MatMultOp: 0,
        PowOp: 0,
    }
    node_type = node.__class__
    pre = precedence.get(node_type)
    assoc = associativity.get(node_type)
    commut = commutativity.get(node_type)
    context = base_context.current
    lpar = context.lpar
    rpar = context.rpar
    left = node.left
    right = node.right
    symbol = node.symbol
    ltype = left.__class__
    rtype = right.__class__
    lpre = operand_precedence(left, base_context)
    rpre = operand_precedence(right, base_context)
    _ = context.space
    if not allow_spaces:
        _ = ""
    render_left = renderer.render_node(left, base_context)
    render_right = renderer.render_node(right, base_context)
    # A continuation inside an operand that gets brackets is dropped (see
    # ``breakable_ops``); this one is kept, beside the operator, if it is marked.
    brk = CONTINUATION_MARK if id(node) in getattr(context, "break_nodes", ()) else ""
    before = brk if brk and node.line_break == "before" else _
    after = brk if brk and node.line_break == "after" else _
    # A power's base that renders with a leading sign (e.g. b substituted as
    # -10.423) must be wrapped, otherwise -10.423² reads as -(10.423²).
    if lpre < pre or (
        node_type is PowOp
        and (
            renderer.leading_sign(render_left)
            or quantity_power_base(node, base_context)
            or scientific_power_base(renderer, node, render_left)
        )
    ):
        left_portion = f"{lpar}{render_left.replace(CONTINUATION_MARK, _)}{rpar}"
    else:
        left_portion = render_left

    right_portion = render_right
    # A right operand that renders with a leading sign (a negative value
    # substituted in the numeric column) is wrapped: 7·(-3), not 7·-3.
    wrapped_right = f"{lpar}{render_right.replace(CONTINUATION_MARK, _)}{rpar}"
    if renderer.leading_sign(render_right):
        right_portion = wrapped_right
    elif rpre <= pre:
        if rpre < pre:
            right_portion = wrapped_right
        elif rpre == pre and not commut:
            right_portion = wrapped_right
    # An empty symbol means juxtaposition (e.g. a superscript power like b²), so
    # the operands butt together with no surrounding spaces.
    if symbol == "":
        return f"{left_portion}{right_portion}"
    return f"{left_portion}{before}{symbol}{after}{right_portion}"


# __init_subclass__ does not fire for BaseRenderer itself, so register it explicitly.
_RENDERER_REGISTRY.setdefault(BaseRenderer.name, BaseRenderer)
