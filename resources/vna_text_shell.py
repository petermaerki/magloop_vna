"""NanoVNA text-shell protocol driver."""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Sequence

from resources.vna_support import get_vna_device_profile

from magloop_vna.vna import (
    AsyncSerialTransport,
    DeviceInfo,
    SweepResult,
    VnaCapabilities,
)

_PROMPT = b"ch> "
_PROMPT_START = b"ch>"
_PROMPT_TIMEOUT_S = 5.0
_MAX_RESPONSE_BYTES = 256 * 1024
_VERSION_RE = re.compile(r"(?<!\d)(\d+)\.(\d+)(?:\.(\d+))?")
_SERIAL_RE = re.compile(r"\bsn\s*:", re.IGNORECASE)


class TextShellResponseError(ValueError):
    """A text-shell sweep returned an invalid response."""


async def connect_text_shell_device(
    serial: AsyncSerialTransport,
    initial_response: bytes,
) -> TextShellDevice:
    await _read_until_prompt(serial, initial_response)
    info_lines = await _execute_command(serial, "info")
    info_text = "\n".join(info_lines)
    version_lines = await _execute_command(serial, "version")
    firmware_version, firmware_tuple = _parse_version(version_lines)
    model_key = _model_key_from_info(
        re.sub(
            r"[\s_-]+",
            "",
            "\n".join((*info_lines, *version_lines)).casefold(),
        )
    )
    profile = get_vna_device_profile(model_key, "text-shell")
    if profile is None or not profile.protocol_implemented:
        raise ValueError(
            "Text-shell device is not supported by the current driver"
        )

    help_lines = await _execute_command(serial, "help")
    serial_number = None
    if any(_SERIAL_RE.search(line) for line in help_lines):
        serial_command = (
            "SN"
            if any(re.search(r"\bSN\s*:", line) for line in help_lines)
            else "sn"
        )
        serial_lines = await _execute_command(serial, serial_command)
        serial_number = " ".join(serial_lines).strip() or None

    mode = _sweep_mode(model_key, firmware_tuple)
    supported_points = _supported_points(
        model_key,
        firmware_tuple,
        profile.supported_points,
    )
    maximum_points = (
        max(supported_points)
        if supported_points is not None
        else profile.maximum_points
    )
    return TextShellDevice(
        serial,
        DeviceInfo(
            model=profile.name,
            protocol="text-shell",
            firmware_version=firmware_version,
            serial_number=serial_number,
            model_key=model_key,
            capabilities=VnaCapabilities(
                minimum_frequency_hz=profile.minimum_frequency_hz,
                maximum_frequency_hz=profile.maximum_frequency_hz,
                maximum_points=maximum_points,
                supported_points=supported_points,
            ),
        ),
        mode,
        info_text,
    )


def _model_key_from_info(normalized_info: str) -> str:
    if "nanovnafv3" in normalized_info:
        return "nanovna-f-v3"
    if "nanovnafv2" in normalized_info:
        return "nanovna-f-v2"
    if "nanovnaf" in normalized_info:
        return "nanovna-f"
    if "nanovnah4" in normalized_info:
        return "nanovna-h4"
    if "nanovnah" in normalized_info:
        return "nanovna-h"
    if "nanovna" in normalized_info:
        return "nanovna"
    raise ValueError("Text-shell response does not identify a NanoVNA device")


def _sweep_mode(
    model_key: str,
    firmware_tuple: tuple[int, int, int] | None,
) -> str:
    if model_key == "nanovna-h4":
        if firmware_tuple is not None and firmware_tuple >= (0, 7, 1):
            return "scan-mask"
        return "scan"
    if firmware_tuple is None:
        return "sweep"
    if firmware_tuple >= (0, 7, 1):
        return "scan-mask"
    if firmware_tuple >= (0, 2, 0):
        return "scan"
    return "sweep"


def _supported_points(
    model_key: str,
    firmware_tuple: tuple[int, int, int] | None,
    profile_points: tuple[int, ...] | None,
) -> tuple[int, ...] | None:
    if model_key != "nanovna-f-v2":
        return profile_points
    if firmware_tuple is None or firmware_tuple < (0, 2, 0):
        return (11, 51, 101)
    if firmware_tuple < (0, 5, 0):
        return (11, 51, 101, 201)
    return profile_points


