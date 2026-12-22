"""Configure and read the NanoVNA calibration frequency grid."""

import asyncio
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from resources.constants import (
    F_CALIBRATION_MAX_HZ,
    F_CALIBRATION_MIN_HZ,
    F_CALIBRATION_STEP,
)
from resources.vna_support import binary_v2_discarded_points

from magloop_vna.dataclasses_SAA2 import SweepData
from magloop_vna.serial_log import SERIAL_LOG
from magloop_vna.vna_init_web import (
    FIFO_PREPARE_COMMAND,
    FIFO_START_COMMAND,
    SWEEP_DATAPOINT_SIZE,
)

if TYPE_CHECKING:
    from magloop_vna.dataclasses_SAA2 import SweepDatapoint
    from magloop_vna.vna import AsyncSerialTransport

# 20261208 Peter: Calibration 10 segmente zu je 33 Punkten: das reichte bei weitem nicht. Bei 6m war die Resonanz voellig zackig.
CALIBRATION_SEGMENTS = 60
CALIBRATION_POINTS_PER_SEGMENT = 101
MAX_FIFO_READS = 3
DISCARDED_FIFO_POINTS = binary_v2_discarded_points(None)
PROTOCOL_WRITE_DELAY_S = 0.05
PROTOCOL_SETUP_WRITES = 3
PROTOCOL_FIFO_READ_WRITES = 1


@dataclass(frozen=True)
class SweepSegment:
    start_hz: int
    step_hz: int
    points: int = 33


@dataclass(frozen=True)
class CalibrationMeasurement:
    frequencies_hz: tuple[int, ...]
    s11_raw: tuple[complex, ...]


class IncompleteSweepError(ValueError):
    """The FIFO response was complete but did not contain every frequency."""


class CalibrationCancelled(Exception):
    """A calibration measurement was cancelled between segments."""


async def _write_protocol_command(
    serial: "AsyncSerialTransport", command: bytes
) -> None:
    # Match NanoVNA Saver's 50 ms pacing; tight writes can leave stale V2 FIFO records.
    await serial.write(command)
    await asyncio.sleep(PROTOCOL_WRITE_DELAY_S)


def calibration_measurement(
    sweep: "Sequence[SweepDatapoint]", start: int, step: int, points: int
) -> CalibrationMeasurement:
    ordered = sorted(sweep, key=lambda point: point.freq_index)
    if [point.freq_index for point in ordered] != list(range(points)):
        raise ValueError("Sweep does not contain every calibration frequency")
    return CalibrationMeasurement(
        frequencies_hz=tuple(start + step * index for index in range(points)),
        s11_raw=tuple(point.s11_raw for point in ordered),
    )


class CalibrationCapture:
    def __init__(self) -> None:
        self._pending: asyncio.Future[CalibrationMeasurement] | None = None

    def request(self) -> asyncio.Future[CalibrationMeasurement]:
        if self._pending is not None and not self._pending.done():
            raise RuntimeError("A calibration measurement is already in progress")
        self._pending = asyncio.get_running_loop().create_future()
        return self._pending

    def begin_sweep(self) -> asyncio.Future[CalibrationMeasurement] | None:
        return self._pending

    def complete_sweep(
        self,
        request: asyncio.Future[CalibrationMeasurement] | None,
        measurement: CalibrationMeasurement,
    ) -> None:
        if request is not None and request is self._pending:
            self._pending = None
            if not request.done():
                request.set_result(measurement)

    def cancel_sweep(self, request: asyncio.Future[CalibrationMeasurement]) -> None:
        if request is self._pending:
            self._pending = None
            if not request.done():
                request.set_exception(CalibrationCancelled("Calibration cancelled."))

    def fail_pending(self, message: str) -> None:
        request = self._pending
        self._pending = None
        if request is not None and not request.done():
            request.set_exception(RuntimeError(message))


def logarithmic_segments(
    start: int, stop: int, segment_count: int, points_per_segment: int
) -> tuple[SweepSegment, ...]:
    if not 0 < start < stop < 2**64 or segment_count < 1 or points_per_segment < 2:
        raise ValueError("Invalid logarithmic sweep grid")
    ratio = (stop / start) ** (1 / (segment_count * points_per_segment - 1))
    segments = []
    for index in range(segment_count):
        first = round(start * ratio ** (index * points_per_segment))
        last = round(
            start * ratio ** (index * points_per_segment + points_per_segment - 1)
        )
        step = round((last - first) / (points_per_segment - 1))
        if index == segment_count - 1:
            first = stop - step * (points_per_segment - 1)
        segments.append(SweepSegment(first, step, points_per_segment))

    frequencies = tuple(
        segment.start_hz + segment.step_hz * index
        for segment in segments
        for index in range(points_per_segment)
    )
    if (
        frequencies[0] != start
        or frequencies[-1] != stop
        or any(segment.start_hz <= 0 or segment.step_hz <= 0 for segment in segments)
        or any(b <= a for a, b in zip(frequencies, frequencies[1:], strict=False))
    ):
        raise IncompleteSweepError(
            "The logarithmic grid cannot be represented without duplicate frequencies"
        )
    return tuple(segments)


