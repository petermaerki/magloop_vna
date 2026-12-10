import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import pytest
from resources.smith_chart import smith_chart_svg

from magloop_vna.utils import SweepConfig
from magloop_vna.vna_scan_peter import ScanResult, ScanState


@pytest.mark.skipif(shutil.which("gjs") is None, reason="JavaScript runtime gjs not available")
def test_tooltip_compares_measurement_with_model() -> None:
    source = Path(__file__).resolve().parent.parent / "resources" / "smith_tooltip.js"
    grid = np.linspace(7_000_000, 7_200_000, 11)
    gamma = 0.5 + 0.45 * np.exp(
        1j * (np.pi + 2 * np.arctan(2 * (grid - 7_100_000) / 200_000))
    )
    result = ScanResult(
        ScanState.GOOD_SCAN, ScanState.GOOD_SCAN,
        SweepConfig(1, len(grid), [grid[0]], [grid[-1]], 1.0),
        grid, gamma, 7_100_000, 0.0, 200_000, True,
    )
    root = ElementTree.fromstring(smith_chart_svg(resonance=result))
    group = root.find(".//*[@id='resonance-hover-smith']")
    assert group is not None
    leave_script = group.attrib["onpointerleave"]
    swr_group = root.find(".//*[@id='resonance-hover-swr']")
    assert swr_group is not None
    swr_path = swr_group.find("{http://www.w3.org/2000/svg}path")
    assert swr_path is not None
    script = r"""
const Gio = imports.gi.Gio;
const [ok, bytes] = Gio.File.new_for_path(ARGV[0]).load_contents(null);
if (!ok) throw new Error("Cannot read tooltip code");
const handler = new Function("event", new TextDecoder().decode(bytes));
function element() {
    return {
        attributes: {}, children: [], textContent: "",
        setAttribute(name, value) { this.attributes[name] = String(value); },
        removeAttribute(name) { delete this.attributes[name]; },
        appendChild(child) { this.children.push(child); },
        getBBox() { return {width: this.textContent.length * 6}; },
    };
}
globalThis.document = {createElementNS: () => element()};
const svg = {
    children: [], viewBox: {baseVal: {x: 0, y: 0, width: 300, height: 100}},
    querySelector(selector) {
        if (selector === "#resonance-hover-smith") {
            return {dataset: {resonanceModel: JSON.stringify({
                ...common, kind: "smith", xlim: [-1, 1], ylim: [-1, 1],
            })}};
        }
        if (selector === "#resonance-hover-swr") {
            return {dataset: {resonanceModel: JSON.stringify({
                ...common, kind: "swr", axes: [110, 100, 210, 0],
                xlim: [7, 7.2], ylim: [1, 6],
            })}};
        }
        const match = /^\[([^=\]]+)(?:="([^"]*)")?\]$/.exec(selector);
        return this.children.find(child => match[1] in child.attributes
            && (match[2] === undefined || child.attributes[match[1]] === match[2])) || null;
    },
    querySelectorAll() { return this.children; },
    contains() { return true; },
    appendChild(child) { this.children.push(child); },
    createSVGPoint() {
        return {matrixTransform(matrix) {
            return {x: matrix.a * this.x + matrix.c * this.y + matrix.e,
                y: matrix.b * this.x + matrix.d * this.y + matrix.f};
        }};
    },
    getScreenCTM() {
        return {a: 1, b: 0, c: 0, d: 1, e: 0, f: 0,
            inverse() { return {a: 1, b: 0, c: 0, d: 1, e: 0, f: 0}; }};
    },
};
const common = {
    axes: [0, 100, 100, 0],
    center: [0.5, 0], radius: 0.45, theta: Math.PI,
    fres: 7100000, bloaded: 200000, range: [7000000, 7200000],
    points: [[7000000, -0.5, -0.5, 5.83], [7100000, 0.2, 0.3, 2.13]],
};
function move(model, x, y, pathData = "M 0 97.89473684210526 L 100 97.89473684210526") {
    const path = {getAttribute: () => pathData};
    const hit = {
        dataset: {resonanceModel: JSON.stringify(model)},
        querySelector: () => path,
    };
    handler.call(svg, {clientX: x, clientY: y, target: {closest: () => hit}});
    return svg.querySelector('[data-model-tooltip="primary"]').children.slice(1)
        .map(child => child.textContent);
}
function check(actual, expected) {
    if (JSON.stringify(actual) !== JSON.stringify(expected)) {
        throw new Error(`Expected ${expected}, got ${actual}`);
    }
}
check(
    move({...common, kind: "smith-point", xlim: [-1, 1], ylim: [-1, 1]}, 60, 35),
    ["f = 7.100000 MHz", "Measured Z (rotated) = 59.6 + j41.1 Ω",
     "Model Z (rotated) = 55.3 + j0.0 Ω"],
);
check(
    move({...common, kind: "smith-point", xlim: [-1, 1], ylim: [-1, 1],
        center: [0, -0.5], theta: Math.PI / 2,
        points: [[7100000, 0.3, -0.2, 2.13]]}, 65, 60),
    ["f = 7.100000 MHz", "Measured Z (rotated) = 82.1 − j37.7 Ω",
     "Model Z (rotated) = 49.8 − j5.0 Ω"],
);
move({...common, kind: "smith-point", xlim: [-1, 1], ylim: [-1, 1]}, 60, 35);
const marker = svg.querySelector('[data-model-marker="primary"]');
const otherMarker = svg.querySelector('[data-model-marker="secondary"]');
const otherTooltip = svg.querySelector('[data-model-tooltip="secondary"]');
if (Number(marker.attributes.cx) !== 60 || Number(marker.attributes.cy) !== 35) {
    throw new Error("Marker does not identify the measurement point");
}
if (Math.abs(Number(otherMarker.attributes.cx) - 160) > 1e-10
    || Math.abs(Number(otherMarker.attributes.cy) - 77.4) > 1e-10) {
    throw new Error("SWR counterpart does not identify the same measurement");
}
check(otherTooltip.children.slice(1).map(child => child.textContent),
    ["f = 7.100000 MHz", "Measured SWR = 2.13", "Model SWR = 1.11"]);
check(
    move({...common, kind: "swr-point", xlim: [7, 7.2], ylim: [1, 6]}, 50, 77.4),
    ["f = 7.100000 MHz", "Measured SWR = 2.13", "Model SWR = 1.11"],
);
if (Math.abs(Number(marker.attributes.cx) - 50) > 1e-10
    || Math.abs(Number(marker.attributes.cy) - 77.4) > 1e-10) {
    throw new Error("Marker does not identify the SWR measurement point");
}
if (Number(otherMarker.attributes.cx) !== 60 || Number(otherMarker.attributes.cy) !== 35) {
    throw new Error("Smith counterpart does not identify the same measurement");
}
check(otherTooltip.children.slice(1).map(child => child.textContent),
    ["f = 7.100000 MHz", "Measured Z (rotated) = 59.6 + j41.1 Ω",
     "Model Z (rotated) = 55.3 + j0.0 Ω"]);
move({...common, kind: "swr-point", xlim: [7, 7.2], ylim: [1, 6],
    center: [0, -0.5], theta: Math.PI / 2,
    points: [[7100000, 0.3, -0.2, 2.13]]}, 50, 77.4);
check(otherTooltip.children.slice(1).map(child => child.textContent),
    ["f = 7.100000 MHz", "Measured Z (rotated) = 82.1 − j37.7 Ω",
     "Model Z (rotated) = 49.8 − j5.0 Ω"]);
check(
    move({...common, kind: "swr-point", xlim: [7, 7.2], ylim: [1, 6],
          points: [[7100000, 1.1, 0, 6]]}, 50, 0),
    ["f = 7.100000 MHz", "Measured SWR = undefined", "Model SWR = 1.11"],
);
check(
    move({...common, kind: "smith", xlim: [-1, 1], ylim: [-1, 1]}, 52.5, 50),
    ["Model: 7.100000 MHz", "Z (rotated) = 55.3 + j0.0 Ω", ""],
);
if (Math.abs(Number(marker.attributes.cx) - 52.5) > 1e-10
    || Math.abs(Number(marker.attributes.cy) - 50) > 1e-10) {
    throw new Error("Marker does not identify the model point");
}
const expectedY = 100 - 20 * ((1.05 / 0.95) - 1);
if (Math.abs(Number(otherMarker.attributes.cx) - 160) > 1e-10
    || Math.abs(Number(otherMarker.attributes.cy) - expectedY) > 1e-10) {
    throw new Error("SWR counterpart does not identify the same model frequency");
}
check(otherTooltip.children.slice(1).map(child => child.textContent),
    ["Model: 7.100000 MHz", "SWR = 1.11", ""]);
check(
    move({...common, kind: "swr", xlim: [7, 7.2], ylim: [1, 6]}, 50, 98),
    ["Model: 7.100000 MHz", "SWR = 1.11", ""],
);
if (Math.abs(Number(marker.attributes.cx) - 50) > 1e-10
    || Math.abs(Number(marker.attributes.cy) - expectedY) > 1e-10) {
    throw new Error("Marker does not identify the SWR model point");
}
if (Math.abs(Number(otherMarker.attributes.cx) - 52.5) > 1e-10
    || Math.abs(Number(otherMarker.attributes.cy) - 50) > 1e-10) {
    throw new Error("Smith counterpart does not identify the same model frequency");
}
check(otherTooltip.children.slice(1).map(child => child.textContent),
    ["Model: 7.100000 MHz", "Z (rotated) = 55.3 + j0.0 Ω", ""]);
const nearest = move(
    {...common, kind: "swr", xlim: [7, 7.2], ylim: [1, 6]},
    50, 60, "M 10 90 L 90 10",
);
if (nearest[0] !== "Model: 7.090000 MHz"
    || Math.abs(Number(marker.attributes.cx) - 45) > 1e-10
    || Math.abs(Number(marker.attributes.cy) - 55) > 1e-10
    || otherTooltip.children[1].textContent !== nearest[0]) {
    throw new Error(`The nearest curve point was not selected: ${nearest}`);
}
const originalScreenCTM = svg.getScreenCTM;
svg.getScreenCTM = () => ({a: 2, b: 0, c: 0, d: 1, e: 0, f: 0,
    inverse() { return {a: 0.5, b: 0, c: 0, d: 1, e: 0, f: 0}; }});
const scaled = move(
    {...common, kind: "swr", xlim: [7, 7.2], ylim: [1, 6]},
    100, 60, "M 10 90 L 90 10",
);
svg.getScreenCTM = originalScreenCTM;
if (scaled[0] !== "Model: 7.096000 MHz"
    || Math.abs(Number(marker.attributes.cx) - 48) > 1e-10
    || Math.abs(Number(marker.attributes.cy) - 52) > 1e-10) {
    throw new Error(`Screen scaling was not considered: ${scaled}`);
}
const clipped = move(
    {...common, kind: "swr", xlim: [7, 7.2], ylim: [1, 6]},
    0, 40, "M -50 0 L 50 100",
);
if (clipped[0] !== "Model: 7.000000 MHz"
    || Math.abs(Number(marker.attributes.cx)) > 1e-10
    || Math.abs(Number(marker.attributes.cy) - 50) > 1e-10) {
    throw new Error(`The nearest visible curve point was not selected: ${clipped}`);
}
const actualModel = JSON.parse(ARGV[2]);
const actualPath = ARGV[3];
const vertices = Array.from(actualPath.matchAll(/([ML])\s*([-+\d.eE]+)\s+([-+\d.eE]+)/g));
const visible = vertices.map(vertex => [Number(vertex[2]), Number(vertex[3])])
    .find(([x, y]) => x > actualModel.axes[0] && x < actualModel.axes[2]
        && y < actualModel.axes[1] && y > actualModel.axes[3]);
if (!visible) throw new Error("No visible vertex in the generated SWR path");
move(actualModel, visible[0], visible[1], actualPath);
if (Math.abs(Number(marker.attributes.cx) - visible[0]) > 1e-5
    || Math.abs(Number(marker.attributes.cy) - visible[1]) > 1e-5) {
    throw new Error("Generated SVG path did not select the nearest point");
}
const angle = Math.PI + 2;
const real = 0.5 + 0.45 * Math.cos(angle);
const imag = 0.45 * Math.sin(angle);
move({...common, kind: "smith", xlim: [-1, 1], ylim: [-1, 1]}, 50 * (real + 1), 50 * (1 - imag));
if (otherMarker.attributes.visibility !== "hidden" || otherTooltip.attributes.visibility !== "hidden") {
    throw new Error("Extrapolated frequency must not show an SWR counterpart");
}
if (otherTooltip.children.slice(1).some(text => (text.attributes.visibility
    || otherTooltip.attributes.visibility) !== "hidden")) {
    throw new Error("Text remains visible in hidden secondary tooltip");
}
const visibleAngle = Math.PI + 1.5;
const highReal = 0.5 + 0.65 * Math.cos(visibleAngle);
const highImag = 0.65 * Math.sin(visibleAngle);
move({...common, kind: "smith", radius: 0.65, xlim: [-1, 1], ylim: [-1, 1]},
    50 * (highReal + 1), 50 * (1 - highImag));
if (otherMarker.attributes.visibility !== "hidden" || otherTooltip.attributes.visibility !== "hidden") {
    throw new Error("Out-of-range SWR must not show a counterpart");
}
const tooltip = svg.querySelector('[data-model-tooltip="primary"]');
if (tooltip.children[3].attributes.visibility !== "hidden") {
    throw new Error("Third line still visible on the model curve");
}
const leave = new Function("event", ARGV[1]);
leave.call({ownerSVGElement: svg});
if (tooltip.attributes.visibility !== "hidden" || marker.attributes.visibility !== "hidden"
    || otherMarker.attributes.visibility !== "hidden" || otherTooltip.attributes.visibility !== "hidden") {
    throw new Error("Tooltip or marker not hidden on leaving the curve");
}
for (const box of [tooltip, otherTooltip]) {
    if (box.children.slice(1).some(text => (text.attributes.visibility
        || box.attributes.visibility) !== "hidden")) {
        throw new Error("Text remains visible after leaving the curve");
    }
}
move({...common, kind: "smith", xlim: [-1, 1], ylim: [-1, 1]}, 52.5, 50);
move({...common, kind: "smith-point", xlim: [-1, 1], ylim: [-1, 1]}, 60, 35);
if (tooltip.children[3].attributes.visibility === "hidden") {
    throw new Error("Third line did not reappear for a measurement point");
}
handler.call(svg, {target: {closest: () => null}});
if (tooltip.attributes.visibility !== "hidden" || marker.attributes.visibility !== "hidden"
    || otherMarker.attributes.visibility !== "hidden" || otherTooltip.attributes.visibility !== "hidden") {
    throw new Error("Tooltip or marker not hidden");
}
"""
    completed = subprocess.run(
        [
            "gjs", "-c", script, str(source), leave_script,
            swr_group.attrib["data-resonance-model"], swr_path.attrib["d"],
        ],
        capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
