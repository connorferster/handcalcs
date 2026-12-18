import re
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from typing import Optional, Any
from handcalcs.renderers.base import (
    HiddenHeader,
    elide_items,
    elide_matrix,
    value_format_code,
    render_subscript as render_bracketed_subscript,
    subscript_value,
    BaseRenderer,
    RenderContext,
    BaseRenderContext,
    ContextKeyError,
    ContextValueError,
    render_condition,
    OP_PRECEDENCE,
    operand_precedence,
    is_source_number,
    literal_text,
    pint_default_format,
    quantity_power_base,
    PAGE_BREAK,
    math_call_name,
    postfix_factorial,
    receiver_needs_parens,
    scientific_power_base,
    render_receiver,
    render_symbolic,
    render_params_block as base_render_params_block,
    dive_call,
)
from handcalcs.renderers.prose import Span, prose_spans

from handcalcs.renderers.identifiers import (
    IdentifierOptions,
    Symbol,
    identifier_options,
    indexed_symbol,
    is_identifier,
    parse_identifier,
)

# Node type imports only used for typing
from handcalcs.parsing.sympy_substitution import is_sympy
from handcalcs.parsing.nodes import (
    HcNode,
    Name,
    Attribute,
    Matrix,
    Subscript,
    NoValue,
    Constant,
    List,
    Tuple,
    Set,
    Dictionary,
)
from handcalcs.parsing.operator_nodes import (
    AddOp,
    MultOp,
    SubOp,
    DivOp,
    ModuloOp,
    FloorOp,
    PowOp,
    HcBinOp,
    HcUnaryOp,
    EqOp,
    GtOp,
    GtEOp,
    LtOp,
    LtEOp,
    NeqOp,
    HcCompOp,
)
from handcalcs.parsing.inline_nodes import (
    InlineComment,
    FunctionCall,
    Keyword,
    Compare,
    ComprehensionChain,
    Lambda,
)
from handcalcs.parsing.line_nodes import (
    CalcLine,
    ExprLine,
    Import,
    Heading,
    CommentLine,
)
from handcalcs.parsing.block_nodes import (
    DiveBlock,
    IfBlock,
    ElseBlock,
    ElifBlock,
    CalcsBlock,
    ForBlock,
    ParamsBlock,
)

BRC = BaseRenderContext


LATEX_SPECIAL_CHARS = {
    "\\": "\\textbackslash{}",
    "&": "\\&",
    "%": "\\%",
    "$": "\\$",
    "#": "\\#",
    "_": "\\_",
    "{": "\\{",
    "}": "\\}",
    "~": "\\textasciitilde{}",
    "^": "\\textasciicircum{}",
}


def latex_escape(text: str) -> str:
    """
    Escape the LaTeX special characters in a plain-text string so it can be
    emitted in text mode (headings, comment paragraphs, inline comments, ...).
    """
    return "".join(LATEX_SPECIAL_CHARS.get(char, char) for char in text)


def latex_text(text: str) -> str:
    """
    Escape prose text for text mode: the LaTeX specials, a backtick, and an
    opening quote set as a left quote (TeX otherwise sets ``'a'`` as two right
    quotes).
    """
    text = latex_escape(text).replace("`", "\\textasciigrave{}")
    text = re.sub(r'(^|[\s(\[])"', r"\1``", text)
    text = re.sub(r"(^|[\s(\[])'", r"\1`", text)
    return text.replace('"', "''")


def latex_prose(text: str, *, math: bool = False, in_math: bool = False) -> str:
    """
    Escape a comment written as prose (headings, comment paragraphs, inline
    comments) and typeset its light markup (see ``renderers.prose``): a pair of
    backticks becomes ``\\texttt{}``, ``**bold**`` ``\\textbf{}`` and ``*italic*``
    ``\\emph{}``. An unpaired backtick is kept literally.

    With ``math``, a ``$...$`` span is passed through as math: as ``$...$``, or as
    ``\\(...\\)`` when the prose sits in a ``\\text{}`` inside math (``in_math``,
    an inline comment), where a ``$`` would end a ``$``-delimited math group for
    MathJax.
    """
    typeset = []
    for span in prose_spans(text, math=math):
        typeset.append(latex_span(span, in_math))
    return "".join(typeset)


def latex_span(span: Span, in_math: bool = False) -> str:
    """One span of prose, typeset for text mode (see ``latex_prose``)."""
    if span.kind == "code":
        return f"\\texttt{{{latex_escape(span.text)}}}"
    if span.kind == "math":
        return f"\\({span.text}\\)" if in_math else f"${span.text}$"
    if span.kind == "strong":
        return f"\\textbf{{{latex_text(span.text)}}}"
    if span.kind == "em":
        return f"\\emph{{{latex_text(span.text)}}}"
    return latex_text(span.text)


## WIDTH ESTIMATE
#
# TeX cannot break a line inside an ``aligned`` box, so the renderer estimates
# how wide each row will be when typeset and re-lays out the rows that would
# overrun the line (see ``LatexRenderer.MAX_ROW_WIDTH``). Widths are in points of
# a 10pt Computer Modern math font; checked against TeX, the estimate of
# real calc rows is within about 10% of the typeset width.

_LATEX_TOKEN = re.compile(r"\\[A-Za-z]+\*?|\\.|\s+|.", re.S)
_SPACE_WIDTHS = {
    "\\ ": 3.33,
    "\\,": 1.67,
    "\\:": 2.22,
    "\\;": 2.78,
    "\\!": -1.67,
    "\\quad": 10.0,
    "\\qquad": 20.0,
    "~": 3.33,
}
# Glyph widths; binary operators and relations add their spacing on top.
_BINOP_WIDTHS = {
    "+": 7.78,
    "-": 7.78,
    "\\cdot": 2.78,
    "\\times": 7.78,
    "\\pm": 7.78,
    "\\mp": 7.78,
    "\\bmod": 18.0,
}
_RELATION_WIDTHS = {
    "=": 7.78,
    "<": 7.78,
    ">": 7.78,
    "\\le": 7.78,
    "\\ge": 7.78,
    "\\lt": 7.78,
    "\\gt": 7.78,
    "\\ne": 7.78,
    "\\in": 6.67,
    "\\notin": 6.67,
    "\\approx": 7.78,
}
_DELIMITER_WIDTHS = {
    "(": 3.89,
    ")": 3.89,
    "[": 2.78,
    "]": 2.78,
    "|": 2.78,
    "\\{": 5.0,
    "\\}": 5.0,
    ".": 0.0,
    "\\lfloor": 4.44,
    "\\rfloor": 4.44,
    "\\lceil": 4.44,
    "\\rceil": 4.44,
}
_SIZED_DELIMITERS = {"\\left", "\\right", "\\bigl", "\\bigr", "\\Bigl", "\\Bigr"}
# Commands whose braced argument is set at the current size; the first group
# is set upright (in text or roman letters).
_UPRIGHT_WRAPPERS = {
    "\\mathrm",
    "\\text",
    "\\operatorname",
    "\\texttt",
    "\\mathsf",
    "\\mbox",
    "\\textrm",
}
_WRAPPERS = _UPRIGHT_WRAPPERS | {
    "\\mathit",
    "\\mathbf",
    "\\boldsymbol",
    "\\mathcal",
    "\\hat",
    "\\bar",
    "\\dot",
    "\\ddot",
    "\\tilde",
    "\\vec",
    "\\overline",
    "\\mathbin",
    "\\mathrel",
    "\\mathop",
}
_ZERO_WIDTH = {"&", "\\displaystyle", "\\textstyle", "\\limits", "\\nolimits"}
_NAMED_OPERATORS = {
    "\\sin",
    "\\cos",
    "\\tan",
    "\\exp",
    "\\log",
    "\\ln",
    "\\sinh",
    "\\cosh",
    "\\tanh",
    "\\arcsin",
    "\\arccos",
    "\\arctan",
    "\\max",
    "\\min",
}
# Letters far from the average letter width.
_UPRIGHT_LETTERS = {
    "m": 8.33,
    "w": 7.22,
    "i": 2.78,
    "l": 2.78,
    "j": 3.06,
    "t": 3.89,
    "f": 3.06,
    "r": 3.92,
    "s": 3.94,
    "M": 9.17,
    "W": 10.28,
    "I": 3.61,
    "J": 5.14,
}
_ITALIC_LETTERS = {
    "m": 8.78,
    "w": 7.16,
    "i": 3.45,
    "l": 2.98,
    "j": 4.12,
    "t": 3.61,
    "f": 4.9,
    "r": 4.51,
    "M": 9.7,
    "W": 9.44,
    "I": 4.4,
    "J": 5.53,
}


