import colorsys
import re
from html import escape, unescape
from collections import deque
from typing import Optional, Any
from handcalcs.renderers.prose import prose_spans
from handcalcs.renderers.base import (
    HiddenHeader,
    BaseRenderer,
    elide_matrix,
    render_constant as render_base_constant,
    render_subscript as render_bracketed_subscript,
    subscript_value,
    RenderContext,
    render_condition,
    infix_binop,
    BaseRenderContext,
    PAGE_BREAK,
    ROOT_SYMBOLS,
    math_call_name,
    postfix_factorial,
    quantity_power_base,
    scientific_power_base,
    OP_PRECEDENCE,
    operand_precedence,
    dive_call,
    render_symbolic,
)

from handcalcs.renderers.identifiers import (
    GREEK_UNICODE,
    Symbol,
    identifier_options,
    indexed_symbol,
    is_identifier,
    parse_identifier,
)

# Node type imports only used for typing
from handcalcs.parsing.nodes import HcNode, Name, Constant, Matrix, Subscript
from handcalcs.parsing.operator_nodes import (
    AddOp,
    DivOp,
    FloorOp,
    HcBinOp,
    HcCompOp,
    PowOp,
)
from handcalcs.parsing.inline_nodes import Attribute, InlineComment, FunctionCall
from handcalcs.parsing.line_nodes import Import, Heading, CommentLine
from handcalcs.parsing.block_nodes import (
    DiveBlock,
    IfBlock,
    ElseBlock,
    CommentsBlock,
    CalcsBlock,
    ForBlock,
)

# Opens a ``# hc: --boxed`` result (``HTMLRenderer.BOX``).
BOXED_OPEN = '<span class="hc-boxed">'

# The default theme colour ("petrol").
DEFAULT_THEME = "#0B5F66"

# Ancestors that mark a dark host page: JupyterLab / Notebook 7 dark themes, VS
# Code's dark and high-contrast notebook themes, and the ``data-theme="dark"``
# convention of most Sphinx themes. ``prefers-color-scheme`` is deliberately not
# used: a light Jupyter theme on a dark OS would pick up the dark colours.
DARK_HOSTS = (
    '[data-jp-theme-light="false"]',
    ".vscode-dark",
    ".vscode-high-contrast",
    '[data-theme="dark"]',
)


def _rgb(color: str) -> tuple[float, float, float]:
    color = color.strip().lstrip("#")
    if len(color) == 3:
        color = "".join(ch * 2 for ch in color)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", color):
        raise ValueError(f"theme_color must be a '#RRGGBB' hex colour, not {color!r}")
    return tuple(int(color[k : k + 2], 16) / 255 for k in (0, 2, 4))


def _hls(hue: float, light: float, sat: float) -> str:
    r, g, b = colorsys.hls_to_rgb(hue % 1.0, light, min(sat, 1.0))
    return "#" + "".join(f"{round(c * 255):02X}" for c in (r, g, b))


def theme_variables(theme_color: str) -> dict[str, str]:
    """
    The CSS custom properties derived from one dark theme colour: the theme is
    the accent, and the three indent-guide colours keep its hue for the first
    level and turn it by +210 and +40 degrees for the next two. A lighter accent
    (``--hc-accent-dark``) is used for text on dark host pages.
    """
    rgb = _rgb(theme_color)
    hue, _, sat = colorsys.rgb_to_hls(*rgb)
    return {
        "--hc-accent": "#" + "".join(f"{round(c * 255):02X}" for c in rgb),
        "--hc-accent-dark": _hls(hue, 0.70, sat * 0.55),
        "--hc-guide-1": _hls(hue, 0.63, sat * 0.37),
        "--hc-guide-2": _hls(hue + 210 / 360, 0.68, sat * 0.60),
        "--hc-guide-3": _hls(hue + 40 / 360, 0.72, sat * 0.27),
    }


def tint_of(color: str):
    """A function giving ``color`` at an opacity, as CSS ``rgba()``."""
    r, g, b = (round(c * 255) for c in _rgb(color))
    return lambda alpha: f"rgba({r},{g},{b},{alpha})"


