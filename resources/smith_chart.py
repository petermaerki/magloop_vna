"""Render live and saved S11 measurements on a Smith chart."""

import html
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Circle, FancyArrowPatch, Rectangle
from matplotlib.textpath import TextToPath
from matplotlib.ticker import FuncFormatter
from matplotlib.transforms import ScaledTranslation
from numpy.typing import NDArray
from resources import constants
from resources.calibration_sweep import CalibrationMeasurement
from resources.default import TARGET_RESONANCE_MHZ

from magloop_vna.vna_scan_peter import (
    PARK_MAX_REFLECTION,
    ScanResult,
    _compute_fres_bloaded,
    _draw_smith_chart,
    _fit_circle,
    _intrinsic_bandwidth,
)


def _label_smith_chart(ax) -> None:
    # ax.text(-0.1, 1.06, "SMITH", transform=ax.transAxes, ha="left", va="top", fontsize=18)
    ax.text(
        -0.1,
        -0.06,
        r"$Z_0=50\ \Omega$",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=18,
    )
    for resistance in (0, 0.2, 0.5, 1, 2, 5):
        x = -1.045 if resistance == 0 else (resistance - 1) / (resistance + 1)
        ax.text(
            x,
            0.03,
            f"{resistance:g}",
            ha="center",
            va="bottom",
            fontsize=18,
            bbox={"facecolor": "white", "edgecolor": "none", "pad": 0.2},
        )
    ax.text(
        (1_000_000 - 1) / (1_000_000 + 1),
        0.03,
        "∞",
        ha="center",
        va="bottom",
        fontsize=20,
        bbox={"facecolor": "white", "edgecolor": "none", "pad": 0.2},
    )
    for reactance in (0.25, 0.5, 1, 2):
        for sign in (1, -1):
            impedance = complex(0, sign * reactance)
            point = 1.1 * (impedance - 1) / (impedance + 1)
            angle = math.degrees(math.atan2(point.imag, point.real)) - 90
            while angle > 90:
                angle -= 180
            while angle < -90:
                angle += 180
            ax.text(
                point.real,
                point.imag,
                f"{'+' if sign > 0 else '-'}j{reactance:g}",
                ha="center",
                va="center",
                fontsize=18,
                rotation=angle,
                rotation_mode="anchor",
            )


def _swr_values(values: Sequence[complex]) -> list[float]:
    result = []
    for value in values:
        magnitude = abs(value)
        result.append((1 + magnitude) / (1 - magnitude) if magnitude < 1 else math.nan)
    return result


def _format_mhz(value: float, _position: int) -> str:
    label = f"{value:.7f}".rstrip("0")
    return label + "0" if label.endswith(".") else label


def _add_rounded_bandwidth_line(ax, start, end, clip_path, gid, zorder) -> None:
    line = FancyArrowPatch(
        start, end, arrowstyle="-", shrinkA=1, shrinkB=1,
        color=constants.COLOR_BLUE, linewidth=2, capstyle="round", zorder=zorder,
    )
    line.set_gid(gid)
    ax.add_patch(line)
    line.set_clip_path(clip_path)


