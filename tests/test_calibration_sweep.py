import asyncio
from struct import pack
from unittest.mock import AsyncMock, call, create_autospec

import pytest
from resources import calibration_sweep

from magloop_vna.dataclasses_SAA2 import SweepDatapoint
from magloop_vna.serial_web import WebSerial


def test_log_grid_has_exact_endpoints_and_maximum_ratio() -> None:
    segments = calibration_sweep.calibration_grid()
    frequencies = [
        segment.start_hz + segment.step_hz * index
        for segment in segments
        for index in range(calibration_sweep.CALIBRATION_POINTS_PER_SEGMENT)
    ]

    assert len(segments) == 10
    assert len(frequencies) == 330
    assert (frequencies[0], frequencies[-1]) == (100_000, 100_000_000)
    assert all(
        0 < a < b and b / a <= 1.03
        for a, b in zip(frequencies, frequencies[1:], strict=False)
    )
    assert len({segment.step_hz for segment in segments}) == 10


def test_calibration_segments_configure_and_read_actual_frequencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serial = create_autospec(WebSerial, instance=True)
    sleep = AsyncMock()
    monkeypatch.setattr(calibration_sweep.asyncio, "sleep", sleep)
    payload = b"".join(
        pack("<iiiiiihxxxxxx", 100, 0, index, 0, 0, 0, index) for index in range(33)
    )
    serial.read_exactly.side_effect = [bytes(192), payload] * 10
    segments = calibration_sweep.calibration_grid()

    async def read_all():
        return [
            await calibration_sweep.run_calibration_segment(serial, segment)
            for segment in segments
        ]

    measurements = asyncio.run(read_all())
    for index, (segment, measurement) in enumerate(
        zip(segments, measurements, strict=True)
    ):
        command = serial.write.await_args_list[index * 5].args[0]
        assert command[:2] == b"\x23\x00"
        assert int.from_bytes(command[2:10], "little") == segment.start_hz
        assert command[10:12] == b"\x23\x10"
        assert int.from_bytes(command[12:20], "little") == segment.step_hz
        assert command[20:] == b"\x21\x20\x21\x00\x21\x22\x01\x00"
        assert serial.write.await_args_list[index * 5 + 1 : index * 5 + 5] == [
            call(bytes(8)),
            call(b"\x20\x30\x00"),
            call(b"\x18\x30\x06"),
            call(b"\x18\x30\x21"),
        ]
        assert measurement.frequencies_hz == tuple(
            segment.start_hz + segment.step_hz * i for i in range(33)
        )
        assert measurement.s11_raw == tuple(complex(i / 100) for i in range(33))
    assert (
        serial.read_exactly.await_args_list
        == [call(192, timeout=30), call(1056, timeout=30)] * 10
    )
    assert (
        sleep.await_args_list == [call(calibration_sweep.PROTOCOL_WRITE_DELAY_S)] * 50
    )


def test_segment_accumulates_valid_indexes_across_fifo_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serial = create_autospec(WebSerial, instance=True)
    sleep = AsyncMock()
    monkeypatch.setattr(calibration_sweep.asyncio, "sleep", sleep)
    serial.read_exactly.side_effect = [bytes(192)] + [
        b"".join(pack("<iiiiiihxxxxxx", 100, 0, i, 0, 0, 0, i) for i in indices)
        for indices in ((0, 1, 3, 0), (1, 2, 3, 0))
    ]

    measurement = asyncio.run(
        calibration_sweep.run_calibration_segment(
            serial, calibration_sweep.SweepSegment(1_000_000, 10_000, 4)
        )
    )

    assert measurement.frequencies_hz == (1_000_000, 1_010_000, 1_020_000, 1_030_000)
    assert measurement.s11_raw == (0j, 0.01 + 0j, 0.02 + 0j, 0.03 + 0j)
    expected_attempt = [
        serial.write.await_args_list[0],
        call(bytes(8)),
        call(b"\x20\x30\x00"),
        call(b"\x18\x30\x06"),
        call(b"\x18\x30\x04"),
        call(b"\x18\x30\x04"),
    ]
    assert serial.write.await_args_list == expected_attempt
    assert (
        serial.read_exactly.await_args_list
        == [call(192, timeout=30)] + [call(128, timeout=30)] * 2
    )
    assert sleep.await_args_list == [
        *([call(calibration_sweep.PROTOCOL_WRITE_DELAY_S)] * 5),
        call(calibration_sweep.PROTOCOL_WRITE_DELAY_S),
    ]