class HTMLRenderer(BaseRenderer):
    """
    Renders a calculation as a self-contained HTML fragment for Jupyter, VS Code
    or any web page.

    Fonts, text colour and headings are left to the host page. On top of that,
    one theme colour (``theme_color``, default petrol ``#0B5F66``) gives the
    calculation a quiet visual structure: each result is highlighted, inline
    comments are muted, imports sit in small code chips, block headers (``Since
    ... is True:``, ``Iterating over ...``) are tinted callouts, params grids sit
    on a tinted panel, multi-line calcs carry an accent bar, and nested block
    bodies get coloured indent guides. Backgrounds are translucent tints of the
    theme, so they work on light and dark pages alike.

    Every colour is a CSS custom property on ``.handcalcs`` (``--hc-accent``,
    ``--hc-guide-1`` to ``--hc-guide-3``, ``--hc-tint``, ``--hc-muted``, ...), so
    a host stylesheet can restyle the output without changing the renderer.

    ``fractions="stacked"`` (the default) shows a division as a fraction, its
    numerator over its denominator, drawn with plain HTML and CSS (no math
    library). A division in an exponent stays on one line (``a<sup>1/2</sup>``).
    ``fractions="inline"`` writes every division on one line, ``a / b``.
    """

    name = "html"
    # A ``# hc: --pagebreak``: the printed page breaks after this empty div.
    CHECK_MARKS = (
        ' <span class="hc-check hc-pass">✓</span>',
        ' <span class="hc-check hc-fail">✗</span>',
    )
    PAGE_BREAK = '<div class="hc-page-break" style="break-after: page;"></div>'
    # A ``# hc: -b`` line break: an empty div, one blank line tall with the
    # flex gap (see ``.hc-break`` in the stylesheet).
    LINE_BREAK = '<div class="hc-break"></div>'
    # A ``# hc: --boxed`` result; see ``result_span``.
    BOX = (BOXED_OPEN, "</span>")
    # A file written by ``to_file`` is a complete page around the output, which
    # is otherwise a fragment for a host page (a notebook, a web app).
    preamble = (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>Calculations</title>\n"
        "<style>body{font-family:system-ui,-apple-system,'Segoe UI',Roboto,"
        "sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;}</style>\n"
        "</head>\n"
        "<body>\n"
    )
    postamble = "\n</body>\n</html>\n"

    FRACTIONS = ("stacked", "inline")

    def __init__(
        self,
        theme_color: str = DEFAULT_THEME,
        fractions: str = "stacked",
    ) -> None:
        super().__init__()
        if fractions not in self.FRACTIONS:
            raise ValueError(
                f"fractions must be one of {', '.join(map(repr, self.FRACTIONS))}, "
                f"not {fractions!r}"
            )
        self.theme_color = theme_color
        self.theme = theme_variables(theme_color)
        self.fractions = fractions
        # How many exponents the node being rendered is inside: a fraction in
        # an exponent is written on one line.
        self.exponent_depth = 0

    # One scoped stylesheet owns ALL vertical rhythm and indentation. Emitted
    # once by ``complete``; every rule except the table rules uses ``:where()``
    # so it contributes zero specificity and a host page's own styles win. ``--hc-gap`` and
    # ``--hc-indent`` are the two knobs everything else references.
    # Leads a continuation row of a multi-line calc (see ``format_calc_grid``).
    CONTINUATION_INDENT = "&emsp;&emsp;"
    STYLE = (
        ".handcalcs{"
        "--hc-gap:0.35em;--hc-indent:1.5em;--hc-param-gap:2em;--hc-eq-gap:0.3em;"
        "--hc-accent-text:var(--hc-accent);"
        '--hc-math-font:"Cambria Math",Cambria,"STIX Two Text","DejaVu Serif",'
        'Georgia,"Times New Roman",serif;'
        # Plain rgba() rather than color-mix(), which WeasyPrint can't draw (it
        # drops the declaration): muted text and chips are translucent black,
        # translucent white on a dark host (see ``theme_style``).
        "--hc-muted:rgba(0,0,0,0.6);--hc-chip:rgba(0,0,0,0.06);"
        "display:flex;flex-direction:column;gap:var(--hc-gap);"
        "line-height:1.6;font-variant-numeric:tabular-nums;}"
        ".handcalcs :where(.hc-block,.hc-body){"
        "display:flex;flex-direction:column;gap:var(--hc-gap);}"
        # A nested body is indented with an indent guide: a thin vertical line
        # under the header's marker, one colour per level (cycled), like a code
        # editor's indent guides.
        ".handcalcs :where(.hc-body){"
        "margin-inline-start:0.55em;"
        "padding-inline-start:calc(var(--hc-indent) - 0.55em);"
        "border-inline-start:2px solid var(--hc-guide);--hc-guide:var(--hc-guide-1);}"
        ".handcalcs :where(.hc-body .hc-body){--hc-guide:var(--hc-guide-2);}"
        ".handcalcs :where(.hc-body .hc-body .hc-body){--hc-guide:var(--hc-guide-3);}"
        ".handcalcs :where(.hc-body .hc-body .hc-body .hc-body){--hc-guide:var(--hc-guide-1);}"
        ".handcalcs :where(.hc-body .hc-body .hc-body .hc-body .hc-body){--hc-guide:var(--hc-guide-2);}"
        ".handcalcs :where(.hc-line,.hc-header,.hc-comment){"
        "margin-block:0;}"
        # The maths is typeset like a hand calculation: a serif maths font
        # (``--hc-math-font``), names in italic, small sub- and superscripts that
        # don't push the lines apart. Comments and headings keep the page's font.
        ".handcalcs :where(.hc-line,.hc-header){"
        "font-family:var(--hc-math-font);line-height:1.6;}"
        ".handcalcs :where(var){font-style:italic;font-size:1.08em;}"
        ".handcalcs :where(sub,sup){font-size:0.7em;line-height:0;white-space:nowrap;}"
        # Block headers (``Since ... is True:``) are callouts: a tinted band with
        # an accent marker; their keywords (``.hc-kw``) are set in the accent.
        ".handcalcs :where(.hc-header){"
        "background:var(--hc-tint);border-radius:4px;padding:0.1em 0.5em;}"
        # The marker is a plain square: a header is not a control (it doesn't fold).
        ".handcalcs :where(.hc-header)::before{"
        'content:"\\25A0";font-size:0.7em;vertical-align:0.12em;'
        "color:var(--hc-accent-text);margin-inline-end:0.55em;}"
        ".handcalcs :where(.hc-kw){color:var(--hc-accent-text);}"
        # The result of a calc with a substitution is highlighted; inline
        # comments are muted.
        ".handcalcs :where(.hc-result){"
        "color:var(--hc-accent-text);background:var(--hc-highlight);font-weight:600;"
        "padding:0 0.25em;border-radius:3px;"
        "-webkit-box-decoration-break:clone;box-decoration-break:clone;}"
        # A ``# hc: --boxed`` result is framed in the text colour.
        ".handcalcs :where(.hc-boxed){"
        "border:1px solid currentColor;padding:0 0.25em;border-radius:0;}"
        ".handcalcs :where(.hc-note){color:var(--hc-muted);}"
        # The pass/fail mark of a ``# hc: --check`` line.
        ".handcalcs :where(.hc-check){font-weight:700;}"
        ".handcalcs :where(.hc-pass){color:#1A7F37;}"
        ".handcalcs :where(.hc-fail){color:#CF222E;}"
        # Imports are small, quiet monospace chips.
        ".handcalcs :where(.hc-import){"
        "align-self:start;font-family:var(--jp-code-font-family,"
        "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace);"
        "font-size:0.85em;color:var(--hc-muted);background:var(--hc-chip);"
        "padding:0.05em 0.5em;border-radius:3px;}"
        ".handcalcs :where(.hc-comment,.hc-note) :where(code){"
        "font-size:0.9em;background:var(--hc-chip);padding:0 0.25em;border-radius:3px;}"
        # A params block is a real table so each ``id = value`` group aligns on
        # its ``=`` (identifier right, ``=`` centered, value left), separated by
        # an empty spacer column. Alignment no longer depends on the fragile
        # ``white-space: pre`` (a zero-specificity rule any host style can beat).
        # ``table-layout:auto`` (the default, stated for intent) sizes every
        # column to its own widest cell; the ``=`` column carries no padding so
        # it shrinks to the sign itself, and the breathing room around it lives
        # on the id/value columns instead (``--hc-eq-gap``).
        # ``width:auto`` + ``align-self:center`` stop the table from stretching to
        # the full flex-container width (the default ``align-items:stretch`` would
        # otherwise blow the columns out and make the ``=`` look over-padded); the
        # table shrinks to its content and sits centered. ``hc-multiline`` overrides
        # the alignment to left (see below). The table sits on a tinted panel
        # (``border-collapse:separate`` so its corners can round).
        # Unlike the rest of the sheet, the table rules carry real specificity
        # (``.handcalcs table.hc-params ...``): notebook hosts style every table
        # (JupyterLab sets a fixed layout, a 12px font, padded right-aligned cells
        # and zebra rows), which would otherwise break the alignment on ``=``.
        ".handcalcs table.hc-params{"
        "margin:0;border:0;border-collapse:separate;border-spacing:0;table-layout:auto;"
        "width:auto;align-self:center;font-size:inherit;color:inherit;"
        "font-variant-numeric:tabular-nums;font-family:var(--hc-math-font);"
        "background:var(--hc-tint);border-radius:4px;padding:0.1em 0.6em;}"
        # A multi-line calc reads as one unit: no panel, an accent bar on its left.
        ".handcalcs table.hc-params.hc-multiline{align-self:start;"
        "background:none;border-radius:0;padding:0 0 0 0.5em;"
        "border-inline-start:2px solid var(--hc-accent-text);}"
        ".handcalcs table.hc-params tr:nth-child(n){background:none;}"
        ".handcalcs table.hc-params td{"
        "padding:0;border:0;vertical-align:baseline;line-height:inherit;"
        "white-space:normal;max-width:none;}"
        ".handcalcs table.hc-params td.hc-param-id{"
        "text-align:right;padding-inline-end:var(--hc-eq-gap);}"
        ".handcalcs table.hc-params td.hc-param-eq{text-align:center;}"
        ".handcalcs table.hc-params td.hc-param-val{"
        "text-align:left;padding-inline-start:var(--hc-eq-gap);}"
        ".handcalcs table.hc-params td.hc-param-gap{width:var(--hc-param-gap);}"
        ".handcalcs table.hc-params td.hc-param-comment{"
        "text-align:left;padding-inline-start:var(--hc-eq-gap);}"
        ".handcalcs :where(.hc-pre){white-space:pre;}"
        ".handcalcs :where(.hc-matrix){display:inline-table;vertical-align:middle;"
        "border-inline:1px solid currentColor;border-radius:0.2em;padding:0 0.15em;}"
        ".handcalcs :where(.hc-matrix-row){display:table-row;}"
        # A stacked fraction: the numerator over the denominator, the bar the
        # numerator's bottom border. ``inline-block`` with block children (not
        # flexbox) so it also lays out in WeasyPrint and email clients. Centred
        # on the line's middle, roughly the math axis. The ``/`` and any brackets
        # it needs are hidden but kept, so copied text and screen readers get
        # ``(a + b)/(c - a)``.
        ".handcalcs :where(.hc-frac){display:inline-block;vertical-align:middle;"
        "text-align:center;line-height:1.3;margin:0.2em 0.15em;position:relative;}"
        ".handcalcs :where(.hc-num,.hc-den){display:block;padding:0 0.2em;}"
        ".handcalcs :where(.hc-num){border-bottom:1px solid currentColor;"
        "padding-bottom:0.08em;}"
        ".handcalcs :where(.hc-den){padding-top:0.12em;}"
        ".handcalcs :where(.hc-frac) :where(.hc-frac){font-size:0.92em;}"
        # Brackets around a stacked fraction are stretched to its height.
        ".handcalcs :where(.hc-paren){display:inline-block;vertical-align:middle;"
        "line-height:1;transform-origin:center;}"
        ".handcalcs :where(.hc-paren-1){transform:scaleY(2.1);margin:0 0.1em;}"
        ".handcalcs :where(.hc-paren-2){transform:scaleY(3);margin:0 0.15em;}"
        ".handcalcs :where(.hc-hidden){position:absolute;width:1px;height:1px;"
        "overflow:hidden;clip-path:inset(50%);white-space:nowrap;}"
        # A `-b` line break: with the flex gap, about one blank line, the same
        # space as the Markdown renderer adds between equations in Jupyter.
        ".handcalcs :where(.hc-break){height:1em;}"
        ".handcalcs :where(.hc-matrix-cell){display:table-cell;text-align:right;"
        "padding:0 0.3em;line-height:1.2;}"
    )

    def theme_style(self) -> str:
        """
        The theme's custom properties on ``.handcalcs``, plus the dark-host
        overrides: a lighter accent for text, stronger tints, and light muted
        text and chips. The dark rule uses ``:is()`` so it outranks the light
        defaults on ``.handcalcs``. The tints are translucent ``rgba()`` of the
        theme (WeasyPrint can't draw ``color-mix()``).
        """
        props = "".join(f"{key}:{value};" for key, value in self.theme.items())
        tint = tint_of(self.theme["--hc-accent"])
        return (
            f".handcalcs{{{props}--hc-tint:{tint(0.09)};--hc-highlight:{tint(0.12)};}}"
            f":is({','.join(DARK_HOSTS)}) .handcalcs{{--hc-accent-text:var(--hc-accent-dark);"
            f"--hc-tint:{tint(0.30)};--hc-highlight:{tint(0.38)};"
            "--hc-muted:rgba(255,255,255,0.6);--hc-chip:rgba(255,255,255,0.08);}"
        )

    def complete(self, tree: list, base_context: BaseRenderContext) -> str:
        # ``self.join`` (inherited) walks the master list via the overridden
        # ``join_item`` below, emitting nested ``<div>``s. Wrap the whole body
        # once in ``.handcalcs`` and inject the scoped stylesheet a single time.
        body = self.join(tree, base_context)
        style = self.theme_style() + self.STYLE
        return f'<div class="handcalcs"><style>{style}</style>{body}</div>'

    def same_column(self, column: str, other: str) -> bool:
        """Columns read the same apart from the symbolic column's ``<var>`` names."""
        return without_var(column) == without_var(other)

    def create_context(self, **config_kwargs):
        # Indentation is now structural (``.hc-body`` padding), not a text
        # prefix, so no ``&nbsp;`` indent is injected into the context.
        return BaseRenderContext(RenderContext(**config_kwargs), RenderContext.sparse())

    def join_item(self, item, depth: int, base_context: BaseRenderContext) -> list[str]:
        """
        HTML counterpart of ``BaseRenderer.join_item``: same master-list
        dispatch, but every line becomes a block-level ``<div>`` and nesting
        (not an indent prefix) expresses depth. ``depth`` is unused because the
        scoped stylesheet's ``.hc-body`` padding supplies indentation.

        Master-list shapes (identical to the base renderer):
        - bare string -> a whole line; block-level HTML (headings, prose ``<p>``,
          etc.) passes through untouched, plain text is wrapped in ``.hc-line``,
          and a multi-line plain string keeps its whitespace via ``.hc-pre``;
        - ``[header, body]`` with a non-empty header -> ``.hc-block`` wrapping a
          ``.hc-header`` line and an indented ``.hc-body``;
        - a headerless (flat) block -- a CommentsBlock/CalcsBlock group -- emits
          its body lines directly, at the current level (no wrapper);
        - an all-string list -> one ``.hc-line`` whose components join with a
          single space.
        Falsy items (``''``/``None``/``[]``) emit nothing -- CSS ``gap`` owns
        inter-line spacing -- and a one-shot line break is ``LINE_BREAK``.
        """
        if not item:
            return []
        context = base_context.current
        if isinstance(item, str):
            if item == PAGE_BREAK:
                return [self.PAGE_BREAK]
            # A one-shot line-break directive is a bare newline.
            if not item.strip("\n"):
                return [self.LINE_BREAK]
            stripped = item.strip()
            # Block-level HTML built by a handler (a heading, a prose <p>) is
            # already a complete element; pass it through as a flex child.
            if stripped.startswith("<"):
                return [stripped]
            # A multi-line plain string keeps its embedded newlines/whitespace
            # via ``white-space: pre`` on ``.hc-pre`` (params grids now render as
            # a table, so this is only a fallback for any other pre-formatted text).
            if "\n" in item:
                return [f'<div class="hc-line hc-pre">{item}</div>']
            return [f'<div class="hc-line">{item}</div>']
        # A block is ``[header, body]`` -- detected by its body being a list.
        if isinstance(item[-1], list):
            header, body = item[0], item[-1]
            inner = "".join(self.join_items(body, depth + 1, base_context))
            if isinstance(header, HiddenHeader):
                # A dive without its header: the body still indented.
                if not inner:
                    return []
                return [
                    f'<div class="hc-block"><div class="hc-body">{inner}</div></div>'
                ]
            # A headerless (flat) block only groups consecutive lines and
            # introduces no intro line: emit its body directly, no wrapper.
            if not (isinstance(header, str) and header.strip()):
                return [inner] if inner else []
            return [
                f'<div class="hc-block"><div class="hc-header">{header}</div>'
                f'<div class="hc-body">{inner}</div></div>'
            ]
        # An all-string list is a rendered line (calc line, import, ...).
        line = context.space.join(item)
        if not line.strip():
            return []
        return [f'<div class="hc-line">{line}</div>']

    def _cell_tds(self, cell, with_comment: bool = False) -> str:
        # Turn an ``["id", "=", "value"]`` triple (or ``None`` padding) into three
        # ``<td>``s -- identifier / ``=`` / value -- so the assignment aligns on its
        # ``=``. Cell components are already rendered HTML (e.g. ``c<sub>x</sub>``),
        # so they are interpolated as-is, not escaped. Shared by the params grid and
        # the multi-line calc grid.
        if isinstance(cell, (list, tuple, deque)):
            parts = [str(part) for part in cell]
        elif cell is None:
            parts = []
        else:
            parts = [str(cell)]
        ident, eq, val, *rest = parts + ["", "", ""]
        comment = rest[0] if rest else ""
        tds = (
            f'<td class="hc-param-id">{ident}</td>'
            f'<td class="hc-param-eq">{eq}</td>'
            f'<td class="hc-param-val">{val}</td>'
        )
        if with_comment:
            tds += f'<td class="hc-param-comment">{comment}</td>'
        return tds

    def format_param_grid(self, rows: list, base_context: BaseRenderContext) -> str:
        # Emit a real table instead of the plain-text grid: every cell becomes an
        # id / ``=`` / value triple of ``<td>``s. Adjacent groups in a row are
        # separated by an empty spacer ``<td>``. The table stays centered (the
        # ``hc-params`` rule) and sizes to its content.
        gap = '<td class="hc-param-gap"></td>'
        body = "".join(
            f"<tr>{gap.join(self._cell_tds(cell, True) for cell in row)}</tr>"
            for row in rows
        )
        return f'<table class="hc-params">{body}</table>'

    def format_calc_grid(self, rows: list, base_context: BaseRenderContext) -> str:
        # A multi-line ("long") calc: each row is a single ``[id, eq, value]`` triple
        # → one ``<tr>`` of three ``<td>``s, reusing the params id/eq/val column
        # alignment so every row lines up on its ``=``. The extra ``hc-multiline``
        # class left-aligns the whole table (the params grid stays centered).
        # The last row holds the result (and any trailing comment); it is
        # highlighted like the result of a one-line calc. A row with an empty ``eq``
        # continues the value above it (a source line continuation) and is indented.
        rows = [list(row) for row in rows]
        for row in rows:
            if not row[1]:
                row[2] = f"{self.CONTINUATION_INDENT}{row[2]}"
        if len(rows) > 1 and rows[-1][1]:
            value, sep, note = str(rows[-1][2]).partition(NOTE_OPEN)
            rows[-1][2] = result_span(value.rstrip()) + (f" {sep}{note}" if sep else "")
        body = "".join(f"<tr>{self._cell_tds(row)}</tr>" for row in rows)
        return f'<table class="hc-params hc-multiline">{body}</table>'


