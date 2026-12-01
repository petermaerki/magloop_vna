"""Dataclasses for decoding NanoVNA-SAA2 sweep FIFO records."""

from __future__ import annotations

import pathlib
from dataclasses import dataclass
from io import BytesIO
from struct import calcsize, unpack

DIRECTORY_OF_THIS_FILE = pathlib.Path(__file__).parent
DIRECTORY_SVG = DIRECTORY_OF_THIS_FILE / pathlib.Path(__file__).stem
DIRECTORY_SVG.mkdir(parents=True, exist_ok=True)

_SWEEP_DATAPOINT_FORMAT = "<iiiiiihxxxxxx"
_SWEEP_DATAPOINT_SIZE = calcsize(_SWEEP_DATAPOINT_FORMAT)


@dataclass
class SweepDatapoint:
    s11_raw: complex
    s21_raw: complex
    freq_index: int

    @staticmethod
    def factory(payload: bytes) -> SweepDatapoint:
        (
            fwd_real,
            fwd_imag,
            rev0_real,
            rev0_imag,
            rev1_real,
            rev1_imag,
            freq_index,
        ) = unpack(_SWEEP_DATAPOINT_FORMAT, payload)
        fwd = complex(fwd_real, fwd_imag)
        refl = complex(rev0_real, rev0_imag)
        thru = complex(rev1_real, rev1_imag)
        return SweepDatapoint(
            s11_raw=refl / fwd,
            s21_raw=thru / fwd,
            freq_index=freq_index,
        )


