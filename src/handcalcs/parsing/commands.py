import argparse
import keyword
import re


class CommentCommandError(ValueError):
    """A ``# hc:`` comment command that cannot be parsed."""


class CommentCommandParser(argparse.ArgumentParser):
    """
    An ArgumentParser for ``# hc:`` comments. argparse's ``error()`` prints a
    usage message and calls ``sys.exit(2)``, which would end the user's whole
    program over a typo in a comment; this one raises instead.
    """

    def error(self, message: str):
        raise CommentCommandError(message)


# add_help=False frees ``-h``, the rc1 spelling of the params-block command (this parser reads
# ``# hc:`` comments, never a real command line). Every flag defaults to None, "not
# given": a command only changes the settings it names, so ``# hc: -f .2f`` leaves an
# earlier ``# hc: -m`` (or ``-i``) in effect.
command_parser = CommentCommandParser(prog="# hc:", add_help=False)


class JoinWords(argparse.Action):
    """Store a multi-word value as one space-separated string (``--mode no_num no_sym``)."""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, " ".join(values))


command_parser.add_argument(
    "-m", "--multiline", "--mult", action="store_true", default=None
)
command_parser.add_argument("-f", "--format-code")
command_parser.add_argument(
    "-w", "--if-winner-only", "--winner", action="store_false", default=None
)
# Hide (``-i``) or show (``-s``) what follows (standalone) or this line (inline). Either
# may end with a condition, ``# hc: -s M_f > 0``; see ``split_condition``.
command_parser.add_argument("-i", "--ignore", action="store_const", const=True)
command_parser.add_argument(
    "-s", "--show", dest="ignore", action="store_const", const=False
)
command_parser.add_argument("-p", "--param-line", action="store_true", default=None)
# Show a number-times-units line (``P = 5 * kN``) as its value alone (``P = 5 kN``),
# from here on (standalone) or for this line (inline); ``# hc: units = False`` ends it.
command_parser.add_argument("-u", "--units", action="store_true", default=None)
# Substitute the SymPy expression a name holds (``x = f  # hc: -y`` runs as ``x =
# <f's expression>``), for this line (inline) or every such line from here on
# (standalone); ``# hc: sympy = False`` ends it. See parsing/sympy_substitution.py.
command_parser.add_argument("-y", "--sympy", action="store_true", default=None)
# Show a boolean result as a pass/fail mark (#251): ``ok = DoU <= 1  # hc: --check``.
command_parser.add_argument("--check", action="store_true", default=None)
# Draw a box around the result: ``M_r = phi * Z * F_y  # hc: --boxed``.
command_parser.add_argument("--boxed", action="store_true", default=None)
command_parser.add_argument("-b", "--line-break", action="store_true", default=None)
# A page break before the next line (standalone) or after this one (inline).
command_parser.add_argument(
    "--pagebreak", "--page-break", dest="page_break", action="store_true", default=None
)
command_parser.add_argument("-c", "--param-cols", "--param_cols", type=int)
# The calc-line columns to show; see ``mode_columns`` in renderers/base.py
# (e.g. ``--mode no_num``, ``--mode ass sym res``). ``-m`` is ``--multiline``.
command_parser.add_argument("--mode", nargs="+", action=JoinWords)
# Render the bodies of the functions called on this line (inline) or on the lines
# that follow (standalone; ``# hc: dive = False`` ends it), before the line. With
# names (``--dive capacity``), only those functions; it may end with a condition
# (``--dive M_f > 0``, see ``dive_tail``). See parsing/dive.py.
command_parser.add_argument("-d", "--dive", nargs="*")

# ``-g`` (grid) opens a params block; ``-h`` is its rc1 spelling, still accepted.
command_parser.add_argument(
    "-g",
    "--grid",
    "--params-block",
    "--params",
    "-h",
    dest="params_block",
    action="store_true",
    default=None,
)