def test_segment_returns_after_one_complete_sweep() -> None:
    serial = create_autospec(WebSerial, instance=True)
    payload = b"".join(
        pack("<iiiiiihxxxxxx", 100, 0, i, 0, 0, 0, i) for i in (2, 3, 0, 1)
    )
    serial.read_exactly.side_effect = [bytes(192), payload]

    measurement = asyncio.run(
        calibration_sweep.run_calibration_segment(
            serial, calibration_sweep.SweepSegment(1_000_000, 10_000, 4)
        )
    )

    assert measurement.frequencies_hz == (1_000_000, 1_010_000, 1_020_000, 1_030_000)
    assert serial.read_exactly.await_count == 2


def test_segment_skips_invalid_indexes_while_collecting() -> None:
    serial = create_autospec(WebSerial, instance=True)
    serial.read_exactly.side_effect = [bytes(192)] + [
        b"".join(pack("<iiiiiihxxxxxx", 100, 0, i, 0, 0, 0, i) for i in (99, 0, 1, 2)),
        b"".join(pack("<iiiiiihxxxxxx", 100, 0, i, 0, 0, 0, i) for i in (3, 0, 1, 2)),
    ]

    measurement = asyncio.run(
        calibration_sweep.run_calibration_segment(
            serial, calibration_sweep.SweepSegment(1_000_000, 10_000, 4)
        )
    )

    assert measurement.frequencies_hz == (1_000_000, 1_010_000, 1_020_000, 1_030_000)
    assert serial.read_exactly.await_count == 3
    assert (
        len(serial.write.await_args_list) == calibration_sweep.PROTOCOL_SETUP_WRITES + 3
    )


def test_segment_fails_when_indexes_are_still_missing_after_fifo_reads() -> None:
    serial = create_autospec(WebSerial, instance=True)
    serial.read_exactly.side_effect = [bytes(192)] + [
        b"".join(pack("<iiiiiihxxxxxx", 100, 0, i, 0, 0, 0, i) for i in indices)
        for indices in [(0, 1, 3, 3)] * 3
    ]

    with pytest.raises(ValueError, match=r"after 3 FIFO reads"):
        asyncio.run(
            calibration_sweep.run_calibration_segment(
                serial, calibration_sweep.SweepSegment(1_000_000, 10_000, 4)
            )
        )
    assert serial.read_exactly.await_count == 4
    assert len(serial.write.await_args_list) == (
        calibration_sweep.PROTOCOL_SETUP_WRITES + 4
    )


def test_segment_rejects_invalid_fifo_index() -> None:
    serial = create_autospec(WebSerial, instance=True)
    payload = b"".join(
        pack("<iiiiiihxxxxxx", 100, 0, i, 0, 0, 0, i) for i in (0, 1, 4, 3)
    )
    serial.read_exactly.side_effect = [bytes(192)] + [payload] * 3

    with pytest.raises(ValueError, match="invalid VNA frequency indexes"):
        asyncio.run(
            calibration_sweep.run_calibration_segment(
                serial, calibration_sweep.SweepSegment(1_000_000, 10_000, 4)
            )
        )
    assert serial.read_exactly.await_count == 4