def _add_model_tooltips(
    svg: str, axes, swr_ax, center, radius, theta, fres, bloaded, grid, corrected,
    measured_swr,
) -> str:
    hide_tooltip = (
        "const svg = this.ownerSVGElement || this; "
        "for (const node of svg.querySelectorAll('[data-model-tooltip], [data-model-marker]')) "
        "node.setAttribute('visibility', 'hidden');"
    )
    models = {
        "smith": {"kind": "smith", "xlim": axes.get_xlim(), "ylim": axes.get_ylim()},
        "swr": {"kind": "swr", "xlim": swr_ax.get_xlim(), "ylim": swr_ax.get_ylim()},
    }
    common = {
        "center": [center.real, center.imag],
        "radius": radius,
        "theta": theta,
        "fres": fres,
        "bloaded": bloaded,
        "range": [float(grid[0]), float(grid[-1])],
    }
    for name, model in models.items():
        pattern = (
            rf'<g id="resonance-calibration-{name}">\s*'
            r'<path d="M ([\d.eE+-]+) ([\d.eE+-]+)\s*'
            r'L ([\d.eE+-]+) ([\d.eE+-]+)\s*"[^>]*/>\s*</g>'
        )
        match = re.search(pattern, svg)
        if match is None:
            raise ValueError(f"Could not locate {name} model coordinates in SVG")
        model.update(common)
        model["axes"] = [float(value) for value in match.groups()]
        svg = svg[:match.start()] + svg[match.end():]
        points = [
            [float(frequency), float(value.real), float(value.imag), float(swr)]
            for frequency, value, swr in zip(grid, corrected, measured_swr, strict=True)
        ]
        for gid, metadata, pointer_events in (
            (f"resonance-hover-{name}", model, "stroke"),
            (
                f"resonance-hover-{name}-points",
                {**model, "kind": f"{name}-point", "points": points},
                "all",
            ),
        ):
            data = html.escape(
                json.dumps(metadata, allow_nan=False, separators=(",", ":")), quote=True
            )
            marker = f'<g id="{gid}">'
            if marker not in svg:
                raise ValueError(f"Could not locate {gid} in SVG")
            svg = svg.replace(
                marker,
                f'<g id="{gid}" data-resonance-model="{data}" '
                f'pointer-events="{pointer_events}" style="cursor: crosshair" '
                f'onpointerleave="{html.escape(hide_tooltip, quote=True)}">',
                1,
            )
    script = Path(__file__).with_name("smith_tooltip.js").read_text(encoding="utf-8")
    root = svg.index("<svg ")
    root_end = svg.index(">", root)
    attributes = (
        f' onpointermove="{html.escape(script, quote=True)}"'
        f' onpointerleave="{html.escape(hide_tooltip, quote=True)}"'
    )
    return svg[:root_end] + attributes + svg[root_end:]


@dataclass(frozen=True)
class _ResonanceDisplay:
    grid: NDArray[np.float64]
    corrected: NDArray[np.complex128]
    center: complex
    radius: float
    frequency: float
    loaded_bandwidth: float
    intrinsic_bandwidth: float
    coupling_factor: float


def _resonance_display(resonance: ScanResult) -> _ResonanceDisplay:
    grid = resonance.grid
    if (
        resonance.tau_s is None
        or not math.isfinite(resonance.tau_s)
        or len(grid) < 4
        or len(grid) != len(resonance.gamma)
        or not np.all(np.isfinite(grid))
        or not np.all(np.diff(grid) > 0)
        or not np.all(np.isfinite(resonance.gamma))
    ):
        raise ValueError("Invalid resonance measurement for display")
    corrected = resonance.gamma * np.exp(1j * 4 * np.pi * grid * resonance.tau_s)
    try:
        center, radius = _fit_circle(corrected)
    except np.linalg.LinAlgError as e:
        raise ValueError("Could not fit the resonance circle") from e
    if not (
        math.isfinite(center.real)
        and math.isfinite(center.imag)
        and math.isfinite(radius)
        and radius > 0
        and abs(center) > 0
    ):
        raise ValueError("Could not calculate a valid resonance circle")
    try:
        f_res, bloaded = _compute_fres_bloaded(grid, corrected)
        bint = _intrinsic_bandwidth(center, radius, bloaded)
    except np.linalg.LinAlgError as e:
        raise ValueError("Could not fit the resonance bandwidth") from e
    if not (
        math.isfinite(f_res)
        and grid[0] <= f_res <= grid[-1]
        and math.isfinite(bloaded)
        and bloaded > 0
        and math.isfinite(bint)
        and bint > 0
    ):
        raise ValueError("Could not calculate a valid resonance circle")
    coupling_factor = radius / abs(center)
    if not math.isfinite(coupling_factor):
        raise ValueError("Could not calculate a valid coupling factor")
    corrected = corrected * (-center.conjugate() / abs(center))
    return _ResonanceDisplay(
        grid, corrected, complex(-abs(center), 0.0), radius,
        f_res, bloaded, bint, coupling_factor,
    )


