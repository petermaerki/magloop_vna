import json
import math
import shutil
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree

import pytest
from PIL import Image
from resources.calibration_sweep import CalibrationMeasurement
from resources.smith_chart import smith_chart_data, smith_chart_svg
from resources.test_recordings import scan_recording

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def page():
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome or Chromium is required for SVG chart tests")
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True, executable_path=chrome)
        page = browser.new_page(viewport={"width": 1200, "height": 1000})
        page.set_content('<div id="smith_chart_plot" style="width:900px"></div>')
        page.add_script_tag(path=str(ROOT / "resources/swr_chart.js"))
        page.add_script_tag(path=str(ROOT / "resources/live_svg_chart.js"))
        yield page
        browser.close()


@pytest.fixture
def results():
    names = (
        "20260820_1739_baby_swr_1p6_330grad_7MHz.s1p",
        "20260820_1754_baby_swr_1p5_330grad_21MHz.s1p",
    )
    return [scan_recording(ROOT / "test_data_raw" / name)[-1] for name in names]


def render(page, data):
    page.evaluate(
        "data => window.updateLiveSvgChart(document.getElementById('smith_chart_plot'), data)",
        data,
    )


def test_disabled_download_buttons_have_matching_grey_style(page):
    page.set_content((ROOT / "resources/page_vna.html").read_text(encoding="utf-8"))
    page.add_style_tag(path=str(ROOT / "resources/styles.css"))
    for button_id in ("download_vna_info", "fine_scan_open", "zoom_scan_open"):
        button = page.locator(f"#{button_id}")
        assert button.is_visible()
        assert button.is_disabled()
        assert button.evaluate(
            """el => {
                const style = getComputedStyle(el);
                return [style.color, style.backgroundColor, style.borderColor, style.cursor];
            }"""
        ) == ["rgb(100, 116, 139)", "rgb(226, 232, 240)", "rgb(203, 213, 225)", "not-allowed"]


@pytest.mark.parametrize(
    ("control", "label"),
    [("#prototype_vna_show", "#prototype_vna_show_label span"),
     ("#fine_scan_open", "#s1p_download_label")],
)
def test_disabled_control_labels_are_grey(page, control, label):
    page.set_content((ROOT / "resources/page_vna.html").read_text(encoding="utf-8"))
    page.add_style_tag(path=str(ROOT / "resources/styles.css"))
    text = page.locator(label)
    assert text.evaluate("el => getComputedStyle(el).color") == "rgb(148, 163, 184)"
    page.locator(control).evaluate("el => el.disabled = false")
    assert text.evaluate("el => getComputedStyle(el).color") != "rgb(148, 163, 184)"


def test_status_output_is_inside_info(page):
    page.set_content((ROOT / "resources/page_vna.html").read_text(encoding="utf-8"))
    info = page.locator("details").filter(has=page.get_by_text("Info", exact=True))
    for element_id in (
        "serial_output", "sweep_error", "calibration_status",
        "calibration_storage_status", "resonance_status",
    ):
        output = info.locator(f"#{element_id}")
        assert output.count() == 1
        assert not output.is_visible()
        output.evaluate("(el, text) => el.textContent = text", element_id)
    info.locator("summary").click()
    for element_id in (
        "serial_output", "sweep_error", "calibration_status",
        "calibration_storage_status", "resonance_status",
    ):
        assert info.locator(f"#{element_id}").is_visible()
        assert info.locator(f"#{element_id}").inner_text() == element_id


