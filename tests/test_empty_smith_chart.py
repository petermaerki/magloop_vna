import json
import math
import re
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import pytest
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import to_rgba
from matplotlib.figure import Figure
from matplotlib.transforms import Bbox
from resources import smith_chart
from resources.calibration_sweep import CalibrationMeasurement
from resources.smith_chart import _draw_smith_chart, _swr_values, smith_chart_svg

from magloop_vna.utils import SweepConfig
from magloop_vna.vna_scan_peter import ScanResult, ScanState


def measurement(
    values: tuple[complex, ...], frequencies: tuple[int, ...] = (1, 2)
) -> CalibrationMeasurement:
    return CalibrationMeasurement(frequencies, values)


def test_empty_smith_chart_has_grid_without_measurement_trace() -> None:
    svg = smith_chart_svg()

    root = ElementTree.fromstring(svg)
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    _, _, width, height = map(float, root.attrib["viewBox"].split())
    assert width > height
    assert r"$Z_0=50\ \Omega$" in svg
    assert "SWR" in svg and "MHz" in svg
    assert "+j0.25" in svg and "-j0.25" in svg
    assert "S11 Smith chart" not in svg
    assert "#e63946" not in svg


@pytest.mark.parametrize("svg_has_target", [True, False])
def test_park_scan_shows_swr_limit_area_and_label(monkeypatch, svg_has_target) -> None:
    figure = Figure(figsize=(10.2, 4.6))
    savefig = figure.savefig

    def save_svg(buffer, **kwargs):
        savefig(buffer, **kwargs)
        if not svg_has_target:
            data = buffer.getvalue().replace(b' target="_blank"', b"")
            buffer.seek(0)
            buffer.truncate()
            buffer.write(data)

    monkeypatch.setattr(figure, "savefig", save_svg)
    monkeypatch.setattr(smith_chart, "Figure", lambda **kwargs: figure)
    svg = smith_chart_svg(live=(0j, 0.1j), frequencies_hz=(100_000, 110_000), park_scan=True)

    smith = figure.axes[0]
    area = next(patch for patch in smith.patches if patch.get_gid() == "park-swr-area")
    label = next(text for text in smith.texts if text.get_gid() == "park-swr-label")
    help_link = next(text for text in smith.texts if text.get_gid() == "park-swr-help")
    note = next(text for text in smith.texts if text.get_gid() == "park-swr-note")
    assert area.center == (0, 0)
    assert area.radius == pytest.approx((1.5 - 1) / (1.5 + 1))
    assert area.get_facecolor() == pytest.approx(to_rgba("#808080", alpha=0.35))
    assert label.get_text() == "park_scan"
    assert label.get_position()[1] < -area.radius
    resistance_label = next(text for text in smith.texts if text.get_text() == "0.5")
    assert label.get_fontsize() == resistance_label.get_fontsize()
    assert label.get_fontfamily() == resistance_label.get_fontfamily()
    assert note.get_text() == "avoid VNA interference\nwhile receiving"
    canvas = FigureCanvasAgg(figure)
    canvas.draw()
    assert note.get_window_extent().y1 < label.get_window_extent().y0
    assert help_link.get_text() == "?"
    assert help_link.get_window_extent().x0 > label.get_window_extent().x1
    root = ElementTree.fromstring(svg)
    links = [node for node in root.iter() if node.get("id") == "park_scan_help"]
    assert len(links) == 1
    assert links[0].get("{http://www.w3.org/1999/xlink}href") == "./description.html#park_scan"
    assert links[0].get("target") == "magloop_vna_description"
    description = (Path(__file__).parents[1] / "description.html").read_text()
    assert '<section id="park_scan">' in description
    assert 'id="park-swr-area"' in svg and 'id="park-swr-label"' in svg
    assert 'id="park-swr-note"' in svg
    assert 'id="live-s11"' in svg


def test_park_scan_area_is_absent_by_default() -> None:
    svg = smith_chart_svg()
    assert 'id="park-swr-area"' not in svg
    assert 'id="park-swr-label"' not in svg
    assert 'id="park-swr-note"' not in svg
    assert 'id="park_scan_help"' not in svg


def test_swr_chart_uses_live_frequencies_and_swr_values(monkeypatch) -> None:
    figure = Figure(figsize=(10.2, 4.6))
    monkeypatch.setattr(smith_chart, "Figure", lambda **kwargs: figure)
    svg = smith_chart_svg(
        live=(0j, 0.5 + 0j, 1 + 0j), frequencies_hz=(13_800_000, 14_000_000, 14_200_000)
    )
    swr = figure.axes[1]
    assert swr.get_ylim() == (1, 6)
    assert list(swr.get_yticks()) == [1, 2, 3, 4, 5, 6]
    assert list(swr.get_xticks()) == pytest.approx([13.8, 14.2])
    left, right = swr.get_xticklabels()
    assert [left.get_text(), right.get_text()] == ["13.8", "14.2"]
    assert left.get_horizontalalignment() == "left"
    assert right.get_horizontalalignment() == "right"
    assert len(swr.get_xgridlines()) == 2
    assert len(swr.get_ygridlines()) == 6
    assert list(swr.lines[0].get_ydata()[:2]) == pytest.approx([1, 3])
    assert math.isnan(swr.lines[0].get_ydata()[2])
    for axis, gid in ((figure.axes[0], "live-s11"), (swr, "live-swr")):
        line = next(line for line in axis.lines if line.get_gid() == gid)
        assert line.get_markerfacecolor() == "#000000"
        assert line.get_markeredgecolor() == "#000000"
    assert 'id="live-swr"' in svg
    assert "data-resonance-model" not in svg
    assert "onpointermove" not in svg
    assert all(tick.label1.get_fontsize() == 18 for tick in swr.yaxis.get_major_ticks())


