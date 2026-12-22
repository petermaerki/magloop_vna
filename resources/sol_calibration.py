"""Calculate and apply frequency-dependent one-port SOL calibration."""

import math
from bisect import bisect_left
from dataclasses import dataclass

from resources.calibration_sweep import CalibrationMeasurement

_RELATIVE_TOLERANCE = 1e-12


@dataclass(frozen=True)
class SolCalibration:
    frequencies_hz: tuple[int, ...]
    ed: tuple[complex, ...]
    es: tuple[complex, ...]
    er: tuple[complex, ...]


def _finite(value: complex) -> bool:
    return (
        math.isfinite(value.real)
        and math.isfinite(value.imag)
        and math.isfinite(math.hypot(value.real, value.imag))
    )


def validate_measurement(measurement: CalibrationMeasurement) -> None:
    frequencies = measurement.frequencies_hz
    if (
        len(frequencies) < 2
        or len(frequencies) != len(measurement.s11_raw)
        or any(not math.isfinite(f) or f <= 0 for f in frequencies)
        or any(a >= b for a, b in zip(frequencies, frequencies[1:], strict=False))
    ):
        raise ValueError("Invalid frequency grid or measurement length")
    if any(not _finite(value) for value in measurement.s11_raw):
        raise ValueError("S11 measurement contains non-finite values")


def calculate_sol(
    short: CalibrationMeasurement,
    open_: CalibrationMeasurement,
    load: CalibrationMeasurement,
) -> SolCalibration:
    for measurement in (short, open_, load):
        validate_measurement(measurement)
    if (
        short.frequencies_hz != open_.frequencies_hz
        or short.frequencies_hz != load.frequencies_hz
    ):
        raise ValueError("Calibration standards must use the same frequency grid")

    ed_values, es_values, er_values = [], [], []
    for frequency, s, o, d in zip(
        short.frequencies_hz, short.s11_raw, open_.s11_raw, load.s11_raw, strict=True
    ):
        difference = o - s
        if not _finite(difference) or abs(difference) <= _RELATIVE_TOLERANCE * max(
            1.0, abs(o), abs(s), abs(d)
        ):
            raise ValueError(f"Unstable OPEN/SHORT separation at {frequency} Hz")
        es = (o + s - 2 * d) / difference
        open_delta = o - d
        er = open_delta * (1 - es)
        if (
            not _finite(es)
            or not _finite(open_delta)
            or not _finite(er)
            or abs(er) <= _RELATIVE_TOLERANCE * max(1.0, abs(open_delta))
        ):
            raise ValueError(f"Unstable calibration coefficients at {frequency} Hz")
        ed_values.append(d)
        es_values.append(es)
        er_values.append(er)
    return SolCalibration(
        short.frequencies_hz, tuple(ed_values), tuple(es_values), tuple(er_values)
    )


def apply_sol(
    calibration: SolCalibration, measurement: CalibrationMeasurement
) -> tuple[complex, ...]:
    validate_measurement(measurement)
    return tuple(
        apply_sol_point(calibration, frequency, raw)
        for frequency, raw in zip(
            measurement.frequencies_hz, measurement.s11_raw, strict=True
        )
    )


def apply_sol_point(calibration: SolCalibration, frequency: int, raw: complex) -> complex:
    if not math.isfinite(frequency) or frequency <= 0 or not _finite(raw):
        raise ValueError("Invalid frequency or S11 measurement")
    frequencies = calibration.frequencies_hz
    if frequency < frequencies[0] or frequency > frequencies[-1]:
        raise ValueError(f"Frequency {frequency} Hz is outside the calibration range")
    index = bisect_left(frequencies, frequency)
    if frequencies[index] == frequency:
        ed, es, er = (
            calibration.ed[index],
            calibration.es[index],
            calibration.er[index],
        )
    else:
        fraction = (frequency - frequencies[index - 1]) / (
            frequencies[index] - frequencies[index - 1]
        )
        ed, es, er = (
            coefficients[index - 1] * (1 - fraction)
            + coefficients[index] * fraction
            for coefficients in (calibration.ed, calibration.es, calibration.er)
        )
    delta = raw - ed
    tracking = es * delta
    denominator = er + tracking
    if (
        not _finite(delta)
        or not _finite(tracking)
        or not _finite(denominator)
        or abs(denominator)
        <= _RELATIVE_TOLERANCE * max(abs(er), abs(tracking), 1e-12)
    ):
        raise ValueError(f"Unstable S11 correction at {frequency} Hz")
    corrected = delta / denominator
    if not _finite(corrected):
        raise ValueError(f"Non-finite S11 correction at {frequency} Hz")
    return corrected