def _parse_version(
    lines: Sequence[str],
) -> tuple[str | None, tuple[int, int, int] | None]:
    match = _VERSION_RE.search("\n".join(lines))
    if match is None:
        return None, None
    major, minor, patch = (int(value or 0) for value in match.groups())
    return match.group(0), (major, minor, patch)


async def _execute_command(
    serial: AsyncSerialTransport,
    command: str,
    *,
    timeout_s: float = _PROMPT_TIMEOUT_S,
) -> list[str]:
    await serial.write(command.encode("ascii") + b"\r")
    response = await _read_until_prompt(serial, timeout_s=timeout_s)
    body = response.rsplit(_PROMPT_START, 1)[0].decode("ascii")
    return [
        line.strip()
        for line in body.replace("\r", "").split("\n")
        if line.strip() and line.strip() != command
    ]


async def _read_until_prompt(
    serial: AsyncSerialTransport,
    initial_response: bytes = b"",
    *,
    timeout_s: float = _PROMPT_TIMEOUT_S,
) -> bytes:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    response = bytearray(initial_response)
    while not (
        response.endswith(_PROMPT)
        or response.endswith(_PROMPT_START)
    ):
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for NanoVNA text-shell prompt")
        response.extend(await serial.read_exactly(1, timeout=remaining))
        if len(response) > _MAX_RESPONSE_BYTES:
            raise ValueError("NanoVNA text-shell response exceeded the size limit")
    return bytes(response)


def _numeric_rows(
    lines: Sequence[str],
    *,
    columns: int,
    response_name: str,
) -> list[tuple[float, ...]]:
    rows = []
    for line_number, line in enumerate(lines, start=1):
        try:
            values = tuple(float(value) for value in line.split())
        except ValueError as error:
            raise ValueError(
                f"Invalid {response_name} response on line {line_number}: {line!r}"
            ) from error
        if len(values) != columns:
            raise ValueError(
                f"Expected {columns} values in {response_name} response line "
                f"{line_number}, received {len(values)}"
            )
        rows.append(values)
    return rows


def _frequency_axis(
    lines: Sequence[str],
    points: int,
    *,
    masked_scan: bool,
) -> tuple[int, ...]:
    rows = _numeric_rows(
        lines,
        columns=1 if masked_scan else 2,
        response_name="frequency",
    )
    if len(rows) != points:
        raise ValueError(
            f"VNA returned {len(rows)} frequencies for a {points}-point sweep"
        )
    if any(not math.isfinite(row[0]) for row in rows):
        raise ValueError("Non-finite value in frequency response")
    frequencies = tuple(round(row[0]) for row in rows)
    if any(
        not math.isclose(row[0], frequency, rel_tol=0.0, abs_tol=0.001)
        for row, frequency in zip(rows, frequencies, strict=True)
    ):
        raise ValueError("VNA returned a non-integer frequency")
    return frequencies


def _s11_values(
    lines: Sequence[str],
    points: int,
    *,
    masked_scan: bool,
) -> tuple[complex, ...]:
    columns = 4 if masked_scan else 2
    rows = _numeric_rows(lines, columns=columns, response_name="S11")
    if len(rows) != points:
        raise ValueError(
            f"VNA returned {len(rows)} S11 values for a {points}-point sweep"
        )
    if any(not math.isfinite(value) for row in rows for value in row[:2]):
        raise ValueError("Non-finite value in S11 response")
    return tuple(complex(row[0], row[1]) for row in rows)