@pytest.mark.parametrize(
    ("calibrations", "expected"),
    [
        ({}, (0.1, 100)),
        ({"short": measurement((0j, 0j), (50_000, 120_000_000))}, (0.05, 120)),
    ],
)
def test_swr_frequency_limits_include_full_calibration_scan(
    monkeypatch, calibrations, expected
) -> None:
    figure = Figure(figsize=(10.2, 4.6))
    monkeypatch.setattr(smith_chart, "Figure", lambda **kwargs: figure)
    smith_chart_svg(
        live=(0j, 0.5 + 0j),
        frequencies_hz=(1_000_000, 2_000_000),
        calibrations=calibrations,
        frequency_range_hz=(100_000, 100_000_000),
    )
    swr = figure.axes[1]
    assert swr.get_xlim() == pytest.approx(expected)
    line = next(line for line in swr.lines if line.get_gid() == "live-swr")
    assert list(line.get_xdata()) == pytest.approx([1, 2])


@pytest.mark.parametrize(
    ("center", "target", "frequency_title"),
    [
        (0.5 + 0j, 7_120_000, "Δf = −0.020000 MHz"),
        (0.3 + 0.4j, 14_100_000, "Δf = −7.000000 MHz"),
        (0.5 + 0j, 7_080_000, "Δf = +0.020000 MHz"),
        (-0.5 + 0j, 7_120_000, "Δf = −0.020000 MHz"),
    ],
)
def test_good_scan_displays_corrected_circle_and_swr_model(
    monkeypatch, center, target, frequency_title
) -> None:
    figure = Figure(figsize=(10.2, 5.6))
    monkeypatch.setattr(smith_chart, "Figure", lambda **kwargs: figure)
    grid = np.linspace(7_000_000, 7_200_000, 13)
    delta = 2 * np.arctan(2 * (grid - 7_100_000) / 200_000)
    theta_res = np.angle(-center)
    corrected = center + 0.45 * np.exp(1j * (theta_res + delta))
    tau = 3e-9
    result = ScanResult(
        state_before=ScanState.GOOD_SCAN,
        state_after=ScanState.GOOD_SCAN,
        cfg=SweepConfig(1, len(grid), [grid[0]], [grid[-1]], 1.0),
        grid=grid,
        gamma=corrected * np.exp(-1j * 4 * np.pi * grid * tau),
        f_res=7_100_000,
        tau_s=tau,
        bint_est=200_000,
        circle_ok=True,
    )
    svg = smith_chart_svg(
        live=(0j, 0j),
        frequencies_hz=(7_000_000, 7_200_000),
        resonance=result,
        target_frequency_hz=target,
        calibrations={"short": measurement((-0.5 + 0j, 0j), (100_000, 100_000_000))},
    )
    smith, swr, coupling_bar, tuning_bar = figure.axes
    intrinsic = 200_000 * abs(center) / (abs(center) + 0.45)
    circle = next(line for line in smith.lines if line.get_gid() == "resonance-circle")
    bandwidth_smith = next(
        line for line in smith.lines if line.get_gid() == "resonance-bandwidth-arc"
    )
    green_fill = next(patch for patch in smith.patches if patch.get_gid() == "resonance-loaded-fill")
    blue_fill = next(patch for patch in smith.patches if patch.get_gid() == "resonance-intrinsic-fill")
    rounded_smith = next(
        patch for patch in smith.patches if patch.get_gid() == "resonance-bandwidth-arc"
    )
    rounded_swr = next(
        patch for patch in swr.patches if patch.get_gid() == "resonance-bandwidth-swr"
    )
    model = next(line for line in swr.lines if line.get_gid() == "resonance-swr")
    bandwidth_swr = next(line for line in swr.lines if line.get_gid() == "resonance-bandwidth-swr")
    loaded_swr = next(
        line for line in swr.lines if line.get_gid() == "resonance-loaded-bandwidth-swr"
    )
    green_swr_fill = next(
        item for item in swr.collections if item.get_gid() == "resonance-loaded-swr-fill"
    )
    blue_swr_fill = next(
        item for item in swr.collections if item.get_gid() == "resonance-intrinsic-swr-fill"
    )
    bandwidth_label = next(text for text in swr.texts if text.get_gid() == "resonance-bandwidth")
    loaded_label = next(
        text for text in swr.texts if text.get_gid() == "resonance-loaded-bandwidth"
    )
    loaded_suffix = next(
        text for text in swr.texts if text.get_gid() == "resonance-loaded-suffix"
    )
    points = next(item for item in smith.collections if item.get_gid() == "live-s11")
    swr_points = next(item for item in swr.collections if item.get_gid() == "live-swr")
    rotation = -center.conjugate() / abs(center)
    displayed = corrected * rotation
    displayed_center = complex(-abs(center), 0)
    assert (max(circle.get_xdata()) + min(circle.get_xdata())) / 2 == pytest.approx(
        displayed_center.real, abs=1e-4
    )
    assert (max(circle.get_ydata()) + min(circle.get_ydata())) / 2 == pytest.approx(0, abs=1e-4)
    for axis, name, visible_points in (
        (smith, "smith", points), (swr, "swr", swr_points)
    ):
        hover_curve = next(line for line in axis.lines if line.get_gid() == f"resonance-hover-{name}")
        hit_points = next(
            item for item in axis.collections if item.get_gid() == f"resonance-hover-{name}-points"
        )
        assert hover_curve.get_linewidth() == 24
        assert hit_points.get_sizes() == pytest.approx([200])
        np.testing.assert_allclose(hit_points.get_offsets(), visible_points.get_offsets())
        assert hit_points.get_alpha() == 0
        assert hit_points.get_zorder() > hover_curve.get_zorder()
    np.testing.assert_allclose(
        points.get_offsets(), np.column_stack((displayed.real, displayed.imag)), atol=1e-14
    )
    np.testing.assert_allclose(swr_points.get_offsets()[:, 0], grid / 1e6)
    np.testing.assert_allclose(
        swr_points.get_offsets()[:, 1], np.clip((1 + abs(corrected)) / (1 - abs(corrected)), 1, 6)
    )
    assert circle.get_color() == model.get_color() == "#00aa00"
    assert bandwidth_smith.get_color() == "#4477cc"
    for axis, ids in (
        (smith, ("resonance-bandwidth-arc", "resonance-loaded-bandwidth-smith")),
        (swr, ("resonance-bandwidth-swr", "resonance-loaded-bandwidth-swr")),
    ):
        for gid in ids:
            assert not next(line for line in axis.lines if line.get_gid() == gid).get_visible()
    assert rounded_smith.get_capstyle() == rounded_swr.get_capstyle() == "round"
    assert rounded_smith.get_linewidth() == rounded_swr.get_linewidth() == model.get_linewidth()
    assert rounded_smith.get_clip_path() is not None
    assert rounded_swr.get_clip_box() is not None
    endpoints = np.asarray(bandwidth_smith.get_xdata()) + 1j * np.asarray(
        bandwidth_smith.get_ydata()
    )
    band_frequencies = 7_100_000 + np.array([-intrinsic / 2, intrinsic / 2])
    expected_angles = theta_res + 2 * np.arctan(2 * (band_frequencies - 7_100_000) / 200_000)
    np.testing.assert_allclose(
        endpoints, (center + 0.45 * np.exp(1j * expected_angles)) * rotation
    )
    assert bandwidth_swr.get_color() == "#4477cc"
    np.testing.assert_allclose(
        bandwidth_swr.get_xdata(),
        [7.1 - intrinsic / 2e6, 7.1 + intrinsic / 2e6],
    )
    endpoint_magnitude = np.abs(endpoints)
    np.testing.assert_allclose(
        bandwidth_swr.get_ydata(),
        (1 + endpoint_magnitude) / (1 - endpoint_magnitude),
    )
    assert circle.get_linewidth() == model.get_linewidth() == 2
    intrinsic_midpoint = np.mean(endpoints)
    gamma_res = center - 0.45 * center / abs(center)
    green_point = (displayed_center + intrinsic_midpoint) / 2
    blue_point = (intrinsic_midpoint + gamma_res * rotation) / 2
    for fill, color, inside, outside in (
        (green_fill, "#00aa00", green_point, blue_point),
        (blue_fill, "#4477cc", blue_point, green_point),
    ):
        assert fill.get_facecolor() == to_rgba(color, 0.15)
        assert fill.get_zorder() < circle.get_zorder()
        assert fill.get_path().contains_point((inside.real, inside.imag))
        assert not fill.get_path().contains_point((outside.real, outside.imag))
    intrinsic_level = float(np.mean(bandwidth_swr.get_ydata()))
    loaded_level = float(np.mean(loaded_swr.get_ydata()))
    resonance_level = (1 + abs(gamma_res)) / (1 - abs(gamma_res))
    for fill, color, inside, outside in (
        (green_swr_fill, "#00aa00", (intrinsic_level + loaded_level) / 2,
         (resonance_level + intrinsic_level) / 2),
        (blue_swr_fill, "#4477cc", (resonance_level + intrinsic_level) / 2,
         (intrinsic_level + loaded_level) / 2),
    ):
        np.testing.assert_allclose(fill.get_facecolor()[0], to_rgba(color, 0.15))
        assert fill.get_paths()[0].contains_point((7.1, inside))
        assert not fill.get_paths()[0].contains_point((7.1, outside))
    for axis, ids in (
        (smith, ("resonance-diameter", "resonance-loaded-smith", "resonance-intrinsic-smith")),
        (swr, ("resonance-frequency", "resonance-loaded-swr", "resonance-intrinsic-swr")),
    ):
        assert all(line.get_gid() not in ids for line in axis.lines)
    assert not any(patch.get_gid() == "resonance-arrowhead" for patch in smith.patches)
    assert all(
        line.get_linewidth() == 3 for line in smith.lines if line.get_color() == "#4477cc"
    )
    assert points.get_sizes() == pytest.approx([9])
    assert swr_points.get_sizes() == pytest.approx([9])
    np.testing.assert_allclose(points.get_facecolors(), [to_rgba("#000000")])
    np.testing.assert_allclose(swr_points.get_facecolors(), [to_rgba("#000000")])
    assert np.sqrt(points.get_sizes()[0]) == model.get_linewidth() + 1
    assert min(model.get_ydata()) == pytest.approx((1 + 0.05) / (1 - 0.05), abs=1e-4)
    assert swr.get_xlim() == pytest.approx((0.1, 100))
    coupling = 0.45 / abs(center)
    assert coupling_bar.get_xlim() == pytest.approx((0, 2))
    assert coupling_bar.patches[0].get_width() == pytest.approx(coupling - 1)
    assert coupling_bar.patches[0].get_facecolor() == to_rgba("#ff9900")
    assert coupling_bar.get_title() == f"Kc = {coupling:.2f}"
    assert tuning_bar.get_xlim() == pytest.approx((target - intrinsic, target + intrinsic))
    assert tuning_bar.patches[0].get_width() == pytest.approx(7_100_000 - target)
    assert tuning_bar.patches[0].get_facecolor() == to_rgba("#4477cc")
    assert tuning_bar.get_xticks() == pytest.approx(
        (target - intrinsic, target, target + intrinsic)
    )
    assert [label.get_text() for label in tuning_bar.get_xticklabels()] == [
        r"−$B_{\mathrm{int}}$",
        f"{target / 1e6:.6f}",
        r"+$B_{\mathrm{int}}$",
    ]
    assert bandwidth_label.get_text() == "$B_{\\mathrm{int}}$\n105.3 kHz"
    assert bandwidth_label.get_color() == "#4477cc"
    assert bandwidth_label.get_horizontalalignment() == "right"
    assert bandwidth_label.get_bbox_patch() is None
    assert loaded_label.get_text() == "$B_{\\mathrm{3dB}}$\n200 kHz"
    assert loaded_label.get_color() == "#00aa00"
    assert loaded_label.get_horizontalalignment() == "left"
    assert loaded_suffix.get_text() == "(loaded)"
    assert loaded_suffix.get_fontsize() < loaded_label.get_fontsize()
    assert loaded_suffix.get_color() == loaded_label.get_color()
    assert tuning_bar.get_title() == frequency_title
    for bar in (coupling_bar, tuning_bar):
        assert bar.title.get_fontsize() == 18
        assert all(label.get_fontsize() == 18 for label in bar.get_xticklabels())
    canvas = FigureCanvasAgg(figure)
    canvas.draw()
    rotation_label = next(text for text in smith.texts if text.get_text() == "phase-rotated display")
    assert all(
        not rotation_label.get_window_extent(canvas.get_renderer()).overlaps(
            text.get_window_extent(canvas.get_renderer())
        )
        for text in smith.texts if text is not rotation_label
    )
    bandwidth_bounds = bandwidth_label.get_window_extent(canvas.get_renderer())
    single_line = swr.text(0, 0, r"$B_{\mathrm{int}}$ = 200 kHz", fontsize=18)
    assert bandwidth_bounds.width < single_line.get_window_extent(canvas.get_renderer()).width
    single_line.remove()
    swr_bounds = swr.get_window_extent(canvas.get_renderer())
    assert swr_bounds.contains(bandwidth_bounds.x1, bandwidth_bounds.y1)
    expected_clip_x = swr.transData.transform(
        np.column_stack((bandwidth_swr.get_xdata(), [1, 1]))
    )[:, 0]
    np.testing.assert_allclose(rounded_swr.get_clip_box().get_points()[:, 0], expected_clip_x)
    loaded_bounds = loaded_label.get_window_extent(canvas.get_renderer())
    assert swr_bounds.contains(loaded_bounds.x0, loaded_bounds.y1)
    assert not bandwidth_bounds.overlaps(loaded_bounds)
    suffix_bounds = loaded_suffix.get_window_extent(canvas.get_renderer())
    assert swr_bounds.contains(suffix_bounds.x1, suffix_bounds.y1)
    assert not bandwidth_bounds.overlaps(suffix_bounds)
    original_position = swr.transAxes.transform((0.98, 0.02))
    actual_position = bandwidth_label.get_transform().transform(bandwidth_label.get_position())
    assert actual_position[0] == pytest.approx(original_position[0])
    assert original_position[1] - actual_position[1] == pytest.approx(18 / 3 * figure.dpi / 72)
    assert not coupling_bar.title.get_window_extent(canvas.get_renderer()).overlaps(
        tuning_bar.title.get_window_extent(canvas.get_renderer())
    )
    ticks = [label.get_window_extent(canvas.get_renderer()) for label in tuning_bar.get_xticklabels()]
    assert not ticks[0].overlaps(ticks[1])
    assert not ticks[1].overlaps(ticks[2])
    chart_bounds = Bbox.union([ax.get_tightbbox(canvas.get_renderer()) for ax in (smith, swr)])
    left = coupling_bar.get_window_extent(canvas.get_renderer())
    right = tuning_bar.get_window_extent(canvas.get_renderer())
    assert left.x0 == pytest.approx(chart_bounds.x0, abs=1)
    assert right.x1 == pytest.approx(chart_bounds.x1, abs=1)
    assert left.width == pytest.approx(right.width)
    assert left.y1 < chart_bounds.y0
    bar_bounds = Bbox.union(
        [ax.get_tightbbox(canvas.get_renderer()) for ax in (coupling_bar, tuning_bar)]
    )
    new_gap = chart_bounds.y0 - bar_bounds.y1
    for ax in (coupling_bar, tuning_bar):
        bounds = ax.get_position()
        ax.set_position((bounds.x0, 0.35 / figure.get_figheight(), bounds.width, bounds.height))
        ax.title.set_fontsize(12)
        ax.tick_params(axis="x", labelsize=10)
    old_bar_bounds = Bbox.union(
        [ax.get_tightbbox(canvas.get_renderer()) for ax in (coupling_bar, tuning_bar)]
    )
    old_gap = chart_bounds.y0 - old_bar_bounds.y1
    assert new_gap == pytest.approx(old_gap / 2, abs=1)
    assert 'id="calibration-short-swr"' in svg
    assert 'id="resonance-circle"' in svg
    assert 'id="resonance-bandwidth-arc"' in svg
    assert 'id="resonance-bandwidth-swr"' in svg
    assert "stroke-linecap: round" in svg
    assert 'id="resonance-loaded-bandwidth-smith"' not in svg
    assert 'id="resonance-loaded-bandwidth-swr"' not in svg
    assert 'id="resonance-loaded-fill"' in svg
    assert 'id="resonance-intrinsic-fill"' in svg
    assert 'id="resonance-loaded-swr-fill"' in svg
    assert 'id="resonance-intrinsic-swr-fill"' in svg
    assert 'id="resonance-diameter"' not in svg
    assert 'id="resonance-frequency"' not in svg
    assert 'id="resonance-loaded-bandwidth"' in svg
    assert 'id="resonance-loaded-suffix"' in svg
    assert 'id="resonance-arrowhead"' not in svg
    assert 'id="resonance-swr"' in svg
    assert 'id="resonance-coupling-bar"' in svg
    assert 'id="resonance-tuning-bar"' in svg
    assert frequency_title in svg
    assert coupling_bar.get_title() in svg
    assert r"−$B_{\mathrm{int}}$" in svg
    assert r"+$B_{\mathrm{int}}$" in svg
    assert 'id="resonance-bandwidth"' in svg


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (7_050_000, 7_150_000),
        (6_900_000, 7_300_000),
    ],
)
def test_swr_bandwidth_shows_both_endpoints(monkeypatch, start, end) -> None:
    figure = Figure(figsize=(10.2, 5.6))
    monkeypatch.setattr(smith_chart, "Figure", lambda **kwargs: figure)
    grid = np.linspace(start, end, 13)
    gamma = 0.5 + 0.45 * np.exp(
        1j * (np.pi + 2 * np.arctan(2 * (grid - 7_100_000) / 200_000))
    )
    result = ScanResult(
        ScanState.GOOD_SCAN, ScanState.GOOD_SCAN,
        SweepConfig(1, len(grid), [grid[0]], [grid[-1]], 1.0),
        grid, gamma, 7_100_000, 0.0, 200_000, True,
    )
    smith_chart_svg(resonance=result)
    swr = figure.axes[1]
    band = next(line for line in swr.lines if line.get_gid() == "resonance-bandwidth-swr")
    expected = [7.1 - (0.1 * 0.5 / 0.95), 7.1 + (0.1 * 0.5 / 0.95)]
    np.testing.assert_allclose(band.get_xdata(), expected)
    green_fill = next(item for item in swr.collections if item.get_gid() == "resonance-loaded-swr-fill")
    blue_fill = next(item for item in swr.collections if item.get_gid() == "resonance-intrinsic-swr-fill")
    green_x = green_fill.get_paths()[0].vertices[:, 0]
    blue_x = blue_fill.get_paths()[0].vertices[:, 0]
    np.testing.assert_allclose([green_x.min(), green_x.max()], [7.0, 7.2])
    np.testing.assert_allclose([blue_x.min(), blue_x.max()], expected)
    np.testing.assert_allclose(
        swr.get_xlim(), [min(start / 1e6, 7.0), max(end / 1e6, 7.2)]
    )