def _latex_argument(tokens: list[str], i: int) -> tuple[list[str], int]:
    """
    The tokens of the macro argument at ``tokens[i]`` (a braced group, or a
    single token) and the index just past it.
    """
    while i < len(tokens) and tokens[i] == " ":
        i += 1
    if i >= len(tokens):
        return [], i
    if tokens[i] != "{":
        return [tokens[i]], i + 1
    depth = 0
    for j in range(i, len(tokens)):
        if tokens[j] == "{":
            depth += 1
        elif tokens[j] == "}":
            depth -= 1
            if depth == 0:
                return tokens[i + 1 : j], j + 1
    return tokens[i + 1 :], len(tokens)


def _latex_width(
    tokens: list[str], scale: float, display: bool, upright: bool
) -> float:
    """
    Width of a run of tokens at ``scale`` (1 for text size, smaller for
    scripts). ``display`` is True in display style, where the parts of a
    fraction keep the full size; ``upright`` is True inside ``\\mathrm``/``\\text``,
    where a space is a real space.
    """
    total = 0.0
    spaced = scale == 1.0  # operator spacing vanishes in script styles
    script = max(scale * 0.7, 0.5)
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if token == "{":
            group, i = _latex_argument(tokens, i - 1)
            total += _latex_width(group, scale, display, upright)
        elif token == " ":
            total += 3.33 * scale if upright else 0.0
        elif token in ("^", "_"):
            group, i = _latex_argument(tokens, i)
            total += _latex_width(group, script, False, False)
        elif token in ("\\frac", "\\dfrac", "\\tfrac"):
            numerator, i = _latex_argument(tokens, i)
            denominator, i = _latex_argument(tokens, i)
            inner = scale if display else script
            total += 2.4 * scale + max(
                _latex_width(numerator, inner, False, False),
                _latex_width(denominator, inner, False, False),
            )
        elif token == "\\sqrt":
            group, i = _latex_argument(tokens, i)
            total += 8.33 * scale + _latex_width(group, scale, display, False)
        elif token in _SIZED_DELIMITERS:
            delimiter, i = _latex_argument(tokens, i)
            total += _DELIMITER_WIDTHS.get("".join(delimiter), 3.89) * scale
        elif token == "\\color":
            _color, i = _latex_argument(tokens, i)
        elif token in _WRAPPERS:
            group, i = _latex_argument(tokens, i)
            total += _latex_width(
                group, scale, display, upright or token in _UPRIGHT_WRAPPERS
            )
        elif token in _SPACE_WIDTHS:
            total += _SPACE_WIDTHS[token] * scale
        elif token in _BINOP_WIDTHS:
            total += (_BINOP_WIDTHS[token] + (4.44 if spaced else 0.0)) * scale
        elif token in _RELATION_WIDTHS:
            total += (_RELATION_WIDTHS[token] + (5.56 if spaced else 0.0)) * scale
        elif token in _NAMED_OPERATORS:
            total += (5.0 * (len(token) - 1) + 1.67) * scale
        elif token in _ZERO_WIDTH or token == "}":
            continue
        elif token in ("(", ")"):
            total += 3.89 * scale
        elif token in (".", ";", ":", "'", "!", "|", "[", "]"):
            total += 2.78 * scale
        elif token == ",":
            total += (2.78 + (1.67 if spaced and not upright else 0.0)) * scale
        elif token.isdigit():
            total += 5.0 * scale
        elif token.isalpha() and len(token) == 1:
            letters = _UPRIGHT_LETTERS if upright else _ITALIC_LETTERS
            if token in letters:
                total += letters[token] * scale
            elif token.isupper():
                total += (7.2 if upright else 7.6) * scale
            else:
                total += (5.0 if upright else 5.6) * scale
        elif token.startswith("\\") and len(token) > 2:
            total += 6.5 * scale  # a symbol command: a Greek letter, \infty, ...
        else:
            total += 5.0 * scale
    return total


def estimate_latex_width(latex: str) -> float:
    """
    Approximate width, in points at 10pt, of ``latex`` typeset as one line of
    display-style math. Alignment markers (``&``) take no width.
    """
    tokens = [
        " " if token.isspace() else token for token in _LATEX_TOKEN.findall(latex)
    ]
    return _latex_width(tokens, 1.0, True, False)


GREEK_LOWER = {
    name: f"\\{name}"
    for name in (
        "alpha",
        "beta",
        "gamma",
        "delta",
        "epsilon",
        "varepsilon",
        "zeta",
        "eta",
        "theta",
        "vartheta",
        "iota",
        "kappa",
        "mu",
        "nu",
        "xi",
        "pi",
        "varpi",
        "rho",
        "varrho",
        "sigma",
        "varsigma",
        "tau",
        "upsilon",
        "phi",
        "varphi",
        "chi",
        "psi",
        "omega",
    )
} | {"omicron": "o", "lamb": "\\lambda"}

# LaTeX only defines the capitals that differ from a Latin letter; the rest are
# typeset as the upright Latin letter they look like.
GREEK_UPPER = (
    {
        name: f"\\{name}"
        for name in (
            "Gamma",
            "Delta",
            "Theta",
            "Xi",
            "Pi",
            "Sigma",
            "Upsilon",
            "Phi",
            "Psi",
            "Omega",
        )
    }
    | {
        name: f"\\mathrm{{{letter}}}"
        for name, letter in (
            ("Alpha", "A"),
            ("Beta", "B"),
            ("Epsilon", "E"),
            ("Zeta", "Z"),
            ("Eta", "H"),
            ("Iota", "I"),
            ("Kappa", "K"),
            ("Mu", "M"),
            ("Nu", "N"),
            ("Omicron", "O"),
            ("Rho", "P"),
            ("Tau", "T"),
            ("Chi", "X"),
        )
    }
    | {"Lamb": "\\Lambda"}
)

GREEK = GREEK_LOWER | GREEK_UPPER

# Namespaces whose attributes are mathematical constants (``math.pi``); the
# namespace is dropped when the attribute is shown symbolically.
MATH_NAMESPACES = ("math", "cmath", "numpy", "np", "scipy.constants")
MATH_CONSTANTS = {"inf": "\\infty", "nan": "\\mathrm{NaN}"}


# Characters a symbol's text can hold (a ``\\$`` or ``___`` in a ``symbols``
# spec) that are special in math mode.
LATEX_MATH_CHARS = {
    "\\": "\\backslash{}",
    "_": "\\_",
    "$": "\\$",
    "%": "\\%",
    "&": "\\&",
    "#": "\\#",
    "{": "\\{",
    "}": "\\}",
    "~": "\\text{\\textasciitilde}",
    "^": "\\text{\\textasciicircum}",
    "'": "\\text{'}",
    " ": "\\ ",
}