HTMLR = HTMLRenderer
BRC = BaseRenderContext

# Opening tag of every rendered inline comment (see ``render_inline_comment``).
NOTE_OPEN = '<span class="hc-note">'


def result_span(text: str) -> str:
    # A boxed result is already one span: it takes the highlight too, so the
    # frame sits on the highlight rather than inside it.
    if text.startswith(BOXED_OPEN):
        return f'<span class="hc-result hc-boxed">{text[len(BOXED_OPEN):]}'
    return f'<span class="hc-result">{text}</span>'


def keyword(text: str) -> str:
    return f'<span class="hc-kw">{text}</span>'


# The element each kind of prose span is wrapped in.
PROSE_TAGS = {"code": "code", "strong": "strong", "em": "em"}


def html_prose(text: str, escape_text: bool = True) -> str:
    """
    A comment written as prose with its light markup (see ``renderers.prose``):
    a `backtick` span becomes ``<code>``, ``**bold**`` ``<strong>`` and
    ``*italic*`` ``<em>``. A ``$`` is not math in HTML. The text is
    HTML-escaped unless ``escape_text`` is False (headings and comment lines,
    whose HTML is passed through as written).
    """
    pieces = []
    for span in prose_spans(text):
        content = escape(span.text, quote=False) if escape_text else span.text
        tag = PROSE_TAGS.get(span.kind)
        pieces.append(f"<{tag}>{content}</{tag}>" if tag else content)
    return "".join(pieces)