def test_matched_resonance_shows_intrinsic_band_at_swr_2_62(monkeypatch) -> None:
    figure = Figure(figsize=(10.2, 5.6))
    monkeypatch.setattr(smith_chart, "Figure", lambda **kwargs: figure)
    grid = np.linspace(6_900_000, 7_300_000, 21)
    detuning = 2 * (grid - 7_100_000) / 100_000
    gamma = 1j * detuning / (2 + 1j * detuning)
    result = ScanResult(
        ScanState.GOOD_SCAN, ScanState.GOOD_SCAN,
        SweepConfig(1, len(grid), [grid[0]], [grid[-1]], 1.0),
        grid, gamma, 7_100_000, 0.0, 100_000, True,
    )
    smith_chart_svg(resonance=result, target_frequency_hz=7_100_000)
    smith, swr, _, tuning = figure.axes
    band = next(line for line in swr.lines if line.get_gid() == "resonance-bandwidth-swr")
    band_smith = next(line for line in smith.lines if line.get_gid() == "resonance-bandwidth-arc")
    loaded_swr = next(
        line for line in swr.lines if line.get_gid() == "resonance-loaded-bandwidth-swr"
    )
    loaded_smith = next(
        line for line in smith.lines if line.get_gid() == "resonance-loaded-bandwidth-smith"
    )
    rounded_smith = next(
        patch for patch in smith.patches if patch.get_gid() == "resonance-bandwidth-arc"
    )
    rounded_swr = next(
        patch for patch in swr.patches if patch.get_gid() == "resonance-bandwidth-swr"
    )
    label = next(text for text in swr.texts if text.get_gid() == "resonance-bandwidth")
    np.testing.assert_allclose(band.get_xdata(), [7.05, 7.15])
    np.testing.assert_allclose(band.get_ydata(), (3 + np.sqrt(5)) / 2, atol=1e-4)
    band_gamma = np.asarray(band_smith.get_xdata()) + 1j * np.asarray(band_smith.get_ydata())
    assert len(band_gamma) == 2
    edge_magnitude = np.abs(band_gamma)
    np.testing.assert_allclose((1 + edge_magnitude) / (1 - edge_magnitude), (3 + np.sqrt(5)) / 2)
    loaded_gamma = np.asarray(loaded_smith.get_xdata()) + 1j * np.asarray(loaded_smith.get_ydata())
    np.testing.assert_allclose(loaded_gamma, [-0.5 - 0.5j, -0.5 + 0.5j], atol=1e-12)
    np.testing.assert_allclose(loaded_swr.get_xdata(), [7.0, 7.2])
    np.testing.assert_allclose(loaded_swr.get_ydata(), 3 + np.sqrt(8), atol=1e-12)
    assert loaded_smith.get_color() == loaded_swr.get_color() == "#00aa00"
    assert loaded_smith.get_linewidth() == loaded_swr.get_linewidth() == 3
    FigureCanvasAgg(figure).draw()
    for axis, original, rounded in (
        (smith, band_smith, rounded_smith), (swr, band, rounded_swr)
    ):
        model_endpoints = axis.transData.transform(
            np.column_stack((original.get_xdata(), original.get_ydata()))
        )
        line_endpoints = rounded.get_transform().transform(
            rounded.get_path().vertices[[0, -1]]
        )
        distances = np.linalg.norm(model_endpoints - line_endpoints, axis=1)
        np.testing.assert_allclose(distances, figure.dpi / 72, atol=0.1)
    assert label.get_text() == "$B_{\\mathrm{int}}$\n100 kHz"
    assert tuning.get_xlim() == pytest.approx((7_000_000, 7_200_000))


