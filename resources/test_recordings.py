"""Run the web application's resonance search on recorded S1P measurements."""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

import numpy as np
from resources.calibration_sweep import CalibrationMeasurement
from resources.resonance_search import ResonanceSearch
from resources.smith_chart import smith_chart_svg

from magloop_vna.vna_scan_peter import (
    FileDataSource,
    ScanResult,
    ScanState,
    _save_phase_swr_svg,
)

ROOT = Path(__file__).resolve().parent.parent
MAX_STEPS = 20
REQUIRED_GOOD_SCANS = 3


def _has_stable_good_scans(results: list[ScanResult]) -> bool:
    return len(results) >= REQUIRED_GOOD_SCANS and all(
        result.state_before == ScanState.GOOD_SCAN
        and result.state_after == ScanState.GOOD_SCAN
        and result.f_res is not None
        for result in results[-REQUIRED_GOOD_SCANS:]
    )


def prepare_output_dir(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Output directory must not be a symlink: {path}")
    path.mkdir(parents=True, exist_ok=True)
    entries = list(path.iterdir())
    for entry in entries:
        if (
            not entry.is_symlink()
            and entry.is_dir()
            and re.fullmatch(r"browser_vna_\d{8}_\d{6}_\d{6}", entry.name)
        ):
            continue
        if (
            entry.is_symlink()
            or not entry.is_dir()
            or not re.fullmatch(r"(?:\d{8}_\d{4}(?:_\d+)?|\d{3,}_.+)", entry.name)
        ):
            raise ValueError(f"Unexpected item in output directory, not deleting: {entry}")
    for entry in entries:
        if not re.fullmatch(r"browser_vna_\d{8}_\d{6}_\d{6}", entry.name):
            shutil.rmtree(entry)


def scan_recording(path: Path, output_dir: Path | None = None) -> list[ScanResult]:
    """Replay the recorded, already calibrated S11 data through the web scan."""
    source = FileDataSource(path.resolve())
    search = ResonanceSearch(None, source=source)
    results = []
    for step in range(1, MAX_STEPS + REQUIRED_GOOD_SCANS + 1):
        segments = search.next_segments()
        frequencies = tuple(
            segment.start_hz + i * segment.step_hz
            for segment in segments
            for i in range(segment.points)
        )
        gamma = source.measure(np.asarray(frequencies, dtype=float))
        measurement = CalibrationMeasurement(frequencies, tuple(gamma))
        result = search.process(measurement)
        results.append(result)
        if output_dir is not None:
            output_dir.mkdir(parents=True, exist_ok=True)
            stem = (
                f"{step:02d}_{result.state_before.value}"
                f"_{len(result.grid)}pts_{result.cfg.segments}_segments"
            )
            frequency = (
                f"{result.f_res / 1e6:.4f}MHz"
                if result.f_res is not None else "no_resonance"
            )
            title = (
                f"{path.stem}  step {step}  "
                f"{result.state_before.value} → {result.state_after.value}  {frequency}"
            )
            _save_phase_swr_svg(
                result.grid, result.gamma, result.f_res,
                output_dir / f"{stem}_phase.svg", title,
            )
            resonance = (
                result
                if result.state_after == ScanState.GOOD_SCAN
                and result.circle_ok
                and result.tau_s is not None
                else None
            )
            try:
                svg = smith_chart_svg(
                    live=measurement.s11_raw,
                    frequencies_hz=measurement.frequencies_hz,
                    resonance=resonance,
                )
            except ValueError as exc:
                if resonance is None:
                    raise
                print(
                    f"{path.name}, step {step}: resonance display failed: {exc}; "
                    "showing measured values.",
                    file=sys.stderr,
                )
                svg = smith_chart_svg(
                    live=measurement.s11_raw,
                    frequencies_hz=measurement.frequencies_hz,
                )
            (output_dir / f"{stem}_smith.svg").write_text(
                svg, encoding="utf-8"
            )
        if (
            result.state_after == ScanState.INITIAL_SCAN
            or _has_stable_good_scans(results)
            or (step >= MAX_STEPS and result.state_after != ScanState.GOOD_SCAN)
        ):
            break
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files", nargs="*", type=Path,
        help="S1P files to replay (default: all files in test_data_raw)",
    )
    parser.add_argument(
        "--no-plots", action="store_true", help="do not write SVG plots"
    )
    args = parser.parse_args()
    files = args.files or sorted((ROOT / "test_data_raw").glob("*.s1p"))
    if not files:
        parser.error("no S1P files found in test_data_raw")

    output_root = None
    if not args.no_plots:
        output_root = ROOT / "test_data_output"
        for path in files:
            if not path.is_file():
                parser.error(f"not a file: {path}")
            if path.resolve().is_relative_to(output_root.resolve()):
                parser.error(f"input file is inside output directory: {path}")
        prepare_output_dir(output_root)
        print(f"Plots: {output_root}")

    found = 0
    for index, path in enumerate(files, 1):
        output_dir = output_root / f"{index:03d}_{path.stem}" if output_root else None
        if output_dir is not None:
            output_dir.mkdir()
        results = scan_recording(path, output_dir)
        result = results[-1]
        if _has_stable_good_scans(results):
            found += 1
            print(f"{path.name}: GOOD_SCAN, {result.f_res / 1e6:.6f} MHz ({len(results)} steps)")
        else:
            if result.state_after == ScanState.INITIAL_SCAN:
                reason = "resonance not found or lost"
            elif result.state_after == ScanState.GOOD_SCAN and result.f_res is None:
                reason = "resonance frequency missing"
            elif result.state_after == ScanState.GOOD_SCAN:
                reason = "fewer than 3 consecutive good scans"
            else:
                reason = "step limit reached"
            print(f"{path.name}: {reason} ({len(results)} steps)")
            if output_dir is not None:
                (output_dir / "failed_note.md").write_text(
                    f"# Resonance search failed\n\n"
                    f"- Input: {path.resolve()}\n"
                    f"- Reason: {reason}\n"
                    f"- Steps: {len(results)}\n"
                    f"- Last scan: {result.state_before.value} → {result.state_after.value}\n",
                    encoding="utf-8",
                )
    print(f"Resonance found: {found}/{len(files)}")
    return 0 if found == len(files) else 1


if __name__ == "__main__":
    raise SystemExit(main())