def test_info_lines_have_uniform_typography_and_spacing(page):
    page.set_content((ROOT / "resources/page_vna.html").read_text(encoding="utf-8"))
    page.add_style_tag(content="""
        .text-sm { font-size: 0.875rem; }
        .leading-normal { line-height: 1.5; }
        .mt-2 { margin-top: 0.5rem; }
        .flex { display: flex; }
        .gap-4 { gap: 1rem; }
    """)
    info = page.locator("details").filter(has=page.get_by_text("Info", exact=True))
    info.locator("summary").click()
    ids = (
        "application_build", "scan_info", "serial_output", "calibration_status",
        "calibration_storage_status", "resonance_status",
    )
    for element_id in ids:
        info.locator(f"#{element_id}").evaluate("(el, text) => el.textContent = text", element_id)
    lines = [
        info.locator(f"#{element_id}").evaluate("""el => {
            const style = getComputedStyle(el);
            const rect = (el.id === 'serial_output' ? el.parentElement : el).getBoundingClientRect();
            return {fontSize: style.fontSize, lineHeight: style.lineHeight, top: rect.top};
        }""")
        for element_id in ids
    ]
    assert len({line["fontSize"] for line in lines}) == 1
    assert len({line["lineHeight"] for line in lines}) == 1
    line_height = float(lines[0]["lineHeight"].removesuffix("px"))
    for previous, current in zip(lines, lines[1:], strict=False):
        assert current["top"] - previous["top"] == pytest.approx(line_height)


def test_disclosure_spacing_is_consistent(page):
    page.set_content((ROOT / "resources/page_vna.html").read_text(encoding="utf-8"))
    page.add_style_tag(content=".mt-2 { margin-top: 0.5rem; } .mb-2 { margin-bottom: 0.5rem; }")
    options, about, info = [
        page.locator("details").filter(has=page.get_by_text(name, exact=True))
        for name in ("Options", "About", "Info")
    ]
    assert page.locator("details > summary").all_inner_texts() == ["Options", "About", "Info"]
    assert all(not section.evaluate("el => el.open") for section in (options, about, info))
    for expand in (False, True):
        if expand:
            options.locator("summary").click()
        options_box, about_box, info_box = (
            section.bounding_box() for section in (options, about, info)
        )
        assert info_box and options_box and about_box
        assert about_box["y"] - (options_box["y"] + options_box["height"]) == (
            info_box["y"] - (about_box["y"] + about_box["height"])
        ) == 8


@pytest.mark.parametrize("background", ["#fed7aa", "#bbf7d0"])
@pytest.mark.parametrize("container_id", ["smith_chart_plot", "fine_scan_chart"])
def test_smith_plot_has_white_background(page, background, container_id):
    page.evaluate(
        """({background, containerId, data}) => {
            const container = document.getElementById(containerId) || document.createElement('div');
            container.id = containerId;
            container.style.cssText = `width: 900px; background: ${background}`;
            document.body.prepend(container);
            window.updateLiveSvgChart(container, data);
        }""",
        {"background": background, "containerId": container_id, "data": smith_chart_data()},
    )
    coordinates = page.locator(f'#{container_id} svg[aria-label="Smith chart"]').evaluate(
        """svg => {
            const point = new DOMPoint(160, 90).matrixTransform(svg.getScreenCTM());
            return [Math.round(point.x), Math.round(point.y)];
        }"""
    )
    image = Image.open(BytesIO(page.screenshot())).convert("RGB")
    assert image.getpixel(tuple(coordinates)) == (255, 255, 255)


