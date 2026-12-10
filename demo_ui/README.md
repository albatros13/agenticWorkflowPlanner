# demo_ui — shared style of the demo apps

One stylesheet, one way to show notifications, and the icons used by every agent demo. It imports
nothing from `agents`, so the demos depend on it and never the other way round.

| File | Role |
| --- | --- |
| `static/demo-ui.css` | Colours, layout, buttons, fields, notifications, badges, lists. |
| `static/demo-ui.js` | `DemoUI.notify`, `DemoUI.notice`, `DemoUI.esc`, `DemoUI.icons`, `DemoUI.trashButton`. |
| `__init__.py` | `mount_demo_ui(app)`: serves both under `/demo-ui`. |
| `pyproject.toml` | Lets this folder be built as a package of its own. |

## Using it in a demo

```python
from demo_ui import mount_demo_ui
mount_demo_ui(app)                       # before app.mount("/", ...)
```

```html
<link rel="stylesheet" href="/demo-ui/demo-ui.css" />
<style> /* only what is specific to this page */ </style>
<script src="/demo-ui/demo-ui.js"></script>
```

| Need | Use |
| --- | --- |
| Main action / other action / neutral | `<button class="primary">` / `class="secondary"` / no class |
| Destructive; icon only | `class="danger"`; `class="icon"` (bin for a list entry: `DemoUI.trashButton(what)`) |
| Smaller button; file picker | add `small`; `<label class="file">` around a hidden file input |
| Notification | `DemoUI.notify(element, message, kind)`; an empty message clears it |
| Notification inside generated HTML | `DemoUI.notice(message, kind)` (escapes the message) |
| Status label | `<span class="badge ok">` (`ok`, `bad`, `warn`, `info`; none = neutral) |
| Clickable entries | `class="items"` around `class="item"`, with `name`, `meta`; `sel` = selected |

Notification kinds: `info`, `success`, `warning` (the user must do something first), `error`
(it failed), `busy` (in progress, with a spinner).

Colours are CSS variables (`--accent`, `--ok`, `--bad`, `--warn`, `--line`, ...). A page may use
them, and may set `--sidebar` for the width of its left column, but should not redefine the shared
classes: `tests/demo_ui` checks this.

## When the agents become separate projects

**Make this folder a versioned package and depend on it; do not copy the files.** Copies drift:
before this folder existed the demos held five copies of the same CSS, which no longer agreed.

1. Move the folder to its own repository (or publish it from here): `uv build demo_ui` already
   produces an `agentic-demo-ui` package.
2. In each project depend on a compatible range, from a package index or from git:
   `"agentic-demo-ui ~= 0.1.0"`, or `"agentic-demo-ui @ git+https://<host>/<repo>@v0.1.0"`.
3. The apps do not change: the import stays `from demo_ui import mount_demo_ui`. Remove `demo_ui*`
   from the main `pyproject.toml`.

From then on version it: a patch for fixes, a minor version for additions, a major version when a
class or function is renamed or removed, so that each project upgrades when it is ready.

Copying ("vendoring") is the fallback for a project that cannot install packages. Then copy
`static/` unmodified, record the version, and never edit the copy. Linking to a central server or
CDN is not recommended: every demo would break or change look with that server.
