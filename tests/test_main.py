from __future__ import annotations

import asyncio
from pathlib import Path

from magloop_vna.dataclasses_SAA2 import SweepData, SweepDatapoint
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


def test_smith_chart_svg_returns_svg_string() -> None:
    sweep = SweepData(
        [
            SweepDatapoint(s11_raw=1 + 0j, s21_raw=0j, freq_index=0),
            SweepDatapoint(s11_raw=0 + 1j, s21_raw=0j, freq_index=1),
        ]
    )

    svg = sweep.smith_chart_svg()

    assert svg.startswith("<?xml")
    assert "<svg" in svg
    assert "</svg>" in svg


def test_save_smith_chart_writes_svg(tmp_path: Path) -> None:
    sweep = SweepData([SweepDatapoint(s11_raw=1 + 0j, s21_raw=0j, freq_index=0)])
    output_path = tmp_path / "smith.svg"

    saved_path = sweep.save_smith_chart(output_path)

    assert saved_path == output_path
    assert saved_path.read_text(encoding="utf-8").startswith("<?xml")