def test_download_progress_header_and_completion_backdrop(page):
    page.set_content((ROOT / "resources/page_vna.html").read_text(encoding="utf-8"))
    page.add_style_tag(path=str(ROOT / "resources/styles.css"))
    page.evaluate(
        """data => {
            const dialog = document.getElementById('fine_scan_dialog');
            dialog.classList.add('fine-scan-measuring', 'fine-scan-progress');
            dialog.style.setProperty('--fine-scan-progress', '50%');
            dialog.showModal();
            window.updateLiveSvgChart(document.getElementById('fine_scan_chart'), data);
        }""",
        smith_chart_data(),
    )
    header = page.locator("#fine_scan_header").bounding_box()
    chart = page.locator("#fine_scan_chart").bounding_box()
    dialog = page.locator("#fine_scan_dialog").bounding_box()
    assert header is not None and chart is not None and dialog is not None
    assert header["y"] + header["height"] <= chart["y"]
    assert page.locator("#fine_scan_progress").count() == 0

    def pixel(image, x, y):
        return image.getpixel((round(x), round(y)))

    left = header["x"] + header["width"] * 0.25
    right = header["x"] + header["width"] * 0.75
    middle = header["y"] + header["height"] / 2
    image = Image.open(BytesIO(page.screenshot())).convert("RGB")
    assert pixel(image, left, middle) == (187, 247, 208)
    assert pixel(image, right, middle) == (255, 255, 255)
    assert pixel(image, chart["x"] + 2, chart["y"] + 2) == (255, 255, 255)
    assert pixel(image, dialog["x"] + 5, dialog["y"] + 5) == (255, 255, 255)
    assert pixel(image, 2, 2) != (187, 247, 208)

    page.evaluate("document.getElementById('fine_scan_dialog').classList.remove('fine-scan-progress')")
    image = Image.open(BytesIO(page.screenshot())).convert("RGB")
    assert pixel(image, left, middle) == (255, 255, 255)
    assert pixel(image, 2, 2) != (187, 247, 208)

    page.evaluate(
        """() => {
            const dialog = document.getElementById('fine_scan_dialog');
            dialog.classList.remove('fine-scan-progress');
            dialog.classList.add('fine-scan-complete');
        }"""
    )
    image = Image.open(BytesIO(page.screenshot())).convert("RGB")
    assert pixel(image, left, middle) == (187, 247, 208)
    assert pixel(image, right, middle) == (187, 247, 208)
    assert pixel(image, chart["x"] + 2, chart["y"] + 2) == (255, 255, 255)
    assert pixel(image, dialog["x"] + 5, dialog["y"] + 5) == (187, 247, 208)
    assert pixel(image, 2, 2) == (187, 247, 208)

    page.evaluate("document.getElementById('fine_scan_dialog').close()")
    image = Image.open(BytesIO(page.screenshot())).convert("RGB")
    assert pixel(image, 2, 2) != (187, 247, 208)


def test_zoom_download_header_is_compact_and_filename_stays_on_same_line(page):
    page.set_content((ROOT / "resources/page_vna.html").read_text(encoding="utf-8"))
    page.add_style_tag(content="""
        body { line-height: 1.5; }
        p, h2 { margin: 0; }
        .mt-1 { margin-top: 0.25rem; }
        .mt-2 { margin-top: 0.5rem; }
        .text-sm { font-size: 0.875rem; }
        .flex { display: flex; }
        .flex-wrap { flex-wrap: wrap; }
        .items-center { align-items: center; }
    """)
    page.add_style_tag(path=str(ROOT / "resources/styles.css"))
    page.evaluate("""() => {
        const dialog = document.getElementById('fine_scan_dialog');
        document.getElementById('fine_scan_filename_prefix').textContent =
            '20261225_1019_zoom_14p0MHz_';
        document.getElementById('fine_scan_status').textContent = 'Scanning segment 1 of 200';
        dialog.classList.add('fine-scan-measuring');
        dialog.showModal();
    }""")
    header = page.locator("#fine_scan_header")
    fine_height = header.bounding_box()["height"]
    fine_spacing = page.locator("#fine_scan_duration").evaluate(
        "el => parseFloat(getComputedStyle(el).lineHeight)"
    )
    page.locator("#fine_scan_dialog").evaluate("el => el.classList.add('fine-scan-zoom')")
    assert header.bounding_box()["height"] < fine_height - 10
    zoom_spacing = page.locator("#fine_scan_duration").evaluate(
        "el => parseFloat(getComputedStyle(el).lineHeight)"
    )
    assert zoom_spacing < fine_spacing

    for width in (1200, 360):
        page.set_viewport_size({"width": width, "height": 1000})
        positions = page.locator("#fine_scan_filename_label").evaluate("""label => {
            const range = document.createRange();
            range.selectNodeContents(label.firstChild);
            return {
                textY: range.getBoundingClientRect().y,
                prefixY: document.getElementById('fine_scan_filename_prefix').getBoundingClientRect().y,
                clientWidth: document.getElementById('fine_scan_dialog').clientWidth,
                scrollWidth: document.getElementById('fine_scan_dialog').scrollWidth
            };
        }""")
        assert abs(positions["textY"] - positions["prefixY"]) < 2
        assert positions["scrollWidth"] <= positions["clientWidth"]
        page.locator("#fine_scan_filename").fill("antenna")
        assert page.locator("#fine_scan_filename").input_value() == "antenna"


