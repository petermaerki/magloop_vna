"""Read NanoVNA V2 firmware and device identification registers."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from magloop_vna.serial_web import WebSerial


@dataclass(frozen=True)
class VnaIdentity:
    firmware: str
    serial_number: str | None


async def read_vna_identity(serial: "WebSerial") -> VnaIdentity:
    await serial.write(b"\r")
    if await serial.read_exactly(1) != b"2":
        raise ValueError("Device does not respond to the NanoVNA V2 protocol")

    await serial.write(bytes.fromhex("10 F0 10 F1"))
    variant, protocol = await serial.read_exactly(2)
    if variant != 2 or protocol != 1:
        raise ValueError(f"Unsupported VNA variant {variant}, protocol {protocol}")

    await serial.write(bytes.fromhex("10 F3 10 F4 12 D0 12 D4 12 D8"))
    data = await serial.read_exactly(14)
    major, minor = data[:2]
    firmware = f"{major}.{minor}"
    if major == 0xFF:
        firmware = f"Bootloader {minor}"

    device_id = data[2:]
    serial_number = None
    if device_id not in (bytes(12), bytes([0xFF]) * 12):
        serial_number = "-".join(
            f"{int.from_bytes(device_id[i:i + 4], 'little'):08X}"
            for i in range(0, 12, 4)
        )
    return VnaIdentity(firmware=firmware, serial_number=serial_number)
