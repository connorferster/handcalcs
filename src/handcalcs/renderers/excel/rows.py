"""
The row model: what the ExcelRenderer produces and the writer lays out.

``ExcelRenderer.render()`` turns a handcalcs sequence into a flat list of these
records. They hold everything the writer needs (names, formulas, cached values,
rich text, formats) and nothing about cell positions, so all handcalcs logic is
testable without opening a workbook.
"""

from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Optional

from .rich_text import RichText


@dataclass
class CalcRow:
    """``| symbol | = | symbolic | = | formula | unit | comment |``"""

    name: str
    symbol: RichText
    symbolic: RichText
    formula: str
    cached: Any
    number_format: str
    unit: Optional[str] = None
    comment: Optional[str] = None
    hidden: bool = False
    # A ``# hc: --check`` row: its TRUE/FALSE value is shown green/red.
    check: bool = False
    # A ``# hc: --boxed`` row: its value cell has a border.
    boxed: bool = False
    # The row's outline level: 1 inside a ``# hc: --dive``, 2 inside a dive in a
    # dive, ... (Excel's row grouping, which folds a dive away).
    outline: int = 0


@dataclass
class ParamRow:
    """
    ``| symbol | = | comment | = | value | unit |``

    ``formula`` is ``None`` for a literal input (the value cell holds
    ``value``); a calculation forced to the param layout with ``# hc: -p``
    keeps its formula, with ``value`` as the cached result.
    """

    name: str
    symbol: RichText
    value: Any
    number_format: str
    formula: Optional[str] = None
    unit: Optional[str] = None
    comment: Optional[str] = None
    hidden: bool = False
    check: bool = False
    boxed: bool = False
    outline: int = 0


@dataclass
class HeadingRow:
    text: str
    level: int = 1
    outline: int = 0


@dataclass
class CommentRow:
    """One paragraph: the lines of a CommentsBlock (or a docstring)."""

    text: str
    outline: int = 0


@dataclass
class DiveRow:
    """The header of a ``# hc: --dive``: the call, its arguments as parameters."""

    text: str
    outline: int = 0


@dataclass
class BlankRow:
    """A ``# hc: -b`` line break."""

    outline: int = 0


@dataclass
class PageBreakRow:
    """A ``# hc: --pagebreak``: a printed page starts at the next row."""


Row = CalcRow | ParamRow | HeadingRow | CommentRow | DiveRow | BlankRow | PageBreakRow