def test_payload_matches_existing_resonance_metadata(results):
    result = results[0]
    root = ElementTree.fromstring(smith_chart_svg(resonance=result))
    group = root.find(".//*[@id='resonance-hover-swr-points']")
    assert group is not None
    expected = json.loads(group.attrib["data-resonance-model"])
    data = json.loads(smith_chart_data(resonance=result))
    assert data["points"] == expected["points"]
    for key in ("center", "radius", "theta", "fres", "bloaded"):
        assert data["model"][key] == expected[key]
    assert data["model"]["coupling"] == pytest.approx(
        data["model"]["radius"] / abs(data["model"]["center"][0])
    )


def test_svg_is_reused_and_tooltips_stay_linked(page, results):
    first = smith_chart_data(resonance=results[0])
    second = smith_chart_data(resonance=results[1])
    render(page, first)
    page.evaluate(
        """() => {
            window.originalRoot = document.querySelector('#smith_chart_plot > div');
            window.originalSmith = document.querySelector('svg[aria-label="Smith chart"]');
            window.originalSWR = document.querySelector('svg[aria-label="SWR chart"]');
        }"""
    )
    page.locator('[data-smith-hit="point"]').nth(3).hover()
    swr = page.locator('svg[aria-label="SWR chart"] g[visibility="visible"] text')
    expected_frequency = results[0].grid[3] / 1e6
    assert swr.all_text_contents()[0] == f"f = {expected_frequency:.6f} MHz"
    assert swr.all_text_contents()[1].startswith("Measured SWR = ")

    render(page, second)
    assert page.evaluate(
        """() => document.querySelector('#smith_chart_plot > div') === window.originalRoot
            && document.querySelector('svg[aria-label="Smith chart"]') === window.originalSmith
            && document.querySelector('svg[aria-label="SWR chart"]') === window.originalSWR"""
    )
    assert swr.count() == 0
    page.locator('[data-hit="point"]').nth(3).hover()
    smith = page.locator('svg[aria-label="Smith chart"] g[visibility="visible"] text')
    assert smith.all_text_contents()[0] == f"f = {results[1].grid[3] / 1e6:.6f} MHz"
    assert smith.all_text_contents()[1].startswith("Measured Z (rotated) = ")


def test_park_calibration_and_empty_states_clear_resonance(page, results):
    render(page, smith_chart_data(resonance=results[0]))
    calibration = CalibrationMeasurement((100_000, 100_000_000), (-.5 + .1j, .5 - .1j))
    data = smith_chart_data(
        live=(0j, .1j), frequencies_hz=(100_000, 110_000),
        calibrations={"short": calibration}, park_scan=True,
    )
    render(page, data)
    assert page.locator("#park-swr-area").get_attribute("visibility") == "visible"
    assert page.locator("#park_scan_help").get_attribute("href") == "./description.html#park_scan"
    assert page.locator('[data-smith-hit="point"]').count() == 0
    assert page.locator('[data-hit="point"]').count() == 0
    assert page.locator("#resonance-coupling-help-anchor").bounding_box() is None
    labels = page.locator('svg[aria-label="SWR chart"] text').all_text_contents()
    assert "0.1" in labels and "100.0" in labels

    render(page, smith_chart_data())
    assert page.locator("#park-swr-area").get_attribute("visibility") == "hidden"
    assert not page.locator("#park_scan_help").is_visible()
    assert page.locator("#resonance-coupling-help-anchor").bounding_box() is None


def test_infinity_label_has_same_background_as_resistance_labels(page):
    render(page, smith_chart_data())
    styles = page.evaluate(
        """() => {
            const labels = [...document.querySelectorAll('svg[aria-label="Smith chart"] text')];
            return ['0.5', '∞'].map(value => {
                const style = getComputedStyle(labels.find(node => node.textContent === value));
                return [style.paintOrder, style.stroke, style.strokeWidth];
            });
        }"""
    )
    assert styles[0] == styles[1]
    assert styles[1][1] == "rgb(255, 255, 255)"