def calibration_grid() -> tuple[SweepSegment, ...]:
    values = (F_CALIBRATION_MIN_HZ, F_CALIBRATION_MAX_HZ)
    if any(
        not isinstance(value, (int, float))
        or (isinstance(value, float) and not value.is_integer())
        for value in values
    ):
        raise ValueError("Calibration frequencies must be whole numbers of Hz")
    start, stop = (int(value) for value in values)
    if not 0 < start < stop < 2**64:
        raise ValueError("Invalid calibration frequency range")
    if (
        not isinstance(F_CALIBRATION_STEP, (int, float))
        or not math.isfinite(F_CALIBRATION_STEP)
        or F_CALIBRATION_STEP <= 1
    ):
        raise ValueError("Calibration step ratio must be finite and greater than 1")

    segments = logarithmic_segments(
        start, stop, CALIBRATION_SEGMENTS, CALIBRATION_POINTS_PER_SEGMENT
    )
    frequencies = tuple(
        segment.start_hz + segment.step_hz * index
        for segment in segments
        for index in range(CALIBRATION_POINTS_PER_SEGMENT)
    )
    if any(
        b / a > F_CALIBRATION_STEP
        for a, b in zip(frequencies, frequencies[1:], strict=False)
    ):
        raise IncompleteSweepError(
            "The 10 x 33 calibration grid cannot satisfy the configured frequency range and step ratio"
        )
    return segments


async def run_calibration_segment(
    serial: "AsyncSerialTransport",
    segment: SweepSegment,
    *,
    timeout_s: float = 30.0,
    model_key: str | None = None,
) -> CalibrationMeasurement:
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not math.isfinite(timeout_s)
        or timeout_s <= 0
    ):
        raise ValueError("timeout_s must be a finite positive number")
    start, step, points = segment.start_hz, segment.step_hz, segment.points
    command = (
        b"\x23\x00"
        + start.to_bytes(8, "little")
        + b"\x23\x10"
        + step.to_bytes(8, "little")
        + b"\x21\x20"
        + points.to_bytes(2, "little")
        + b"\x21\x22\x01\x00"
    )
    await _write_protocol_command(serial, command)
    await _write_protocol_command(serial, FIFO_PREPARE_COMMAND)
    await _write_protocol_command(serial, FIFO_START_COMMAND)
    # After a sweep change the FIFO can contain old values with new indexes.
    # Keep the workaround except on the tested Plus4 hardware class.
    # See saa2_20261206_beobachtung.md for measurements and limitations.
    discarded = binary_v2_discarded_points(model_key)
    if discarded:
        await _write_protocol_command(serial, bytes((0x18, 0x30, discarded)))
        await serial.read_exactly(discarded * SWEEP_DATAPOINT_SIZE, timeout=timeout_s)
    seen: dict[int, SweepDatapoint] = {}
    observed_invalid_indices: set[int] = set()
    missing: list[int] = list(range(points))
    for attempt in range(MAX_FIFO_READS):
        invalid_indices: set[int] = set()
        duplicate_indices: set[int] = set()
        await _write_protocol_command(serial, bytes((0x18, 0x30, points)))
        payload = await serial.read_exactly(
            points * SWEEP_DATAPOINT_SIZE,
            timeout=timeout_s,
        )
        for point in SweepData.factory(payload):
            index = point.freq_index
            if not 0 <= index < points:
                invalid_indices.add(index)
                continue
            if index in seen:
                duplicate_indices.add(index)
            else:
                seen[index] = point
            if len(seen) == points:
                return calibration_measurement(list(seen.values()), start, step, points)
        missing = sorted(set(range(points)) - seen.keys())
        observed_invalid_indices.update(invalid_indices)
        if attempt + 1 < MAX_FIFO_READS:
            ignored = (
                f"; ignored out-of-range indexes {sorted(invalid_indices)}"
                if invalid_indices
                else ""
            )
            repeated = (
                f"; repeated indexes {sorted(duplicate_indices)}"
                if duplicate_indices
                else ""
            )
            SERIAL_LOG.comment(
                f"VNA segment at {start} Hz attempt {attempt + 1} returned "
                f"missing indexes {missing}{ignored}{repeated}; "
                "reading the next FIFO batch"
            )
    if observed_invalid_indices:
        raise ValueError(
            f"Sweep at {start} Hz received invalid VNA frequency indexes "
            f"{sorted(observed_invalid_indices)}; missing frequency indexes "
            f"{missing} after {MAX_FIFO_READS} FIFO reads"
        )
    raise ValueError(
        f"Sweep at {start} Hz missing frequency indices {missing} "
        f"after {MAX_FIFO_READS} FIFO reads"
    )
