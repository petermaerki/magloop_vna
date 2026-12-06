"""Adapt the resonance scanner to asynchronous, calibrated Web Serial sweeps."""

import math
from dataclasses import replace

import numpy as np
from resources import constants
from resources.calibration_sweep import CalibrationMeasurement, SweepSegment
from resources.sol_calibration import SolCalibration, apply_sol

from magloop_vna import vna_scan_peter as scanner
from magloop_vna.utils import SweepConfig, grid


class _CalibrationBounds(scanner.DataSource):
    def __init__(self, calibration: SolCalibration) -> None:
        self._frequencies = calibration.frequencies_hz

    @property
    def f_min_hz(self) -> float:
        return float(self._frequencies[0])

    @property
    def f_max_hz(self) -> float:
        return float(self._frequencies[-1])

    def measure(self, freqs_hz: np.ndarray) -> np.ndarray:
        raise NotImplementedError("Web Serial measurements are asynchronous")


class ResonanceSearch(scanner.ResonanceScanner):
    def __init__(
        self, calibration: SolCalibration | None, *, source: scanner.DataSource | None = None
    ) -> None:
        if (calibration is None) == (source is None):
            raise ValueError("Provide either a calibration or a calibrated data source")
        for name in (
            "STEP_RATIO_INITIAL",
            "F_MIN_HZ",
            "F_MAX_HZ",
            "ZOOM_PTS_MIN",
            "ZOOM_PTS_MAX",
            "_ZOOM_REFINEMENT_FACTOR",
            "_ZOOM_POINTS_PER_BLOADED",
            "GOOD_PTS_MIN",
            "GOOD_PTS_MAX",
            "GOOD_PTS",
            "MIN_STEP_RATIO",
            "_CIRCLE_MIN_PTS",
            "_ARC_TAN",
            "_BLOADED_SAFETY",
        ):
            setattr(scanner, name, getattr(constants, name))
        self._calibration = calibration
        self._pending_measurement: tuple[SweepConfig, np.ndarray, np.ndarray] | None = (
            None
        )
        self._config: SweepConfig | None = None
        self._frequencies: tuple[int, ...] | None = None
        self._initial_step_ratio = constants.STEP_RATIO_INITIAL
        bounds = _CalibrationBounds(calibration) if calibration is not None else source
        assert bounds is not None
        super().__init__(bounds, pts=constants.GOOD_PTS)
        if self._f_lo >= self._f_hi:
            raise ValueError("Resonance search range does not overlap the calibration")

    def set_initial_step_ratio(self, value: float) -> None:
        if not math.isfinite(value) or not constants.MIN_STEP_RATIO <= value <= constants.MAX_STEP_RATIO:
            raise ValueError(
                f"Initial step ratio must be between {constants.MIN_STEP_RATIO} and {constants.MAX_STEP_RATIO}"
            )
        self._initial_step_ratio = value

    def _reset(self) -> None:
        super()._reset()
        self._step_ratio = self._initial_step_ratio

    def next_segments(self) -> tuple[SweepSegment, ...]:
        if self.state == scanner.ScanState.INITIAL_SCAN:
            self._reset()
        if self.state == scanner.ScanState.PARK_SCAN:
            start = scanner.PARK_START_HZ
            stop = scanner.PARK_STOP_HZ
            points = scanner.PARK_POINTS
            step = (stop - start) // (points - 1)
            segment = SweepSegment(start, step, points)
            self._config = SweepConfig(
                segments=1,
                points_per_segment=points,
                segment_starts=[float(start)],
                segment_stops=[float(stop)],
                step_ratio_actual=1 + step / start,
            )
            self._frequencies = tuple(start + i * step for i in range(points))
            return (segment,)
        if not (
            math.isfinite(self._f_lo)
            and math.isfinite(self._f_hi)
            and self._f_lo < self._f_hi
            and math.isfinite(self._step_ratio)
            and self._step_ratio > 1
        ):
            raise ValueError("Invalid resonance search frequency range or resolution")
        low, high = math.ceil(self._f_lo), math.floor(self._f_hi)
        if self.state == scanner.ScanState.GOOD_SCAN:
            points = self._pts
            if high - low < points - 1:
                raise ValueError(
                    f"Cannot fit {points} whole-Hz points in resonance range "
                    f"{self._f_lo:.3f}-{self._f_hi:.3f} Hz"
                )
            step = (high - low) // (points - 1)
            first = low + (high - low - step * (points - 1)) // 2
            last = first + step * (points - 1)
            segments = [SweepSegment(first, step, points)]
            cfg = SweepConfig(
                segments=1,
                points_per_segment=points,
                segment_starts=[float(first)],
                segment_stops=[float(last)],
                step_ratio_actual=(last / first) ** (1 / (points - 1)),
            )
        else:
            cfg = grid(self._f_lo, self._f_hi, self._step_ratio)
            if cfg.segments == 1 and cfg.points_per_segment > high - low + 1:
                points = high - low + 1
                if points < 4:
                    raise ValueError(
                        f"Resonance range {self._f_lo:.3f}-{self._f_hi:.3f} Hz "
                        "contains fewer than 4 whole-Hz frequencies"
                    )
                cfg = replace(
                    cfg,
                    points_per_segment=points,
                    segment_starts=[float(low)],
                    segment_stops=[float(high)],
                    step_ratio_actual=(high / low) ** (1 / (points - 1)),
                )
            segments = []
            for i, (start, stop) in enumerate(
                zip(cfg.segment_starts, cfg.segment_stops, strict=True)
            ):
                minimum = (
                    segments[-1].start_hz
                    + segments[-1].step_hz * (segments[-1].points - 1)
                    + 1
                    if segments
                    else low
                )
                first = max(minimum, round(start))
                step = round((stop - start) / (cfg.points_per_segment - 1))
                if i == len(cfg.segment_starts) - 1:
                    step = min(step, (high - minimum) // (cfg.points_per_segment - 1))
                    first = high - step * (cfg.points_per_segment - 1)
                segments.append(SweepSegment(first, step, cfg.points_per_segment))
        frequencies = tuple(
            part.start_hz + i * part.step_hz
            for part in segments
            for i in range(part.points)
        )
        if (
            not frequencies
            or frequencies[0] < low
            or frequencies[-1] > high
            or any(
                part.step_hz <= 0 or not 2 <= part.points <= 101 for part in segments
            )
            or any(a >= b for a, b in zip(frequencies, frequencies[1:], strict=False))
        ):
            raise ValueError("Resonance sweep cannot be represented in whole Hz")
        self._config = cfg
        self._frequencies = frequencies
        return tuple(segments)

    def process(self, measurement: CalibrationMeasurement) -> scanner.ScanResult:
        if self._config is None:
            raise RuntimeError("Resonance scan was not planned")
        if measurement.frequencies_hz != self._frequencies:
            raise ValueError("Resonance measurement does not match the planned sweep")
        corrected = (
            apply_sol(self._calibration, measurement)
            if self._calibration is not None else measurement.s11_raw
        )
        self._pending_measurement = (
            self._config,
            np.asarray(measurement.frequencies_hz, dtype=float),
            np.asarray(corrected, dtype=complex),
        )
        try:
            return self.step()
        finally:
            self._pending_measurement = None
            self._config = None
            self._frequencies = None

    def _measure(self) -> tuple[SweepConfig, np.ndarray, np.ndarray]:
        if self._pending_measurement is None:
            raise RuntimeError("No complete resonance measurement is available")
        return self._pending_measurement
