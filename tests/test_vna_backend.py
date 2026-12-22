import asyncio
from struct import pack
from unittest.mock import AsyncMock

import pytest
from resources import vna_backend
from resources.calibration_sweep import CalibrationMeasurement, SweepSegment
from resources.vna_identity import VnaIdentity

from magloop_vna.vna import (
    DeviceInfo,
    SweepResult,
    VnaCapabilities,
)


class FakeSerial:
    def __init__(self) -> None:
        self.writes: list[bytes] = []

    async def write(self, _data: bytes) -> None:
        self.writes.append(_data)

    async def read_exactly(self, size: int, timeout: float = 3.0) -> bytes:
        del timeout
        return b"2" if size == 1 else bytes(size)

    async def close(self) -> None:
        pass


def make_device(
    *,
    capabilities: VnaCapabilities | None = None,
) -> vna_backend.BinaryV2Device:
    return vna_backend.BinaryV2Device(
        FakeSerial(),
        DeviceInfo(
            model="test binary-V2 device",
            protocol="binary-v2",
            firmware_version="1.2",
            serial_number="test-serial",
            capabilities=capabilities or VnaCapabilities(maximum_points=65_535),
        ),
    )


def test_connect_vna_identifies_the_open_transport_and_exposes_generic_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serial = FakeSerial()

    async def identify(_serial, *, initial_response):
        assert initial_response == b"2"
        return VnaIdentity(
            protocol_family="binary-v2",
            variant=2,
            protocol_version=1,
            firmware="1.2",
            serial_number="ABC-123",
        )

    monkeypatch.setattr(vna_backend, "read_vna_identity", identify)
    device = asyncio.run(vna_backend.connect_vna(serial))

    assert device.info.model == "binary-v2 compatible device (exact model unknown)"
    assert device.info.protocol == "binary-v2"
    assert device.info.firmware_version == "1.2"
    assert device.info.serial_number == "ABC-123"
    assert device.info.variant == 2
    assert device.info.protocol_version == 1


def test_connect_vna_applies_v2_plus4_profile_and_frequency_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def identify(_serial, *, initial_response):
        assert initial_response == b"2"
        return VnaIdentity(
            protocol_family="binary-v2",
            variant=2,
            protocol_version=1,
            firmware="1.2",
            serial_number="ABC-123",
            hardware_revision=4,
            model_key="v2-plus4",
        )

    monkeypatch.setattr(vna_backend, "read_vna_identity", identify)
    device = asyncio.run(vna_backend.connect_vna(FakeSerial()))

    assert device.info.model == "NanoVNA V2 (4.4 GHz hardware class; Plus4-compatible)"
    assert device.info.hardware_revision == "2.0.4"
    assert device.info.capabilities.minimum_frequency_hz == 50_000
    assert device.info.capabilities.maximum_frequency_hz == 4_400_000_000
    assert device.info.capabilities.maximum_points == 1023

    with pytest.raises(
        vna_backend.UnsupportedSweepError,
        match="4400000000 Hz maximum",
    ):
        asyncio.run(
            device.sweep(
                start_hz=50_000,
                stop_hz=4_500_000_000,
                points=2,
            )
        )


def test_litevna64_exits_usb_mode_after_a_complete_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serial = FakeSerial()

    async def identify(_serial, *, initial_response):
        assert initial_response == b"2"
        return VnaIdentity(
            protocol_family="binary-v2",
            variant=2,
            protocol_version=1,
            firmware="2.2",
            serial_number="LITE-64",
            hardware_revision=2,
            model_key="litevna64",
        )

    monkeypatch.setattr(vna_backend, "read_vna_identity", identify)
    monkeypatch.setattr(vna_backend, "run_init_sequence", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        vna_backend,
        "run_calibration_segment",
        AsyncMock(
            return_value=CalibrationMeasurement(
                frequencies_hz=(50_000, 100_000),
                s11_raw=(1 + 0j, 0.5 + 0j),
            )
        ),
    )
    device = asyncio.run(vna_backend.connect_vna(serial))

    async def initialize_and_sweep() -> SweepResult:
        await device.initialize()
        return await device.sweep(
            start_hz=50_000,
            stop_hz=100_000,
            points=2,
        )

    result = asyncio.run(initialize_and_sweep())

    assert result.frequency_hz == (50_000, 100_000)
    assert device.info.model == "LiteVNA64"
    assert device.info.hardware_revision == "2.2.0"
    assert device.info.capabilities.maximum_frequency_hz == 6_300_000_000
    assert device.info.capabilities.maximum_points == 65_535
    assert device.info.capabilities.requires_usb_mode_exit_after_sweep
    assert serial.writes[-1] == bytes.fromhex("20 26 02")


def test_litevna64_exits_usb_mode_after_an_incomplete_fifo_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serial = FakeSerial()
    driver = vna_backend.BinaryV2Device(
        serial,
        DeviceInfo(
            model="LiteVNA64",
            protocol="binary-v2",
            firmware_version="2.2",
            serial_number=None,
            capabilities=VnaCapabilities(
                requires_usb_mode_exit_after_sweep=True,
            ),
        ),
    )
    monkeypatch.setattr(vna_backend, "run_init_sequence", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        vna_backend,
        "run_calibration_segment",
        AsyncMock(side_effect=ValueError("incomplete FIFO")),
    )

    async def read_sweep() -> None:
        await driver.initialize()
        await driver.sweep(
            start_hz=50_000,
            stop_hz=100_000,
            points=2,
        )

    with pytest.raises(ValueError, match="incomplete FIFO"):
        asyncio.run(read_sweep())

    assert serial.writes[-1] == bytes.fromhex("20 26 02")