def latex_word(text: str) -> str:
    """One character in math italic; a longer word (not a number) upright."""
    typeset = "".join(LATEX_MATH_CHARS.get(char, char) for char in text)
    if len(text) > 1 and not text.removeprefix("-").isdigit():
        return f"\\mathrm{{{typeset}}}"
    return typeset


_UPRIGHT = re.compile(r"\\mathrm\{([^{}]*)\}")


def latex_subscripts(parts: list[str]) -> str:
    """
    Sibling subscripts joined by commas, with neighbouring upright words set as
    one group (``\\mathrm{pl,Rd}``, as in Eurocode notation).
    """
    joined: list[str] = []
    for part in parts:
        upright = _UPRIGHT.fullmatch(part)
        previous = _UPRIGHT.fullmatch(joined[-1]) if joined else None
        if upright and previous:
            joined[-1] = f"\\mathrm{{{previous.group(1)},{upright.group(1)}}}"
        else:
            joined.append(part)
    return ",".join(joined)


def latex_symbol(symbol: Symbol) -> str:
    """Typeset a parsed ``Symbol`` (see ``latex_identifier``)."""
    if symbol.is_text:
        # No Greek letter: the base is one symbol or one upright word.
        typeset = latex_word(symbol.text())
    else:
        typeset = "\\ ".join(
            " ".join(
                GREEK[text] if is_greek else latex_word(text)
                for is_greek, text in pieces
            )
            for pieces in symbol.words
        )
    for accent in symbol.accents:
        typeset = f"\\{accent}{{{typeset}}}"
    superscripts = ",".join(latex_symbol(sup) for sup in symbol.superscripts)
    if symbol.primes and not superscripts:
        typeset += "'" * symbol.primes
    elif symbol.primes or superscripts:
        primes = "\\prime" * symbol.primes
        typeset += f"^{{{primes}{superscripts}}}"
    if symbol.subscripts:
        subscripts = latex_subscripts([latex_symbol(sub) for sub in symbol.subscripts])
        typeset += f"_{{{subscripts}}}"
    return typeset


def latex_identifier(identifier: str, options: IdentifierOptions | None = None) -> str:
    """
    Typeset a Python identifier as a LaTeX math symbol (see
    ``identifiers.parse_identifier``).

    - Single underscores are subscripts: ``N_pl_Rd`` -> ``N_{\\mathrm{pl,Rd}}``
      in the comma style (the default), ``x_a_b`` -> ``x_{a_{b}}`` in the nested
      style.
    - Double underscores are spaces and triple underscores literal underscores.
    - A component that names a greek letter becomes that letter
      (``omega_2`` -> ``\\omega_{2}``), and so does a Unicode Greek letter
      (``σ_R`` -> ``\\sigma_{R}``, ``ΔH`` -> ``\\Delta H``) and, with
      ``greek_prefixes``, a leading Greek name followed by an uppercase letter
      or a digit (``DeltaH`` -> ``\\Delta H``). Each ``__``-separated word gets
      the same lookup (``Delta__H`` -> ``\\Delta\\ H``).
    - ``hat``, ``bar``, ``prime`` and ``star`` decorate the component before
      them (``x_hat`` -> ``\\hat{x}``, ``M_star`` -> ``M^{*}``).
    - Any other component longer than one character is a word, set upright
      (``class_section`` -> ``\\mathrm{class}_{\\mathrm{section}}``).
    - An identifier in ``options.symbols`` is typeset from its spec.

    Text that isn't an identifier (it already holds LaTeX, from a ``name:pre``
    rule or an earlier pass) is returned unchanged, so the swap is idempotent.
    """
    options = options or IdentifierOptions()
    if identifier not in options.symbols and not is_identifier(identifier):
        return identifier
    return latex_symbol(parse_identifier(spell_accents(identifier), options))


# Unicode combining accents and the identifier accent each one spells.
COMBINING_ACCENTS = {
    "\u0302": "hat",
    "\u0304": "bar",
    "\u0305": "bar",
    "\u0307": "dot",
    "\u0308": "ddot",
}


def spell_accents(identifier: str) -> str:
    """
    Spell a combining accent in an identifier as its ``_accent`` suffix
    (``x̄`` -> ``x_bar``, ``ŷ_2`` -> ``y_hat_2``), so it is typeset with an
    accent command rather than passed to LaTeX as raw Unicode.
    """
    if identifier.isascii():
        return identifier
    # Decompose precomposed letters (ŷ is one code point) to find the accents.
    decomposed = unicodedata.normalize("NFD", identifier)
    if not any(mark in decomposed for mark in COMBINING_ACCENTS):
        return identifier
    out = ""
    for char in decomposed:
        accent = COMBINING_ACCENTS.get(char)
        out += f"_{accent}" if accent else char
    return unicodedata.normalize("NFC", out)


# The LaTeX symbol of each operator node type (see ``swap_operator_symbols``).
OPERATOR_SYMBOLS = {
    "mult_op": "\\cdot",
    "add_op": "+",
    "sub_op": "-",
    "modulo_op": "\\bmod",
    "mat_mult_op": "\\mathbin{@}",
    "lt_op": " < ",
    "gt_op": " > ",
    "lte_op": " \\le ",
    "gte_op": " \\ge ",
    "eq_op": " == ",
    "neq_op": " \\ne ",
    "in_op": " \\in ",
    "not_in_op": " \\notin ",
    "is_op": " \\;\\mathrm{is}\\; ",
    "is_not_op": " \\;\\mathrm{is\\ not}\\; ",
    "and_op": "\\;\\mathrm{and}\\;",
    "or_op": "\\;\\mathrm{or}\\;",
}


# Python math functions typeset as LaTeX operators (see ``swap_func_symbols``).
MATH_FUNCS = {
    "sin": "\\sin",
    "cos": "\\cos",
    "tan": "\\tan",
    "sqrt": "\\sqrt",
    "exp": "\\exp",
    "sinh": "\\sinh",
    "tanh": "\\tanh",
    "cosh": "\\cosh",
    "asin": "\\arcsin",
    "acos": "\\arccos",
    "atan": "\\arctan",
    "atan2": "\\arctan",
    "asinh": "\\operatorname{arcsinh}",
    "acosh": "\\operatorname{arccosh}",
    "atanh": "\\operatorname{arctanh}",
}


