"""Acquire and export a calibrated fine-resolution one-port sweep."""

from collections.abc import Callable

from resources.calibration_sweep import (
    CalibrationMeasurement,
    SweepSegment,
    logarithmic_segments,
)
from resources.sol_calibration import SolCalibration, apply_sol

from magloop_vna.vna import VnaDevice

START_HZ = 500_000
STOP_HZ = 60_000_000
SEGMENTS = 230
POINTS_PER_SEGMENT = 101


class FineScanCancelled(Exception):
    """The user cancelled the fine-resolution scan."""


def fine_grid() -> tuple[SweepSegment, ...]:
    return logarithmic_segments(START_HZ, STOP_HZ, SEGMENTS, POINTS_PER_SEGMENT)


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
    if not frequencies or frequencies[0] > START_HZ or frequencies[-1] < STOP_HZ:
        raise ValueError("SOL calibration must cover 0.5–60 MHz.")


async def acquire_fine_scan(
    device: VnaDevice,
    calibration: SolCalibration,
    *,
    progress: Callable[[int, int], None],
    cancelled: Callable[[], bool],
    connected: Callable[[], bool],
) -> str:
    validate_fine_calibration(calibration)
    segments = fine_grid()
    lines = ["# HZ S RI R 50"]
    for index, segment in enumerate(segments):
        if cancelled():
            raise FineScanCancelled()
        if not connected():
            raise RuntimeError("VNA or calibration changed during the fine scan.")
        expected = tuple(segment.start_hz + segment.step_hz * point for point in range(segment.points))
        result = await device.sweep(
            start_hz=expected[0], stop_hz=expected[-1], points=segment.points,
        )
        if cancelled():
            raise FineScanCancelled()
        if not connected():
            raise RuntimeError("VNA or calibration changed during the fine scan.")
        if result.frequency_hz != expected:
            raise ValueError(f"VNA returned an unexpected frequency grid for segment {index + 1}.")
        corrected = apply_sol(calibration, CalibrationMeasurement(result.frequency_hz, result.s11_raw))
        lines.extend(
            f"{frequency} {value.real:.17g} {value.imag:.17g}"
            for frequency, value in zip(expected, corrected, strict=True)
        )
        progress(index + 1, len(segments))
    return "\n".join(lines) + "\n"
