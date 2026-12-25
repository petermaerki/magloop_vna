import asyncio

import pytest
from resources.vna_backend import (
    UnsupportedVnaProtocolError,
    connect_vna,
)
from resources.vna_text_shell import TextShellResponseError


class ScriptedSerial:
    def __init__(self, responses: list[bytes]) -> None:
        self._responses = bytearray(b"".join(responses))
        self.writes: list[bytes] = []

    async def write(self, data: bytes) -> None:
        self.writes.append(data)

    async def read_exactly(self, size: int, timeout: float = 3.0) -> bytes:
        del timeout
        if len(self._responses) < size:
            raise TimeoutError("scripted response exhausted")
        result = bytes(self._responses[:size])
        del self._responses[:size]
        return result

    async def close(self) -> None:
        pass


def _responses(
    *,
    info: str,
    version: str,
    startup_prompt: bytes = b"\r\nch> ",
    help_text: str = "help info version sweep scan",
    serial_number: str | None = None,
    serial_echo: str = "sn",
) -> list[bytes]:
    responses = [
        startup_prompt,
        f"info\r\n{info}\r\nch> ".encode(),
        f"version\r\n{version}\r\nch> ".encode(),
        f"help\r\n{help_text}\r\nch> ".encode(),
    ]
    if serial_number is not None:
        responses.append(
            f"{serial_echo}\r\n{serial_number}\r\nch> ".encode()
        )
    return responses