class LatexRenderer(BaseRenderer):
    """
    Renders a HandCalcs sequence as a LaTeX fragment (requires amsmath) that can
    be pasted into the body of a .tex document.

    Prose (headings, comment paragraphs, imports, block headers) is emitted as
    text-mode paragraphs. Each run of calc lines (a CalcsBlock) becomes one
    flush-left display-style ``aligned`` group, aligned on the first ``=`` of every row. The
    body of a nested block (if/for/def) is indented with a ``list`` environment.

    The class attributes below are the structural tokens; override them in a
    subclass to change the document wrappers.
    """

    name = "latex"

    # Math groups are set flush-left as displaystyle boxes (not centred
    # displays), so they line up with the prose and show a nested block's indent.
    # Each box goes through ``\hcfit`` (FIT_DEFINITION), which scales it down
    # to the line width if it is still too wide: TeX cannot break a line inside
    # an ``aligned`` box, so an over-long group would otherwise run off the page.
    MATH_OPEN = "\\noindent\\hcfit{$\\displaystyle\n\\begin{aligned}[t]"
    MATH_CLOSE = "\\end{aligned}$}"
    # Defines ``\hcfit``; written once at the top of any output that uses it.
    # ``\providecommand`` keeps a definition of your own. The scaling needs
    # graphicx; without it an over-wide group is set at full size, as before.
    FIT_DEFINITION = (
        "\\providecommand{\\hcfit}[1]{\\sbox0{#1}%\n"
        "  \\ifdim\\wd0>\\linewidth\\ifdefined\\resizebox"
        "\\resizebox{\\linewidth}{!}{\\usebox0}%\n"
        "  \\else\\usebox0\\fi\\else\\usebox0\\fi}"
    )
    # The widest a calc row may be, in points at 10pt (the text width of a
    # default ``article``), before it is laid out over several lines as with
    # ``# hc: -m``: ``target = symbolic``, then ``= numeric`` and ``= result``
    # each on a row of their own. A row that is still too wide gets a math
    # group of its own, so only that group is scaled down by ``\hcfit``.
    # ``None`` turns both off.
    MAX_ROW_WIDTH: Optional[float] = 345.0
    # True while a ``# hc: -g`` grid, which may be reflowed to fit the line, is
    # formatted (see ``render_params_block``); a ``;`` grid keeps its rows.
    reflow_param_grid = False
    # Vertical space before and after each math group (a box has none of the
    # display skip a centred display gets).
    MATH_SKIP = "\\medskip"
    PARAGRAPH = "\\noindent "
    ROW_SEP = " \\\\\n"
    # A ``# hc: -b`` line break: one blank line.
    LINE_BREAK = "\\vspace{\\baselineskip}"
    PAGE_BREAK = "\\newpage"
    CONTINUATION_INDENT = "\\quad"
    BLOCK_OPEN = "\\begin{list}{}{\\setlength{\\leftmargin}{1.5em}}\\item[]"
    BLOCK_CLOSE = "\\end{list}"
    # Collections longer than MAX_ITEMS show only their first and last
    # EDGE_ITEMS items (see ``join_items``).
    MAX_ITEMS = 10
    # An inline comment renders as COMMENT_OPEN + text + COMMENT_CLOSE.
    COMMENT_OPEN = "\\quad\\text{("
    COMMENT_CLOSE = ")}"
    # Typeset ``$...$`` in comments as math (``comment_math``); see ``__init__``.
    COMMENT_MATH = True
    HEADINGS = ("section*", "subsection*", "subsubsection*", "paragraph*")
    # Symbol tables used by the swap rules; override in a subclass to change them.
    OPERATOR_SYMBOLS = OPERATOR_SYMBOLS
    MATH_FUNCS = MATH_FUNCS
    # A ``# hc: --check`` mark; ``\\checkmark`` needs amssymb and ``\\color``
    # xcolor (MathJax and KaTeX have both).
    CHECK_MARKS = (
        "\\quad{\\color{green}\\checkmark}",
        "\\quad{\\color{red}\\boldsymbol{\\times}}",
    )
    # A ``# hc: --boxed`` result; ``\\boxed`` is amsmath's (MathJax and KaTeX
    # have it too).
    BOX = ("\\boxed{", "}")
    IF_EXP_KEYWORDS = ("\\;\\mathrm{if}\\;", "\\;\\mathrm{else}\\;")
    COMPREHENSION_KEYWORDS = ("\\;\\mathrm{for}\\;", "\\;\\mathrm{in}\\;")
    DIVE_ARROW = "\\rightarrow"
    # A file written by ``to_file`` is a complete document; the output itself is
    # a fragment for a document's body. amssymb and xcolor are for CHECK_MARKS,
    # graphicx for scaling an over-wide math group (FIT_DEFINITION).
    preamble = (
        "\\documentclass{article}\n"
        "\\usepackage{amsmath}\n"
        "\\usepackage{amssymb}\n"
        "\\usepackage{xcolor}\n"
        "\\usepackage{graphicx}\n"
        "\\begin{document}\n"
    )
    postamble = "\\end{document}\n"

    def __init__(self, comment_math: Optional[bool] = None) -> None:
        """
        ``comment_math``: typeset a ``$...$`` span in a comment (heading, comment
        line or inline comment) as math, ``# stress in $\\sigma_x$``. True by
        default (``COMMENT_MATH``); with False, a ``$`` in a comment is always shown
        as a dollar sign. A literal ``$`` can also be written ``\\$``.
        """
        super().__init__()
        self.comment_math = self.COMMENT_MATH if comment_math is None else comment_math

    def create_context(self, **kwargs):
        # Spacing inside math mode is insignificant, so space/newline stay plain
        # whitespace; all LaTeX structure is added by ``join_item``.
        context = BaseRenderContext(
            global_context=RenderContext(
                space=" ",
                newline="\n",
                indent="",
                lpar="\\left(",
                rpar="\\right)",
                **kwargs,
            ),
            line_context=RenderContext.sparse(),
        )
        return context

    def complete(self, tree: list, base_context: BRC):
        body = self.join(tree, base_context).strip()
        if self.FIT_DEFINITION and "\\hcfit{" in body:
            body = f"{self.FIT_DEFINITION}\n\n{body}"
        return body + "\n"

    def join_item(self, item, depth: int, base_context: BRC) -> list[str]:
        """
        LaTeX counterpart of ``BaseRenderer.join_item``. Master-list shapes:

        - bare string -> a text paragraph (headings, the params grid, which is
          already a complete math group); a one-shot line break -> ``\\medskip``;
        - headerless block whose body is opened by MATH_OPEN (a CalcsBlock) ->
          one ``aligned`` math group, rows separated by ``\\\\``, no group at
          all when every row is empty (e.g. all lines ``# hc: -i``);
        - other headerless block (a CommentsBlock) -> its body at this level;
        - ``[header, body]`` -> the header paragraph, then the body indented in
          a ``list`` environment;
        - all-string list -> a text paragraph whose parts join with a space.
        """
        if not item:
            return []
        context = base_context.current
        if isinstance(item, str):
            if item == PAGE_BREAK:
                return [f"{self.PAGE_BREAK}\n\n"]
            if not item.strip():
                return [f"{self.LINE_BREAK}\n\n"]
            return [f"{self.paragraph(item)}\n\n"]
        if isinstance(item[-1], list):
            header, body = item[0], item[-1]
            if body and body[0] == self.MATH_OPEN:
                return self.join_math_group(body[1:-1], depth, base_context)
            if isinstance(header, HiddenHeader):
                # A dive without its header: the body still indented.
                return [
                    f"{self.BLOCK_OPEN}\n",
                    *self.join_items(body, depth + 1, base_context),
                    f"{self.BLOCK_CLOSE}\n\n",
                ]
            if not (isinstance(header, str) and header.strip()):
                return self.join_items(body, depth, base_context)
            return [
                f"{self.paragraph(header)}\n\n",
                f"{self.BLOCK_OPEN}\n",
                *self.join_items(body, depth + 1, base_context),
                f"{self.BLOCK_CLOSE}\n\n",
            ]
        joined = context.space.join(item)
        if not joined.strip():
            return []
        return [f"{self.paragraph(joined)}\n\n"]

    def scientific(self, rendered: str) -> bool:
        """A value typeset as ``2.4 \\times 10^{3}`` (or ``10^{3}`` alone)."""
        text = rendered.lstrip("-+ ")
        return "\\times 10^{" in text or text.startswith("10^{")

    def join_quantity(self, magnitude: str, units: str, base_context: BRC) -> str:
        """A quantity of an array, its units set apart as a scalar's are."""
        return f"{magnitude}\\ {units}"

    def paragraph(self, text: str) -> str:
        """
        Prefix a text paragraph with PARAGRAPH (``\\noindent``) unless it is
        already a complete structural command (a heading or a math group).
        """
        if text.startswith(
            (
                "\\section",
                "\\subsection",
                "\\subsubsection",
                "\\paragraph",
                self.MATH_SKIP,
                self.PARAGRAPH,
            )
        ):
            return text
        return f"{self.PARAGRAPH}{text}"

    def join_math_group(self, rows: list, depth: int, base_context: BRC) -> list[str]:
        """
        Join the rows of a CalcsBlock into a single ``aligned`` math group.

        A row wider than MAX_ROW_WIDTH (even after ``join_math_row`` has split
        it over several lines) is set as a group of its own, so that when
        ``\\hcfit`` scales it down to the line width the rows around it keep
        their size.
        """
        math_rows = [self.join_math_row(row, base_context) for row in rows]
        math_rows = [row for row in math_rows if row]
        groups: list[list[str]] = [[]]
        for row in math_rows:
            if self.row_too_wide(row):
                groups += [[row], []]
            else:
                groups[-1].append(row)
        return [f"{self.math_group(group)}\n\n" for group in groups if group]

    def row_too_wide(self, row: str) -> bool:
        """
        True when a joined ``aligned`` row (which may span several lines,
        separated by ROW_SEP) has a line estimated wider than MAX_ROW_WIDTH.
        """
        if self.MAX_ROW_WIDTH is None:
            return False
        return any(
            estimate_latex_width(line) > self.MAX_ROW_WIDTH
            for line in row.split(self.ROW_SEP)
        )

    def math_group(self, rows: list[str]) -> str:
        """
        Wrap pre-joined ``aligned`` rows in MATH_OPEN/MATH_CLOSE, with MATH_SKIP
        paragraphs before and after.
        """
        body = self.ROW_SEP.join(rows)
        return f"{self.MATH_SKIP}\n{self.MATH_OPEN}\n{body}\n{self.MATH_CLOSE}\n\n{self.MATH_SKIP}"

    def join_math_row(self, row, base_context: BRC) -> str:
        """
        Join one calc line's components into an ``aligned`` row, placing the
        alignment point ``&`` before its first assignment symbol. A string row
        (a pre-formatted multiline grid, or a one-shot line break) passes
        through unchanged; a line break is dropped since rows are already
        separated. An inline comment stays at the end of its line's row.

        A row with substitution columns (more than ``target = value``) that
        would be wider than MAX_ROW_WIDTH is laid out over several lines, like
        a ``# hc: -m`` calc (see ``split_math_row``).
        """
        context = base_context.current
        if isinstance(row, str):
            return row.strip()
        parts = list(row)
        if parts and parts[0] == "":
            return ""
        if parts.count(context.assign) > 1 and self.row_too_wide(
            context.space.join(parts)
        ):
            return self.split_math_row(parts, base_context)
        if context.assign in parts:
            idx = parts.index(context.assign)
            parts[idx] = f"&{parts[idx]}"
        return context.space.join(parts).strip()

    def split_math_row(self, parts: list[str], base_context: BRC) -> str:
        """
        Lay out the components of a calc row (``target = symbolic = numeric =
        result``) as a multiline grid: the target and the first column on the
        first line, then one line per further column, each opened by its
        assignment symbol at the alignment point (``format_calc_grid``). An
        inline comment, the last part, rides the last (result) line.
        """
        context = base_context.current
        _ = context.space
        columns: list[list[str]] = [[]]
        for part in parts:
            if part == context.assign:
                columns.append([])
            else:
                columns[-1].append(part)
        target, *values = (_.join(column).strip() for column in columns)
        rows = [
            ["" if k else target, context.assign, value]
            for k, value in enumerate(values)
        ]
        return self.format_calc_grid(rows, base_context)

    def format_param_grid(self, rows: list, base_context: BRC) -> str:
        """
        A params grid is its own ``aligned`` group, laid out like the v1 params
        cell: each ``id = value [comment]`` cell is an ``r l`` column pair and
        cells are joined by a bare ``&``. As in v1, a thin ``\\;`` after each value
        is the gap between cells. In a grid with comments, a comment sits one ``\\;``
        after its value (its leading ``\\quad`` is dropped) and every non-last cell
        is followed by a ``\\qquad``, so the gap to the next assignment is wider
        than the gap inside a cell, whether or not that cell has a comment.

        A grid estimated wider than MAX_ROW_WIDTH is first reflowed into fewer
        columns (see ``fit_param_grid``).
        """
        _ = base_context.current.space
        rows = self.fit_param_grid(rows, base_context)
        lines = [
            f"{_}&".join(cells) for cells in self.param_grid_cells(rows, base_context)
        ]
        return self.math_group(lines)

    def fit_param_grid(self, rows: list, base_context: BRC) -> list:
        """
        A ``# hc: -g`` grid unchanged if it fits in MAX_ROW_WIDTH, otherwise its
        cells, in reading order, reflowed into the most columns that fit (one
        column at the least; a grid still too wide is scaled down by
        ``\\hcfit``). A ``;`` grid keeps the rows as written.
        """
        if self.MAX_ROW_WIDTH is None or not self.reflow_param_grid:
            return rows
        cells = [cell for row in rows for cell in row if cell is not None]
        n_cols = max((len(row) for row in rows), default=0)
        for cols in range(n_cols, 1, -1):
            grid = (
                rows
                if cols == n_cols
                else [cells[k : k + cols] for k in range(0, len(cells), cols)]
            )
            if self.param_grid_width(grid, base_context) <= self.MAX_ROW_WIDTH:
                return grid
        return [[cell] for cell in cells]

    def param_grid_width(self, rows: list, base_context: BRC) -> float:
        """Estimated width of a params grid: the widest cell of each column, summed."""
        widths: list[float] = []
        for cells in self.param_grid_cells(rows, base_context):
            for k, cell in enumerate(cells):
                width = estimate_latex_width(cell)
                if k < len(widths):
                    widths[k] = max(widths[k], width)
                else:
                    widths.append(width)
        return sum(widths)

    def param_grid_cells(self, rows: list, base_context: BRC) -> list[list[str]]:
        """The ``aligned`` text of each cell of a params grid, row by row."""
        _ = base_context.current.space
        has_comments = any(
            cell is not None and len(cell) > 3 and str(cell[3])
            for row in rows
            for cell in row
        )
        lines = []
        for row in rows:
            # ``aligned`` allows ragged rows, so trailing padding cells are dropped.
            row = list(row)
            while row and row[-1] is None:
                row.pop()
            cells = []
            for k, cell in enumerate(row):
                if cell is None:
                    cells.append("&")
                    continue
                ident, eq, val, *comment = list(map(str, cell)) + ["", "", ""]
                text = f"{ident} &{eq}{_}{val}"
                if not has_comments:
                    text += f"{_}\\;"
                else:
                    if comment and comment[0]:
                        text += f"{_}\\;{_}{comment[0].removeprefix(chr(92) + 'quad')}"
                    if k < len(row) - 1:
                        text += f"{_}\\qquad"
                cells.append(text)
            lines.append(cells)
        return lines

    def format_calc_grid(self, rows: list, base_context: BRC) -> str:
        """
        A multiline (``# hc: -m``) calc: one ``aligned`` row per ``[id, eq, value]``
        triple, all aligned on ``eq``. Returned as a single pre-joined string that
        sits as one row inside its CalcsBlock's math group.

        A row with an empty ``eq`` continues the row above (a line continuation in
        the source) and is indented by ``CONTINUATION_INDENT``. An empty group
        ``{}`` closes the row before it and opens the continuation, so an operator
        at the break keeps its binary spacing.
        """
        _ = base_context.current.space
        lines = []
        for k, (ident, eq, val) in enumerate(rows):
            if not eq:
                val = f"{self.CONTINUATION_INDENT}{_}{{}}{val}"
            if k + 1 < len(rows) and not rows[k + 1][1]:
                val = f"{val}{{}}"
            lines.append(f"{ident}{_}&{eq}{_}{val}".strip())
        return self.ROW_SEP.join(lines)