def test_model_hover_metadata_matches_circle_and_axes() -> None:
    center, radius, fres, bint = 0.5 + 0.2j, 0.25, 7_100_000.0, 120_000.0
    grid = np.linspace(6_900_000, 7_300_000, 13)
    theta_res = np.angle(-center)
    gamma = center + radius * np.exp(
        1j * (theta_res + 2 * np.arctan(2 * (grid - fres) / bint))
    )
    rotation = -center.conjugate() / abs(center)
    tau = 3e-9
    result = ScanResult(
        ScanState.GOOD_SCAN, ScanState.GOOD_SCAN,
        SweepConfig(1, len(grid), [grid[0]], [grid[-1]], 1.0),
        grid, gamma * np.exp(-1j * 4 * np.pi * grid * tau), fres, tau, bint, True,
    )
    svg = smith_chart_svg(resonance=result)
    root = ElementTree.fromstring(svg)
    assert "onpointermove" in root.attrib and "onpointerleave" in root.attrib
    assert "[data-model-tooltip], [data-model-marker]" in root.attrib["onpointerleave"]
    assert "resonance-calibration-" not in svg
    for kind in ("smith", "swr"):
        group = root.find(f".//*[@id='resonance-hover-{kind}']")
        assert group is not None
        model = json.loads(group.attrib["data-resonance-model"])
        assert model["kind"] == kind
        assert model["center"] == pytest.approx([-abs(center), 0])
        assert model["radius"] == pytest.approx(radius)
        assert model["fres"] == pytest.approx(fres)
        assert model["bloaded"] == pytest.approx(bint)
        assert model["range"] == [grid[0], grid[-1]]
        assert group.attrib["pointer-events"] == "stroke"
        assert group.attrib["onpointerleave"] == root.attrib["onpointerleave"]
    smith = root.find(".//*[@id='resonance-hover-smith']")
    assert smith is not None
    model = json.loads(smith.attrib["data-resonance-model"])
    path = smith.find("{http://www.w3.org/2000/svg}path")
    assert path is not None
    match = re.match(r"M ([\d.eE+-]+) ([\d.eE+-]+)", path.attrib["d"])
    assert match is not None
    x, y = map(float, match.groups())
    x0, y0, x1, y1 = model["axes"]
    actual_real = model["xlim"][0] + (x - x0) / (x1 - x0) * (
        model["xlim"][1] - model["xlim"][0]
    )
    actual_imag = model["ylim"][0] + (y - y0) / (y1 - y0) * (
        model["ylim"][1] - model["ylim"][0]
    )
    assert complex(actual_real, actual_imag) == pytest.approx(-abs(center) + radius, abs=1e-7)
    for name in ("smith", "swr"):
        points_id = f"resonance-hover-{name}-points"
        hit_points = root.find(f".//*[@id='{points_id}']")
        assert hit_points is not None
        assert svg.index(f'id="resonance-hover-{name}"') < svg.index(f'id="{points_id}"')
        assert len(hit_points.findall(".//{http://www.w3.org/2000/svg}use")) == len(grid)
        point_model = json.loads(hit_points.attrib["data-resonance-model"])
        assert point_model["kind"] == f"{name}-point"
        assert hit_points.attrib["pointer-events"] == "all"
        assert hit_points.attrib["onpointerleave"] == root.attrib["onpointerleave"]
        assert len(point_model["points"]) == len(grid)
        for sample, frequency, value in zip(point_model["points"], grid, gamma, strict=True):
            rotated = value * rotation
            assert sample[:3] == pytest.approx([frequency, rotated.real, rotated.imag])


