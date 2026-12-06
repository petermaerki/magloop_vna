import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("gjs") is None, reason="JavaScript runtime gjs not available")
def test_audio_glide_envelope_and_disabling() -> None:
    source = Path(__file__).resolve().parent.parent / "resources" / "resonance_beep.js"
    script = r"""
const Gio = imports.gi.Gio;
const [ok, bytes] = Gio.File.new_for_path(ARGV[0]).load_contents(null);
if (!ok) throw new Error("Cannot read audio code");
const checkbox = {id: "resonance_beep", checked: false};
const status = {textContent: ""};
let change;
globalThis.document = {
    getElementById: id => id === checkbox.id ? checkbox : status,
    addEventListener: (event, callback) => { if (event === "change") change = callback; },
};
const oscillators = [];
const gains = [];
let contexts = 0;
function parameter() {
    const calls = [];
    return {
        calls,
        setValueAtTime: (...args) => calls.push(["set", ...args]),
        linearRampToValueAtTime: (...args) => calls.push(["ramp", ...args]),
    };
}
class AudioContext {
    constructor() { contexts++; this.currentTime = 1; this.state = "running"; }
    createOscillator() {
        const oscillator = {
            frequency: parameter(), startTimes: [], stopTimes: [],
            connect() {}, disconnect() {},
            start(time) { this.startTimes.push(time); },
            stop(time) { this.stopTimes.push(time); },
        };
        oscillators.push(oscillator);
        return oscillator;
    }
    createGain() {
        const gain = {gain: parameter(), connect() {}, disconnect() {}};
        gains.push(gain);
        return gain;
    }
}
globalThis.AudioContext = AudioContext;
eval(new TextDecoder().decode(bytes));
function check(condition, message) { if (!condition) throw new Error(message); }
check(contexts === 0, "Audio must not start before the user enables it");
checkbox.checked = true;
change({target: checkbox});
check(contexts === 1, `Enabling must create audio context: ${status.textContent}`);
window.resonanceBeep.play(-0.5);
check(oscillators.length === 1, "Expected one tone");
check(oscillators[0].frequency.calls[0][1] === 1000, "First tone must be 1000 Hz");
check(oscillators[0].frequency.calls[1][0] === "ramp"
    && oscillators[0].frequency.calls[1][1] === 750
    && oscillators[0].frequency.calls[1][2] === 1.2,
    "Pitch must glide to the requested frequency over 200 ms");
check(oscillators.every(o => o.type === "sine"), "Tone must be a sine wave");
check(oscillators[0].startTimes[0] === 1 && oscillators[0].stopTimes[0] === 1.2,
      "Tone must last 200 ms");
check(gains.every(g => g.gain.calls[0][1] === 0
    && g.gain.calls[1][0] === "ramp"
    && g.gain.calls[3][0] === "ramp"
    && g.gain.calls[3][1] === 0), "Tones must fade in and out");
for (const [delta, expected] of [[-1, 500], [0, 1000], [1, 1500]]) {
    window.resonanceBeep.play(delta);
    check(oscillators.at(-1).frequency.calls[1][1] === expected,
          `Incorrect target pitch for ${delta}`);
}
checkbox.checked = false;
change({target: checkbox});
check(oscillators[0].stopTimes.length === 1 && oscillators[0].stopTimes[0] === 1.2,
      "Disabling must leave the active tone to fade out normally");
"""
    subprocess.run(
        ["gjs", "-c", script, str(source)], check=True, text=True
    )


