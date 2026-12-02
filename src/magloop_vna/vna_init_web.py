"""Initialization sequence of a NanoVNA-V2 / LiteVNA64 over Web Serial.

It replays the sniffed NanoVNA-V2 / LiteVNA64 serial protocol:
device identification, feature probes, sweep setup, and FIFO reads.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .serial_log import SERIAL_LOG

if TYPE_CHECKING:
    from .vna import AsyncSerialIO

# (comment, command, number of bytes in the answer)
INIT_SEQUENCE: tuple[tuple[str, bytes, int], ...] = (
    ("Identify the device by probing its serial response", b"\r", 1),
    ("", b"\r", 1),
    (
        "Distinguish LiteVNA64 by reading hardware and firmware IDs",
        bytes.fromhex("10 F0 10 F2"),
        2,
    ),
    ("", bytes.fromhex("10 F3 10 F4"), 2),
    (
        "Create the selected VNA driver; its constructor reads firmware/features",
        bytes.fromhex("10 F3 10 F4"),
        2,
    ),
    ("", bytes.fromhex("10 F0 10 F2"), 2),
)

SET_SWEEP_COMMAND = bytes.fromhex(
    "23 00 60 E3 16 00 00 00 00 00 "
    "23 10 47 73 01 00 00 00 00 00 "
    "21 20 1B 00 21 22 01 00"
)
FIFO_PREPARE_COMMAND = bytes(8)
FIFO_START_COMMAND = bytes.fromhex("20 30 00")
SWEEP_DATAPOINT_SIZE = 32


async def run_init_sequence(serial: AsyncSerialIO) -> list[bytes]:
    """Send the init commands and return the answers."""
    answers: list[bytes] = []
    for comment, command, answer_size in INIT_SEQUENCE:
        if comment:
            SERIAL_LOG.comment(comment)
        await serial.write(command)
        answers.append(await serial.read_exactly(answer_size))
    return answers


async def run_sweep_sequence(
    serial: AsyncSerialIO,
    datapoints: int = 27,
) -> bytes:
    """Configure and read one 32-byte-per-point LiteVNA sweep."""
    if not 1 <= datapoints <= 255:
        raise ValueError("datapoints must be between 1 and 255")

    SERIAL_LOG.comment(
        "vna.setSweep(start_hz=1500000.0, "
        "stop_hz=3971238.842437833, "
        f"vna.datapoints={datapoints})"
    )
    await serial.write(SET_SWEEP_COMMAND)

    SERIAL_LOG.comment("vna.readValues(attempt=0)")
    await serial.write(FIFO_PREPARE_COMMAND)
    await serial.write(FIFO_START_COMMAND)
    await serial.write(bytes((0x18, 0x30, datapoints)))
    return await serial.read_exactly(datapoints * SWEEP_DATAPOINT_SIZE)