def _validate_display_inputs(
    live: Sequence[complex] | None,
    frequencies_hz: Sequence[int] | None,
    frequency_range_hz: tuple[int, int] | None,
) -> None:
    if live is not None and (
        frequencies_hz is None
        or len(live) != len(frequencies_hz)
        or len(frequencies_hz) < 2
        or any(a >= b for a, b in zip(frequencies_hz, frequencies_hz[1:], strict=False))
    ):
        raise ValueError("Live S11 values require matching, increasing frequencies")
    if frequency_range_hz is not None and not 0 < frequency_range_hz[0] < frequency_range_hz[1]:
        raise ValueError("Frequency range must be positive and increasing")


def smith_chart_data(
    live: Sequence[complex] | None = None,
    calibrations: Mapping[str, CalibrationMeasurement] | None = None,
    *,
    frequencies_hz: Sequence[int] | None = None,
    frequency_range_hz: tuple[int, int] | None = None,
    resonance: ScanResult | None = None,
    park_scan: bool = False,
    target_frequency_hz: float = TARGET_RESONANCE_MHZ * 1e6,
) -> str:
    """Serialize measurements and resonance data for the browser charts."""
    _validate_display_inputs(live, frequencies_hz, frequency_range_hz)
    display = _resonance_display(resonance) if resonance is not None else None
    if display is not None:
        if not math.isfinite(target_frequency_hz) or target_frequency_hz <= 0:
            raise ValueError("Target resonance must be finite and positive")
        low = target_frequency_hz - display.intrinsic_bandwidth
        high = target_frequency_hz + display.intrinsic_bandwidth
        if not (math.isfinite(low) and math.isfinite(high) and low < target_frequency_hz < high):
            raise ValueError("Target resonance is outside the displayable frequency range")
        magnitude = np.clip(np.abs(display.corrected), 0, 1 - 1e-12)
        swrs = np.clip((1 + magnitude) / (1 - magnitude), 1, 6)
        points = [
            [float(f), float(value.real), float(value.imag), float(swr)]
            for f, value, swr in zip(display.grid, display.corrected, swrs, strict=True)
        ]
        model = {
            "center": [display.center.real, display.center.imag],
            "radius": display.radius,
            "theta": float(np.angle(-display.center)),
            "fres": display.frequency,
            "bloaded": display.loaded_bandwidth,
            "bint": display.intrinsic_bandwidth,
            "coupling": display.coupling_factor,
        }
    else:
        values = live if live is not None else ()
        freqs = frequencies_hz if live is not None and frequencies_hz is not None else ()
        points = [
            [
                frequency,
                value.real if math.isfinite(value.real) else None,
                value.imag if math.isfinite(value.imag) else None,
                swr if math.isfinite(swr) else None,
            ]
            for frequency, value, swr in zip(freqs, values, _swr_values(values), strict=True)
        ]
        model = None
    calibration_data = []
    for name, measurement in (calibrations or {}).items():
        calibration_data.append({
            "name": name,
            "points": [
                [
                    frequency,
                    value.real if math.isfinite(value.real) else None,
                    value.imag if math.isfinite(value.imag) else None,
                    swr if math.isfinite(swr) else None,
                ]
                for frequency, value, swr in zip(
                    measurement.frequencies_hz,
                    measurement.s11_raw,
                    _swr_values(measurement.s11_raw),
                    strict=True,
                )
            ],
        })
    return json.dumps({
        "points": points,
        "model": model,
        "calibrations": calibration_data,
        "frequencyRange": frequency_range_hz,
        "park": park_scan,
        "target": target_frequency_hz,
    }, allow_nan=False, separators=(",", ":"))


