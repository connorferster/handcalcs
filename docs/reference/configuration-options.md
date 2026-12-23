# Configuration options

| Option | Type | Default | Used by |
|---|---|---|---|
| `format_code` | `str` | `".5g"` | every renderer (via the render context) |
| `default_renderer` | `str` | `"base"` | `HandCalcs()` with no renderer |
| `jupyter_renderer` | `str` | `"markdown"` | `%%render` (also set by `%hc_default_renderer`) |
| `subscripts` | `str` | the renderer's (`"comma"`) | the built-in renderers: `"comma"` or `"nested"` subscripts |
| `symbols` | `dict` | (none) | the built-in renderers: display specs for names |
| `greek_prefixes` | `bool` | the renderer's (`True`) | the built-in renderers: `DeltaH` → ΔH |
| `hidden_by_default` | `bool` | `False` | every renderer: start hidden, as after `# hc: -i` |
| `dive_fold` | `bool` | `False` | every renderer: `F_y`, not `F_y → F_y`, in a dive's header |
| `dive_header` | `bool` | `True` | every renderer: `False` leaves out a dive's header |
| `dive_dedent` | `bool` | `False` | every renderer: with no header, a dive's lines flush with the lines around it |
| `if_header` | `bool` | `True` | every renderer but Excel: `False` leaves out an `if`/`elif`/`else`'s header lines; the branch that ran is flush with the lines around it |
| any other name | any | (none) | copied onto the render context of every render |

The three base options (`format_code`, `default_renderer`, `jupyter_renderer`) must be
strings. `subscripts`, `symbols` and `greek_prefixes` are ordinary context fields: they
are copied onto the render context like any other name, and the built-in renderers read
them (an invalid `subscripts` value raises `ValueError` when rendering). `default_renderer` and `jupyter_renderer` are
not copied onto the render context.

## Files and environment

| | |
|---|---|
| Config file | `hc_config.json` in the per-user config directory (`platformdirs.user_config_dir("handcalcs")`) |
| Override | `HANDCALCS_CONFIG=/path/to/file.json` |
| Loaded | once, when `handcalcs` is imported |
| Copied | by each `HandCalcs` object when it is created, and by `@handcalc` when it decorates |

Source: {src}`handcalcs.config`. Guide: [Configuration](../getting-started/configuration.md).
