"""Acquire and export a calibrated fine-resolution one-port sweep."""

import asyncio
from collections.abc import Callable

import numpy as np
from resources.calibration_sweep import CalibrationMeasurement, SweepSegment
from resources.overview_scan_s1p import (
    F_START_HZ,
    F_STOP_HZ,
    outer_zoom_indexes,
    overview_grid,
)
from resources.sol_calibration import SolCalibration, apply_sol

from magloop_vna.vna import DeviceInfo, SweepResult, VnaDevice
from magloop_vna.vna_scan_peter import FileDataSource

ZOOM_AVERAGES = 10


class FineScanCancelled(Exception):
    """The user cancelled the fine-resolution scan."""


class DemoS1pDevice:
    def __init__(self, source: FileDataSource) -> None:
        self.source = source
        self.info = DeviceInfo(
            model="Demo VNA", protocol="demo", firmware_version=None, serial_number=None
        )

    async def initialize(self) -> str:
        return "Demo VNA"

    async def sweep(
        self, *, start_hz: int, stop_hz: int, points: int, timeout_s: float | None = None
    ) -> SweepResult:
        if (
            points < 2 or stop_hz <= start_hz
            or (stop_hz - start_hz) % (points - 1)
            or start_hz < self.source.f_min_hz or stop_hz > self.source.f_max_hz
        ):
            raise ValueError("Demo sweep is outside the recorded range or has an invalid grid.")
        step_hz = (stop_hz - start_hz) // (points - 1)
        frequencies = tuple(start_hz + i * step_hz for i in range(points))
        await asyncio.sleep(0)
        values = self.source.measure(np.asarray(frequencies, dtype=float))
        return SweepResult(frequencies, tuple(complex(value) for value in values))

    async def close(self) -> None:
        pass


def s1p_filename(value: str) -> str:
    filename = value.strip()
    if (
        not filename
        or filename in (".", "..")
        or any(char in '<>:"/\\|?*' or ord(char) < 32 for char in filename)
        or filename.endswith(".")
    ):
        raise ValueError("Enter a valid filename without path separators.")
    if not filename.lower().endswith(".s1p"):
        filename += ".s1p"
    return filename


def validate_fine_calibration(calibration: SolCalibration) -> None:
    frequencies = calibration.frequencies_hz
    if not frequencies or frequencies[0] > F_START_HZ or frequencies[-1] < F_STOP_HZ:
        raise ValueError("SOL calibration must cover 1.3–60 MHz.")


async def acquire_fine_scan(
    device: VnaDevice,
    calibration: SolCalibration,
    *,
    progress: Callable[[int, int, int], None],
    on_segment: Callable[[int, int, tuple[int, ...], tuple[complex, ...]], None],
    cancelled: Callable[[], bool],
    connected: Callable[[], bool],
) -> str:
    return await acquire_s1p_scan(
        device,
        calibration,
        overview_grid(),
        progress=progress,
        on_segment=on_segment,
        cancelled=cancelled,
        connected=connected,
    )