def test_invalid_resonance_fit_is_reported() -> None:
    grid = np.linspace(7_000_000, 7_200_000, 13)
    result = ScanResult(
        ScanState.GOOD_SCAN, ScanState.GOOD_SCAN,
        SweepConfig(1, len(grid), [grid[0]], [grid[-1]], 1.0),
        grid, np.zeros(len(grid), dtype=complex), 7_100_000, 0.0, None, True,
    )
    with pytest.raises(ValueError, match="valid resonance circle"):
        smith_chart_svg(resonance=result)


@pytest.mark.parametrize("factor", [0.5, 1.0, 1.5, 2.5])
@pytest.mark.parametrize("phase", [0.0, 1.8])
def test_coupling_bar_shows_circle_ratio_independent_of_phase(
    monkeypatch, factor, phase
) -> None:
    figure = Figure(figsize=(10.2, 5.6))
    monkeypatch.setattr(smith_chart, "Figure", lambda **kwargs: figure)
    monkeypatch.setattr(
        smith_chart, "_compute_fres_bloaded", lambda *_: (7_100_000.0, 100_000.0)
    )
    grid = np.linspace(7_000_000, 7_200_000, 11)
    center = 0.2 * np.exp(1j * phase)
    radius = 0.2 * factor
    gamma = center + radius * np.exp(1j * (phase + np.linspace(-1, 1, 11)))
    result = ScanResult(
        ScanState.GOOD_SCAN, ScanState.GOOD_SCAN,
        SweepConfig(1, len(grid), [grid[0]], [grid[-1]], 1.0),
        grid, gamma, 7_100_000, 0.0, 100_000, True,
    )

    smith_chart_svg(resonance=result)

    bar = figure.axes[2]
    assert bar.get_title() == f"Kc = {factor:.2f}"
    assert bar.patches[0].get_width() == pytest.approx(factor - 1)


