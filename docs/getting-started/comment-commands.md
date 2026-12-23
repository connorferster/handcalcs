# Comment commands

A comment that starts with `hc:` is a **command**: it changes how lines are rendered and
is not shown itself. Commands work in every interface and every built-in renderer.

```python
x = a / b  # hc: -f .2f        <- applies to this line only
# hc: -f .3g                   <- applies to every following line
```

## The commands

| Command | Long form | Effect |
|---|---|---|
| `-f CODE` | `--format-code CODE` | Number format code, e.g. `.2f`, `.3e`, `.4g`. See [Formatting numbers](formatting-numbers.md). |
| `-m` | `--multiline` | Break a calculation over several lines, aligned on `=`, for long equations. |
| `-p` | `--param-line` | Show only *target = result*, hiding the symbolic and substituted steps. |
| `-u` | `--units` | Show a number times units (`P = 5 * kN`) as its value alone, `P = 5 kN`. Lines that calculate are unchanged. See [Units](../cookbook/units.md#calculate-with-forallpeople). |
| `-y` | `--sympy` | Substitute a SymPy expression: `x = f`, where `f` holds one, runs as `x = <the expression>` with the values its symbols have. See [SymPy](../cookbook/sympy.md). |
| `-g` | `--grid` | Start a [parameter grid](writing-calculations.md#parameter-grids) of the following assignments and bare names, keeping their comments. |
| `-c N` | `--param-cols N` | Number of columns in `-g` parameter grids (default 3). |
| `-b` | `--line-break` | Insert vertical space here. |
| | `--check` | On a comparison, show ✓ or ✗ instead of `True`/`False`. See [Checks](../cookbook/checks.md#mark-a-check-as-pass-or-fail). |
| | `--boxed` | Draw a box around the result, to make it stand out. |
| | `--pagebreak` (`--page-break`) | Start a new page: before the next line when on its own line, after the line when inline. |
| `-i` | `--ignore` | Run the line but leave it out of the output. On its own line, hide every following line. |
| `-s` | `--show` | Show the line, or every following line, again after `-i`. |
| `-d` | `--dive [NAME ...] [CONDITION]` | Show the working inside the functions the line calls, before it. See [The functions a calculation calls](functions.md). |

`-i` and `-s` may end with a condition, a Python expression: `# hc: -s M_f > 0` shows
what follows if it is true and hides it if it is false. See
[Show or hide a section on a condition](../cookbook/showing-and-hiding.md#show-or-hide-a-section-on-a-condition).
`--dive` may too: `# hc: --dive M_f > 0` opens the functions only when it is true. See
[Dive on a condition](functions.md#dive-on-a-condition).

Flags can be combined: `# hc: -m -f .2f`.

`-w` (`--if-winner-only`) is accepted but has no effect yet.

## Scope

Where you put a command decides how long it lasts:

- **At the end of a line** (`x = a / b  # hc: -f .2f`), it applies to that line only.
  A line can carry a command *or* a normal comment, not both.
- **On its own line** (`# hc: -f .2f`), it applies to **every following line** until
  another command changes it. The exceptions are `-b`, which inserts space once, and
  `-g`, which applies to the grid directly below it.

```{hc-example}
a = 2
b = 3
x = a / b  # hc: -f .2f
y = a / b
# hc: -f .1f
z = a / b
w = b / a
```

```{warning}
A standalone `# hc: -i` hides **everything after it**, until a `# hc: -s`. To hide a
single line, put `# hc: -i` at the end of that line.
```

A command changes only the settings it names: `# hc: -f .2f` leaves an earlier `-m` or
`-i` in effect.

### Turning a setting off again

Apart from `-s`, which undoes `-i`, the flags can only switch a setting *on*. To switch
one back off, or to set a value, use the assignment form described next:
`# hc: multiline = False`, `# hc: param_line = False`, `# hc: format_code = ".5g"`.

## The assignment form

Instead of flags, a command can be one or more Python assignments:

```python
# hc: format_code = ".2f"
# hc: param_cols = 2
x = a / b  # hc: multiline = True
```

Each value must be a literal: a number, a string, `True`, `False` or `None`. The comment
is read, never run, so `# hc: format_code = fc` or `# hc: format_code = "." + "2f"` is an
error.

Each assignment sets a field on the **render context**, the settings object the
renderer reads. The flags are shorthands for these fields:

| Flag | Context field |
|---|---|
| `-f` | `format_code` |
| `-m` | `multiline` |
| `-p` | `param_line` |
| `-u` | `units` |
| `-y` | `sympy` |
| `-c` | `param_cols` |
| `-i` / `-s` | `ignore` (`True` / `False`) |
| `--check` | `check` |
| `--boxed` | `boxed` |

Any other name is allowed too, and is passed to the renderer. A
[customized](../customizing/render-context.md) or [custom](../building-renderers/render-context.md)
renderer can read its own fields this way, for example `# hc: highlight = True`.

```{note}
The assignment form is executed as Python, so only use it in code you trust (which is
already true of any code you render, because handcalcs runs it).
```

## Choosing which steps appear: `mode`

The `mode` field picks the steps of a calculation that are shown. The default, `"full"`,
shows them all. Otherwise give a string containing any of:

| Word | Step |
|---|---|
| `ass` | the assignment target (`c`) |
| `sym` | the symbolic formula (`2 a + b/3`) |
| `num` | the formula with values substituted |
| `res` | the result |

For example, to show formulas only (symbolically, as v1's `symbolic` override did):

```{hc-example}
a = 2
b = 3
# hc: mode = "ass sym"
c = 2*a + b/3
d = a**2 + b**2
```

## Examples

### A long equation

```{hc-example}
:setup: from math import pi, sqrt
omega_2 = 1.0; L = 6000; E = 200000; I_y = 160e6; G = 77e3; J = 133e3; C_w = 200e9
M_u = omega_2 * pi / L * sqrt(E * I_y * G * J + (pi * E / L)**2 * I_y * C_w)  # hc: -m
```

### Results only

```{hc-example}
a = 2
b = 3
c = a**2 + b**2  # hc: -p
```

### A parameter grid, two columns wide

```{hc-example}
# hc: -g -c 2
f_c = 30     # Concrete strength, MPa
f_y = 400    # Rebar yield, MPa
b = 300      # Width, mm
d = 540      # Effective depth, mm
```

### Hide working lines

```{hc-example}
L_mm = 6000
L = L_mm / 1000  # hc: -i
w = 5
M = w * L**2 / 8
```

### A pass/fail check

```{hc-example}
M_f = 180
M_r = 240
M_f <= M_r  # hc: --check
```

### A boxed result

```{hc-example}
phi = 0.9
Z_x = 1.2e6
F_y = 350
M_r = phi * Z_x * F_y / 1e6  # hc: --boxed
```

### Several settings at once

```{hc-example}
a = 2.0
b = 7.0
# hc: format_code = ".3f"; mode = "ass sym res"
c = (a + b) / 3
d = c**2
```

The [cookbook](../cookbook/index.md) has many more. See the
[comment command reference](../reference/comment-commands.md) for a compact table.