## SWAP RULES


@HTMLRenderer.register("heading")
def render_heading(
    renderer: HTMLR, node: Heading, base_context: BaseRenderContext
) -> str:
    # A heading renders as a single block-level element in the master list, its
    # markdown level reproduced from the node's ``heading_level``. It carries no
    # trailing newline: ``join`` passes block-level HTML through as a flex child
    # and the container's ``gap`` supplies the spacing.
    content = html_prose(node.content, escape_text=False)
    return f"<h{node.heading_level}>{content}</h{node.heading_level}>"


@HTMLRenderer.register("comments_block")
def render_comments_block(
    renderer: HTMLR, node: CommentsBlock, base_context: BaseRenderContext
) -> str:
    # A run of consecutive comment lines is true prose, so it renders as a single
    # flowing ``<p>`` paragraph (its lines joined by a space) rather than one
    # ``.hc-line`` per source line. ``join`` passes the ``<p>`` through as a
    # block-level flex child; ``.hc-comment`` tames its margin. Comment commands
    # (``# hc: ...``) in the run render to '' and drop out; an all-empty block
    # (e.g. only commands) emits nothing. A `backtick` span becomes ``<code>``.
    context = base_context.current
    _ = context.space
    lines = [renderer.render(line, base_context) for line in node.lines]
    texts = [line for line in lines if isinstance(line, str) and line.strip()]
    if not texts:
        return ""
    return f'<p class="hc-comment">{html_prose(_.join(texts), escape_text=False)}</p>'