def test_coupling_factor_rejects_circle_centered_at_origin(monkeypatch) -> None:
    grid = np.linspace(7_000_000, 7_200_000, 11)
    gamma = 0.5 * np.exp(1j * np.linspace(-1, 1, len(grid)))
    result = ScanResult(
        ScanState.GOOD_SCAN, ScanState.GOOD_SCAN,
        SweepConfig(1, len(grid), [grid[0]], [grid[-1]], 1.0),
        grid, gamma, 7_100_000, 0.0, 100_000, True,
    )
    monkeypatch.setattr(smith_chart, "_fit_circle", lambda _: (0j, 0.5))

    with pytest.raises(ValueError, match="valid resonance circle"):
        smith_chart_svg(resonance=result)


def test_swr_long_frequency_labels_align_with_axis_edges(monkeypatch) -> None:
    figure = Figure(figsize=(10.2, 4.6))
    monkeypatch.setattr(smith_chart, "Figure", lambda **kwargs: figure)
    smith_chart_svg(live=(0j, 0j), frequencies_hz=(14_123_456, 14_123_458))
    canvas = FigureCanvasAgg(figure)
    canvas.draw()
    swr = figure.axes[1]
    left, right = (label.get_window_extent(canvas.get_renderer()) for label in swr.get_xticklabels())
    bounds = swr.get_window_extent(canvas.get_renderer())
    assert left.x0 == pytest.approx(bounds.x0)
    assert right.x1 == pytest.approx(bounds.x1)
    assert left.x1 < right.x0


