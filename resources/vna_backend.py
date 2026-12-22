"""VNA connection factory for binary-V2 and text-shell devices."""

from __future__ import annotations

import asyncio
import math

from resources.calibration_sweep import (
    CalibrationMeasurement,
    MAX_FIFO_READS,
    PROTOCOL_FIFO_READ_WRITES,
    PROTOCOL_SETUP_WRITES,
    PROTOCOL_WRITE_DELAY_S,
    SweepSegment,
    run_calibration_segment,
)
from resources.vna_identity import read_vna_identity
from resources.vna_support import get_vna_device_profile
from resources.vna_text_shell import connect_text_shell_device

from magloop_vna.vna import (
    AsyncSerialTransport,
    DeviceInfo,
    SweepResult,
    VnaCapabilities,
    VnaDevice,
)
from magloop_vna.vna_init_web import run_init_sequence

_MAX_U64 = 2**64 - 1
_MAX_POINTS = 2**16 - 1
_DEFAULT_READ_TIMEOUT_S = 30.0
_SWEEP_TIMEOUT_PER_POINT_S = 0.1


class UnsupportedVnaProtocolError(ValueError):
    """The selected device does not speak a supported VNA protocol."""


class UnsupportedSweepError(ValueError):
    """The requested sweep cannot be represented or exceeds known capabilities."""


class VnaSweepTimeoutError(TimeoutError):
    """A sweep did not complete before its timeout."""


class VnaInitializationTimeoutError(TimeoutError):
    """VNA initialization did not complete before its timeout."""


class VnaNotReadyError(RuntimeError):
    """The VNA cannot safely perform another sweep in its current state."""


async def connect_vna(serial: AsyncSerialTransport) -> VnaDevice:
    """Identify an already-open serial transport and return its protocol driver."""
    try:
        await serial.write(b"\r")
        initial_response = await serial.read_exactly(1)
    except TimeoutError as error:
        raise TimeoutError(f"VNA protocol probe timed out: {error}") from error

    if initial_response != b"2":
        try:
            return await connect_text_shell_device(serial, initial_response)
        except TimeoutError as error:
            raise TimeoutError(
                f"VNA text-shell identification timed out: {error}"
            ) from error
        except ValueError as error:
            raise UnsupportedVnaProtocolError(
                f"Selected device is not supported: {error}"
            ) from error

    try:
        identity = await read_vna_identity(serial, initial_response=initial_response)
    except TimeoutError as error:
        raise TimeoutError(f"VNA identity probe timed out: {error}") from error
    except ValueError as error:
        raise UnsupportedVnaProtocolError(
            f"Selected device is not supported: {error}"
        ) from error

    if identity.protocol_family != "binary-v2":
        raise UnsupportedVnaProtocolError(
            f"Unsupported VNA protocol family: {identity.protocol_family}"
        )
    profile = get_vna_device_profile(identity.model_key)
    info = DeviceInfo(
        model=(
            profile.name
            if profile is not None
            else f"{identity.protocol_family} compatible device (exact model unknown)"
        ),
        protocol=identity.protocol_family,
        firmware_version=identity.firmware,
        serial_number=identity.serial_number,
        model_key=identity.model_key,
        variant=identity.variant,
        protocol_version=identity.protocol_version,
        hardware_revision=(
            "2.2.0"
            if identity.model_key == "litevna64"
            else (
                f"2.0.{identity.hardware_revision}"
                if identity.hardware_revision is not None
                else None
            )
        ),
        capabilities=VnaCapabilities(
            minimum_frequency_hz=(
                profile.minimum_frequency_hz if profile is not None else None
            ),
            maximum_frequency_hz=(
                profile.maximum_frequency_hz if profile is not None else None
            ),
            maximum_points=(
                profile.maximum_points if profile is not None else _MAX_POINTS
            ),
            requires_usb_mode_exit_after_sweep=(
                profile.requires_usb_mode_exit_after_sweep
                if profile is not None
                else False
            ),
        ),
    )
    return BinaryV2Device(serial, info)