async def acquire_s1p_scan(
    device: VnaDevice,
    calibration: SolCalibration | None,
    segments: tuple[SweepSegment, ...],
    *,
    zoom_segments: tuple[SweepSegment, ...] = (),
    comments: tuple[str, ...] = (),
    progress: Callable[[int, int, int], None],
    on_segment: Callable[[int, int, tuple[int, ...], tuple[complex, ...]], None],
    cancelled: Callable[[], bool],
    connected: Callable[[], bool],
) -> str:
    if isinstance(device, DemoS1pDevice):
        if calibration is not None:
            raise ValueError("Demo S11 values are already calibrated.")
    elif calibration is None:
        raise ValueError("A SOL calibration is required for a VNA scan.")
    else:
        validate_fine_calibration(calibration)
    if zoom_segments and len(zoom_segments) != 2:
        raise ValueError("A zoom scan requires inner and outer segments.")
    outer_indexes = outer_zoom_indexes(zoom_segments[0], zoom_segments[1]) if zoom_segments else ()
    if zoom_segments and (zoom_segments[0] == zoom_segments[1] or not outer_indexes):
        raise ValueError("The outer zoom scan has no distinct points within the scan range.")
    measurement_segments = (*zoom_segments, *segments)
    completed_segments: dict[SweepSegment, tuple[tuple[int, ...], tuple[complex, ...]]] = {}
    total = len(segments) + len(zoom_segments) * ZOOM_AVERAGES
    completed = 0
    for index, segment in enumerate(measurement_segments):
        expected = tuple(segment.start_hz + segment.step_hz * point for point in range(segment.points))
        repetitions = ZOOM_AVERAGES if index < len(zoom_segments) else 1
        sums = [0j] * segment.points
        for repetition in range(1, repetitions + 1):
            if cancelled():
                raise FineScanCancelled()
            if not connected():
                raise RuntimeError("VNA or calibration changed during the fine scan.")
            progress(completed + 1, total, segment.start_hz)
            result = await device.sweep(
                start_hz=expected[0], stop_hz=expected[-1], points=segment.points,
            )
            if cancelled():
                raise FineScanCancelled()
            if not connected():
                raise RuntimeError("VNA or calibration changed during the fine scan.")
            if result.frequency_hz != expected:
                raise ValueError(f"VNA returned an unexpected frequency grid for segment {index + 1}.")
            corrected = (
                result.s11_raw if calibration is None
                else apply_sol(calibration, CalibrationMeasurement(result.frequency_hz, result.s11_raw))
            )
            sums = [total_value + value for total_value, value in zip(sums, corrected, strict=True)]
            averaged = tuple(value / repetition for value in sums)
            completed += 1
            if zoom_segments and index == 1:
                displayed_frequencies = tuple(expected[i] for i in outer_indexes)
                displayed_values = tuple(averaged[i] for i in outer_indexes)
            else:
                displayed_frequencies = expected
                displayed_values = averaged
            on_segment(completed, total, displayed_frequencies, displayed_values)
        completed_segments[segment] = displayed_frequencies, displayed_values
    lines = [
        "! https://petermaerki.github.io/magloop_vna/",
        f"! Download {'zoom' if zoom_segments else 'fine'}.s1p",
        "! SOL-corrected S11.",
    ]
    if isinstance(device, DemoS1pDevice):
        lines.append("! DEMO: interpolated recorded data; not a new VNA measurement.")
    if zoom_segments:
        if isinstance(device, DemoS1pDevice):
            lines.append(
                f"! Zoom scan: each linear sweep evaluated {ZOOM_AVERAGES} times from the same recording."
            )
        else:
            lines.append(f"! Zoom scan: each linear sweep averaged {ZOOM_AVERAGES} times.")
        for name, segment in zip(("Inner", "Outer"), zoom_segments, strict=True):
            stop_hz = segment.start_hz + segment.step_hz * (segment.points - 1)
            lines.append(
                f"! {name} sweep: {segment.start_hz} to {stop_hz} Hz, {segment.points} points."
            )
        lines.append(f"! Coarse scan: {len(segments)} linear sweeps; overlapping points omitted.")
        for index, segment in enumerate(segments, start=1):
            stop_hz = segment.start_hz + segment.step_hz * (segment.points - 1)
            lines.append(
                f"! Coarse sweep {index}: {segment.start_hz} to {stop_hz} Hz, "
                f"{segment.points} points, step {segment.step_hz} Hz."
            )
    else:
        lines.append(f"! Fine scan: {len(segments)} linear sweeps; endpoints follow an inverse-frequency grid.")
    for comment in comments:
        clean = " ".join("".join(c if c.isprintable() else " " for c in comment).split())
        lines.append(f"! {clean.encode('ascii', 'backslashreplace').decode('ascii')}")
    lines.append("# HZ S RI R 50")
    points = sorted(
        (
            (frequency, value)
            for frequencies, values in completed_segments.values()
            for frequency, value in zip(frequencies, values, strict=True)
        ),
        key=lambda point: point[0],
    )
    if any(a[0] >= b[0] for a, b in zip(points, points[1:], strict=False)):
        raise ValueError("The S1P scan contains duplicate frequencies.")
    lines.extend(f"{frequency} {value.real:.17g} {value.imag:.17g}" for frequency, value in points)
    return "\n".join(lines) + "\n"