def test_bars_show_current_resonance_values(page, results):
    target = 7_100_000
    serialized = smith_chart_data(resonance=results[0], target_frequency_hz=target)
    model = json.loads(serialized)["model"]
    render(page, serialized)
    texts = page.locator("#smith_chart_plot svg").nth(2).locator("text").all_text_contents()
    difference = (model["fres"] - target) / 1e6
    assert f'Kc = {model["coupling"]:.2f}' in texts
    assert f'Δf = {"−" if difference < 0 else "+"}{abs(difference):.6f} MHz' in texts
    assert f"{target / 1e6:.6f}" in texts
    with pytest.raises(ValueError, match="Target resonance"):
        smith_chart_data(resonance=results[0], target_frequency_hz=math.nan)


def test_calibration_paths_are_reused_and_invalidated(page, results):
    calibration = CalibrationMeasurement(
        (100_000, 50_000_000, 100_000_000), (-.5 + .1j, .2j, .5 - .1j)
    )
    data = smith_chart_data(calibrations={"short": calibration}, resonance=results[0])
    render(page, data)
    page.evaluate(
        """() => {
            window.smithCalibration = document.querySelector('[data-layer="smith-calibrations"] path');
            window.swrCalibration = document.querySelector('[data-layer="swr-calibrations"] path');
        }"""
    )
    render(page, data)
    assert page.evaluate(
        """() => document.querySelector('[data-layer="smith-calibrations"] path') === window.smithCalibration
            && document.querySelector('[data-layer="swr-calibrations"] path') === window.swrCalibration"""
    )
    wider = smith_chart_data(
        calibrations={"short": calibration}, resonance=results[0],
        frequency_range_hz=(50_000, 120_000_000),
    )
    render(page, wider)
    assert page.evaluate(
        """() => document.querySelector('[data-layer="smith-calibrations"] path') === window.smithCalibration
            && document.querySelector('[data-layer="swr-calibrations"] path') !== window.swrCalibration"""
    )
    page.evaluate(
        "window.swrCalibration = document.querySelector('[data-layer=\"swr-calibrations\"] path')"
    )
    changed = CalibrationMeasurement(
        (100_000, 50_000_000, 100_000_000), (-.5 + .1j, .3j, .5 - .1j)
    )
    render(page, smith_chart_data(calibrations={"short": changed}, resonance=results[0]))
    assert page.evaluate(
        """() => document.querySelector('[data-layer="smith-calibrations"] path') !== window.smithCalibration
            && document.querySelector('[data-layer="swr-calibrations"] path') !== window.swrCalibration"""
    )
    render(page, smith_chart_data(resonance=results[0]))
    assert page.locator('[data-layer="smith-calibrations"] path').count() == 0
    assert page.locator('[data-layer="swr-calibrations"] path').count() == 0


def test_fine_scan_chart_does_not_duplicate_main_help_ids(page, results):
    data = smith_chart_data(resonance=results[0])
    render(page, data)
    page.evaluate(
        """data => {
            const fine = document.createElement('div');
            fine.id = 'fine_scan_chart';
            document.body.prepend(fine);
            window.updateLiveSvgChart(fine, data);
        }""",
        data,
    )
    for anchor in (
        "resonance-coupling-help-anchor", "resonance-tuning-help-anchor",
        "resonance-loaded-bandwidth", "resonance-bandwidth", "park_scan_help",
    ):
        assert page.locator(f"[id='{anchor}']").count() == 1
        assert page.locator(f"#smith_chart_plot [id='{anchor}']").count() == 1
    assert page.evaluate(
        """() => {
            const ids = [...document.querySelectorAll('clipPath')].map(node => node.id);
            return ids.length === 4 && new Set(ids).size === 4;
        }"""
    )


