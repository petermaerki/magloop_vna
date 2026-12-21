import json
import math
import re
import shutil
from pathlib import Path
from xml.etree import ElementTree

import pytest
from resources.smith_chart import smith_chart_svg
from resources.test_recordings import scan_recording

from magloop_vna.vna_scan_peter import _intrinsic_bandwidth

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def page():
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome or Chromium is required for SWR chart tests")
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True, executable_path=chrome)
        page = browser.new_page(viewport={"width": 1000, "height": 800})
        page.set_content('<div id="chart" style="width:750px"></div>')
        page.add_script_tag(path=str(ROOT / "resources/swr_chart.js"))
        page.evaluate("window.chart = createSWRChart(document.getElementById('chart'))")
        yield page
        browser.close()


def recorded_data(filename):
    results = scan_recording(ROOT / "test_data_raw" / filename)
    root = ElementTree.fromstring(smith_chart_svg(resonance=results[-1]))
    group = root.find(".//*[@id='resonance-hover-swr-points']")
    assert group is not None
    metadata = json.loads(group.attrib["data-resonance-model"])
    model = {
        key: metadata[key] for key in ("center", "radius", "theta", "fres", "bloaded")
    }
    model["bint"] = _intrinsic_bandwidth(
        complex(*model["center"]), model["radius"], model["bloaded"]
    )
    return {"points": metadata["points"], "model": model}


@pytest.fixture
def recordings():
    return [
        recorded_data("20260820_1739_baby_swr_1p6_330grad_7MHz.s1p"),
        recorded_data("20260820_1754_baby_swr_1p5_330grad_21MHz.s1p"),
    ]


def test_recorded_model_updates_existing_svg_and_tooltip(page, recordings):
    first, second = recordings
    page.evaluate(
        """data => {
            chart.update(data);
            window.originalSvg = chart.svg;
            window.originalGrid = chart.svg.querySelector('g[stroke="black"]');
            window.originalCurve = chart.svg.querySelector('[data-hit="model"]');
        }""",
        first,
    )
    first_path = page.locator('[data-hit="model"]').get_attribute("d")
    assert first_path
    point = page.locator('[data-hit="point"]').nth(3)
    point.hover(force=True)
    visible = page.locator('svg g[visibility="visible"] text').all_text_contents()
    assert visible[0] == f'f = {first["points"][3][0] / 1e6:.6f} MHz'
    assert visible[1].startswith("Measured SWR = ")
    assert visible[2].startswith("Model SWR = ")

    page.evaluate("data => chart.update(data)", second)
    assert page.evaluate(
        """chart.svg === window.originalSvg
            && chart.svg.querySelector('g[stroke="black"]') === window.originalGrid
            && chart.svg.querySelector('[data-hit="model"]') === window.originalCurve"""
    )
    assert page.locator('[data-hit="model"]').get_attribute("d") != first_path
    assert page.locator('svg g[visibility="visible"]').count() == 0
    page.locator('[data-hit="point"]').nth(3).hover(force=True)
    visible = page.locator('svg g[visibility="visible"] text').all_text_contents()
    assert visible[0] == f'f = {second["points"][3][0] / 1e6:.6f} MHz'


def test_curve_and_frequency_limits_match_recorded_model(page, recordings):
    data = recordings[0]
    model = data["model"]
    data["calibrations"] = [{
        "points": [[100_000, 1.5], [100_000_000, None]],
    }]
    page.evaluate("data => chart.update(data)", data)
    labels = page.locator("#chart svg text").all_text_contents()
    assert "0.1" in labels
    assert "100.0" in labels
    curve = page.locator('[data-hit="model"]').get_attribute("d")
    vertices = re.findall(r"[ML] ([\d.-]+) ([\d.-]+)", curve)
    assert len(vertices) == 500
    index = 250
    frequency = data["points"][0][0] + (
        data["points"][-1][0] - data["points"][0][0]
    ) * index / 499
    angle = model["theta"] + 2 * math.atan(
        2 * (frequency - model["fres"]) / model["bloaded"]
    )
    real = model["center"][0] + model["radius"] * math.cos(angle)
    imag = model["center"][1] + model["radius"] * math.sin(angle)
    magnitude = math.hypot(real, imag)
    value = min(10, (1 + magnitude) / (1 - magnitude))
    expected_x = 80 + (frequency - 100_000) * 224 / (100_000_000 - 100_000)
    expected_y = 242 - (value - 1) * 224 / 5
    assert float(vertices[index][0]) == pytest.approx(expected_x, abs=1e-4)
    assert float(vertices[index][1]) == pytest.approx(expected_y, abs=1e-4)


def test_model_tooltip_uses_the_current_curve(page, recordings):
    results = []
    for data in recordings:
        page.evaluate("data => chart.update(data)", data)
        page.evaluate(
            """() => {
                const curve = chart.svg.querySelector('[data-hit="model"]');
                const commands = [...curve.getAttribute("d").matchAll(
                    /[ML] ([\\d.-]+) ([\\d.-]+)/g)];
                const point = chart.svg.createSVGPoint();
                point.x = Number(commands[250][1]);
                point.y = Number(commands[250][2]);
                const screen = point.matrixTransform(chart.svg.getScreenCTM());
                curve.dispatchEvent(new PointerEvent('pointermove', {
                    bubbles: true, clientX: screen.x, clientY: screen.y,
                }));
            }"""
        )
        lines = page.locator('svg g[visibility="visible"] text').all_text_contents()
        assert lines[0].startswith("Model: ")
        assert lines[1].startswith("SWR = ")
        results.append(lines[0])
    assert results[0] != results[1]


def test_fixed_and_bandwidth_labels_do_not_overlap(page, recordings):
    page.evaluate("data => chart.update(data)", recordings[0])
    assert page.evaluate(
        """() => {
            const texts = [...chart.svg.querySelectorAll('text')];
            const swr = texts.find(node => node.textContent === 'SWR').getBBox();
            const six = texts.find(node => node.textContent === '6').getBBox();
            const overlap = (a, b) => a.x < b.x + b.width && b.x < a.x + a.width
                && a.y < b.y + b.height && b.y < a.y + a.height;
            const bands = texts.filter(node => node.getAttribute('fill') === '#00aa00'
                || node.getAttribute('fill') === '#4477cc');
            return !overlap(swr, six) && bands.length === 2
                && bands.every(node => !overlap(
                    node.children[0].getBBox(), node.children[1].getBBox()));
        }"""
    )


def test_unmodelled_measurements_and_invalid_input(page, recordings):
    data = {"points": recordings[0]["points"]}
    page.evaluate("data => chart.update(data)", data)
    assert page.locator('[data-hit="model"]').get_attribute("d") == ""
    assert page.locator('[data-hit="point"]').count() == 0
    assert page.locator("#chart svg path[stroke='#e63946']").get_attribute("d")
    with pytest.raises(Exception, match="Invalid measurement points"):
        page.evaluate("data => chart.update(data)", {"points": [[2, 0, 0, 1], [1, 0, 0, 1]]})


def test_unmodelled_swr_above_scale_is_clipped_not_clamped(page):
    page.evaluate(
        "data => chart.update(data)",
        {"points": [[1_000_000, 0, 0, 1], [2_000_000, .9, 0, 19]]},
    )
    curve = page.locator("#chart svg path[stroke='#e63946']").get_attribute("d")
    vertices = re.findall(r"[ML] ([\d.-]+) ([\d.-]+)", curve)
    assert float(vertices[1][1]) < 18
