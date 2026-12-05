"""Render live and saved S11 measurements on a Smith chart."""

import html
import json
import math
import re
from collections.abc import Mapping, Sequence
from io import BytesIO
from pathlib import Path

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Polygon
from matplotlib.ticker import FuncFormatter
from matplotlib.transforms import ScaledTranslation
from resources import constants
from resources.calibration_sweep import CalibrationMeasurement
from resources.default import TARGET_RESONANCE_MHZ

from magloop_vna.vna_scan_peter import (
    ScanResult,
    _compute_fres_bint,
    _draw_smith_chart,
    _fit_circle,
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


def _add_model_tooltips(
    svg: str, axes, swr_ax, center, radius, theta, fres, bint, grid, corrected, measured_swr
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
        "bint": bint,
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


def smith_chart_svg(
    live: Sequence[complex] | None = None,
    calibrations: Mapping[str, CalibrationMeasurement] | None = None,
    *,
    frequencies_hz: Sequence[int] | None = None,
    frequency_range_hz: tuple[int, int] | None = None,
    resonance: ScanResult | None = None,
    target_frequency_hz: float = TARGET_RESONANCE_MHZ * 1e6,
) -> str:
    if live is not None and (
        frequencies_hz is None
        or len(live) != len(frequencies_hz)
        or len(frequencies_hz) < 2
        or any(a >= b for a, b in zip(frequencies_hz, frequencies_hz[1:], strict=False))
    ):
        raise ValueError("Live S11 values require matching, increasing frequencies")
    if (
        frequency_range_hz is not None
        and not 0 < frequency_range_hz[0] < frequency_range_hz[1]
    ):
        raise ValueError("Frequency range must be positive and increasing")
    if resonance is not None:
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
            f_res, bint = _compute_fres_bint(grid, corrected)
        except np.linalg.LinAlgError as e:
            raise ValueError("Could not fit the resonance bandwidth") from e
        if not (
            math.isfinite(f_res)
            and grid[0] <= f_res <= grid[-1]
            and math.isfinite(bint)
            and bint > 0
        ):
            raise ValueError("Could not calculate a valid resonance circle")
        theta_res = float(np.angle(-center))
        theta = np.linspace(0, 2 * np.pi, 300)
        f_dense = np.linspace(grid[0], grid[-1], 500)
        delta = 2 * np.arctan(2 * (f_dense - f_res) / bint)
        model = center + radius * np.exp(1j * (theta_res + delta))
    fig = Figure(figsize=(10.2, 5.6 if resonance is not None else 4.6))
    ax, swr_ax = fig.subplots(
        1, 2, gridspec_kw={"width_ratios": [1.1, 0.825], "wspace": 0.08}
    )
    if resonance is not None:
        fig.subplots_adjust(bottom=(4.6 * 0.11 + 1) / 5.6, top=(4.6 * 0.88 + 1) / 5.6)
    _draw_smith_chart(ax)
    _label_smith_chart(ax)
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
        (circle,) = ax.plot(
            center.real + radius * np.cos(theta),
            center.imag + radius * np.sin(theta),
            color=constants.COLOR_GREEN,
            linewidth=2,
            zorder=2,
        )
        circle.set_gid("resonance-circle")
        (hover_circle,) = ax.plot(
            center.real + radius * np.cos(theta),
            center.imag + radius * np.sin(theta),
            color="black", alpha=0, linewidth=24, zorder=20,
        )
        hover_circle.set_gid("resonance-hover-smith")
        dx, dy = radius * math.cos(theta_res), radius * math.sin(theta_res)
        (arrow,) = ax.plot(
            [center.real - dx, center.real + dx],
            [center.imag - dy, center.imag + dy],
            color=constants.COLOR_BLUE,
            linewidth=3,
            zorder=3,
        )
        arrow.set_gid("resonance-diameter")
        tip_x, tip_y = center.real + dx, center.imag + dy
        arrowhead = Polygon(
            [
                (tip_x, tip_y),
                (tip_x - 0.25 * dx + 0.12 * dy, tip_y - 0.25 * dy - 0.12 * dx),
                (tip_x - 0.25 * dx - 0.12 * dy, tip_y - 0.25 * dy + 0.12 * dx),
            ],
            closed=True,
            facecolor=constants.COLOR_BLUE,
            edgecolor="none",
            zorder=3,
        )
        arrowhead.set_gid("resonance-arrowhead")
        ax.add_patch(arrowhead)
        points = ax.scatter(
            corrected.real,
            corrected.imag,
            s=50,
            color=constants.COLOR_RED,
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
        bandwidth_khz = f"{bint / 1e3:.1f}".removesuffix(".0")
        bandwidth_fontsize = 18
        bandwidth_label = swr_ax.text(
            0.98,
            0.02,
            "$B_{\\mathrm{int}}$\n" + f"{bandwidth_khz} kHz",
            transform=swr_ax.transAxes
            + ScaledTranslation(0, -bandwidth_fontsize / (3 * 72), fig.dpi_scale_trans),
            ha="right",
            multialignment="right",
            va="bottom",
            fontsize=bandwidth_fontsize,
            zorder=6,
        )
        bandwidth_label.set_gid("resonance-bandwidth")
        magnitude = np.clip(np.abs(corrected), 0, 1 - 1e-12)
        measured_swr = np.clip((1 + magnitude) / (1 - magnitude), 1, 6)
        model_magnitude = np.clip(np.abs(model), 0, 1 - 1e-12)
        model_swr = np.clip((1 + model_magnitude) / (1 - model_magnitude), 1, 10)
        (curve,) = swr_ax.plot(
            f_dense / 1e6, model_swr, color=constants.COLOR_GREEN, linewidth=2, zorder=3
        )
        curve.set_gid("resonance-swr")
        (hover_swr,) = swr_ax.plot(
            f_dense / 1e6, model_swr,
            color="black", alpha=0, linewidth=24, zorder=20,
        )
        hover_swr.set_gid("resonance-hover-swr")
        marker = swr_ax.axvline(
            f_res / 1e6, color=constants.COLOR_BLUE, linewidth=2.4, zorder=4
        )
        marker.set_gid("resonance-frequency")
        points = swr_ax.scatter(
            grid / 1e6,
            measured_swr,
            s=50,
            color=constants.COLOR_RED,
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
        low, high = target_frequency_hz - bint / 2, target_frequency_hz + bint / 2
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
        impedance_ax = fig.add_axes(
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
        impedance_ax.set_gid("resonance-resistance-bar")
        tuning_ax.set_gid("resonance-tuning-bar")

        gamma_res = center + radius * np.exp(1j * theta_res)
        impedance_magnitude = (
            abs(50 * (1 + gamma_res) / (1 - gamma_res))
            if gamma_res != 1
            else math.inf
        )
        if math.isfinite(impedance_magnitude):
            impedance_ax.barh(
                0, impedance_magnitude - 50, left=50, height=0.8, color="#ff9900"
            )
            impedance_ax.axvline(50, color=constants.COLOR_BLACK, linewidth=1)
            impedance_ax.set_xlim(40, 60)
            impedance_ax.set_ylim(-0.5, 0.5)
            impedance_ax.set_yticks([])
            impedance_ax.set_xticks([40, 50, 60], ["40", "50", "60"])
            impedance_ax.set_title(f"|Z| = {impedance_magnitude:.1f} Ω", fontsize=18)
        else:
            impedance_ax.axis("off")
            impedance_ax.text(
                0.5,
                0.5,
                "|Z| unavailable",
                ha="center",
                va="center",
                transform=impedance_ax.transAxes,
                fontsize=18,
            )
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
                r"−0.5 $B_{\mathrm{int}}$",
                f"{target_frequency_hz / 1e6:.6f}",
                r"+0.5 $B_{\mathrm{int}}$",
            ],
        )
        frequency_difference = f"{(f_res - target_frequency_hz) / 1e6:+.6f}"
        tuning_ax.set_title(f"Δf = {frequency_difference.replace('-', '−')} MHz", fontsize=18)
        for bar_ax in (impedance_ax, tuning_ax):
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
    if resonance is not None:
        svg = _add_model_tooltips(
            svg, ax, swr_ax, center, radius, theta_res, f_res, bint, grid, corrected, measured_swr
        )
    return svg
