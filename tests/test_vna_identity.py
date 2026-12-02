import asyncio
from unittest.mock import call, create_autospec

import pytest
from resources.vna_identity import read_vna_identity

from magloop_vna.serial_web import WebSerial


def test_read_vna_identity() -> None:
    serial = create_autospec(WebSerial, instance=True)
    serial.read_exactly.side_effect = [
        b"2",
        b"\x02\x01",
        b"\x02\x04",
        bytes.fromhex("01 02 78 56 34 12 F0 DE BC 9A 44 33 22 11"),
    ]

    identity = asyncio.run(read_vna_identity(serial))

    assert identity.protocol_family == "binary-v2"
    assert identity.variant == 2
    assert identity.protocol_version == 1
    assert identity.firmware == "1.2"
    assert identity.serial_number == "12345678-9ABCDEF0-11223344"
    assert identity.hardware_revision == 4
    assert identity.model_key == "v2-plus4"
    assert serial.write.await_args_list == [
        call(b"\r"),
        call(bytes.fromhex("10 F0 10 F1")),
        call(bytes.fromhex("10 F0 10 F2")),
        call(bytes.fromhex("10 F3 10 F4 12 D0 12 D4 12 D8")),
    ]
    assert serial.read_exactly.await_args_list == [
        call(1),
        call(2),
        call(2),
        call(14),
    ]


@pytest.mark.parametrize("device_id", [bytes(12), b"\xff" * 12])
def test_unavailable_serial_number(device_id: bytes) -> None:
    serial = create_autospec(WebSerial, instance=True)
    serial.read_exactly.side_effect = [
        b"2",
        b"\x02\x01",
        b"\x02\x02",
        b"\xff\x03" + device_id,
    ]

    identity = asyncio.run(read_vna_identity(serial))

    assert identity.firmware == "Bootloader 3"
    assert identity.serial_number is None
    assert identity.model_key is None


def test_identifies_litevna64_from_saver_hardware_and_firmware_signature() -> None:
    serial = create_autospec(WebSerial, instance=True)
    serial.read_exactly.side_effect = [
        b"2",
        b"\x02\x01",
        b"\x02\x02",
        bytes.fromhex("02 02 78 56 34 12 F0 DE BC 9A 44 33 22 11"),
    ]

    identity = asyncio.run(read_vna_identity(serial))

    assert identity.hardware_revision == 2
    assert identity.firmware == "2.2"
    assert identity.model_key == "litevna64"


def test_rejects_mismatched_device_and_hardware_variants() -> None:
    serial = create_autospec(WebSerial, instance=True)
    serial.read_exactly.side_effect = [b"2", b"\x02\x01", b"\x03\x04"]

    with pytest.raises(ValueError, match="variant changed"):
        asyncio.run(read_vna_identity(serial))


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
