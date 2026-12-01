import asyncio
from unittest.mock import call, create_autospec

import pytest

from magloop_vna.serial_web import WebSerial
from resources.vna_identity import read_vna_identity


def test_read_vna_identity() -> None:
    serial = create_autospec(WebSerial, instance=True)
    serial.read_exactly.side_effect = [
        b"2",
        b"\x02\x01",
        bytes.fromhex("01 02 78 56 34 12 F0 DE BC 9A 44 33 22 11"),
    ]

    identity = asyncio.run(read_vna_identity(serial))

    assert identity.firmware == "1.2"
    assert identity.serial_number == "12345678-9ABCDEF0-11223344"
    assert serial.write.await_args_list == [
        call(b"\r"),
        call(bytes.fromhex("10 F0 10 F1")),
        call(bytes.fromhex("10 F3 10 F4 12 D0 12 D4 12 D8")),
    ]
    assert serial.read_exactly.await_args_list == [call(1), call(2), call(14)]


@pytest.mark.parametrize("device_id", [bytes(12), b"\xff" * 12])
def test_unavailable_serial_number(device_id: bytes) -> None:
    serial = create_autospec(WebSerial, instance=True)
    serial.read_exactly.side_effect = [b"2", b"\x02\x01", b"\xff\x03" + device_id]

    identity = asyncio.run(read_vna_identity(serial))

    assert identity.firmware == "Bootloader 3"
    assert identity.serial_number is None


@pytest.mark.parametrize("responses", [[b"x"], [b"2", b"\x03\x01"]])
def test_rejects_unsupported_protocol(responses: list[bytes]) -> None:
    serial = create_autospec(WebSerial, instance=True)
    serial.read_exactly.side_effect = responses

    with pytest.raises(ValueError):
        asyncio.run(read_vna_identity(serial))


def test_read_timeout_propagates() -> None:
    serial = create_autospec(WebSerial, instance=True)
    serial.read_exactly.side_effect = TimeoutError("no response")

    with pytest.raises(TimeoutError, match="no response"):
        asyncio.run(read_vna_identity(serial))