LR = LatexRenderer


## TEXT-MODE HANDLERS


@LR.register("heading")
def render_heading(renderer: LR, node: Heading, base_context: BRC) -> str:
    level = min(node.heading_level, len(renderer.HEADINGS)) - 1
    content = latex_prose(node.content, math=renderer.comment_math)
    return f"\\{renderer.HEADINGS[level]}{{{content}}}"


@LR.register("comment_line")
def render_comment_line(renderer: LR, node: CommentLine, base_context: BRC) -> str:
    return latex_prose(node.content, math=renderer.comment_math)


@LR.register("import")
def render_import(renderer: LR, node: Import, base_context: BRC) -> str:
    """
    An import renders as a single typewriter line of the Python source.
    """
    return f"\\texttt{{{latex_escape(import_source(node))}}}"


def import_source(node: Import) -> str:
    """The Python source of an import statement, rebuilt from its node."""
    names = ", ".join(
        (
            f"{name.identifier} as {name.value}"
            if name.value is not None
            else f"{name.identifier}"
        )
        for name in node.names
    )
    if node.import_from:
        dots = "." * (node.import_from_level or 0)
        module = node.import_from_module or ""
        source = f"from {dots}{module} import {names}"
    else:
        source = f"import {names}"
    return source


@LR.register("header:if_block")
def if_block_header(renderer: LR, node: IfBlock, base_context: BRC) -> str:
    sym_expr = render_condition(renderer, node.test, base_context, "sym")
    num_expr = render_condition(renderer, node.test, base_context, "num")
    # Fixed-size \\bigl( \\bigr) rather than \\left( \\right): TeX cannot break
    # a line inside a \\left...\\right group, and a long condition must wrap.
    return (
        f"Since $\\bigl({sym_expr}\\bigr) \\rightarrow "
        f"\\bigl({num_expr}\\bigr)$ is True:"
    )