# ``calcs_block`` intentionally has no HTML override: the inherited
# ``BaseRenderer`` handler returns a clean headerless ``[header, body]`` group
# and the overridden ``join_item`` emits one ``.hc-line`` per calc line, with
# vertical rhythm owned by the stylesheet's ``gap`` (no per-line ``<br>``, no
# wrapping ``<p>``). An ignored/``-i`` line renders to '' and is skipped, so no
# empty element is emitted.


@HTMLRenderer.register("import")
def render_import(
    renderer: HTMLR, node: Import, base_context: BaseRenderContext
) -> str:
    # An import is a quiet monospace chip (``.hc-import``) showing the import
    # statement as written; the chip itself marks it as an import.
    names = ", ".join(
        (
            f"{name.identifier} as {name.value}"
            if name.value is not None
            else name.identifier
        )
        for name in node.names
    )
    if node.import_from:
        dots = "." * (node.import_from_level or 0)
        text = f"from {dots}{node.import_from_module or ''} import {names}"
    else:
        text = f"import {names}"
    return f'<div class="hc-import">{escape(text)}</div>'


@HTMLRenderer.register("inline_comment")
def render_inline_comment(
    renderer: HTMLR, node: InlineComment, base_context: BaseRenderContext
) -> str:
    # Inline comments are muted (``.hc-note``), so they read the same in calc
    # lines, multi-line grids and params grids.
    context = base_context.current
    content = html_prose(node.content)
    return f"{NOTE_OPEN}{context.lpar}{content}{context.rpar}</span>"


@HTMLRenderer.register("calc_line:post")
@HTMLRenderer.register("expr_line:post")
def mark_result(renderer: HTMLR, rendered, node, base_context: BaseRenderContext):
    """
    Highlight the result of a one-line calc that shows a substitution, and
    stretch the brackets around stacked fractions (see ``stretch_brackets``).

    A rendered line is ``[col, '=', col, '=', col, comment?]``: the columns
    interleave with the ``=`` sign, so the list has an odd length unless a
    comment trails it. Only a line with three or more columns (target, an
    expression and its result) has a result worth highlighting; a param line
    (``a = 5``) stays plain. Grids and ignored lines are strings and pass through.
    """
    if not isinstance(rendered, list):
        return stretch_brackets(rendered) if isinstance(rendered, str) else rendered
    rendered = [
        stretch_brackets(column) if isinstance(column, str) else column
        for column in rendered
    ]
    has_comment = len(rendered) % 2 == 0
    result_idx = len(rendered) - 1 - has_comment
    if result_idx < 4:
        return rendered
    rendered = list(rendered)
    rendered[result_idx] = result_span(rendered[result_idx])
    return rendered