class TextShellDevice:
    def __init__(
        self,
        serial: AsyncSerialTransport,
        info: DeviceInfo,
        sweep_mode: str,
        info_text: str,
    ) -> None:
        self._serial = serial
        self._info = info
        self._sweep_mode = sweep_mode
        self._info_text = info_text
        self._initialized = False
        self._closed = False
        self._synchronized = True

    @property
    def info(self) -> DeviceInfo:
        return self._info

    async def initialize(self) -> str:
        if self._closed:
            raise RuntimeError("VNA is disconnected; reconnect before using it")
        if not self._synchronized:
            raise RuntimeError(
                "VNA response state is uncertain after a communication failure; "
                "reconnect before initializing"
            )
        self._initialized = True
        return " | ".join(
            value
            for value in (
                self._info.model,
                self._info.firmware_version,
                self._info_text,
            )
            if value
        )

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
            raise RuntimeError("VNA is disconnected; reconnect before sweeping")
        if not self._initialized:
            raise RuntimeError("Initialize the VNA before requesting a sweep")
        if not self._synchronized:
            raise RuntimeError(
                "VNA response state is uncertain after a communication failure; "
                "reconnect before sweeping"
            )
        if timeout_s is not None and (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s)
            or timeout_s <= 0
        ):
            raise ValueError("timeout_s must be a finite positive number")

        per_command_timeout = (
            timeout_s
            if timeout_s is not None
            else max(5.0, points * 0.1)
        )
        total_timeout = (
            timeout_s if timeout_s is not None else per_command_timeout * 4
        )
        try:
            result = await asyncio.wait_for(
                self._read_sweep(start_hz, stop_hz, points, per_command_timeout),
                timeout=total_timeout,
            )
        except TimeoutError as error:
            self._synchronized = False
            raise TimeoutError(
                f"NanoVNA text-shell sweep timed out after {total_timeout:g} seconds; "
                "reconnect before retrying"
            ) from error
        except OSError:
            self._synchronized = False
            raise
        except (ValueError, OverflowError) as error:
            self._synchronized = False
            raise TextShellResponseError(str(error)) from error
        return result

    async def _read_sweep(
        self,
        start_hz: int,
        stop_hz: int,
        points: int,
        timeout_s: float,
    ) -> SweepResult:
        if self._sweep_mode == "scan-mask":
            prefix = f"scan {start_hz} {stop_hz} {points}"
            frequency_command = f"{prefix} 0b001"
            data_command = f"{prefix} 0b110"
        else:
            await _execute_command(
                self._serial,
                f"{self._sweep_mode} {start_hz} {stop_hz} {points}",
                timeout_s=timeout_s,
            )
            frequency_command = "frequencies"
            data_command = "data 0"
        frequency_lines = await _execute_command(
            self._serial, frequency_command, timeout_s=timeout_s
        )
        frequencies = _frequency_axis(
            frequency_lines, points, masked_scan=self._sweep_mode == "scan-mask"
        )
        step_hz = (stop_hz - start_hz) // (points - 1)
        if frequencies != tuple(start_hz + index * step_hz for index in range(points)):
            raise ValueError("VNA returned an unexpected frequency grid")
        data_lines = await _execute_command(
            self._serial, data_command, timeout_s=timeout_s
        )
        return SweepResult(
            frequency_hz=frequencies,
            s11_raw=_s11_values(
                data_lines,
                points,
                masked_scan=self._sweep_mode == "scan-mask",
            ),
        )

    async def close(self) -> None:
        self._closed = True
        await self._serial.close()

    def _validate_sweep(self, start_hz: int, stop_hz: int, points: int) -> None:
        if any(
            isinstance(value, bool) or not isinstance(value, int)
            for value in (start_hz, stop_hz, points)
        ):
            raise ValueError("Sweep frequencies and point count must be integers")
        if start_hz <= 0 or stop_hz <= start_hz:
            raise ValueError("Sweep must have positive ascending frequencies")
        if points < 2:
            raise ValueError("A sweep requires at least two points")
        maximum_points = self._info.capabilities.maximum_points
        if maximum_points is not None and points > maximum_points:
            raise ValueError(
                f"Requested {points} points; this VNA supports at most {maximum_points}"
            )
        supported_points = self._info.capabilities.supported_points
        if supported_points is not None and points not in supported_points:
            supported = ", ".join(str(value) for value in supported_points)
            raise ValueError(
                f"Requested {points} points; this VNA supports point counts: "
                f"{supported}"
            )
        if (stop_hz - start_hz) % (points - 1):
            raise ValueError(
                "Sweep range must divide evenly into the requested point intervals"
            )
        capabilities = self._info.capabilities
        if (
            capabilities.minimum_frequency_hz is not None
            and start_hz < capabilities.minimum_frequency_hz
        ):
            raise ValueError(
                f"Start frequency {start_hz} Hz is below this VNA's "
                f"{capabilities.minimum_frequency_hz} Hz minimum"
            )
        if (
            capabilities.maximum_frequency_hz is not None
            and stop_hz > capabilities.maximum_frequency_hz
        ):
            raise ValueError(
                f"Stop frequency {stop_hz} Hz exceeds this VNA's "
                f"{capabilities.maximum_frequency_hz} Hz maximum"
            )