@pytest.mark.skipif(shutil.which("gjs") is None, reason="JavaScript runtime gjs not available")
def test_audio_unavailable_is_reported() -> None:
    source = Path(__file__).resolve().parent.parent / "resources" / "resonance_beep.js"
    script = r"""
const Gio = imports.gi.Gio;
const [ok, bytes] = Gio.File.new_for_path(ARGV[0]).load_contents(null);
if (!ok) throw new Error("Cannot read audio code");
const checkbox = {id: "resonance_beep", checked: true};
const status = {textContent: ""};
let change;
globalThis.document = {
    getElementById: id => id === checkbox.id ? checkbox : status,
    addEventListener: (event, callback) => { if (event === "change") change = callback; },
};
eval(new TextDecoder().decode(bytes));
change({target: checkbox});
if (checkbox.checked || !status.textContent.includes("Web Audio is not supported")) {
    throw new Error("Unavailable audio must be reported and the checkbox unchecked");
}
"""
    subprocess.run(
        ["gjs", "-c", script, str(source)], check=True, text=True
    )


@pytest.mark.skipif(shutil.which("gjs") is None, reason="JavaScript runtime gjs not available")
def test_audio_interruption_retry_and_stale_resume() -> None:
    source = Path(__file__).resolve().parent.parent / "resources" / "resonance_beep.js"
    script = r"""
const Gio = imports.gi.Gio;
const [ok, bytes] = Gio.File.new_for_path(ARGV[0]).load_contents(null);
if (!ok) throw new Error("Cannot read audio code");
const checkbox = {id: "resonance_beep", checked: false};
const status = {textContent: ""};
let change;
globalThis.document = {
    getElementById: id => id === checkbox.id ? checkbox : status,
    addEventListener: (event, callback) => { if (event === "change") change = callback; },
};
let timer;
globalThis.setTimeout = callback => { timer = callback; return 1; };
globalThis.clearTimeout = () => { timer = null; };
let instance;
let created = 0;
let played = 0;
const resumes = [];
class AudioContext {
    constructor() { instance = this; created++; this.state = "running"; this.currentTime = 0; }
    resume() {
        return {then: (resolve, reject) => resumes.push({resolve, reject})};
    }
    createOscillator() {
        return {
            frequency: {setValueAtTime() {}, linearRampToValueAtTime() {}},
            connect() {}, disconnect() {}, start() { played++; }, stop() {},
        };
    }
    createGain() {
        return {
            gain: {setValueAtTime() {}, linearRampToValueAtTime() {}},
            connect() {}, disconnect() {},
        };
    }
}
globalThis.AudioContext = AudioContext;
eval(new TextDecoder().decode(bytes));
function check(condition, message) { if (!condition) throw new Error(message); }
function enable() { checkbox.checked = true; change({target: checkbox}); }
function disable() { checkbox.checked = false; change({target: checkbox}); }
enable();
instance.state = "suspended";
window.resonanceBeep.play(0);
check(!checkbox.checked && status.textContent.includes("interrupted"),
      "An interrupted context must be reported with beep disabled");
enable();
check(checkbox.checked && status.textContent.includes("Starting"),
      "Enabling again must try to resume audio");
window.resonanceBeep.play(0);
check(checkbox.checked, "A pending resume must not be treated as an interruption");
disable();
enable();
resumes[0].reject(new Error("old attempt"));
check(checkbox.checked && status.textContent.includes("Starting"),
      "A stale failure must not affect a newer attempt");
instance.state = "running";
resumes[1].resolve();
check(checkbox.checked && status.textContent === "" && timer === null,
      "A successful resume must clear the status and timeout");
window.resonanceBeep.play(0);
check(played === 1, "A tone must play after audio resumes");
instance.state = "suspended";
window.resonanceBeep.play(0);
enable();
timer();
check(!checkbox.checked && status.textContent.includes("did not start"),
      "A resume that never settles must fail with an actionable error");
resumes[2].resolve();
check(!checkbox.checked && status.textContent.includes("did not start"),
      "A late resume must not undo the timeout");
instance.state = "closed";
enable();
check(created === 2 && checkbox.checked && status.textContent === "",
      "A closed context must be replaced on retry");
"""
    subprocess.run(["gjs", "-c", script, str(source)], check=True, text=True)
