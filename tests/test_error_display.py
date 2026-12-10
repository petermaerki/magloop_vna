import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("gjs") is None, reason="JavaScript runtime gjs not available")
def test_pyscript_errors_are_bounded_and_clearable() -> None:
    source = Path(__file__).resolve().parent.parent / "resources" / "error_display.js"
    script = r"""
const Gio = imports.gi.Gio;
const [ok, bytes] = Gio.File.new_for_path(ARGV[0]).load_contents(null);
if (!ok) throw new Error("Cannot read error display code");
globalThis.window = globalThis;
const children = [];
function append(message, className = "py-error") {
    const node = {
        message, className,
        remove() { children.splice(children.indexOf(this), 1); },
    };
    children.push(node);
}
globalThis.document = {
    body: {
        querySelectorAll(selector) {
            if (selector !== ":scope > .py-error") throw new Error("Unexpected selector");
            return children.filter(node => node.className === "py-error");
        },
    },
};
let changed;
globalThis.MutationObserver = class {
    constructor(callback) { changed = callback; }
    observe(target, options) {
        if (target !== document.body || !options.childList) throw new Error("Not observing body");
    }
};
append("unrelated", "other");
for (let i = 1; i <= 7; i++) append(String(i));
eval(new TextDecoder().decode(bytes));
function messages() {
    return children.filter(node => node.className === "py-error").map(node => node.message).join(",");
}
function check(condition, message) { if (!condition) throw new Error(message); }
check(messages() === "3,4,5,6,7", "Must trim existing messages on startup");
append("8");
append("9");
changed();
check(messages() === "5,6,7,8,9", "Must retain the five newest messages");
window.clearPyScriptErrors();
check(messages() === "", "Must clear error messages");
check(children.length === 1 && children[0].message === "unrelated",
      "Must preserve unrelated page content");
append("10");
changed();
check(messages() === "10", "Must keep observing after clearing");
"""
    subprocess.run(["gjs", "-c", script, str(source)], check=True, text=True)