# A show/hide flag followed by an expression (not by another flag): the expression
# runs to the end of the comment.
CONDITION = re.compile(r"(?:^|\s)(-i|--ignore|-s|--show)\s+(?!-[A-Za-z-])(\S.*)$")
# ``--dive`` and what follows it to the end of the comment, when no other flag comes
# after: function names, a condition, or names then a condition (see ``dive_tail``).
DIVE = re.compile(r"(?:^|\s)(?:-d|--dive)\s+((?:(?!-[A-Za-z-])\S+\s*)+)$")


def _is_name(word: str) -> bool:
    return word.isidentifier() and not keyword.iskeyword(word)


def _is_expression(text: str) -> bool:
    try:
        compile(text, "<hc condition>", "eval")
    except SyntaxError:
        return False
    return True


def dive_tail(words: list[str]) -> tuple[list[str], str | None]:
    """
    The function names and the condition in what follows ``--dive``. Words that are
    all names are function names (``--dive f g``). Otherwise the condition is the
    longest run of words to the end that is a Python expression, after names
    (``--dive M_f > 0``, ``--dive capacity M_f > 0``). A lone name is a function
    name, never a condition: ``--dive ok`` dives into ``ok()``.
    """
    if all(_is_name(word) for word in words):
        return words, None
    for start in range(len(words)):
        if not all(_is_name(word) for word in words[:start]):
            break
        rest = " ".join(words[start:])
        if _is_expression(rest):
            return words[:start], rest
    return words, None


def split_conditional(args: list[str]) -> tuple[list[str], str | None, str | None]:
    """
    The flags of ``args``, the condition at the end of the comment (or None) and
    the command it belongs to: "ignore" for ``-i``/``-s`` (``-i A_s < A_req``),
    "dive" for ``--dive`` (``--dive M_f > 0``). The condition is the rest of the
    comment, so it is kept as written rather than parsed as flags (``-s M_f > -5``
    would otherwise read ``-5`` as one).
    """
    joined = " ".join(args)
    match = CONDITION.search(joined)
    if match is not None:
        return joined[: match.start(2)].split(), match.group(2).strip(), "ignore"
    match = DIVE.search(joined)
    if match is not None:
        names, condition = dive_tail(match.group(1).split())
        if condition is not None:
            return joined[: match.start(1)].split() + names, condition, "dive"
    return args, None, None


def split_condition(args: list[str]) -> tuple[list[str], str | None]:
    """The flags of ``args`` and the condition of a conditional command, or None."""
    flags, condition, _ = split_conditional(args)
    return flags, condition


def parse_commands(comment: str, args: list[str]) -> dict:
    """
    Parse the flags of the ``# hc:`` comment ``comment`` (already split into
    ``args``). Raises CommentCommandError naming the comment if they are invalid.

    A conditional show/hide flag adds its expression as ``condition``, a
    conditional ``--dive`` as ``dive_condition``; the parser evaluates it and
    replaces it with the outcome (see ``resolve_condition``).
    """
    flags, condition, owner = split_conditional(args)
    try:
        commands = vars(command_parser.parse_args(flags))
    except CommentCommandError as error:
        raise CommentCommandError(
            f"Invalid handcalcs comment command '# {comment}': {error}"
        ) from None
    if condition is not None:
        commands["condition" if owner == "ignore" else "dive_condition"] = condition
    return commands


def resolve_condition(commands: dict, evaluate) -> dict:
    """
    ``commands`` with its condition replaced by the outcome: ``-i <expr>`` hides
    when the expression is true and shows when it is false, ``-s <expr>`` the
    reverse; ``--dive <expr>`` dives when it is true and is off (``dive =
    False``) when it is false. ``evaluate`` returns the value of the expression.
    """
    condition = commands.pop("condition", None)
    if condition is not None:
        commands["ignore"] = commands["ignore"] == bool(evaluate(condition))
    condition = commands.pop("dive_condition", None)
    if condition is not None and not evaluate(condition):
        commands["dive"] = False
    return commands