def test_segment_discards_six_records_and_keeps_following_values() -> None:
    serial = create_autospec(WebSerial, instance=True)

    def records(indices, real, imag):
        return b"".join(
            pack("<iiiiiihxxxxxx", 100, 0, real + index, imag, 0, 0, index)
            for index in indices
        )

    serial.read_exactly.side_effect = [
        records((0, 1, 2, 3, 0, 1), 80, 90),
        records((0, 1, 2, 3), 10, 20),
    ]
    measurement = asyncio.run(
        calibration_sweep.run_calibration_segment(
            serial, calibration_sweep.SweepSegment(1_000_000, 10_000, 4)
        )
    )

    assert measurement.s11_raw == pytest.approx(
        (0.10 + 0.20j, 0.11 + 0.20j, 0.12 + 0.20j, 0.13 + 0.20j)
    )
    assert serial.write.await_args_list[1:] == [
        call(bytes(8)),
        call(b"\x20\x30\x00"),
        call(b"\x18\x30\x06"),
        call(b"\x18\x30\x04"),
    ]


@pytest.mark.parametrize(
    ("start", "stop", "step"),
    [
        (0, 100_000_000, 1.03),
        (1.5, 100_000_000, 1.03),
        (100_000, 100_000, 1.03),
        (100_000, 100_000_000, 1),
        (100_000, 100_000_000, float("inf")),
        (100_000, 100_000_000, 1.029),
        (1, 100, 1.03),
    ],
)
def test_invalid_calibration_grid_is_rejected(
    monkeypatch: pytest.MonkeyPatch, start: float, stop: float, step: float
) -> None:
    monkeypatch.setattr(calibration_sweep, "F_CALIBRATION_MIN_HZ", start)
    monkeypatch.setattr(calibration_sweep, "F_CALIBRATION_MAX_HZ", stop)
    monkeypatch.setattr(calibration_sweep, "F_CALIBRATION_STEP", step)

    with pytest.raises(ValueError):
        calibration_sweep.calibration_grid()


def test_measurement_orders_raw_s11_by_frequency() -> None:
    sweep = [
        SweepDatapoint(s11_raw=2 + 3j, s21_raw=0j, freq_index=1),
        SweepDatapoint(s11_raw=-1 + 1j, s21_raw=0j, freq_index=0),
    ]

    measurement = calibration_sweep.calibration_measurement(
        sweep, 1_000_000, 1_000_000, 2
    )

    assert measurement.frequencies_hz == (1_000_000, 2_000_000)
    assert measurement.s11_raw == (-1 + 1j, 2 + 3j)


def test_measurement_rejects_duplicate_frequency() -> None:
    point = SweepDatapoint(s11_raw=1 + 0j, s21_raw=0j, freq_index=0)

    with pytest.raises(ValueError, match="every calibration frequency"):
        calibration_sweep.calibration_measurement(
            [point, point], 1_000_000, 1_000_000, 2
        )


def test_capture_waits_for_sweep_started_after_request() -> None:
    async def check() -> None:
        capture = calibration_sweep.CalibrationCapture()
        old_sweep = capture.begin_sweep()
        request = capture.request()
        old = calibration_sweep.CalibrationMeasurement((1,), (1 + 0j,))
        new = calibration_sweep.CalibrationMeasurement((1,), (2 + 0j,))

        capture.complete_sweep(old_sweep, old)
        assert not request.done()
        with pytest.raises(RuntimeError, match="already in progress"):
            capture.request()
        new_sweep = capture.begin_sweep()
        capture.complete_sweep(new_sweep, new)
        assert await request == new

    asyncio.run(check())


def test_capture_failure_releases_waiter_and_allows_retry() -> None:
    async def check() -> None:
        capture = calibration_sweep.CalibrationCapture()
        request = capture.request()
        capture.fail_pending("Sweep stopped")
        with pytest.raises(RuntimeError, match="Sweep stopped"):
            await request
        retry = capture.request()
        measurement = calibration_sweep.CalibrationMeasurement((1,), (3 + 0j,))
        capture.complete_sweep(capture.begin_sweep(), measurement)
        assert await retry == measurement

    asyncio.run(check())
