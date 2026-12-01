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

from magloop_vna.dataclasses_SAA2 import SweepData
from magloop_vna.serial_log import SERIAL_LOG
from magloop_vna.vna_init_web import (
    FIFO_PREPARE_COMMAND,
    FIFO_START_COMMAND,
    SWEEP_DATAPOINT_SIZE,
)

if TYPE_CHECKING:
    from magloop_vna.dataclasses_SAA2 import SweepDatapoint
    from magloop_vna.serial_web import WebSerial

SEGMENTS = 10
POINTS_PER_SEGMENT = 33
MAX_FIFO_SWEEPS = 3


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

    def fail_pending(self, message: str) -> None:
        request = self._pending
        self._pending = None
        if request is not None and not request.done():
            request.set_exception(RuntimeError(message))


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

    ratio = (stop / start) ** (1 / (SEGMENTS * POINTS_PER_SEGMENT - 1))
    segments = []
    for index in range(SEGMENTS):
        first = round(start * ratio ** (index * POINTS_PER_SEGMENT))
        last = round(start * ratio ** (index * POINTS_PER_SEGMENT + POINTS_PER_SEGMENT - 1))
        step = round((last - first) / (POINTS_PER_SEGMENT - 1))
        if index == SEGMENTS - 1:
            first = stop - step * (POINTS_PER_SEGMENT - 1)
        segments.append(SweepSegment(first, step))

    frequencies = tuple(
        segment.start_hz + segment.step_hz * index
        for segment in segments
        for index in range(POINTS_PER_SEGMENT)
    )
    if (
        frequencies[0] != start
        or frequencies[-1] != stop
        or any(segment.start_hz <= 0 or segment.step_hz <= 0 for segment in segments)
        or any(
            b <= a or b / a > F_CALIBRATION_STEP
            for a, b in zip(frequencies, frequencies[1:], strict=False)
        )
    ):
        raise IncompleteSweepError(
            "The 10 x 33 calibration grid cannot satisfy the configured frequency range and step ratio"
        )
    return tuple(segments)


async def run_calibration_segment(
    serial: "WebSerial", segment: SweepSegment
) -> CalibrationMeasurement:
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
    await serial.write(command)
    await serial.write(FIFO_PREPARE_COMMAND)
    await serial.write(FIFO_START_COMMAND)
    seen: dict[int, SweepDatapoint] = {}
    for attempt in range(MAX_FIFO_SWEEPS):
        await serial.write(bytes((0x18, 0x30, points)))
        payload = await serial.read_exactly(points * SWEEP_DATAPOINT_SIZE, timeout=30)
        for point in SweepData.factory(payload):
            if not 0 <= point.freq_index < points:
                raise ValueError(f"Invalid VNA frequency index: {point.freq_index}")
            seen[point.freq_index] = point
        if len(seen) == points:
            return calibration_measurement(list(seen.values()), start, step, points)
        missing = sorted(set(range(points)) - seen.keys())
        if attempt + 1 < MAX_FIFO_SWEEPS:
            SERIAL_LOG.comment(
                f"VNA segment at {start} Hz missing frequency indices {missing}; "
                "reading more FIFO records"
            )
    raise ValueError(
        f"Sweep at {start} Hz missing frequency indices {missing} "
        f"after {MAX_FIFO_SWEEPS} FIFO reads"
    )
