"""Acquire and export a calibrated fine-resolution one-port sweep."""

from collections.abc import Callable

from resources.calibration_sweep import CalibrationMeasurement
from resources.overview_scan_s1p import F_START_HZ, F_STOP_HZ, overview_grid
from resources.sol_calibration import SolCalibration, apply_sol

from magloop_vna.vna import VnaDevice


class FineScanCancelled(Exception):
    """The user cancelled the fine-resolution scan."""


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
    validate_fine_calibration(calibration)
    segments = overview_grid()
    lines = ["# HZ S RI R 50"]
    for index, segment in enumerate(segments):
        if cancelled():
            raise FineScanCancelled()
        if not connected():
            raise RuntimeError("VNA or calibration changed during the fine scan.")
        expected = tuple(segment.start_hz + segment.step_hz * point for point in range(segment.points))
        progress(index + 1, len(segments), segment.start_hz)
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
        on_segment(index + 1, len(segments), expected, corrected)
        lines.extend(
            f"{frequency} {value.real:.17g} {value.imag:.17g}"
            for frequency, value in zip(expected, corrected, strict=True)
        )
    return "\n".join(lines) + "\n"