@LR.register("header:for_block")
def for_block_header(renderer: LR, node: ForBlock, base_context: BRC) -> str:
    base_context.line_context.current_mode = "sym"
    target = renderer.render(node.assigns[0], base_context)
    iterable = renderer.render(node.iterator[0], base_context)
    return f"Iterating over each ${target}$ in ${iterable}$:"


@LR.register("header:dive_block")
def dive_block_header(renderer: LR, node: DiveBlock, base_context: BRC) -> str:
    call = render_symbolic(renderer, dive_call(node), base_context)
    return f"Calculating ${call}$:"


@LR.register("function_call")
def render_function_call(renderer: LR, node: FunctionCall, base_context: BRC) -> str:
    """
    A function's name and namespace are symbols, not values, so they render
    symbolically in both columns (``acc.append(11.31)``, not the
    namespace's runtime value). The symbolic pass applies the 'name:sym' swaps
    to the identifiers in place, so the numeric pass reuses those identifiers
    rather than re-rendering (which would apply the non-idempotent swaps twice).
    """
    context = base_context.current
    symbolic = getattr(context, "current_mode", "sym") == "sym"
    namespace_node = node.namespace
    if not namespace_node or getattr(namespace_node, "identifier", None) == "__main__":
        namespace = ""
    elif not isinstance(namespace_node, Name):
        # A method of an expression, (a * b).to("mm"): the receiver is
        # rendered like any operand, substituted in the numeric column.
        namespace = renderer.render(namespace_node, base_context)
        if receiver_needs_parens(namespace_node):
            namespace = f"{context.lpar}{namespace}{context.rpar}"
    elif "." in namespace_node.identifier:
        # A dotted namespace (np.linalg) is typeset part by part.
        options = identifier_options(renderer, base_context)
        namespace = ".".join(
            latex_identifier(part, options)
            for part in namespace_node.identifier.split(".")
        )
    elif symbolic:
        namespace = renderer.render(namespace_node, base_context)
    else:
        namespace = getattr(namespace_node, "identifier", "")
    if symbolic:
        function_name = renderer.render(node.function_name, base_context)
    else:
        function_name = node.function_name.identifier
    args = ", ".join(renderer.render(arg, base_context) for arg in node.args)
    prefix = f"{namespace}." if namespace else ""
    return f"{prefix}{function_name}{node.pre}{args}{node.post}"


@LR.register("keyword")
def render_keyword(renderer: LR, node: Keyword, base_context: BRC) -> str:
    """
    A keyword argument. The keyword is a symbol in both columns, typeset like
    an identifier (``days=3`` -> ``\\mathrm{days} = 3``); a ``**mapping``
    unpacking renders as ``\\ast\\ast`` before the mapping.
    """
    value = renderer.render(node.value, base_context)
    if node.arg is None:
        return f"\\ast\\ast {value}"
    return f"{latex_identifier(node.arg, identifier_options(renderer, base_context))} = {value}"


@LR.register("params_block")
def render_params_block(renderer: LR, node: ParamsBlock, base_context: BRC) -> str:
    """
    The base params grid, marking a ``# hc: -g`` grid (one without
    ``row_sizes``) as free to reflow into fewer columns if it is too wide for
    the line (``fit_param_grid``). A ``;`` grid keeps the layout written.
    """
    renderer.reflow_param_grid = not node.row_sizes
    try:
        return base_render_params_block(renderer, node, base_context)
    finally:
        renderer.reflow_param_grid = False


@LR.register("calcs_block:pre")
def calcs_block_pre_post(
    renderer: LR, node: CalcsBlock, base_context: BRC
) -> CalcsBlock:
    """
    Marks the body of a CalcsBlock as a math group: ``join_item`` recognises
    the MATH_OPEN/MATH_CLOSE sentinels and joins the rows between them as one
    ``aligned`` environment.
    """
    node.body_pre = renderer.MATH_OPEN
    node.body_post = renderer.MATH_CLOSE
    return node


## SWAP RULES


@LR.register("name:sym")
def swap_identifier(renderer: LR, node: Name, base_context: BRC) -> Name:
    """
    Typeset a Name's identifier (see ``latex_identifier``).

    Registered as a 'sym' rule on the Name node: the identifier is only shown in
    symbolic mode (numeric mode renders the Name's value instead).
    """
    node.identifier = latex_identifier(
        node.identifier, identifier_options(renderer, base_context)
    )
    return node


@LR.register("attribute")
def render_attribute(renderer: LR, node: Attribute, base_context: BRC) -> str:
    """
    An attribute access. Math-library namespaces are dropped so that constants
    read as symbols (``math.pi`` -> ``\\pi``); any other namespace is kept and
    typeset like a Name (``\\mathrm{beam}.\\mathrm{length}``). The numeric
    column shows the captured value, as for a Name.
    """
    context = base_context.current
    options = identifier_options(renderer, base_context)
    if node.receiver is not None:
        receiver = render_receiver(renderer, node.receiver, base_context)
        return f"{receiver}.{latex_identifier(node.identifier, options)}"
    if context.current_mode == "num" and not isinstance(node.value, NoValue):
        return renderer.render_node(node.value, base_context)
    identifier = MATH_CONSTANTS.get(node.identifier) or latex_identifier(
        node.identifier, options
    )
    namespace = node.namespace
    if namespace in ("", "__main__", None) or namespace in MATH_NAMESPACES:
        return identifier
    namespace = ".".join(
        latex_identifier(part, options) for part in namespace.split(".")
    )
    return f"{namespace}.{identifier}"


@LR.register("lambda")
def render_lambda(renderer: LR, node: Lambda, base_context: BRC) -> str:
    """A lambda as written, with ``lambda`` upright: ``\\mathrm{lambda}\\;x\\colon x``."""
    params = ", ".join(render_symbolic(renderer, p, base_context) for p in node.params)
    body = render_symbolic(renderer, node.body, base_context)
    return f"\\mathrm{{lambda}}\\;{params}\\colon\\;{body}"


