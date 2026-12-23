"""Run pieces of app/static/app.js in node: cut a function or an event handler out of the file and give it stubs."""

import shutil
import subprocess
from pathlib import Path

import pytest

JS = (Path(__file__).resolve().parents[1] / "app/static/app.js").read_text(encoding="utf-8")

# A DOM element that accepts anything, one per selector; `$("#x")` is the same element every time.
PRELUDE = r"""
const els = new Map();
function el(sel = "") {
  const classes = new Set();
  const e = {
    sel, value: "", textContent: "", innerHTML: "", disabled: false, checked: false, dataset: {}, style: {}, handlers: {},
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)), remove: (...c) => c.forEach((x) => classes.delete(x)),
      contains: (c) => classes.has(c), toggle: (c, on = !classes.has(c)) => (on ? classes.add(c) : classes.delete(c), on),
    },
    addEventListener: (type, fn) => { e.handlers[type] = fn; },
    querySelector: (s) => $(`${sel} ${s}`), querySelectorAll: () => [], setAttribute() {}, focus() {}, scrollIntoView() {},
  };
  return e;
}
function $(sel) { if (!els.has(sel)) els.set(sel, el(sel)); return els.get(sel); }
const $$ = () => [];
const document = { querySelector: () => null, querySelectorAll: () => [], getElementById: (id) => $("#" + id) };
const window = {};
const calls = [];
const reply = (body, status = 200) => ({ ok: status < 300, status, json: async () => body, clone() { return this; } });
const escapeHtml = (s) => String(s);
const tick = () => new Promise((r) => setImmediate(r));
function deferred() { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; }
function check(cond, what) { if (!cond) { console.error("FAILED: " + what); process.exit(1); } }
"""


def func(name: str) -> str:
    """The source of a top-level (or two-space indented) function."""
    for head in (f"function {name}(", f"async function {name}("):
        for indent in ("", "  "):
            i = JS.find(f"\n{indent}{head}")
            if i >= 0:
                end = JS.index(f"\n{indent}}}\n", i)
                return JS[i + 1 : end + len(indent) + 2]
    raise AssertionError(f"no function {name} in app.js")


def block(start: str, end: str) -> str:
    """The source from `start` up to and including the first `end` after it."""
    i = JS.index(start)
    return JS[i : JS.index(end, i) + len(end)]


def run(script: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = PRELUDE + "\n(async () => {\n" + script + "\n})().then(() => process.exit(0), (e) => { console.error(e); process.exit(1); });"
    r = subprocess.run([node, "-e", src], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-2000:]
