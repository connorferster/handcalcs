import re
import ast

from .commands import CommentCommandError

HEADING_PREFIX = re.compile(r"^#(?:\s*#+)?")


def is_markdown_heading(comment: str) -> bool:
    """
    Returns True if the comment represents a markdown heading: '##' or more
    '#'s, which may be split by spaces after the Python comment marker, so
    '# ##' and '#  ##' are headings too (the same as '###').
    """
    comment = comment.lstrip()
    if comment.startswith("##"):
        return True
    return comment.startswith("#") and comment[1:].lstrip().startswith("##")


def heading_prefix_length(comment: str) -> tuple[int, int]:
    """
    Returns (number of '#'s, length) of the heading prefix of 'comment': the
    comment marker, any spaces after it and the run of '#'s that follows.
    """
    match = HEADING_PREFIX.match(comment)
    prefix = match.group(0) if match else ""
    return prefix.count("#"), len(prefix)


def is_comment_command(comment: str) -> bool:
    """
    Returns True if the comment represents a markdown heading.
    """
    pattern = re.compile(r"^hc\:[\s]*")
    match = pattern.match(comment)
    return bool(match)


# A comment command after a description: ``Unbraced length  # hc: -f .2f``.
TRAILING_COMMAND = re.compile(r"^(?P<description>.*?)\s*#\s*(?P<command>hc:.*)$")


def split_trailing_command(comment: str) -> tuple[str, str | None]:
    """
    The description and the ``hc:`` command of an inline comment that has both,
    ``Unbraced length  # hc: -f .2f`` (the comment without its leading ``#``):
    ``("Unbraced length", "hc: -f .2f")``. A comment with no trailing command is
    returned whole, with None.
    """
    match = TRAILING_COMMAND.match(comment)
    if match is None or not match.group("description"):
        return comment, None
    return match.group("description"), match.group("command")


def inline_command(comment: str) -> str:
    """
    The command of an inline comment (without its leading ``#``): the comment
    itself, or the command after its description (see ``split_trailing_command``).
    """
    _, command = split_trailing_command(comment)
    return comment if command is None else command


def split_commands(comment: str) -> list[str]:
    """
    Splits the commands by white space.
    """
    commands = strip_command_prefix(comment)
    return commands.split()


def strip_command_prefix(comment: str) -> str:
    """
    Splits the commands by white space.
    """
    pattern = re.compile(r"^hc\:[\s]*")
    stripped = pattern.sub("", comment)
    return stripped


def parse_kwargs(comment: str) -> dict:
    """
    For kwarg comment commands (``# hc: mode = "ass sym"``).

    The comment is parsed, never run: it must be one or more ``name = <literal>``
    assignments (``;``-separated), and anything else raises a SyntaxError, which
    tells the callers to read it with the flag parser instead. (Running it would
    let a flag pass as an expression: ``-s`` is a valid expression once
    forallpeople's ``top_level=True`` has put ``s`` in ``builtins``.) A value that
    is not a literal (``format_code = fc``) raises a CommentCommandError.
    """
    stripped = strip_command_prefix(comment)
    tree = ast.parse(stripped)
    if not tree.body or not all(
        isinstance(stmt, ast.Assign)
        and all(isinstance(target, ast.Name) for target in stmt.targets)
        for stmt in tree.body
    ):
        raise SyntaxError(f"'{stripped}' is not a kwarg comment command")
    kwargs = {}
    for stmt in tree.body:
        try:
            value = ast.literal_eval(stmt.value)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            names = ", ".join(f"'{target.id}'" for target in stmt.targets)
            raise CommentCommandError(
                f"Invalid handcalcs comment command '# {comment}': the value of "
                f"{names} must be a literal (a number, string, True/False or None), "
                f"not '{ast.unparse(stmt.value)}'."
            ) from None
        for target in stmt.targets:
            kwargs[target.id] = value
    return kwargs