@LR.register("subscript")
def render_subscript(renderer: LR, node: Subscript, base_context: BRC) -> str:
    """
    An index or key lookup. A name indexed by integers, short strings or names
    shows each index as a subscript (``xs[0]`` -> ``\\mathrm{xs}_{0}``,
    ``M_Ed[i]`` -> ``M_{\\mathrm{Ed},i}``); any other lookup is shown in
    brackets. The numeric column shows the element, as for a Name.
    """
    value = subscript_value(renderer, node, base_context)
    if value is not None:
        return value
    if node.labels is None:
        return render_bracketed_subscript(renderer, node, base_context)
    options = identifier_options(renderer, base_context)
    return latex_symbol(indexed_symbol(node.container.identifier, node.labels, options))


@LR.register("mult_op:pre")
@LR.register("add_op:pre")
@LR.register("sub_op:pre")
@LR.register("modulo_op:pre")
@LR.register("mat_mult_op:pre")
@LR.register("lt_op:pre")
@LR.register("gt_op:pre")
@LR.register("lte_op:pre")
@LR.register("gte_op:pre")
@LR.register("eq_op:pre")
@LR.register("neq_op:pre")
@LR.register("in_op:pre")
@LR.register("not_in_op:pre")
@LR.register("is_op:pre")
@LR.register("is_not_op:pre")
@LR.register("and_op:pre")
@LR.register("or_op:pre")
def swap_operator_symbols(renderer: LR, node: HcNode, base_context: BRC) -> HcNode:
    """
    Swap an operator's Python symbol for its LaTeX form.

    The symbol is looked up by node type (not by its current symbol), so the
    swap is idempotent across the symbolic and numeric passes. Comparison and
    membership symbols carry their own spacing because Compare joins its parts
    with no separator.
    """
    node.symbol = renderer.OPERATOR_SYMBOLS[node.type]
    return node


@LR.register("unary_op:pre")
def swap_unary_not(renderer: LR, node: HcUnaryOp, base_context: BRC) -> HcUnaryOp:
    if node.symbol.strip() == "not":
        node.symbol = "\\mathrm{not}\\;"
    return node


def _wrap_signed(rendered: str, base_context: BRC) -> str:
    """Parenthesise an operand that renders with a leading sign."""
    context = base_context.current
    if rendered.lstrip().startswith(("-", "+")):
        return f"{context.lpar}{rendered}{context.rpar}"
    return rendered


@LR.register("pow_op")
def render_pow_op(renderer: LR, node: PowOp, base_context: BRC) -> str:
    """
    ``{base}^{exponent}``. The exponent is braced, so it never needs parens. The
    base is parenthesised when it binds no tighter than the power (including a
    left-nested power, since ``**`` is right-associative) or renders signed.
    """
    context = base_context.current
    base = renderer.render_node(node.left, base_context)
    exponent = renderer.render_node(node.right, base_context)
    base_pre = operand_precedence(node.left, base_context)
    # A value whose own LaTeX is already bracketed (see format_latex_repr) is
    # not bracketed twice.
    own_brackets = base.startswith("\\left(") and base.endswith("\\right)")
    if base_pre <= OP_PRECEDENCE[PowOp] or (
        (
            quantity_power_base(node, base_context)
            or scientific_power_base(renderer, node, base)
        )
        and not own_brackets
    ):
        base = f"{context.lpar}{base}{context.rpar}"
    else:
        base = _wrap_signed(base, base_context)
    return f"{base}^{{{exponent}}}"


@LR.register("div_op")
def render_div_op(renderer: LR, node: DivOp, base_context: BRC) -> str:
    """``\\frac{num}{den}``: the fraction bar groups both operands, so no parens."""
    numerator = renderer.render_node(node.left, base_context)
    denominator = renderer.render_node(node.right, base_context)
    return f"\\frac{{{numerator}}}{{{denominator}}}"


@LR.register("floor_op")
def render_floor_op(renderer: LR, node: FloorOp, base_context: BRC) -> str:
    numerator = renderer.render_node(node.left, base_context)
    denominator = renderer.render_node(node.right, base_context)
    return f"\\left\\lfloor\\frac{{{numerator}}}{{{denominator}}}\\right\\rfloor"


## VALUES


def format_latex_number(value, format_code: str) -> str:
    """
    Format a real number with ``format_code`` and typeset any exponent as
    ``\times 10^{n}`` (e.g. ``2e+05`` -> ``2 \times 10^{5}``).
    """
    try:
        formatted = f"{value:{format_code}}"
    except (ValueError, TypeError):
        formatted = f"{value}"
    return typeset_latex_number(formatted)


def typeset_latex_number(formatted: str) -> str:
    """
    Typeset a number already written out as text: any exponent becomes
    ``\times 10^{n}`` and infinities and NaN get their maths symbols.
    """
    if formatted in ("inf", "+inf"):
        return "\\infty"
    if formatted == "-inf":
        return "-\\infty"
    if formatted == "nan":
        return "\\mathrm{NaN}"
    mantissa, sep, exponent = formatted.lower().partition("e")
    if not sep:
        return formatted
    try:
        power = int(exponent)
    except ValueError:
        return formatted
    if mantissa in ("1", "1.0"):
        return f"10^{{{power}}}"
    return f"{mantissa} \\times 10^{{{power}}}"


@LR.register("constant")
def render_constant(renderer: LR, node: Constant, base_context: BRC) -> str:
    value = node.value
    fc = value_format_code(value, base_context.current.format_code)
    if isinstance(value, bool) or value is None:
        return f"\\mathrm{{{value}}}"
    # A number literal from the source keeps its digits as written (the format
    # code is for calculated values); only an exponent is typeset.
    # (A hex, octal or binary literal has no exponent: 0xe5 is not 0x * 10^5.)
    if is_source_number(node):
        text = literal_text(node)
        if isinstance(value, complex) or text.lower().startswith(("0x", "0o", "0b")):
            return text
        return typeset_latex_number(text)
    if isinstance(value, str):
        return f"\\text{{``{latex_escape(value)}''}}"
    if isinstance(value, complex):
        real = format_latex_number(value.real, fc)
        imag = format_latex_number(abs(value.imag), fc)
        sign = "-" if value.imag < 0 else "+"
        if value.real == 0:
            return f"{'-' if value.imag < 0 else ''}{imag}j"
        return f"{real} {sign} {imag}j"
    if isinstance(value, (int, float)):
        return format_latex_number(value, fc)
    quantity = format_latex_quantity(value, fc)
    if quantity is not None:
        return quantity
    own_latex = format_latex_repr(value)
    if own_latex is not None:
        return own_latex
    return latex_escape(f"{value}")