def test_binary_v2_sweep_returns_actual_frequency_axis_and_raw_s11(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serial = FakeSerial()
    segment_result = CalibrationMeasurement(
        frequencies_hz=(1_000_000, 1_500_000, 2_000_000),
        s11_raw=(1 + 2j, 3 + 4j, 5 + 6j),
    )
    initialize = AsyncMock(return_value=[b"\x01", b"\x02"])
    sweep_segment = AsyncMock(return_value=segment_result)
    monkeypatch.setattr(vna_backend, "run_init_sequence", initialize)
    monkeypatch.setattr(vna_backend, "run_calibration_segment", sweep_segment)
    device = vna_backend.BinaryV2Device(
        serial,
        DeviceInfo(
            model="test",
            protocol="binary-v2",
            firmware_version="1.2",
            serial_number=None,
        ),
    )

    async def read_sweep() -> SweepResult:
        assert await device.initialize() == "01 | 02"
        return await device.sweep(
            start_hz=1_000_000,
            stop_hz=2_000_000,
            points=3,
        )

    result = asyncio.run(read_sweep())

    assert result == SweepResult(
        frequency_hz=(1_000_000, 1_500_000, 2_000_000),
        s11_raw=(1 + 2j, 3 + 4j, 5 + 6j),
    )
    sweep_segment.assert_awaited_once_with(
        serial,
        SweepSegment(start_hz=1_000_000, step_hz=500_000, points=3),
        timeout_s=30.0,
        model_key=None,
    )


@pytest.mark.parametrize(
    ("model_key", "discarded"),
    [("v2-plus4", 0), ("saa2-v2", 6), ("litevna64", 6), (None, 6), ("unknown-v2", 6)],
)
def test_only_plus4_keeps_first_fifo_records(monkeypatch, model_key, discarded) -> None:
    serial = FakeSerial()
    payload = b"".join(
        pack("<iiiiiihxxxxxx", 100, 0, 10 + index, 20, 0, 0, index)
        for index in (1, 0)
    )
    read = AsyncMock(side_effect=([bytes(192)] if discarded else []) + [payload])
    monkeypatch.setattr(serial, "read_exactly", read)
    monkeypatch.setattr(vna_backend, "run_init_sequence", AsyncMock(return_value=[]))
    device = vna_backend.BinaryV2Device(
        serial,
        DeviceInfo(
            model="test", protocol="binary-v2", firmware_version="1.2",
            serial_number=None, model_key=model_key,
        ),
    )

    async def sweep():
        await device.initialize()
        return await device.sweep(start_hz=1_000_000, stop_hz=1_010_000, points=2)

    result = asyncio.run(sweep())

    assert result.s11_raw == pytest.approx((0.10 + 0.20j, 0.11 + 0.20j))
    assert serial.writes[3:] == (
        [bytes.fromhex("18 30 06")] if discarded else []
    ) + [bytes.fromhex("18 30 02")]
    assert [entry.args[0] for entry in read.await_args_list] == (
        [192] if discarded else []
    ) + [64]


@pytest.mark.parametrize(
    ("start_hz", "stop_hz", "points", "message"),
    [
        (0, 100, 2, "positive ascending"),
        (100, 100, 2, "positive ascending"),
        (100, 200, 1, "at least two"),
        (100, 201, 3, "divide evenly"),
        (100, 65_635, 65_536, "at most 65535"),
        (150, 300, 2, "exceeds"),
    ],
)
def test_vna_sweep_rejects_invalid_or_unsupported_requests(
    start_hz: int,
    stop_hz: int,
    points: int,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = make_device(
        capabilities=VnaCapabilities(
            minimum_frequency_hz=150,
            maximum_frequency_hz=250,
            maximum_points=100,
        )
    )
    segment = AsyncMock()
    monkeypatch.setattr(vna_backend, "run_calibration_segment", segment)

    with pytest.raises(vna_backend.UnsupportedSweepError, match=message):
        asyncio.run(
            driver.sweep(
                start_hz=start_hz,
                stop_hz=stop_hz,
                points=points,
            )
        )
    segment.assert_not_awaited()


def test_vna_sweep_timeout_marks_transport_unsynchronized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = make_device()
    monkeypatch.setattr(vna_backend, "run_init_sequence", AsyncMock(return_value=[]))
    blocked = asyncio.Event()

    async def read_segment(*_args, **_kwargs):
        await blocked.wait()

    monkeypatch.setattr(vna_backend, "run_calibration_segment", read_segment)

    async def time_out() -> None:
        await driver.initialize()
        with pytest.raises(
            vna_backend.VnaSweepTimeoutError,
            match="reconnect before retrying",
        ):
            await driver.sweep(
                start_hz=1_000_000,
                stop_hz=2_000_000,
                points=2,
                timeout_s=0.01,
            )
        with pytest.raises(vna_backend.VnaNotReadyError, match="reconnect"):
            await driver.sweep(
                start_hz=1_000_000,
                stop_hz=2_000_000,
                points=2,
            )

    asyncio.run(time_out())


def test_sweep_result_rejects_partial_or_non_monotonic_data() -> None:
    with pytest.raises(ValueError, match="equal non-zero lengths"):
        SweepResult(frequency_hz=(1, 2), s11_raw=(0j,))
    with pytest.raises(ValueError, match="strictly increasing"):
        SweepResult(frequency_hz=(1, 1), s11_raw=(0j, 1 + 0j))
