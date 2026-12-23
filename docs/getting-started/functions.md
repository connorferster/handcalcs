# Diving into pre-written functions

A calculation is often built from functions written once and used again: a section
property, a resistance, a check. `# hc: --dive` (or `-d`) on a line renders the
calculations within the function, with the values of that call, before the line
itself. You don't need `@handcalc` on the functions you dive into.

```{hc-example}
def plastic_moment(Z, F_y):
    M_p = Z * F_y
    return M_p

def flexural_resistance(Z, F_y, phi=0.9):
    """Factored flexural resistance, CSA S16 13.5."""
    M_p = plastic_moment(Z, F_y)
    M_r = phi * M_p
    return M_r

Z_x = 1210e3  # mm³
F_y = 350     # MPa
M_r = flexural_resistance(Z_x, F_y)  # hc: --dive
```

The block starts with a header that maps the name of the outer variable (the argument
being passed in) to each parameter of the function (the name of the variable within
the function body). These mappings are shown using arrows, e.g. `Z_x → Z`. Every parameter is listed. Parameters with default values show
the default value with the standard `=` sign, e.g. `φ=0.9`. An argument that is an
expression is shown as written: `2 * b_f → b`.

After the header, the docstring of the function is shown (as a paragraph) and then the 
function implementation (body). The calling line follows, with the function's result.

A final `return M_r` isn't shown, because the line above it already shows `M_r`. A
`return` of an expression (`return a * b`) is shown with its value.

## How deep to go

A dive goes down one level only for the function calls on the marked line. To go further, mark the
lines _inside_ a function that call other functions. The comments are part of the
function, so a library of calculation functions can carry its own `--dive` comments,
and every calculation that dives into them shows the same depth:

```{hc-example}
def plastic_moment(Z, F_y):
    M_p = Z * F_y
    return M_p

def flexural_resistance(Z, F_y, phi=0.9):
    M_p = plastic_moment(Z, F_y)  # hc: --dive
    M_r = phi * M_p
    return M_r

M_r = flexural_resistance(1210e3, 350)  # hc: --dive
```

## When there are multiple function calls on a line

`--dive` opens every call on the line to a function written in Python. To dive into functions
selectively, you can pass the name(s) of the functions on that line you want to dive into: `# hc: --dive flexural_resistance`.

Some calls have no Python code to show, so they are skipped:

- builtins and compiled functions (`max`, `math.sqrt`, numpy's ufuncs);
- lambdas, generators and classes;
- functions whose source can't be read.

A function you named that has nothing to show gets a warning; a plain `--dive` skips
these calls quietly.

When a line calls the same function twice (`area(a) + area(b)`), each call gets its own
block, in the order the calls ran. In a loop, the last pass is shown, as for every
other line in a loop.

## Scope

As with every command, `--dive` at the end of a line applies to that line, and on its
own line it applies to every line after it, until `# hc: dive = False`:

```python
# hc: --dive
M_r = flexural_resistance(Z_x, F_y)
V_r = shear_resistance(A_w, F_y)
# hc: dive = False
```

## Dive on a condition

`--dive` may end with a condition, a Python expression, as `-i` and `-s` may. The
functions are opened when it is true and the line is shown on its own when it is false:

```python
M_r = flexural_resistance(Z_x, F_y)  # hc: --dive M_f > 0.9 * M_r
```

At the end of a line the condition is checked after the line ran, so it can use the
line's own result, as here. On its own line it is checked with the values at that point,
and decides whether the lines after it dive. With function names, the condition comes
after them: `# hc: --dive flexural_resistance M_f > 0`.

Words that are all names are read as function names. So `--dive ok` opens a function
named `ok` and does not test `ok`. To dive when a variable is true, compare it:
`--dive ok == True`.

Commands inside a function's body apply inside it only. A `# hc: -f .1f` in the body
formats the body's lines, and the lines after the call keep the format they had. A
line hidden with `-i` hides its dive too.

## A quieter dive

Three settings change how a dive is shown. Each is off until you set it, so a dive
looks as above by default.

| Setting | Default | Effect |
|---|---|---|
| `dive_fold` | `False` | An argument passed under its own name is shown as the name alone: `F_y`, not `F_y → F_y`. A renamed argument (`Z_x → Z`), an expression and a default (`φ=0.9`) are kept. |
| `dive_header` | `True` | `False` leaves out the "Calculating ..." line. The function's lines are still indented. |
| `dive_dedent` | `False` | With the header left out, sets the function's lines flush with the lines around them, as if they were written there. |

```{hc-example}
# hc: dive_header = False; dive_dedent = True
def plastic_moment(Z, F_y):
    M_p = Z * F_y
    return M_p

Z_x = 1210e3  # mm³
F_y = 350     # MPa
M_p = plastic_moment(Z_x, F_y)  # hc: --dive
```

Set them like any other setting:

- in the code, on a line of their own: `# hc: dive_fold = True`. As with every
  command, the setting holds for the lines after it, and inside a function only for
  that function;
- for one render: `render_context={"dive_header": False}` on `@handcalc` or `HandCalcs`;
- for the session or for good: `handcalcs.set_option("dive_fold", True)`, then
  `handcalcs.save_config()` (see [Configuration](configuration.md));
- on the command line: `--dive-fold`, `--dive-header False`, `--dive-dedent`.

## In each renderer

| Renderer | A dive is |
|---|---|
| ASCII, Markdown, LaTeX | the header, with the body indented (quoted in Markdown) |
| HTML | a tinted header, with the body indented beside a coloured rule for each level |
| Word | the header, with the body indented |
| Excel | a header row, a row for each parameter (a formula reading the argument), then the body's rows, grouped so the dive folds away |

With `dive_fold`, Excel folds the header row's text, but keeps a row for every
parameter, because the formulas read them. Without the header (`dive_header = False`)
there is no header row, and the rows are still grouped; with `dive_dedent` too, they
aren't grouped.

In Excel, each name inside a dive has the function's name in front
(`flexural_resistance.M_r`), so it never clashes with the sheet's own `M_r`. The calling
line's formula reads the cell of the name the function returns. For that, the function
must end with `return <name>`.

A dive needs each line's values, which handcalcs records while the code runs. It works
in every interface (`%%render`, `HandCalcs`, `@handcalc` and the command line), but not
with the `line_values` option turned off.