@HTMLRenderer.register("header:if_block")
def if_block_header(
    renderer: HTMLRenderer, node: IfBlock, base_context: BaseRenderContext
) -> str:
    context = base_context.current
    _ = context.space
    sym_expr = render_condition(renderer, node.test, base_context, "sym")
    num_expr = render_condition(renderer, node.test, base_context, "num")
    # No trailing <br>: the ``.hc-header`` div supplies the break structurally.
    return stretch_brackets(
        f"{keyword('Since')}{_}({sym_expr}){_}\u2192{_}({num_expr}){_}"
        f"{keyword(f'is{_}True:')}"
    )


@HTMLRenderer.register("header:else_block")
def else_block_header(
    renderer: HTMLRenderer, node: ElseBlock, base_context: BaseRenderContext
) -> str:
    return keyword("Otherwise:")


@HTMLRenderer.register("header:for_block")
def for_block_header(
    renderer: HTMLRenderer, node: ForBlock, base_context: BaseRenderContext
) -> str:
    context = base_context.current
    _ = context.space
    base_context.line_context.current_mode = "sym"
    target = renderer.render(node.assigns[0], base_context)
    iterable = renderer.render(node.iterator[0], base_context)
    # No trailing <br>: the ``.hc-header`` div supplies the break structurally.
    over_each = keyword(f"Iterating{_}over{_}each")
    return f"{over_each}{_}{target}{_}{keyword('in')}{_}{iterable}:"


@HTMLRenderer.register("header:dive_block")
def dive_block_header(
    renderer: HTMLRenderer, node: DiveBlock, base_context: BaseRenderContext
) -> str:
    _ = base_context.current.space
    call = render_symbolic(renderer, dive_call(node), base_context)
    # No trailing <br>: the ``.hc-header`` div supplies the break structurally.
    return f"{keyword('Calculating')}{_}{call}:"


GREEK = GREEK_UNICODE


# What an accent component adds after the symbol it decorates.
ACCENT_MARKS = {
    "hat": "\u0302",
    "bar": "\u0305",
    "dot": "\u0307",
    "ddot": "\u0308",
}
PRIME_MARK = "\u2032"


def html_symbol(symbol: Symbol, space: str = " ", italic: bool = True) -> str:
    """A parsed ``Symbol`` as HTML: Greek letters, combining accents, primes,
    ``<sup>`` and ``<sub>`` (sibling subscripts separated by commas). The name
    itself is a ``<var>`` (set in italic, as in typeset maths); its subscripts
    and superscripts are upright."""
    markup = space.join(
        "".join(GREEK[text] if is_greek else escape(text) for is_greek, text in pieces)
        for pieces in symbol.words
    )
    markup += "".join(ACCENT_MARKS[accent] for accent in symbol.accents)
    markup += PRIME_MARK * symbol.primes
    if italic and markup:
        markup = f"<var>{markup}</var>"
    if symbol.superscripts:
        sups = ",".join(html_symbol(sup, space, False) for sup in symbol.superscripts)
        markup += f"<sup>{sups}</sup>"
    if symbol.subscripts:
        subs = ",".join(html_symbol(sub, space, False) for sub in symbol.subscripts)
        markup += f"<sub>{subs}</sub>"
    return markup


@HTMLR.register("name:sym")
def swap_identifier(renderer: HTMLR, node: Name, base_context: BRC) -> Name:
    """
    Typeset a Name's identifier as HTML from its parsed ``Symbol`` (see
    ``identifiers.parse_identifier``): ``sigma_max`` -> ``σ<sub>max</sub>``,
    ``N_pl_Rd`` -> ``N<sub>pl,Rd</sub>`` (or nested, with the ``subscripts``
    option), ``DeltaH`` -> ``ΔH``, ``x_hat`` -> x̂, ``M_star`` ->
    ``M<sup>*</sup>``; ``__`` is a space and ``___`` an underscore. An identifier
    in the ``symbols`` option is typeset from its spec.

    Text that isn't an identifier (markup from a ``name:pre`` rule) is left
    alone. Registered as a 'sym' rule on the Name node: the identifier is only
    shown in symbolic mode (numeric mode renders the Name's value instead).
    """
    if node.function and isinstance(node.identifier, str):
        # A function's name is one upright word: ``glulam_mr``, not glulam
        # with a subscript.
        node.identifier = escape(unescape(node.identifier))
        return node
    options = identifier_options(renderer, base_context)
    identifier = node.identifier
    if identifier in options.symbols or is_identifier(identifier):
        symbol = parse_identifier(identifier, options)
        italic = not getattr(node, "upright", False)
        node.identifier = html_symbol(symbol, base_context.current.space, italic)
    return node


@HTMLR.register("function_call:pre")
def upright_call_names(
    renderer: HTMLR, node: FunctionCall, base_context: BRC
) -> FunctionCall:
    """
    Mark a call's function name, and the module it is called from, to be set
    upright rather than as an italic variable: ``sin(x)``, ``np.linspace``,
    ``(a · 3).to("mm")``, as typeset maths writes them.
    """
    for name in (node.function_name, node.namespace):
        if isinstance(name, Name):
            name.upright = True
    return node


@HTMLR.register("matrix")
def render_matrix(renderer: HTMLR, node: Matrix, base_context: BRC) -> str:
    """A 2-D array as a small table in brackets."""
    rows = [[renderer.render(cell, base_context) for cell in row] for row in node.rows]
    rows = elide_matrix(rows, base_context, "⋯", "⋮")
    cells = (
        '<span class="hc-matrix-row">'
        + "".join(f'<span class="hc-matrix-cell">{cell}</span>' for cell in row)
        + "</span>"
        for row in rows
    )
    return f'<span class="hc-matrix">{"".join(cells)}</span>'


@HTMLR.register("constant")
def render_constant(renderer: HTMLR, node: Constant, base_context: BRC) -> str:
    """A value; a string is escaped and shown in quotes, “W310x39”."""
    if isinstance(node.value, str) and (node.calculated or node.source_text):
        return f"“{escape(node.value)}”"
    return render_base_constant(renderer, node, base_context)