class BinaryV2Device:
    def __init__(self, serial: AsyncSerialTransport, info: DeviceInfo) -> None:
        self._serial = serial
        self._info = info
        self._initialized = False
        self._closed = False
        self._synchronized = True

    @property
    def info(self) -> DeviceInfo:
        return self._info

    async def initialize(self) -> str:
        if self._closed:
            raise VnaNotReadyError("VNA is disconnected; reconnect before using it")
        if not self._synchronized:
            raise VnaNotReadyError(
                "VNA response state is uncertain after a communication failure; "
                "reconnect before initializing"
            )
        try:
            answers = await run_init_sequence(self._serial)
        except TimeoutError as error:
            self._synchronized = False
            raise VnaInitializationTimeoutError(
                f"VNA initialization timed out: {error}"
            ) from error
        except OSError:
            self._synchronized = False
            raise
        self._initialized = True
        return " | ".join(answer.hex(" ").upper() for answer in answers)

    async def sweep(
        self,
        *,
        start_hz: int,
        stop_hz: int,
        points: int,
        timeout_s: float | None = None,
    ) -> SweepResult:
        self._validate_sweep(start_hz, stop_hz, points)
        if self._closed:
            raise VnaNotReadyError("VNA is disconnected; reconnect before sweeping")
        if not self._initialized:
            raise VnaNotReadyError("Initialize the VNA before requesting a sweep")
        if not self._synchronized:
            raise VnaNotReadyError(
                "VNA response state is uncertain after a communication failure; "
                "reconnect before sweeping"
            )

        per_read_timeout = self._read_timeout(points, timeout_s)
        total_timeout = (
            per_read_timeout * (MAX_FIFO_READS + 1)
            + PROTOCOL_WRITE_DELAY_S
            * (PROTOCOL_SETUP_WRITES + PROTOCOL_FIFO_READ_WRITES * (MAX_FIFO_READS + 1))
        )
        step_hz = (stop_hz - start_hz) // (points - 1)

        async def run_sweep() -> CalibrationMeasurement:
            try:
                return await run_calibration_segment(
                    self._serial,
                    SweepSegment(start_hz, step_hz, points),
                    timeout_s=per_read_timeout,
                    model_key=self._info.model_key,
                )
            finally:
                if self._info.capabilities.requires_usb_mode_exit_after_sweep:
                    await self._serial.write(bytes.fromhex("20 26 02"))

        try:
            measurement = await asyncio.wait_for(run_sweep(), timeout=total_timeout)
        except TimeoutError as error:
            self._synchronized = False
            raise VnaSweepTimeoutError(
                f"VNA sweep timed out after {total_timeout:g} seconds; "
                f"reconnect before retrying. Cause: {error}"
            ) from error
        except OSError:
            self._synchronized = False
            raise

        result = SweepResult(
            frequency_hz=measurement.frequencies_hz,
            s11_raw=measurement.s11_raw,
        )
        if len(result.frequency_hz) != points or result.frequency_hz[-1] != stop_hz:
            self._synchronized = False
            raise ValueError("VNA returned an incomplete sweep")
        return result

    async def close(self) -> None:
        self._closed = True
        await self._serial.close()

    def _validate_sweep(self, start_hz: int, stop_hz: int, points: int) -> None:
        if any(isinstance(value, bool) or not isinstance(value, int) for value in (start_hz, stop_hz, points)):
            raise UnsupportedSweepError("Sweep frequencies and point count must be integers")
        if start_hz <= 0 or stop_hz <= start_hz:
            raise UnsupportedSweepError("Sweep must have positive ascending frequencies")
        if points < 2:
            raise UnsupportedSweepError("A sweep requires at least two points")
        if points > _MAX_POINTS:
            raise UnsupportedSweepError(
                f"Binary-V2 protocol supports at most {_MAX_POINTS} points"
            )
        maximum_points = self._info.capabilities.maximum_points
        if maximum_points is not None and points > maximum_points:
            raise UnsupportedSweepError(
                f"Requested {points} points; this VNA supports at most {maximum_points}"
            )
        if (stop_hz - start_hz) % (points - 1):
            raise UnsupportedSweepError(
                "Sweep range must divide evenly into the requested point intervals"
            )
        step_hz = (stop_hz - start_hz) // (points - 1)
        if start_hz > _MAX_U64 or step_hz > _MAX_U64 or stop_hz > _MAX_U64:
            raise UnsupportedSweepError(
                "Sweep frequencies exceed the binary-V2 64-bit register range"
            )
        capabilities = self._info.capabilities
        if capabilities.minimum_frequency_hz is not None and start_hz < capabilities.minimum_frequency_hz:
            raise UnsupportedSweepError(
                f"Start frequency {start_hz} Hz is below this VNA's "
                f"{capabilities.minimum_frequency_hz} Hz minimum"
            )
        if capabilities.maximum_frequency_hz is not None and stop_hz > capabilities.maximum_frequency_hz:
            raise UnsupportedSweepError(
                f"Stop frequency {stop_hz} Hz exceeds this VNA's "
                f"{capabilities.maximum_frequency_hz} Hz maximum"
            )

    @staticmethod
    def _read_timeout(points: int, timeout_s: float | None) -> float:
        if timeout_s is not None:
            if (
                isinstance(timeout_s, bool)
                or not isinstance(timeout_s, (int, float))
                or not math.isfinite(timeout_s)
                or timeout_s <= 0
            ):
                raise UnsupportedSweepError("timeout_s must be a finite positive number")
            return timeout_s
        return max(_DEFAULT_READ_TIMEOUT_S, points * _SWEEP_TIMEOUT_PER_POINT_S)
