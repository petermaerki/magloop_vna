"""Utility helpers for reading and interpolating S1P measurement files."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

_HERE = Path(__file__).resolve().parent
# repo root is three levels up: vna_resonance/ → NanoVNASaver/ → src/ → repo/
_REPO_ROOT = _HERE.parent.parent.parent

RAW_DATA_DIR = _HERE.parent.parent / "test_data_raw"
# SVG test output – separate from the Python test suite under tests/
TESTS_DIR = _REPO_ROOT / "vna_resonance_output"
DEBUG_SEARCH_DIR = _REPO_ROOT / "debug_search_output"


@dataclass
class SweepConfig:
    """VNA sweep configuration for a log-spaced scan without duplicate frequencies.

    Attributes
    ----------
    segments : int
        Number of sweep segments (minimised — fewer segments = faster scan).
    points_per_segment : int
        Points per segment (same for every segment).
    segment_starts : list[float]
        Start frequency in Hz for each segment.
    segment_stops : list[float]
        Stop frequency in Hz for each segment.
    step_ratio_actual : float
        Actual multiplicative step between adjacent frequencies (≤ requested).
    """
    segments: int
    points_per_segment: int
    segment_starts: list[float]
    segment_stops: list[float]
    step_ratio_actual: float


def grid(
    f_min_hz: float = 1.5e6,
    f_max_hz: float = 60e6,
    step_ratio: float = 1.0679,
    max_pts_per_segment: int = 101,
    overhead_ms: float = 16.0,
    t_pt_ms: float = 1.0,
) -> SweepConfig:
    """Compute VNA segment-sweep parameters for a log-spaced scan without duplicates.

    The NanoVNA sweeps **linearly** within each segment, so the worst-case step
    ratio occurs at the LOW-frequency end of each segment:

        max_ratio = 1 + (r − 1) / (M − 1)   where r = f_stop / f_start

    This must stay ≤ step_ratio, giving the minimum required M per segment.

    Among all feasible (N, M) pairs, the one minimising total scan time is
    chosen::

        time = N × overhead_ms + N × M × t_pt_ms

    Parameters
    ----------
    f_min_hz, f_max_hz : float
        Scan range in Hz.
    step_ratio : float
        Max allowed multiplicative step between adjacent measurements (e.g. 1.068).
    max_pts_per_segment : int
        Hardware limit on points per segment (default 101 for NanoVNA SAA2).
    overhead_ms : float
        Fixed time overhead per segment in ms (default 16 ms, optimised driver).
    t_pt_ms : float
        Measurement time per point in ms (default 1 ms at 1 kHz bandwidth).

    Returns
    -------
    SweepConfig
        N segments × M linearly spaced points, no duplicate frequencies.
    """
    R = f_max_hz / f_min_hz
    dr = step_ratio - 1.0

    best_time = float("inf")
    best_N = best_M = 1

    for N in range(1, 10_000):
        r = R ** (1.0 / N)
        M = max(2, math.ceil((r - 1) / dr + 1))
        if M > max_pts_per_segment:
            continue
        t = N * overhead_ms + N * M * t_pt_ms
        if t < best_time:
            best_time = t
            best_N, best_M = N, M
        elif t > best_time + overhead_ms:
            break  # time increasing monotonically from here

    N, M = best_N, best_M
    total = N * M

    sr_actual = R ** (1.0 / (total - 1))

    starts = [f_min_hz * sr_actual ** (k * M) for k in range(N)]
    stops = [f_min_hz * sr_actual ** (k * M + M - 1) for k in range(N)]

    return SweepConfig(
        segments=N,
        points_per_segment=M,
        segment_starts=starts,
        segment_stops=stops,
        step_ratio_actual=sr_actual,
    )


def parse_s1p(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """Parse an S1P file (HZ S RI format).

    Returns
    -------
    freqs_hz : ndarray, shape (N,)
    gamma    : ndarray of complex, shape (N,)
    """
    freqs: list[float] = []
    gammas: list[complex] = []
    with path.open() as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("!") or line.startswith("#"):
                continue
            parts = line.split()
            freqs.append(float(parts[0]))
            gammas.append(complex(float(parts[1]), float(parts[2])))
    return np.array(freqs), np.array(gammas)


def interpolate_gamma(filename: str | Path, freq_hz: float) -> complex:
    """Return the reflection coefficient γ at *freq_hz* Hz from a test_data_raw file.

    The file is looked up in *test_data_raw/* when *filename* is given as a bare
    name or relative path.  Values are linearly interpolated between the two
    adjacent measured frequencies.

    Parameters
    ----------
    filename : str or Path
        File name (e.g. ``"20260820_1739_baby_swr_1p6_330grad_7MHz.s1p"``) or
        an absolute path to the S1P file.
    freq_hz : float
        Query frequency in Hz.

    Returns
    -------
    complex
        Linearly interpolated γ = real + j·imag at *freq_hz*.

    Raises
    ------
    ValueError
        If *freq_hz* is outside the measured frequency range.
    """
    path = Path(filename)
    if not path.is_absolute():
        path = RAW_DATA_DIR / path

    freqs, gamma = parse_s1p(path)

    if freq_hz < freqs[0] or freq_hz > freqs[-1]:
        raise ValueError(
            f"freq_hz={freq_hz:.0f} Hz is outside the measured range "
            f"[{freqs[0]:.0f}, {freqs[-1]:.0f}] Hz"
        )

    real = float(np.interp(freq_hz, freqs, gamma.real))
    imag = float(np.interp(freq_hz, freqs, gamma.imag))
    return complex(real, imag)
