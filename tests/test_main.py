from __future__ import annotations

import asyncio

from magloop_vna.vna_init_web import (
    FIFO_PREPARE_COMMAND,
    FIFO_START_COMMAND,
    INIT_SEQUENCE,
    SET_SWEEP_COMMAND,
    run_init_sequence,
    run_sweep_sequence,
)


class FakeSerial:
    def __init__(self, answer_sizes: list[int]) -> None:
        self.writes: list[bytes] = []
        self.answer_sizes = answer_sizes
        self.answer_index = 0

    async def write(self, payload: bytes) -> None:
        self.writes.append(payload)

    async def read_exactly(self, size: int) -> bytes:
        del size
        expected = self.answer_sizes[self.answer_index]
        self.answer_index += 1
        return bytes(expected) if expected <= 255 else bytes(expected)[0:0]


def test_init_sequence_replays_all_initial_commands() -> None:
    serial = FakeSerial([entry[2] for entry in INIT_SEQUENCE])
    answers = asyncio.run(run_init_sequence(serial))

    assert len(answers) == len(INIT_SEQUENCE)
    assert serial.writes == [entry[1] for entry in INIT_SEQUENCE]


def test_sweep_sequence_replays_set_sweep_and_fifo_commands() -> None:
    serial = FakeSerial([864])

    async def read_exactly(size: int) -> bytes:
        assert size == 864
        serial.answer_index += 1
        return bytes(b"\x00" * size)

    serial.read_exactly = read_exactly
    payload = asyncio.run(run_sweep_sequence(serial))

    assert len(payload) == 864
    assert serial.writes == [
        SET_SWEEP_COMMAND,
        FIFO_PREPARE_COMMAND,
        FIFO_START_COMMAND,
        bytes.fromhex("18 30 1B"),
    ]