class SweepData(list[SweepDatapoint]):
    @staticmethod
    def factory(payload: bytes) -> SweepData:
        if len(payload) % _SWEEP_DATAPOINT_SIZE:
            raise ValueError(
                f"Sweep payload length must be a multiple of "
                f"{_SWEEP_DATAPOINT_SIZE} bytes"
            )
        return SweepData(
            [
                SweepDatapoint.factory(payload[offset : offset + _SWEEP_DATAPOINT_SIZE])
                for offset in range(0, len(payload), _SWEEP_DATAPOINT_SIZE)
            ]
        )

    def smith_chart_svg(self) -> str:
        """Create an SVG Smith chart for this S11 sweep."""
        if not self:
            raise ValueError("Cannot create a Smith chart from empty SweepData")

        from matplotlib.figure import Figure  # noqa: PLC0415

        from .vna_scan_peter import _draw_smith_chart  # noqa: PLC0415

        datapoints = sorted(self, key=lambda datapoint: datapoint.freq_index)
        gamma = [datapoint.s11_raw for datapoint in datapoints]

        fig = Figure(figsize=(6, 6))
        ax = fig.subplots()
        _draw_smith_chart(ax)
        ax.plot(
            [value.real for value in gamma],
            [value.imag for value in gamma],
            color="#e63946",
            marker="o",
            markersize=3,
            linewidth=1.0,
        )
        ax.set_title(f"S11 Smith chart ({len(gamma)} points)")

        svg_buffer = BytesIO()
        fig.savefig(svg_buffer, format="svg", bbox_inches="tight")
        return svg_buffer.getvalue().decode("utf-8")

    def save_smith_chart(self, output_path: pathlib.Path) -> pathlib.Path:
        """Save the S11 sweep as an SVG Smith chart."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(self.smith_chart_svg(), encoding="utf-8")
        return output_path


def main() -> None:
    for index, hexload in enumerate(
        (
            "00 00 00 40 00 00 00 00 "
            "00 92 07 9A 80 F3 BC 12 "
            "6D 62 FF FF 43 D9 00 00 "
            "00 00 00 00 00 00 00 00",
            "00 00 00 40 00 00 00 00 A0 BD 05 EC 00 B8 36 40 F1 3B 00 00 04 8C FF FF 00 00 00 00 00 00 00 37 00 00 00 40 00 00 00 00 20 D0 25 F1 00 2D F4 40 71 0A 00 00 28 CD FF FF 01 00 00 00 00 00 00 7F 00 00 00 40 00 00 00 00 10 0F 47 F6 00 1C 53 41 D1 B1 00 00 17 16 00 00 02 00 00 00 00 00 00 5C 00 00 00 40 00 00 00 00 40 24 60 FB 80 6F 5A 41 1C 3F 00 00 55 BD FF FF 03 00 00 00 00 00 00 72 00 00 00 40 00 00 00 00 60 97 68 00 00 AB 04 41 48 DD FF FF C8 B6 FF FF 04 00 00 00 00 00 00 23 00 00 00 40 00 00 00 00 A0 21 5D 05 00 A6 59 40 B1 9D 00 00 A9 53 00 00 05 00 00 00 00 00 00 48 00 00 00 40 00 00 00 00 20 D6 37 0A 80 FD 5A 3F EB 0D 00 00 B3 59 00 00 06 00 00 00 00 00 00 54 00 00 00 40 00 00 00 00 D0 67 F5 0E C0 D3 04 3E 30 B7 FF FF B9 F7 FF FF 07 00 00 00 00 00 00 06 00 00 00 40 00 00 00 00 80 3F 93 13 C0 B1 59 3C 1D 9F 00 00 21 01 00 00 08 00 00 00 00 00 00 76 00 00 00 40 00 00 00 00 80 C3 05 18 80 0A 5F 3A 31 0F 00 00 1E 85 FF FF 09 00 00 00 00 00 00 78 00 00 00 40 00 00 00 00 00 DC 4D 1C 80 F4 17 38 B5 22 00 00 EF AE FF FF 0A 00 00 00 00 00 00 ED 00 00 00 40 00 00 00 00 80 46 64 20 00 9E 7F 35 90 E4 00 00 FC F8 FF FF 0B 00 00 00 00 00 00 D8 00 00 00 40 00 00 00 00 40 DB 45 24 00 E3 A4 32 CD 76 00 00 CC 30 00 00 0C 00 00 00 00 00 00 A5 00 00 00 40 00 00 00 00 80 73 E7 27 00 A0 83 2F 9C 2E 00 00 B0 22 00 00 0D 00 00 00 00 00 00 A5 00 00 00 40 00 00 00 00 00 54 4E 2B 40 2E 1F 2C C0 F1 FF FF 2E 64 00 00 0E 00 00 00 00 00 00 AA 00 00 00 40 00 00 00 00 80 B8 6B 2E 80 B7 84 28 CD 17 00 00 FA F9 FF FF 0F 00 00 00 00 00 00 E1 00 00 00 40 00 00 00 00 00 74 47 31 00 6B B0 24 A1 3D 00 00 DE EA FF FF 10 00 00 00 00 00 00 B8 00 00 00 40 00 00 00 00 80 9A D2 33 C0 13 AB 20 91 2F 00 00 E2 AB FF FF 11 00 00 00 00 00 00 A2 00 00 00 40 00 00 00 00 80 74 0D 36 00 68 7B 1C 88 36 00 00 EE 16 00 00 12 00 00 00 00 00 00 BD 00 00 00 40 00 00 00 00 00 67 F9 37 20 1A 24 18 17 E1 FF FF 99 03 00 00 13 00 00 00 00 00 00 87 00 00 00 40 00 00 00 00 80 DC 90 39 00 93 AA 13 19 62 00 00 D1 1C 00 00 14 00 00 00 00 00 00 9E 00 00 00 40 00 00 00 00 00 14 CE 3A E0 F5 18 0F A0 D0 FF FF 02 D4 FF FF 15 00 00 00 00 00 00 EC 00 00 00 40 00 00 00 00 80 55 B1 3B 60 68 6F 0A 2C 5E 00 00 97 D8 FF FF 16 00 00 00 00 00 00 A2 00 00 00 40 00 00 00 00 80 30 39 3C 20 9A BD 05 91 14 00 00 7C EB FF FF 17 00 00 00 00 00 00 F9 00 00 00 40 00 00 00 00 C0 CB 65 3C F0 99 03 01 10 B0 00 00 07 93 FF FF 18 00 00 00 00 00 00 CA 00 00 00 40 00 00 00 00 C0 7D 36 3C F8 1E 4E FC 7E F6 FF FF E8 AF FF FF 19 00 00 00 00 00 00 00 00 00 00 40 00 00 00 00 C0 3F A9 3B E0 36 99 F7 51 B0 FF FF E9 AE FF FF 1A 00 00 00 00 00 00 FA",
        ),
        start=1,
    ):
        payload = bytes.fromhex(hexload)

        sd = SweepData.factory(payload=payload)
        print("-" * 80)
        print(sd)
        sd.save_smith_chart(DIRECTORY_SVG / f"smithchard_{index}.svg")


if __name__ == "__main__":
    main()