@pytest.mark.parametrize("width", [600, 1000])
def test_chart_spacing_and_size_match_previous_display(page, results, width):
    result = results[0]
    page.evaluate(
        """([svg, width]) => {
            const reference = document.createElement('div');
            reference.id = 'reference';
            reference.style.width = `${width}px`;
            reference.innerHTML = svg;
            reference.querySelector('svg').style.width = '100%';
            reference.querySelector('svg').style.height = 'auto';
            document.body.appendChild(reference);
            document.getElementById('smith_chart_plot').style.width = `${width}px`;
        }""",
        [smith_chart_svg(resonance=result), width],
    )
    render(page, smith_chart_data(resonance=result))
    measured = page.evaluate(
        """() => {
            function measure(smith, swr, bar) {
                const a = smith.getBoundingClientRect();
                const b = swr.getBoundingClientRect();
                const c = bar.getBoundingClientRect();
                return {
                    smithWidth: a.width, swrWidth: b.width,
                    horizontalGap: b.left - a.right,
                    verticalGap: c.top - Math.max(a.bottom, b.bottom),
                };
            }
            const old = document.getElementById('reference');
            const current = document.getElementById('smith_chart_plot');
            return [
                measure(old.querySelector('#axes_1 #line2d_1 path'),
                    old.querySelector('#axes_2 > g:first-child path'),
                    old.querySelector('#resonance-coupling-help-anchor path')),
                measure(current.querySelector('svg[aria-label="Smith chart"] g[stroke="black"] path'),
                    current.querySelector('svg[aria-label="SWR chart"] g[stroke="black"] path:last-child'),
                    current.querySelector('#resonance-coupling-help-anchor')),
            ];
        }"""
    )
    previous, current = measured
    for key in ("smithWidth", "swrWidth", "horizontalGap", "verticalGap"):
        assert current[key] == pytest.approx(previous[key], abs=width * .025)


def test_overlapping_svg_viewports_do_not_block_smith_points(page, results):
    data = json.loads(smith_chart_data(resonance=results[0]))
    data["points"][0][1:] = [.97, 0, 6]
    render(page, json.dumps(data))
    page.locator('[data-smith-hit="point"]').first.hover()
    assert page.locator('svg[aria-label="Smith chart"] g[visibility="visible"] text').count() == 3
    assert page.evaluate(
        """() => {
            const svg = document.querySelector('svg[aria-label="Smith chart"]');
            const a = svg.getBoundingClientRect();
            const b = svg.querySelector('g[visibility="visible"] rect').getBoundingClientRect();
            return b.left >= a.left && b.right <= a.right && b.top >= a.top && b.bottom <= a.bottom;
        }"""
    )


@pytest.mark.parametrize("width", [600, 1000])
def test_chart_labels_remain_inside_viewports(page, results, width):
    page.locator("#smith_chart_plot").evaluate("(node, width) => node.style.width = `${width}px`", width)
    for data in (
        smith_chart_data(resonance=results[0]),
        smith_chart_data(live=(0j, .1j), frequencies_hz=(100_000, 110_000), park_scan=True),
        smith_chart_data(),
    ):
        render(page, data)
        outside = page.evaluate(
            """() => [...document.querySelectorAll('#smith_chart_plot svg')].flatMap(svg => {
                const bounds = svg.getBoundingClientRect();
                return [...svg.querySelectorAll('text')]
                    .filter(node => getComputedStyle(node).visibility === 'visible' && node.textContent)
                    .filter(node => {
                        const rect = node.getBoundingClientRect();
                        return rect.left < bounds.left - 1 || rect.right > bounds.right + 1
                            || rect.top < bounds.top - 1 || rect.bottom > bounds.bottom + 1;
                    }).map(node => node.textContent);
            })"""
        )
        assert outside == []
        smith = page.locator('svg[aria-label="Smith chart"]')
        assert "phase-rotated display" not in smith.locator("text").all_text_contents()
        top_gap = smith.evaluate(
            """svg => {
                const bounds = svg.getBoundingClientRect();
                const label = [...svg.querySelectorAll('text')]
                    .find(node => node.textContent === '+j1').getBoundingClientRect();
                return (label.top - bounds.top) / bounds.width;
            }"""
        )
        assert 0 <= top_gap < 0.035