@HTMLR.register("subscript")
def render_subscript(renderer: HTMLR, node: Subscript, base_context: BRC) -> str:
    """
    An index or key lookup. A name indexed by integers, short strings or names
    shows each index as a subscript (``xs[0]`` -> ``xs<sub>0</sub>``); any
    other lookup is shown in brackets. The numeric column shows the element.
    """
    value = subscript_value(renderer, node, base_context)
    if value is not None:
        return value
    if node.labels is None:
        return render_bracketed_subscript(renderer, node, base_context)
    options = identifier_options(renderer, base_context)
    symbol = indexed_symbol(node.container.identifier, node.labels, options)
    return html_symbol(symbol, base_context.current.space)


@HTMLR.register("pow_op")
def render_pow_op(renderer: HTMLR, node: PowOp, base_context: BRC) -> str:
    """
    ``base<sup>exponent</sup>``. The superscript groups the exponent, so it
    needs no brackets. The base is bracketed when it binds no tighter than the
    power (including a left-nested power, since ``**`` is right-associative),
    renders signed, or is a quantity.
    """
    context = base_context.current
    base = renderer.render_node(node.left, base_context)
    if (
        operand_precedence(node.left, base_context) <= OP_PRECEDENCE[PowOp]
        or renderer.leading_sign(base)
        or quantity_power_base(node, base_context)
        or scientific_power_base(renderer, node, base)
    ):
        base = f"{context.lpar}{base}{context.rpar}"
    renderer.exponent_depth += 1
    try:
        exponent = renderer.render_node(node.right, base_context)
    finally:
        renderer.exponent_depth -= 1
    return f"{base}<sup>{exponent}</sup>"


def hidden(text: str) -> str:
    """Text kept for copying and screen readers but not shown."""
    return f'<span class="hc-hidden">{text}</span>' if text else ""


def stacked_fraction(
    renderer: HTMLR, node: HcBinOp, base_context: BRC, separator: str
) -> str:
    """
    The operands of ``node`` as a stacked fraction. The bar groups each operand,
    so the brackets an inline division needs are only kept hidden.
    """
    context = base_context.current
    numerator = renderer.render_node(node.left, base_context)
    denominator = renderer.render_node(node.right, base_context)
    precedence = OP_PRECEDENCE[type(node)]
    if operand_precedence(node.left, base_context) < precedence:
        numerator = f"{hidden(context.lpar)}{numerator}{hidden(context.rpar)}"
    if operand_precedence(node.right, base_context) <= precedence:
        denominator = f"{hidden(context.lpar)}{denominator}{hidden(context.rpar)}"
    return (
        f'<span class="hc-frac"><span class="hc-num">{numerator}</span>'
        f"{hidden(separator)}"
        f'<span class="hc-den">{denominator}</span></span>'
    )


TAG = re.compile(r"(<[^>]+>)")


def without_var(html: str) -> str:
    """``html`` without ``<var>`` tags."""
    return html.replace("<var>", "").replace("</var>", "")


def stretch_brackets(html: str) -> str:
    """
    Make the visible brackets that enclose a stacked fraction as tall as it
    (``.hc-paren-1``, or ``.hc-paren-2`` around nested fractions), as LaTeX's
    ``\\left( \\right)`` does. Brackets inside hidden text, and brackets that
    don't pair up within ``html``, are left alone.
    """
    if "hc-frac" not in html:
        return html
    tokens = [
        [token] if token.startswith("<") else list(token) for token in TAG.split(html)
    ]
    spans: list[str] = []  # the open spans: "hidden", "frac" or ""
    opened: list[list] = []  # [token, char, frac level, deepest level inside]
    for t, token in enumerate(tokens):
        if token and token[0].startswith("<"):
            tag = token[0]
            if tag.startswith("</span"):
                if spans:
                    spans.pop()
            elif tag.startswith("<span"):
                kind = (
                    "hidden"
                    if "hc-hidden" in tag
                    else "frac" if "hc-frac" in tag else ""
                )
                spans.append(kind)
                if kind == "frac":
                    level = spans.count("frac")
                    for paren in opened:
                        paren[3] = max(paren[3], level)
            continue
        if "hidden" in spans:
            continue
        for c, char in enumerate(token):
            if char == "(":
                level = spans.count("frac")
                opened.append([t, c, level, level])
            elif char == ")" and opened:
                ot, oc, level, deepest = opened.pop()
                depth = min(deepest - level, 2)
                if depth:
                    tokens[ot][oc] = f'<span class="hc-paren hc-paren-{depth}">(</span>'
                    token[c] = f'<span class="hc-paren hc-paren-{depth}">)</span>'
    return "".join("".join(token) for token in tokens)


def stacks(renderer: HTMLR) -> bool:
    """True if a division is drawn as a stacked fraction here."""
    return renderer.fractions == "stacked" and not renderer.exponent_depth


@HTMLR.register("div_op")
def render_div_op(renderer: HTMLR, node: DivOp, base_context: BRC) -> str:
    """A stacked fraction, or ``a / b`` (inline, or in an exponent)."""
    if stacks(renderer):
        return stacked_fraction(renderer, node, base_context, "/")
    _ = "" if renderer.exponent_depth else base_context.current.space
    return infix_binop(node, renderer, bool(_), base_context)


@HTMLR.register("floor_op")
def render_floor_op(renderer: HTMLR, node: FloorOp, base_context: BRC) -> str:
    """A stacked fraction in floor brackets, ``⌊a/b⌋``; or ``a // b``."""
    if stacks(renderer):
        return f"⌊{stacked_fraction(renderer, node, base_context, '//')}⌋"
    _ = "" if renderer.exponent_depth else base_context.current.space
    return infix_binop(node, renderer, bool(_), base_context)


# The display symbol of each arithmetic operator: ``*`` is a centred dot, the
# others keep their Python symbol. Multiplication and both divisions carry no
# pre/post wrapping of their own: any brackets around an operand come from the
# infix precedence logic (lpar/rpar).
OPERATOR_SYMBOLS = {
    "mult_op": "·",
    "div_op": "/",
    "floor_op": "//",
    "add_op": "+",
    "sub_op": "-",
}
UNWRAPPED_OPERATORS = {"mult_op", "div_op", "floor_op"}


