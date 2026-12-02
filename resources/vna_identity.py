"""Read NanoVNA V2 firmware and device identification registers."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from resources.vna_support import identify_binary_v2_model_key

if TYPE_CHECKING:
    from magloop_vna.vna import AsyncSerialTransport


@dataclass(frozen=True)
class VnaIdentity:
    protocol_family: str
    variant: int
    protocol_version: int
    firmware: str
    serial_number: str | None
    hardware_revision: int | None = None
    model_key: str | None = None


async def read_vna_identity(
    serial: "AsyncSerialTransport",
    *,
    initial_response: bytes | None = None,
) -> VnaIdentity:
    if initial_response is None:
        await serial.write(b"\r")
        initial_response = await serial.read_exactly(1)
    if initial_response != b"2":
        raise ValueError("Device does not respond to the NanoVNA V2 protocol")

    await serial.write(bytes.fromhex("10 F0 10 F1"))
    variant, protocol = await serial.read_exactly(2)
    if variant != 2 or protocol != 1:
        raise ValueError(f"Unsupported VNA variant {variant}, protocol {protocol}")

    await serial.write(bytes.fromhex("10 F0 10 F2"))
    hardware_variant, hardware_revision = await serial.read_exactly(2)
    if hardware_variant != variant:
        raise ValueError(
            "VNA variant changed while reading hardware revision "
            f"({variant} to {hardware_variant})"
        )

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
    return VnaIdentity(
        protocol_family="binary-v2",
        variant=variant,
        protocol_version=protocol,
        firmware=firmware,
        serial_number=serial_number,
        hardware_revision=hardware_revision,
        model_key=identify_binary_v2_model_key(hardware_revision, firmware),
    )
