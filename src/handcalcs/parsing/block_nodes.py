from collections import deque
from dataclasses import dataclass, field
from typing import Any, Optional, Callable
from .nodes import List, Tuple, Dictionary, Set, HcNode
from .line_nodes import CalcLine, ExprLine, CommentLine
from .inline_nodes import FunctionCall, InlineComment, InlineCommand


@dataclass
class HcBlockNode(HcNode):
    level: int = 0
    header_pre: str = ""
    header_post: str = ""
    body_pre: str = ""
    body_post: str = ""


@dataclass
class ParamsBlock(HcBlockNode):
    lines: deque[CalcLine] = field(default_factory=deque)
    # True for a block opened by ``# hc: -g``: each cell keeps its line comment.
    # A ``;`` block has nowhere to put one, so its comments are dropped.
    with_comments: bool = False
    # For a ``;`` block, how many of ``lines`` each source line holds: the grid
    # keeps the source's rows. Empty for a ``# hc: -g`` block, which reflows its
    # cells into ``param_cols`` columns.
    row_sizes: list[int] = field(default_factory=list)
    type: str = "params_block"


@dataclass
class CommentsBlock(HcBlockNode):
    """CommentsBlock is an abstraction to allow formatting to apply to a group of CommentLines
    recognizing that the linebreaks in the code are not necessarily important
    to the rendered result."""

    lines: deque[CommentLine] = field(default_factory=deque)
    type: str = "comments_block"


@dataclass
class CalcsBlock(HcBlockNode):
    """CalcsBlock is an abstraction to allow formatting to apply to a group of CalcLines
    recognizing that groups of calcs look good if they are grouped together."""

    lines: deque[CalcLine] = field(default_factory=deque)
    type: str = "calcs_block"


# Use leading underscores for attribute
@dataclass
class ForBlock(HcBlockNode):
    lines: deque[HcBlockNode | CalcLine | ExprLine] = field(default_factory=deque)
    assigns: deque[str] = field(default_factory=deque)
    iterator: deque[HcBlockNode | ExprLine | List | Tuple | Dictionary | str] = field(
        default_factory=deque
    )
    type: str = "for_block"


@dataclass
class DiveBlock(HcBlockNode):
    """
    The body of a function called on a ``# hc: --dive`` line, with the values of
    that call: shown before the line. ``call`` is the call as written, and
    ``bindings`` its arguments matched to the function's parameters (see
    ``Binding``); ``lines`` is the parsed body, ending at the ``return`` that
    ran. ``comment`` is the calling line's inline comment, so that a ``# hc:
    -i`` there hides the dive too.
    """

    call: Optional[FunctionCall] = None
    bindings: deque = field(default_factory=deque)
    lines: deque = field(default_factory=deque)
    name: str = ""
    comment: Optional[InlineComment | InlineCommand] = None
    # The name the function returns at its end (``return M_r``), or None.
    returns: Optional[str] = None
    type: str = "dive_block"


@dataclass
class IfBlock(HcBlockNode):
    lines: deque[HcBlockNode | CalcLine | ExprLine] = field(default_factory=deque)
    test: deque[HcBlockNode | str | float | int | Any] = field(default_factory=deque)
    orelse: deque[HcBlockNode | CalcLine | ExprLine] = field(default_factory=deque)
    is_true: Optional[bool] = None
    type: str = "if_block"


@dataclass
class ElseBlock(HcBlockNode):
    lines: deque[Any] = field(default_factory=deque)
    type: str = "else_block"


@dataclass
class ElifBlock(HcBlockNode):
    lines: deque[IfBlock] = field(default_factory=deque)
    type: str = "elif_block"

    @classmethod
    def from_if_tree(cls, ib: IfBlock):
        def flatten_if_tree(ib: IfBlock) -> deque[IfBlock]:
            acc = deque([ib])
            orelse = ib.orelse
            if len(orelse) == 1 and isinstance(orelse[0], IfBlock):
                # `elif`: the parser wraps the chained branch in a single nested
                # IfBlock, which continues the flattened chain.
                acc.extend(flatten_if_tree(orelse[0]))
            elif orelse:
                # Plain `else` (one *or more* statements): the whole orelse body
                # becomes the ElseBlock's lines. Passing it positionally would
                # bind it to the inherited `level` field, so name it explicitly.
                acc.append(ElseBlock(lines=orelse))
            # An empty `orelse` deque means there was no else/elif branch.
            return acc

        flattened_tree = flatten_if_tree(ib)
        return cls(lines=flattened_tree)

    def taken_branch(self) -> "IfBlock | ElseBlock | None":
        """
        The branch that ran: the first ``if``/``elif`` whose test is true, else
        the ``else`` branch, or None when no branch ran or when it is unknown
        (see ``branch_unknown``).
        """
        for branch in self.lines:
            if isinstance(branch, IfBlock) and branch.is_true is None:
                return None
            if getattr(branch, "is_true", False):
                return branch
        if self.lines and isinstance(self.lines[-1], ElseBlock):
            return self.lines[-1]
        return None

    def branch_unknown(self) -> bool:
        """
        True when a test before the branch that ran could not be evaluated, so
        which branch ran is unknown.
        """
        for branch in self.lines:
            if not isinstance(branch, IfBlock) or branch.is_true:
                return False
            if branch.is_true is None:
                return True
        return False