def _sweep_responses(
    *,
    mode: str,
    start_hz: int,
    stop_hz: int,
    points: int,
) -> list[bytes]:
    prefix = f"scan {start_hz} {stop_hz} {points}"
    if mode == "scan-mask":
        frequencies = "\r\n".join(
            str(start_hz + index * (stop_hz - start_hz) // (points - 1))
            for index in range(points)
        )
        data = "\r\n".join("0.1 0.2 0.3 0.4" for _ in range(points))
        return [
            f"{prefix} 0b001\r\n{frequencies}\r\nch> ".encode(),
            f"{prefix} 0b110\r\n{data}\r\nch> ".encode(),
        ]

    prefix = f"{mode} {start_hz} {stop_hz} {points}"
    frequency_rows = "\r\n".join(
        f"{start_hz + index * (stop_hz - start_hz) // (points - 1)} 0"
        for index in range(points)
    )
    data_rows = "\r\n".join("0.1 0.2" for _ in range(points))
    return [
        f"{prefix}\r\nch> ".encode(),
        f"frequencies\r\n{frequency_rows}\r\nch> ".encode(),
        f"data 0\r\n{data_rows}\r\nch> ".encode(),
    ]


def test_h4_scan_mask_framing_parses_frequency_and_s11() -> None:
    serial = ScriptedSerial(
        _responses(
            info="NanoVNA-H 4",
            version="0.7.1",
            help_text="info version scan sn:",
            serial_number="H4-123",
        )
        + [
            b"scan 100000 200000 2 0b001\r\n100000\r\n200000\r\nch> ",
            b"scan 100000 200000 2 0b110\r\n"
            b"0.1 0.2 0.3 0.4\r\n0.5 0.6 0.7 0.8\r\nch> ",
        ]
    )

    async def read_sweep():
        device = await connect_vna(serial)
        assert device.info.model == "NanoVNA-H4"
        assert device.info.protocol == "text-shell"
        assert device.info.firmware_version == "0.7.1"
        assert device.info.serial_number == "H4-123"
        assert device.info.capabilities.maximum_frequency_hz == 1_500_000_000
        await device.initialize()
        return await device.sweep(
            start_hz=100_000,
            stop_hz=200_000,
            points=2,
        )

    result = asyncio.run(read_sweep())

    assert result.frequency_hz == (100_000, 200_000)
    assert result.s11_raw == (0.1 + 0.2j, 0.5 + 0.6j)
    assert serial.writes == [
        b"\r",
        b"info\r",
        b"version\r",
        b"help\r",
        b"sn\r",
        b"scan 100000 200000 2 0b001\r",
        b"scan 100000 200000 2 0b110\r",
    ]


def test_unexpected_help_response_stops_before_s11_and_requires_reconnect() -> None:
    responses = _responses(info="NanoVNA-H4", version="0.7.1")
    responses.insert(3, b"\r\nch> ")
    responses += _sweep_responses(
        mode="scan-mask", start_hz=100_000, stop_hz=200_000, points=2
    )
    serial = ScriptedSerial(responses)

    async def read_sweep() -> None:
        device = await connect_vna(serial)
        await device.initialize()
        with pytest.raises(TextShellResponseError, match="Invalid frequency response.*help"):
            await device.sweep(start_hz=100_000, stop_hz=200_000, points=2)
        with pytest.raises(RuntimeError, match="reconnect before sweeping"):
            await device.sweep(start_hz=100_000, stop_hz=200_000, points=2)

    asyncio.run(read_sweep())
    assert serial.writes[-1] == b"scan 100000 200000 2 0b001\r"


@pytest.mark.parametrize(
    ("frequencies", "data", "error", "last_command"),
    [
        ("100000\r\n200001", "0 0 0 0\r\n0 0 0 0", "frequency grid", "0b001"),
        ("100000\r\n200000", "nan 0 0 0\r\n0 0 0 0", "Non-finite", "0b110"),
    ],
)
def test_text_shell_rejects_invalid_sweep_responses(
    frequencies, data, error, last_command
) -> None:
    serial = ScriptedSerial(
        _responses(info="NanoVNA-H4", version="0.7.1")
        + [
            f"scan 100000 200000 2 0b001\r\n{frequencies}\r\nch> ".encode(),
            f"scan 100000 200000 2 0b110\r\n{data}\r\nch> ".encode(),
        ]
    )

    async def read_sweep() -> None:
        device = await connect_vna(serial)
        await device.initialize()
        with pytest.raises(TextShellResponseError, match=error):
            await device.sweep(start_hz=100_000, stop_hz=200_000, points=2)
        with pytest.raises(RuntimeError, match="reconnect before sweeping"):
            await device.sweep(start_hz=100_000, stop_hz=200_000, points=2)

    asyncio.run(read_sweep())
    assert serial.writes[-1].decode().strip().endswith(last_command)


def test_h4_legacy_scan_reads_frequency_and_data_commands() -> None:
    serial = ScriptedSerial(
        _responses(
            info="NanoVNA-H4",
            version="0.6.0",
            startup_prompt=b"\r\n?\r\nch>",
        )
        + [
            b"scan 100000 200000 2\r\nch> ",
            b"frequencies\r\n100000 0\r\n200000 0\r\nch> ",
            b"data 0\r\n0.25 -0.5\r\n0.75 -1.0\r\nch>",
        ]
    )

    async def read_sweep():
        device = await connect_vna(serial)
        await device.initialize()
        return await device.sweep(
            start_hz=100_000,
            stop_hz=200_000,
            points=2,
        )

    result = asyncio.run(read_sweep())

    assert result.frequency_hz == (100_000, 200_000)
    assert result.s11_raw == (0.25 - 0.5j, 0.75 - 1j)
    assert serial.writes[-3:] == [
        b"scan 100000 200000 2\r",
        b"frequencies\r",
        b"data 0\r",
    ]


def test_nanovna_legacy_firmware_uses_sweep_command() -> None:
    serial = ScriptedSerial(
        _responses(
            info="NanoVNA",
            version="0.1.1",
            startup_prompt=b"ch> ",
        )
        + [
            b"sweep 100000 200000 2\r\nch> ",
            b"frequencies\r\n100000 0\r\n200000 0\r\nch> ",
            b"data 0\r\n0.1 0.0\r\n0.2 0.0\r\nch> ",
        ]
    )

    async def read_sweep():
        device = await connect_vna(serial)
        await device.initialize()
        return await device.sweep(
            start_hz=100_000,
            stop_hz=200_000,
            points=2,
        )

    result = asyncio.run(read_sweep())

    assert result.frequency_hz == (100_000, 200_000)
    assert result.s11_raw == (0.1 + 0j, 0.2 + 0j)
    assert b"sweep 100000 200000 2\r" in serial.writes


def test_nanovna_h_is_not_misidentified_as_generic_nanovna() -> None:
    device = asyncio.run(
        connect_vna(
            ScriptedSerial(_responses(info="NanoVNA-H", version="0.6.0"))
        )
    )

    assert device.info.model_key == "nanovna-h"
    assert device.info.capabilities.maximum_frequency_hz == 1_500_000_000


def test_text_shell_rejects_unsupported_model_and_sweep_limits() -> None:
    unknown_shell = ScriptedSerial(
        _responses(info="tinySA Ultra", version="1.0.0")
    )
    with pytest.raises(UnsupportedVnaProtocolError, match="does not identify"):
        asyncio.run(connect_vna(unknown_shell))

    too_high = ScriptedSerial(
        _responses(info="NanoVNA-H4", version="0.6.0")
    )

    async def try_out_of_range_sweep() -> None:
        device = await connect_vna(too_high)
        await device.initialize()
        await device.sweep(
            start_hz=100_000,
            stop_hz=1_600_000_000,
            points=2,
        )

    with pytest.raises(ValueError, match="1500000000 Hz maximum"):
        asyncio.run(try_out_of_range_sweep())


@pytest.mark.parametrize(
    (
        "info",
        "version",
        "help_text",
        "serial_number",
        "expected_model_key",
        "expected_mode",
        "serial_command",
    ),
    [
        ("NanoVNA-F", "0.1.0", "help info version", None, "nanovna-f", "sweep", None),
        (
            "NanoVNA-F",
            "NanoVNA-F_V2 v0.5.0",
            "help info version SN:",
            "F2-123",
            "nanovna-f-v2",
            "scan",
            "SN",
        ),
        (
            "NanoVNA-F",
            "NanoVNA-F_V3 v1.0.6",
            "help info version sn:",
            "F3-123",
            "nanovna-f-v3",
            "scan-mask",
            "sn",
        ),
    ],
)
def test_f_family_identification_serial_and_firmware_sweep_modes(
    info: str,
    version: str,
    help_text: str,
    serial_number: str | None,
    expected_model_key: str,
    expected_mode: str,
    serial_command: str | None,
) -> None:
    start_hz = 100_000
    stop_hz = 200_000
    points = 11
    serial = ScriptedSerial(
        _responses(
            info=info,
            version=version,
            help_text=help_text,
            serial_number=serial_number,
            serial_echo="SN" if serial_command == "SN" else "sn",
        )
        + _sweep_responses(
            mode=expected_mode,
            start_hz=start_hz,
            stop_hz=stop_hz,
            points=points,
        )
    )

    async def read_sweep():
        device = await connect_vna(serial)
        assert device.info.model_key == expected_model_key
        assert device.info.serial_number == serial_number
        await device.initialize()
        return await device.sweep(
            start_hz=start_hz,
            stop_hz=stop_hz,
            points=points,
        )

    result = asyncio.run(read_sweep())

    assert result.frequency_hz == tuple(range(start_hz, stop_hz + 1, 10_000))
    assert result.s11_raw == (0.1 + 0.2j,) * points
    if serial_command is not None:
        assert f"{serial_command}\r".encode() in serial.writes


@pytest.mark.parametrize(
    ("firmware", "maximum_points", "supported_points"),
    [
        ("0.1.9", 101, (11, 51, 101)),
        ("0.2.0", 201, (11, 51, 101, 201)),
        ("0.5.0", 301, (11, 51, 101, 201, 301)),
        ("unknown", 101, (11, 51, 101)),
    ],
)
def test_f_v2_firmware_controls_supported_point_counts(
    firmware: str,
    maximum_points: int,
    supported_points: tuple[int, ...],
) -> None:
    serial = ScriptedSerial(
        _responses(info="NanoVNA-F V2", version=firmware)
    )
    device = asyncio.run(connect_vna(serial))

    assert device.info.capabilities.maximum_points == maximum_points
    assert device.info.capabilities.supported_points == supported_points


def test_f_family_profiles_only_set_supported_minimum_frequencies() -> None:
    f_device = asyncio.run(
        connect_vna(
            ScriptedSerial(_responses(info="NanoVNA-F", version="0.1.0"))
        )
    )
    f2_device = asyncio.run(
        connect_vna(
            ScriptedSerial(_responses(info="NanoVNA-F V2", version="0.5.0"))
        )
    )
    f3_device = asyncio.run(
        connect_vna(
            ScriptedSerial(_responses(info="NanoVNA-F V3", version="1.0.6"))
        )
    )

    assert f_device.info.capabilities.minimum_frequency_hz == 10_000
    assert f2_device.info.capabilities.minimum_frequency_hz == 50_000
    assert f3_device.info.capabilities.minimum_frequency_hz is None


@pytest.mark.parametrize(
    ("info", "version", "points", "stop_hz", "error"),
    [
        ("NanoVNA-F", "1.0.0", 102, 150_000, "at most 101"),
        ("NanoVNA-F V2", "0.5.0", 151, 150_000, "point counts"),
        ("NanoVNA-F V3", "1.0.6", 52, 150_000, "point counts"),
        ("NanoVNA-F", "1.0.0", 11, 1_500_050_000, "1500000000 Hz maximum"),
        ("NanoVNA-F V2", "0.5.0", 11, 3_000_050_000, "3000000000 Hz maximum"),
        ("NanoVNA-F V3", "1.0.6", 11, 6_300_050_000, "6300000000 Hz maximum"),
    ],
)
def test_f_family_rejects_unsupported_sweep_limits(
    info: str,
    version: str,
    points: int,
    stop_hz: int,
    error: str,
) -> None:
    serial = ScriptedSerial(_responses(info=info, version=version))

    async def read_sweep() -> None:
        device = await connect_vna(serial)
        await device.initialize()
        await device.sweep(
            start_hz=50_000,
            stop_hz=stop_hz,
            points=points,
        )

    with pytest.raises(ValueError, match=error):
        asyncio.run(read_sweep())


@pytest.mark.parametrize(
    ("info", "version", "first_response"),
    [
        (
            "NanoVNA-F",
            "0.1.0",
            b"sweep 50000 150000 11\r\nch> ",
        ),
        (
            "NanoVNA-F V2",
            "0.5.0",
            b"scan 50000 150000 11\r\nch> ",
        ),
        (
            "NanoVNA-F V3",
            "1.0.6",
            None,
        ),
    ],
)
def test_f_family_sweep_timeout_requires_reconnect(
    info: str,
    version: str,
    first_response: bytes | None,
) -> None:
    sweep_responses = [first_response] if first_response is not None else []
    serial = ScriptedSerial(
        _responses(info=info, version=version) + sweep_responses
    )

    async def read_sweep() -> None:
        device = await connect_vna(serial)
        await device.initialize()
        with pytest.raises(TimeoutError, match="reconnect before retrying"):
            await device.sweep(
                start_hz=50_000,
                stop_hz=150_000,
                points=11,
                timeout_s=0.1,
            )
        with pytest.raises(RuntimeError, match="reconnect before sweeping"):
            await device.sweep(
                start_hz=50_000,
                stop_hz=150_000,
                points=11,
            )

    asyncio.run(read_sweep())