def test_swr_chart_overlays_selected_raw_calibration_values(monkeypatch) -> None:
    figure = Figure(figsize=(10.2, 4.6))
    monkeypatch.setattr(smith_chart, "Figure", lambda **kwargs: figure)
    svg = smith_chart_svg(
        live=(0j, 0j),
        frequencies_hz=(13_800_000, 14_200_000),
        calibrations={
            "short": measurement((-0.5 + 0j, 0.25j), (13_900_000, 14_100_000)),
        },
    )
    swr = figure.axes[1]
    curve = next(line for line in swr.lines if line.get_gid() == "calibration-short-swr")
    assert list(curve.get_xdata()) == pytest.approx([13.9, 14.1])
    assert list(curve.get_ydata()) == pytest.approx([3, 5 / 3])
    assert curve.get_color() == "#808080"
    assert swr.get_xlim() == pytest.approx([13.8, 14.2])
    assert 'id="calibration-short-swr"' in svg
    assert 'id="calibration-open-swr"' not in svg


@pytest.mark.parametrize(
    ("live", "frequencies", "calibrations", "expected"),
    [
        ((0j, 0j), (13_800_000, 14_200_000), {}, (13.8, 14.2)),
        (
            (0j, 0j),
            (13_800_000, 14_200_000),
            {"short": measurement((1 + 0j, 1 + 0j), (100_000, 100_000_000))},
            (0.1, 100),
        ),
        (
            (0j, 0j),
            (13_800_000, 14_200_000),
            {
                "short": measurement((0j, 0j), (1_000_000, 10_000_000)),
                "open": measurement((0j, 0j), (15_000_000, 30_000_000)),
            },
            (1, 30),
        ),
        (
            None,
            None,
            {"load": measurement((0j, 0j), (2_000_000, 5_000_000))},
            (2, 5),
        ),
    ],
)
def test_swr_frequency_limits_cover_all_displayed_traces(
    monkeypatch, live, frequencies, calibrations, expected
) -> None:
    figure = Figure(figsize=(10.2, 4.6))
    monkeypatch.setattr(smith_chart, "Figure", lambda **kwargs: figure)
    smith_chart_svg(live=live, frequencies_hz=frequencies, calibrations=calibrations)
    assert figure.axes[1].get_xlim() == pytest.approx(expected)