# The number at the start of a formatted quantity ("22.50 kN·m").
LEADING_NUMBER = re.compile(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?")


def format_latex_quantity(value, format_code: str) -> Optional[str]:
    """
    A quantity with units in LaTeX, its number formatted with ``format_code``
    and its units upright (``22.5\\ \\mathrm{kN} \\cdot \\mathrm{m}``), or
    None for a value that is not a known quantity.

    A pint quantity is formatted with pint's LaTeX format (``L``), abbreviated
    (``~``) when its registry's default format is. Another object with a
    ``_repr_latex_`` (a forallpeople Physical) keeps the units of that repr,
    which ignores the format code, after the number formatted with it.
    """
    default_format = pint_default_format(value)
    if default_format is not None:
        abbreviate = "~" if "~" in default_format else ""
        # A unit (ureg.m) has no number to format.
        number = format_code if hasattr(value, "magnitude") else ""
        try:
            return f"{value:{number}{abbreviate}L}"
        except (ValueError, TypeError):
            return None
    repr_latex = getattr(value, "_repr_latex_", None)
    if not callable(repr_latex):
        return None
    try:
        latex = str(repr_latex()).strip().strip("$")
        formatted = f"{value:{format_code}}"
    except (ValueError, TypeError):
        return None
    number = LEADING_NUMBER.match(formatted)
    if number is None or "\\ " not in latex:
        return None
    units = latex.split("\\ ", 1)[1]
    return f"{typeset_latex_number(number.group())}\\ {units}"


def format_latex_repr(value) -> Optional[str]:
    """
    A value's own ``_repr_latex_`` used as is (``1 \\pm 0.1`` from worstcase),
    or None if it has none. The ``$`` delimiters and a leading
    ``\\displaystyle`` (sympy) are dropped. LaTeX with a space in it (``1 \\pm
    0.1``, ``x + 1``) is bracketed so that it reads as one value beside an
    operator.
    """
    repr_latex = getattr(value, "_repr_latex_", None)
    if not callable(repr_latex):
        return None
    try:
        latex = repr_latex()
    except Exception:
        return None
    if not isinstance(latex, str):
        return None
    latex = latex.strip().strip("$").strip()
    latex = latex.removeprefix("\\displaystyle").strip()
    if not latex:
        return None
    if " " in latex and not is_sympy(value):
        # A SymPy value is bracketed by the operators, as a sum, product or
        # power is (see operand_precedence), so only where it needs it.
        return f"\\left({latex}\\right)"
    return latex


def join_items(renderer: LR, items: list[str], base_context: BRC) -> str:
    """
    Comma-join a collection's rendered items, shortened around ``\\ldots``
    by the ``max_items`` and ``edge_items`` render-context fields (an
    ``aligned`` row cannot break).
    """
    return ", ".join(elide_items(items, base_context, "\\ldots"))


@LR.register("list")
def render_list(renderer: LR, node: List, base_context: BRC) -> str:
    elems = [renderer.render(elem, base_context) for elem in node.elems]
    return f"[{join_items(renderer, elems, base_context)}]"


@LR.register("matrix")
def render_matrix(renderer: LR, node: Matrix, base_context: BRC) -> str:
    """A 2-D array as a matrix in brackets (``bmatrix``)."""
    rows = [[renderer.render(cell, base_context) for cell in row] for row in node.rows]
    rows = elide_matrix(rows, base_context, "\\cdots", "\\vdots")
    body = " \\\\ ".join(" & ".join(row) for row in rows)
    return f"\\begin{{bmatrix}} {body} \\end{{bmatrix}}"


@LR.register("tuple")
def render_tuple(renderer: LR, node: Tuple, base_context: BRC) -> str:
    elems = [renderer.render(elem, base_context) for elem in node.elems]
    if node.bare:
        return ", ".join(elems)
    return f"({join_items(renderer, elems, base_context)})"


@LR.register("set")
def render_set(renderer: LR, node: Set, base_context: BRC) -> str:
    elems = [renderer.render(elem, base_context) for elem in node.elems]
    return f"\\{{{join_items(renderer, elems, base_context)}\\}}"


@LR.register("dictionary")
def render_dictionary(renderer: LR, node: Dictionary, base_context: BRC) -> str:
    keys = [renderer.render(elem, base_context) for elem in node.keys]
    values = [renderer.render(elem, base_context) for elem in node.values]
    items = [f"{key}\\colon {value}" for key, value in zip(keys, values)]
    return f"\\{{{join_items(renderer, items, base_context)}\\}}"


@LR.register("inline_comment")
def render_inline_comment(renderer: LR, node: InlineComment, base_context: BRC) -> str:
    content = latex_prose(node.content, math=renderer.comment_math, in_math=True)
    return f"{renderer.COMMENT_OPEN}{content}{renderer.COMMENT_CLOSE}"


MATH_CONSTANTS = {
    "pi": "\\pi",
    "tau": "\\tau",
    "e": "e",
    "inf": "\\infty",
    "nan": "\\mathrm{NaN}",
}


@LR.register("attribute:sym")
def swap_math_constants(renderer: LR, node: Attribute, base_context: BRC) -> Attribute:
    """
    Show a math/numpy constant as its symbol (``math.pi`` -> ``\\pi``),
    dropping the module namespace. Idempotent: once swapped, the namespace is
    empty and the rule no longer matches.
    """
    if (
        node.namespace in ("math", "cmath", "numpy", "np")
        and node.identifier in MATH_CONSTANTS
    ):
        node.namespace = ""
        node.identifier = MATH_CONSTANTS[node.identifier]
    return node


@LR.register("function_call:pre")
def swap_func_symbols(
    renderer: LR, node: FunctionCall, base_context: BRC
) -> FunctionCall:
    """
    Swap function names for special function symbols in Latex. e.g. swap a ``sqrt(...)`` call's
    function name for the '\\sqrt{}' symbol.

    Registered as a 'pre' rule on function_call: the function name is shown in
    both symbolic and numeric columns, so the swap must be mode-independent. The
    mutation is idempotent across the two render passes.
    """
    # This rule runs on both the symbolic and numeric passes over the same node.
    # A name that has already been swapped (a LaTeX command, or emptied for
    # floor/ceil) must be left alone so the second pass does not re-wrap it.
    identifier = node.function_name.identifier
    if identifier == "" or identifier.startswith("\\"):
        return node
    node.pre = "\\left("
    node.post = "\\right)"
    # A math-library prefix reads as noise on a math function (e.g.
    # 'math.\\lfloor x\\rfloor'), so drop the namespace, as for attributes.
    if getattr(node.namespace, "identifier", None) in MATH_NAMESPACES:
        node.namespace = deque()
    name = math_call_name(node)
    if node.function_name.identifier == "sqrt":
        node.function_name.identifier = "\\sqrt"
        node.function_name.value = "\\sqrt"
        node.pre = "{"
        node.post = "}"
    elif name == "cbrt":
        node.namespace = deque()
        node.function_name.identifier = "\\sqrt[3]"
        node.function_name.value = "\\sqrt[3]"
        node.pre = "{"
        node.post = "}"
    elif name == "factorial":
        postfix_factorial(node, "\\left(", "\\right)")
    elif node.function_name.identifier == "floor":
        node.function_name.identifier = ""
        node.function_name.value = ""
        node.pre = "\\lfloor "
        node.post = "\\rfloor"
    elif node.function_name.identifier == "ceil":
        node.function_name.identifier = ""
        node.function_name.value = ""
        node.pre = "\\lceil "
        node.post = "\\rceil"
    elif node.function_name.identifier in renderer.MATH_FUNCS:
        func_identifier = node.function_name.identifier
        latex_func_name = renderer.MATH_FUNCS[func_identifier]
        node.function_name.identifier = latex_func_name
        node.function_name.value = latex_func_name
    else:
        # A method (one that keeps its namespace) is set upright with ordinary
        # spacing; \\operatorname would add an operator's gap after the '.'.
        new_func_name = node.function_name.identifier.replace("_", "\\_")
        is_method = bool(node.namespace) and getattr(
            node.namespace, "identifier", None
        ) not in ("", "__main__")
        wrapper = "\\mathrm" if is_method else "\\operatorname"
        wrapped_func_name = f"{wrapper}{{{new_func_name}}}"
        node.function_name.identifier = wrapped_func_name
        node.function_name.value = wrapped_func_name
    return node


@LR.register("comprehension_chain:post")
def escape_comprehension_braces(
    renderer: LR, rendered: str, node: ComprehensionChain, base_context: BRC
) -> str:
    """A set or dict comprehension's braces are escaped to show in math mode."""
    if node.comp_type in ("set", "dict") and rendered.startswith("{"):
        return f"\\{{{rendered[1:-1]}\\}}"
    return rendered