def smith_chart_svg(
    live: Sequence[complex] | None = None,
    calibrations: Mapping[str, CalibrationMeasurement] | None = None,
    *,
    frequencies_hz: Sequence[int] | None = None,
    frequency_range_hz: tuple[int, int] | None = None,
    resonance: ScanResult | None = None,
    park_scan: bool = False,
    target_frequency_hz: float = TARGET_RESONANCE_MHZ * 1e6,
) -> str:
    _validate_display_inputs(live, frequencies_hz, frequency_range_hz)
    if resonance is not None:
        display = _resonance_display(resonance)
        grid, corrected = display.grid, display.corrected
        center, radius = display.center, display.radius
        f_res, bloaded = display.frequency, display.loaded_bandwidth
        bint, coupling_factor = display.intrinsic_bandwidth, display.coupling_factor
        theta_res = float(np.angle(-center))
        theta = np.linspace(0, 2 * np.pi, 300)
        f_dense = np.linspace(grid[0], grid[-1], 500)
        delta = 2 * np.arctan(2 * (f_dense - f_res) / bloaded)
        model = center + radius * np.exp(1j * (theta_res + delta))
        band_frequencies = f_res + np.array([-bint / 2, bint / 2])
        band_angles = theta_res + 2 * np.arctan(2 * (band_frequencies - f_res) / bloaded)
        band_gamma = center + radius * np.exp(1j * band_angles)
        loaded_frequencies = f_res + np.array([-bloaded / 2, bloaded / 2])
        loaded_gamma = center + radius * np.exp(1j * (theta_res + np.array([-np.pi / 2, np.pi / 2])))
    fig = Figure(figsize=(10.2, 5.6 if resonance is not None else 4.6))
    ax, swr_ax = fig.subplots(
        1, 2, gridspec_kw={"width_ratios": [1.1, 0.825], "wspace": 0.08}
    )
    if resonance is not None:
        fig.subplots_adjust(bottom=(4.6 * 0.11 + 1) / 5.6, top=(4.6 * 0.88 + 1) / 5.6)
    _draw_smith_chart(ax)
    _label_smith_chart(ax)
    if resonance is not None:
        ax.text(
            0.5, 1.07, "phase-rotated display",
            transform=ax.transAxes, ha="center", va="bottom", fontsize=10,
        )
    if park_scan:
        park_area = Circle(
            (0, 0), PARK_MAX_REFLECTION, facecolor="#808080", edgecolor="#808080",
            alpha=0.35, linewidth=1, zorder=1,
        )
        park_area.set_gid("park-swr-area")
        ax.add_patch(park_area)
        label = ax.text(
            0, -PARK_MAX_REFLECTION - 0.03, "park_scan",
            ha="center", va="top", fontsize=18, zorder=3,
        )
        label.set_gid("park-swr-label")
        help_link = ax.annotate(
            "?", xy=(1, 0.5), xycoords=label, xytext=(4, 0),
            textcoords="offset points", ha="left", va="center", fontsize=12,
            bbox={"boxstyle": "round,pad=0.15", "facecolor": "white",
                  "edgecolor": "#cbd5e1"},
            zorder=4,
        )
        help_link.set_gid("park-swr-help")
        help_link.set_url("./description.html#park_scan")
        note = ax.annotate(
            "avoid VNA interference\nwhile receiving",
            xy=(0, -PARK_MAX_REFLECTION - 0.03), xytext=(0, -22),
            textcoords="offset points", ha="center", va="top", fontsize=12, zorder=3,
            bbox={"facecolor": "white", "edgecolor": "none", "alpha": 0.85, "pad": 1},
        )
        note.set_gid("park-swr-note")
    for name, measurement in (calibrations or {}).items():
        values = measurement.s11_raw
        (line,) = ax.plot(
            [value.real for value in values],
            [value.imag for value in values],
            color="#808080",
            linestyle="-",
            linewidth=2,
            marker="o",
            markersize=4.5,
            label=name.upper(),
            zorder=3,
        )
        line.set_gid(f"calibration-{name}")
        if values:
            value = values[0]
            (marker,) = ax.plot(
                value.real,
                value.imag,
                color="#e63946",
                marker="o",
                markerfacecolor="none",
                markeredgewidth=1.5,
                markersize=9,
                linestyle="none",
                zorder=5,
            )
            marker.set_gid(f"calibration-{name}-start")
    if resonance is not None:
        intrinsic_angle = 2 * np.arctan(bint / bloaded)
        green_angles = np.concatenate((
            np.linspace(-np.pi / 2, -intrinsic_angle, 101),
            np.linspace(intrinsic_angle, np.pi / 2, 101),
        ))
        blue_angles = np.linspace(-intrinsic_angle, intrinsic_angle, 151)
        for angles, color, gid in (
            (green_angles, constants.COLOR_GREEN, "resonance-loaded-fill"),
            (blue_angles, constants.COLOR_BLUE, "resonance-intrinsic-fill"),
        ):
            boundary = center + radius * np.exp(1j * (theta_res + angles))
            (area,) = ax.fill(
                boundary.real, boundary.imag, color=color, alpha=0.15, linewidth=0, zorder=1
            )
            area.set_gid(gid)
        (circle,) = ax.plot(
            center.real + radius * np.cos(theta),
            center.imag + radius * np.sin(theta),
            color=constants.COLOR_GREEN,
            linewidth=2,
            zorder=2,
        )
        circle.set_gid("resonance-circle")
        for endpoints, gid, color in (
            (band_gamma, "resonance-bandwidth-arc", constants.COLOR_BLUE),
            (loaded_gamma, "resonance-loaded-bandwidth-smith", constants.COLOR_GREEN),
        ):
            (bandwidth_line,) = ax.plot(
                endpoints.real,
                endpoints.imag,
                color=color,
                linewidth=3,
                zorder=2.5,
            )
            bandwidth_line.set_gid(gid)
            bandwidth_line.set_visible(False)
        _add_rounded_bandwidth_line(
            ax,
            (band_gamma[0].real, band_gamma[0].imag),
            (band_gamma[1].real, band_gamma[1].imag),
            Circle((center.real, center.imag), radius, transform=ax.transData),
            "resonance-bandwidth-arc",
            2.5,
        )
        (hover_circle,) = ax.plot(
            center.real + radius * np.cos(theta),
            center.imag + radius * np.sin(theta),
            color="black", alpha=0, linewidth=24, zorder=20,
        )
        hover_circle.set_gid("resonance-hover-smith")
        points = ax.scatter(
            corrected.real,
            corrected.imag,
            s=9,
            color=constants.COLOR_BLACK,
            linewidths=0,
            zorder=21,
        )
        points.set_gid("live-s11")
        hit_points = ax.scatter(
            corrected.real, corrected.imag,
            s=200, color="black", alpha=0, linewidths=0, zorder=22,
        )
        hit_points.set_gid("resonance-hover-smith-points")
    elif live is not None:
        (line,) = ax.plot(
            [value.real for value in live],
            [value.imag for value in live],
            color="#e63946",
            marker="o",
            markerfacecolor=constants.COLOR_BLACK,
            markeredgecolor=constants.COLOR_BLACK,
            markersize=3,
            linewidth=1.0,
            label="Live S11",
            zorder=4,
        )
        line.set_gid("live-s11")
    box = swr_ax.get_position()
    swr_ax.set_position(
        [box.x0, box.y0 + box.height * 0.05, box.width, box.height * 0.95]
    )
    swr_ax.set_ylim(1, 6)
    swr_ax.set_yticks(range(1, 7))
    swr_ax.tick_params(
        axis="both", which="both", length=0, labelsize=18, colors="black"
    )
    swr_ax.tick_params(axis="x", pad=12)
    for spine in swr_ax.spines.values():
        spine.set_color("black")
        spine.set_linewidth(0.6)
    swr_ax.grid(color="black", linewidth=0.6)
    swr_ax.set_axisbelow(True)
    swr_ax.text(
        -0.17,
        5.98,
        "SWR",
        transform=swr_ax.get_yaxis_transform(),
        ha="right",
        va="center",
        fontsize=18,
    )
    swr_ax.text(
        -0.15,
        -0.047,
        "MHz",
        transform=swr_ax.transAxes,
        ha="right",
        va="top",
        fontsize=18,
    )
    frequency_ranges = [frequency_range_hz] if frequency_range_hz is not None else []
    for name, measurement in (calibrations or {}).items():
        frequency_ranges.append(measurement.frequencies_hz)
        (line,) = swr_ax.plot(
            [frequency / 1e6 for frequency in measurement.frequencies_hz],
            _swr_values(measurement.s11_raw),
            color="#808080",
            linestyle="-",
            linewidth=2,
            marker="o",
            markersize=4.5,
            zorder=3,
        )
        line.set_gid(f"calibration-{name}-swr")
    if resonance is not None:
        frequency_ranges.append(grid)
        bandwidth_fontsize = 18
        for bandwidth, title, x, align, color, gid in (
            (bloaded, r"$B_{\mathrm{3dB}}$", 0.02, "left",
             constants.COLOR_GREEN, "resonance-loaded-bandwidth"),
            (bint, r"$B_{\mathrm{int}}$", 0.98, "right",
             constants.COLOR_BLUE, "resonance-bandwidth"),
        ):
            bandwidth_khz = f"{bandwidth / 1e3:.1f}".removesuffix(".0")
            bandwidth_label = swr_ax.text(
                x,
                0.02,
                f"{title}\n{bandwidth_khz} kHz",
                transform=swr_ax.transAxes
                + ScaledTranslation(0, -bandwidth_fontsize / (3 * 72), fig.dpi_scale_trans),
                ha=align,
                multialignment=align,
                va="bottom",
                fontsize=bandwidth_fontsize,
                color=color,
                zorder=6,
            )
            bandwidth_label.set_gid(gid)
            if gid == "resonance-loaded-bandwidth":
                title_width, _, _ = TextToPath().get_text_width_height_descent(
                    title, bandwidth_label.get_fontproperties(), ismath=True
                )
                loaded_suffix = swr_ax.annotate(
                    "(loaded)",
                    xy=(0, 1),
                    xycoords=bandwidth_label,
                    xytext=(title_width, 0),
                    textcoords="offset points",
                    ha="left",
                    va="top",
                    fontsize=10,
                    color=color,
                    zorder=6,
                )
                loaded_suffix.set_gid("resonance-loaded-suffix")
        magnitude = np.clip(np.abs(corrected), 0, 1 - 1e-12)
        measured_swr = np.clip((1 + magnitude) / (1 - magnitude), 1, 6)
        model_magnitude = np.clip(np.abs(model), 0, 1 - 1e-12)
        model_swr = np.clip((1 + model_magnitude) / (1 - model_magnitude), 1, 10)
        (curve,) = swr_ax.plot(
            f_dense / 1e6, model_swr, color=constants.COLOR_GREEN, linewidth=2, zorder=3
        )
        curve.set_gid("resonance-swr")
        band_swr_levels = []
        for frequencies, endpoints, gid, color in (
            (band_frequencies, band_gamma, "resonance-bandwidth-swr", constants.COLOR_BLUE),
            (loaded_frequencies, loaded_gamma, "resonance-loaded-bandwidth-swr", constants.COLOR_GREEN),
        ):
            band_magnitude = np.clip(np.abs(endpoints), 0, 1 - 1e-12)
            band_swr = np.clip((1 + band_magnitude) / (1 - band_magnitude), 1, 10)
            band_swr_levels.append(float(np.mean(band_swr)))
            (bandwidth_swr,) = swr_ax.plot(
                frequencies / 1e6,
                band_swr,
                color=color, linewidth=3, zorder=3.5,
            )
            bandwidth_swr.set_gid(gid)
            bandwidth_swr.set_visible(False)
            if color == constants.COLOR_BLUE:
                _add_rounded_bandwidth_line(
                    swr_ax,
                    (frequencies[0] / 1e6, band_swr[0]),
                    (frequencies[1] / 1e6, band_swr[1]),
                    Rectangle(
                        (frequencies[0] / 1e6, 1),
                        (frequencies[1] - frequencies[0]) / 1e6,
                        5,
                        transform=swr_ax.transData,
                    ),
                    gid,
                    3.5,
                )
            frequency_ranges.append(frequencies)
        fill_frequencies = np.sort(np.concatenate((
            np.linspace(loaded_frequencies[0], loaded_frequencies[1], 500),
            band_frequencies,
            [f_res],
        )))
        fill_angles = theta_res + 2 * np.arctan(2 * (fill_frequencies - f_res) / bloaded)
        fill_gamma = center + radius * np.exp(1j * fill_angles)
        fill_magnitude = np.clip(np.abs(fill_gamma), 0, 1 - 1e-12)
        fill_swr = np.clip((1 + fill_magnitude) / (1 - fill_magnitude), 1, 10)
        intrinsic_swr, loaded_swr = band_swr_levels
        green_area = swr_ax.fill_between(
            fill_frequencies / 1e6,
            np.maximum(fill_swr, intrinsic_swr),
            loaded_swr,
            color=constants.COLOR_GREEN, alpha=0.15, linewidth=0, zorder=1,
        )
        green_area.set_gid("resonance-loaded-swr-fill")
        within_intrinsic = (fill_frequencies >= band_frequencies[0]) & (
            fill_frequencies <= band_frequencies[1]
        )
        blue_area = swr_ax.fill_between(
            fill_frequencies / 1e6,
            fill_swr,
            intrinsic_swr,
            where=within_intrinsic,
            color=constants.COLOR_BLUE, alpha=0.15, linewidth=0, zorder=1,
        )
        blue_area.set_gid("resonance-intrinsic-swr-fill")
        (hover_swr,) = swr_ax.plot(
            f_dense / 1e6, model_swr,
            color="black", alpha=0, linewidth=24, zorder=20,
        )
        hover_swr.set_gid("resonance-hover-swr")
        points = swr_ax.scatter(
            grid / 1e6,
            measured_swr,
            s=9,
            color=constants.COLOR_BLACK,
            linewidths=0,
            zorder=21,
        )
        points.set_gid("live-swr")
        hit_points = swr_ax.scatter(
            grid / 1e6, measured_swr,
            s=200, color="black", alpha=0, linewidths=0, zorder=22,
        )
        hit_points.set_gid("resonance-hover-swr-points")
    elif live is not None and frequencies_hz is not None:
        frequency_ranges.append(frequencies_hz)
        (line,) = swr_ax.plot(
            [frequency / 1e6 for frequency in frequencies_hz],
            _swr_values(live),
            color="#e63946",
            linewidth=1.0,
            marker="o",
            markerfacecolor=constants.COLOR_BLACK,
            markeredgecolor=constants.COLOR_BLACK,
            markersize=3,
            zorder=4,
        )
        line.set_gid("live-swr")
    if frequency_ranges:
        start = min(min(frequencies) for frequencies in frequency_ranges) / 1e6
        stop = max(max(frequencies) for frequencies in frequency_ranges) / 1e6
    else:
        start = constants.F_CALIBRATION_MIN_HZ / 1e6
        stop = constants.F_CALIBRATION_MAX_HZ / 1e6
    swr_ax.set_xlim(start, stop)
    swr_ax.set_xticks((start, stop))
    swr_ax.xaxis.set_major_formatter(FuncFormatter(_format_mhz))
    left_label, right_label = swr_ax.get_xticklabels()
    left_label.set_horizontalalignment("left")
    right_label.set_horizontalalignment("right")
    if resonance is not None:
        if not math.isfinite(target_frequency_hz) or target_frequency_hz <= 0:
            raise ValueError("Target resonance must be finite and positive")
        low, high = target_frequency_hz - bint, target_frequency_hz + bint
        if not (
            math.isfinite(low)
            and math.isfinite(high)
            and low < target_frequency_hz < high
        ):
            raise ValueError(
                "Target resonance is outside the displayable frequency range"
            )

        canvas = FigureCanvasAgg(fig)
        bounds = fig.get_tightbbox(canvas.get_renderer())
        width_inches, height_inches = fig.get_size_inches()
        gap = 0.16
        bar_width = (bounds.width - gap) / 2
        coupling_ax = fig.add_axes(
            (
                bounds.x0 / width_inches,
                0.44 / height_inches,
                bar_width / width_inches,
                0.4 / height_inches,
            )
        )
        tuning_ax = fig.add_axes(
            (
                (bounds.x0 + bar_width + gap) / width_inches,
                0.44 / height_inches,
                bar_width / width_inches,
                0.4 / height_inches,
            )
        )
        coupling_ax.set_gid("resonance-coupling-bar")
        tuning_ax.set_gid("resonance-tuning-bar")

        coupling_ax.barh(
            0, coupling_factor - 1, left=1, height=0.8, color="#ff9900"
        )
        coupling_ax.axvline(1, color=constants.COLOR_BLACK, linewidth=1)
        coupling_ax.set_xlim(0, 2)
        coupling_ax.set_ylim(-0.5, 0.5)
        coupling_ax.set_yticks([])
        coupling_ax.set_xticks([0, 1, 2], ["0", "1", "2"])
        coupling_ax.set_title(f"Kc = {coupling_factor:.2f}", fontsize=18)
        tuning_ax.barh(
            0,
            f_res - target_frequency_hz,
            left=target_frequency_hz,
            height=0.8,
            color=constants.COLOR_BLUE,
        )
        tuning_ax.axvline(target_frequency_hz, color=constants.COLOR_BLACK, linewidth=1)
        tuning_ax.set_xlim(low, high)
        tuning_ax.set_ylim(-0.5, 0.5)
        tuning_ax.set_yticks([])
        tuning_ax.set_xticks(
            [low, target_frequency_hz, high],
            [
                r"−$B_{\mathrm{int}}$",
                f"{target_frequency_hz / 1e6:.6f}",
                r"+$B_{\mathrm{int}}$",
            ],
        )
        frequency_difference = f"{(f_res - target_frequency_hz) / 1e6:+.6f}"
        tuning_ax.set_title(f"Δf = {frequency_difference.replace('-', '−')} MHz", fontsize=18)
        for name, bar_ax in (("coupling", coupling_ax), ("tuning", tuning_ax)):
            anchor = Rectangle(
                (0, 0), 1, 1, transform=bar_ax.transAxes,
                facecolor="none", edgecolor="none",
            )
            anchor.set_gid(f"resonance-{name}-help-anchor")
            anchor.set_in_layout(False)
            bar_ax.add_patch(anchor)
            bar_ax.tick_params(axis="x", labelsize=18)
            labels = bar_ax.get_xticklabels()
            if labels:
                labels[0].set_horizontalalignment("left")
                labels[-1].set_horizontalalignment("right")
        renderer = canvas.get_renderer()
        tuning_ax.get_tightbbox(renderer)
        left, middle, right = [
            label.get_window_extent(renderer) for label in tuning_ax.get_xticklabels()
        ]
        if left.x1 > middle.x0 or middle.x1 > right.x0:
            tick = tuning_ax.xaxis.get_major_ticks()[1]
            gap_pixels = max(0, middle.y1 - min(left.y0, right.y0) + 2)
            tick.set_pad(tick.get_pad() + gap_pixels * 72 / fig.dpi)
    if resonance is not None:
        for name, axis in (("smith", ax), ("swr", swr_ax)):
            (calibration,) = axis.plot(
                [0, 1], [0, 1], transform=axis.transAxes,
                color="black", alpha=0, clip_on=False,
            )
            calibration.set_gid(f"resonance-calibration-{name}")
            calibration.set_in_layout(False)
    svg_buffer = BytesIO()
    fig.savefig(svg_buffer, format="svg", bbox_inches="tight", pad_inches=0.02)
    svg = svg_buffer.getvalue().decode("utf-8")
    if park_scan:
        svg, link_count = re.subn(
            r'<a xlink:href="\./description\.html#park_scan"(?: target="_blank")?>',
            '<a id="park_scan_help" xlink:href="./description.html#park_scan" '
            'target="magloop_vna_description" aria-label="Help for park scan '
            '(opens in a separate tab)" style="pointer-events: bounding-box">',
            svg,
        )
        if link_count != 1:
            raise ValueError("Could not locate the park scan help link in SVG")
    if resonance is not None:
        svg = _add_model_tooltips(
            svg, ax, swr_ax, center, radius, theta_res, f_res, bloaded, grid, corrected,
            measured_swr,
        )
    return svg