def test_swr_outside_physical_range_is_not_displayed_as_finite() -> None:
    values = _swr_values((0j, 0.5j, 1 + 0j, 1.1 + 0j))
    assert values[:2] == pytest.approx([1, 3])
    assert all(math.isnan(value) for value in values[2:])


def test_live_values_require_matching_increasing_frequencies() -> None:
    with pytest.raises(ValueError, match="matching, increasing frequencies"):
        smith_chart_svg(live=(0j, 0j), frequencies_hz=(2, 1))


def test_smith_chart_horizontal_axis_is_black() -> None:
    ax = Figure().subplots()
    _draw_smith_chart(ax)
    axis = next(
        line for line in ax.lines
        if tuple(line.get_xdata()) == (-1.0, 1.0)
        and tuple(line.get_ydata()) == (0.0, 0.0)
    )
    assert axis.get_color() == "#000000"


def test_smith_chart_displays_live_and_selected_calibration_curves() -> None:
    svg = smith_chart_svg(
        live=(0.1 + 0.2j, 0.2 + 0.3j),
        calibrations={
            "short": measurement((-0.8 + 0.1j, -0.7 + 0.2j)),
            "load": measurement((0j, 0.1j)),
        },
        frequencies_hz=(1, 2),
    )
    root = ElementTree.fromstring(svg)
    elements = {element.get("id"): element for element in root.iter() if element.get("id")}

    assert "live-s11" in elements
    assert "calibration-short" in elements
    assert "calibration-load" in elements
    assert "calibration-open" not in elements
    assert "#e63946" in ElementTree.tostring(elements["live-s11"], encoding="unicode")
    for name in ("short", "load"):
        assert "#808080" in ElementTree.tostring(
            elements[f"calibration-{name}"], encoding="unicode"
        )
        assert "stroke-dasharray" not in ElementTree.tostring(
            elements[f"calibration-{name}"], encoding="unicode"
        )
    assert "S11 Smith chart" not in svg


def test_smith_chart_uses_saved_measurement_values() -> None:
    first = smith_chart_svg(calibrations={"short": measurement((-0.5 + 0j, -0.6 + 0j))})
    second = smith_chart_svg(calibrations={"short": measurement((0.5 + 0j, 0.6 + 0j))})

    def trace(svg: str) -> str:
        root = ElementTree.fromstring(svg)
        line = next(element for element in root.iter() if element.get("id") == "calibration-short")
        path = line.find("{http://www.w3.org/2000/svg}path")
        assert path is not None
        return path.attrib["d"]

    assert trace(first) != trace(second)


def test_selected_standard_marks_100khz_with_red_circle() -> None:
    svg = smith_chart_svg(
        calibrations={
            "open": measurement((0.7 + 0.1j, 0.8 + 0j), (100_000, 1_000_000)),
            "load": measurement((0.1j, 0j), (100_000, 1_000_000)),
        }
    )
    root = ElementTree.fromstring(svg)
    elements = {element.get("id"): element for element in root.iter() if element.get("id")}
    for name in ("open", "load"):
        marker = ElementTree.tostring(
            elements[f"calibration-{name}-start"], encoding="unicode"
        )
        assert "#e63946" in marker
        assert "fill-opacity: 0" in marker
    assert "calibration-short-start" not in elements