@HTMLR.register("mult_op:pre")
@HTMLR.register("div_op:pre")
@HTMLR.register("floor_op:pre")
@HTMLR.register("add_op:pre")
@HTMLR.register("sub_op:pre")
def swap_py_operators(renderer: HTMLR, node: HcBinOp, base_context: BRC) -> HcBinOp:
    """
    Rewrite a binary operator's display symbol/pre/post to the HTML form (a
    power is drawn by ``render_pow_op``).

    Registered as a 'pre' rule on each arithmetic operator node: the swap is
    mode-independent (the same symbol is shown in both the symbolic and numeric
    columns), so it must run before rendering regardless of mode. The mutation
    is idempotent, so re-running it on the second (numeric) pass is harmless.
    """
    if node.type in OPERATOR_SYMBOLS:
        node.symbol = OPERATOR_SYMBOLS[node.type]
        if node.type in UNWRAPPED_OPERATORS:
            node.pre = ""
            node.post = ""
    return node


@HTMLR.register("gt_op:pre")
@HTMLR.register("lt_op:pre")
@HTMLR.register("gte_op:pre")
@HTMLR.register("lte_op:pre")
def swap_angle_ops(renderer: HTMLR, node: HcCompOp, base_context: BRC) -> HcCompOp:
    """
    Modifies the symbol in the <, <=, >, >= operators to be HTML safe
    """
    if node.symbol == "<":
        node.symbol = "&lt;"
    elif node.symbol == "<=":
        node.symbol = "&le;"
    elif node.symbol == ">":
        node.symbol = "&gt;"
    elif node.symbol == ">=":
        node.symbol = "&ge;"
    return node


@HTMLR.register("gt_op:post")
@HTMLR.register("lt_op:post")
@HTMLR.register("gte_op:post")
@HTMLR.register("lte_op:post")
@HTMLR.register("eq_op:post")
@HTMLR.register("neq_op:post")
def space_comparison(
    renderer: HTMLR, rendered, node: HcCompOp, base_context: BRC
) -> str:
    """
    Space comparison operators like the arithmetic ones (``a &lt; b``, not
    ``a&lt;b``); ``!=`` becomes ``≠``.
    """
    _ = base_context.current.space
    symbol = "\u2260" if rendered == "!=" else rendered
    return f"{_}{symbol}{_}"


# Modules whose functions and constants read as plain maths, so their module
# prefix is dropped: ``math.sqrt(x)`` shows as ``√(x)``, ``math.sin(x)`` as
# ``sin(x)`` and ``math.pi`` as ``π``. Every ``math``/``cmath`` function
# qualifies; numpy also holds array functions (``np.linspace``), so only its
# elementwise maths functions do. A module is recognised by its real name (via
# the render context's ``global_ns``, so ``import math as m`` works) or, when
# no namespace was supplied, by the conventional alias.
MATH_MODULES = {"math": "math", "cmath": "cmath", "numpy": "numpy", "np": "numpy"}
NUMPY_MATH_FUNCTIONS = {
    "sqrt",
    "cbrt",
    "exp",
    "log",
    "log2",
    "log10",
    "abs",
    "sin",
    "cos",
    "tan",
    "arcsin",
    "arccos",
    "arctan",
    "arctan2",
    "sinh",
    "cosh",
    "tanh",
    "degrees",
    "radians",
    "deg2rad",
    "rad2deg",
    "floor",
    "ceil",
    "hypot",
}
MATH_CONSTANTS = {"pi": "π", "tau": "τ", "e": "e", "inf": "∞"}


def math_module(alias: str, base_context: BRC) -> Optional[str]:
    """The maths module ('math', 'cmath' or 'numpy') that ``alias`` names, if any."""
    global_ns = getattr(base_context.current, "global_ns", None) or {}
    module = getattr(global_ns.get(alias), "__name__", alias)
    return MATH_MODULES.get(module)


@HTMLR.register("function_call:pre")
def drop_math_namespace(
    renderer: HTMLR, node: FunctionCall, base_context: BRC
) -> FunctionCall:
    """
    Drop the module prefix of a maths function call (``math.sqrt(x)`` →
    ``sqrt(x)``, which ``swap_sqrt_symbol`` then shows as ``√(x)``).

    A mode-independent 'pre' rule, registered before ``swap_sqrt_symbol`` so it
    still sees the ``sqrt`` name. Clearing the namespace is idempotent, and the
    base handler renders an empty namespace as nothing.
    """
    namespace = getattr(node.namespace, "identifier", None)
    if not isinstance(namespace, str):
        return node
    module = math_module(namespace, base_context)
    name = getattr(node.function_name, "identifier", None)
    if module in ("math", "cmath") or (
        module == "numpy" and name in NUMPY_MATH_FUNCTIONS
    ):
        node.namespace = deque()
    return node


@HTMLR.register("attribute:sym")
def swap_math_constants(
    renderer: HTMLR, node: Attribute, base_context: BRC
) -> Attribute:
    """
    Show a maths constant as its symbol in the symbolic column: ``math.pi`` →
    ``π``, ``math.tau`` → ``τ``, ``math.e`` → ``e``, ``math.inf`` → ``∞`` (also
    for ``cmath`` and numpy). The numeric column still shows the value.
    """
    if node.identifier in MATH_CONSTANTS and math_module(
        node.namespace or "", base_context
    ):
        node.namespace = ""
        node.identifier = MATH_CONSTANTS[node.identifier]
    return node


@HTMLR.register("function_call:pre")
def swap_sqrt_symbol(
    renderer: HTMLR, node: FunctionCall, base_context: BRC
) -> FunctionCall:
    """
    Swap a ``sqrt(...)`` call's function name for the '√' symbol.

    Registered as a 'pre' rule on function_call: the function name is shown in
    both symbolic and numeric columns, so the swap must be mode-independent. The
    mutation is idempotent across the two render passes.
    """
    name = math_call_name(node)
    if name == "":  # already set in its own notation
        return node
    node.pre = "("
    node.post = ")"
    if name == "factorial":
        return postfix_factorial(node, "(", ")")
    if name in ROOT_SYMBOLS:
        node.function_name.identifier = ROOT_SYMBOLS[name]
        node.function_name.value = ROOT_SYMBOLS[name]
    return node
