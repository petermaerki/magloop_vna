#!/usr/bin/env python3
"""Resonance scanner state machine for VNA measurements.

Designed for later port into nanoVNA Saver.  Scanner logic is separated via
DataSource so the same state machine runs against saved S1P files (for tests)
or a live VNA implementation.

States
------
initial_scan  : wide scan over the full frequency range to find a resonance
zoom_scan     : iteratively narrow the scan window around the detected resonance
good_scan     : tracks raw measurements; displays averaged recent sweeps
park_scan     : monitors a matched load at 100–110 kHz

Transitions
-----------
initial_scan  → zoom_scan        resonance detected in wide scan
zoom_scan     → zoom_scan        zoom_in: resonance found, refine resolution
zoom_scan     → good_scan        resonance_good: resolved loaded bandwidth + circle visible
zoom_scan     → initial_scan     resonance_lost: no resonance detected
good_scan     → good_scan        tracking_resonance: apply 5% of drift up to one
                               grid step; re-centre fully for larger drift
good_scan     → initial_scan     resonance_lost: circle no longer visible
any scan      → park_scan        all measured SWR values are below 1.5
park_scan     → initial_scan     any measured SWR is 1.5 or greater

In good_scan, raw measurements drive tracking so large changes are handled
immediately. The avg parameter sets the number of complex S11 sweeps averaged
for display (default 1: no averaging). Sweeps are interpolated onto the current
frequencies without extrapolation. Large drift or resonance loss resets this
averaging history.
Changing avg keeps the newest raw sweeps that fit in the updated window.
Zoom targets a quarter of the measured raster spacing (8-101 points), stopping
at the loaded bandwidth / 5 when the current window is bandwidth-based.
Its window preserves the previous raster uncertainty and enough samples for
detection. Good requires five samples per estimated bandwidth. Bandwidth
estimates are not limited to a fixed fraction of the resonance frequency.
The pts target (4-101, default GOOD_PTS) applies only in good_scan.
Good windows target a 270-degree arc; zoom retains an extra bandwidth margin.

Test output
-----------
    vna_resonance_output/<stem>/01_initial_scan_<npts>pts_<N>_segments_<M>_pts.svg
    vna_resonance_output/<stem>/01_initial_scan_<npts>pts_<N>_segments_<M>_pts_circle.svg

Search debug output
-------------------
Set debug_save_search_svg = True to save one test-style SVG and the displayed
S11 data as S1P for each displayed sweep, under debug_search_output/<timestamp>/.
Sweeps superseded while the UI is busy or skipped by the good_scan refresh
interval are not displayed or saved. The refresh interval does not slow scans
or change the averaging and tracking.
Without a valid circle, the SVG shows phase/SWR; otherwise it shows Smith/SWR.
    tests/<stem>/02_zoom_scan_...
    ...  (stops at first good_scan step, inclusive)
"""

from __future__ import annotations

import enum
import logging
import math
import shutil
from typing import TYPE_CHECKING
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

try:
    from .utils import RAW_DATA_DIR, TESTS_DIR, SweepConfig, grid as compute_grid, parse_s1p
except ImportError:
    from utils import RAW_DATA_DIR, TESTS_DIR, SweepConfig, grid as compute_grid, parse_s1p

if TYPE_CHECKING:
    from matplotlib.axes import Axes

# ── constants ────────────────────────────────────────────────────────────────

STEP_RATIO_INITIAL: float = 1.0679
F_MIN_HZ: float = 1.5e6
F_MAX_HZ: float = 60e6
ZOOM_PTS_MIN: int = 8
ZOOM_PTS_MAX: int = 101
_ZOOM_REFINEMENT_FACTOR: int = 4
_ZOOM_POINTS_PER_BLOADED: int = 5
GOOD_PTS_MIN: int = 4
GOOD_PTS_MAX: int = 101
GOOD_PTS: int = 12 # 30 Gerade zahl ist gut dann hat es ein Punkt bei der Resonanz.
debug_save_search_svg: bool = False
MIN_STEP_RATIO: float = 1.0001

_CIRCLE_MIN_PTS: int = 4
_CIRCLE_MAX_REVERSE_FRACTION: float = 0.05
_ZOOM_MAX_INVALID_SCANS: int = 4
_TAU_MAX_INITIAL_DEVIATION: float = 0.20
_TAU_ADJUSTMENT_FRACTION: float = 0.10

_ARC_DEG: float = 270.0
_ARC_TAN: float = math.tan(math.radians(_ARC_DEG / 2) / 2)   # tan(67.5°) ≈ 2.414
_BLOADED_SAFETY: float = 2.0

COLOR_BLUE = "#4477cc"
COLOR_RED = "#e63946"
COLOR_GREEN = "#00aa00"
COLOR_GRID = "#c7c7c7"
COLOR_BLACK = "#000000"
COLOR_BG = "white"


# ── data source abstraction ───────────────────────────────────────────────────

class DataSource(ABC):
    """Abstract provider of VNA gamma measurements.

    Replace FileDataSource with a VnaDataSource that calls the real hardware.
    The scanner code stays identical.
    """

    @property
    @abstractmethod
    def f_min_hz(self) -> float: ...

    @property
    @abstractmethod
    def f_max_hz(self) -> float: ...

    @abstractmethod
    def measure(self, freqs_hz: np.ndarray) -> np.ndarray:
        """Return complex gamma values at the requested frequencies."""


class FileDataSource(DataSource):
    """Simulate VNA measurements by interpolating a saved S1P file."""

    def __init__(self, s1p_path: Path | str) -> None:
        path = Path(s1p_path)
        if not path.is_absolute():
            path = RAW_DATA_DIR / path
        self._freqs, self._gamma = parse_s1p(path)

    @property
    def f_min_hz(self) -> float:
        return float(self._freqs[0])

    @property
    def f_max_hz(self) -> float:
        return float(self._freqs[-1])

    def measure(self, freqs_hz: np.ndarray) -> np.ndarray:
        return (
            np.interp(freqs_hz, self._freqs, self._gamma.real)
            + 1j * np.interp(freqs_hz, self._freqs, self._gamma.imag)
        )


# ── state machine types ───────────────────────────────────────────────────────

class ScanState(enum.Enum):
    INITIAL_SCAN = "initial_scan"
    ZOOM_SCAN    = "zoom_scan"
    GOOD_SCAN    = "good_scan"
    PARK_SCAN    = "park_scan"


PARK_START_HZ = 100_000
PARK_STOP_HZ = 110_000
PARK_POINTS = 11
PARK_MAX_SWR = 1.5
PARK_MAX_REFLECTION = (PARK_MAX_SWR - 1) / (PARK_MAX_SWR + 1)


@dataclass
class ScanResult:
    """Display data for one step; good_scan values use averaged complex S11.

    averaged_sweeps is the largest contributor count at a displayed frequency.
    """
    state_before: ScanState
    state_after:  ScanState
    cfg:          SweepConfig
    grid:         np.ndarray
    gamma:        np.ndarray
    f_res:        float | None   # detected resonance frequency, Hz
    tau_s:        float | None   # cable-delay estimate, seconds
    bint_est:     float | None   # internal bandwidth estimate, Hz
    circle_ok:    bool           # True when gamma arc looks like a resonance
    averaged_sweeps: int = 1
    tau_limit_reached: bool = False
    tau_initial_s: float | None = None


# ── signal-processing helpers ────────────────────────────────────────────────

def _vna_grid(cfg: SweepConfig) -> np.ndarray:
    parts = [
        np.linspace(start, stop, cfg.points_per_segment)
        for start, stop in zip(cfg.segment_starts, cfg.segment_stops)
    ]
    return np.concatenate(parts)


def _grid_spacing_at(grid: np.ndarray, frequency: float) -> float:
    right = int(np.searchsorted(grid, frequency, side="right"))
    right = min(max(right, 1), len(grid) - 1)
    return float(grid[right] - grid[right - 1])


def _estimate_tau_linear(grid: np.ndarray, gamma_grid: np.ndarray) -> float:
    phase = np.unwrap(np.angle(gamma_grid))
    slope = np.polyfit(grid, phase, 1)[0]
    return -slope / (4.0 * math.pi)


def _detrended_phase(grid: np.ndarray, gamma_grid: np.ndarray) -> np.ndarray:
    phase = np.unwrap(np.angle(gamma_grid))
    if len(grid) < 6:
        # Edge intervals estimate background slope without fitting away resonance.
        slope = 0.5 * (
            (phase[1] - phase[0]) / (grid[1] - grid[0])
            + (phase[-1] - phase[-2]) / (grid[-1] - grid[-2])
        )
        return phase - (phase[0] + slope * (grid - grid[0]))
    span = grid[-1] - grid[0]
    if not math.isfinite(span) or span <= 0:
        raise ValueError("Phase fit requires an increasing frequency range")
    normalized_grid = 2.0 * ((grid - grid[0]) / span) - 1.0
    coeffs = np.polyfit(normalized_grid, phase, 3)
    return phase - np.polyval(coeffs, normalized_grid)


def _detect(grid: np.ndarray, gamma_grid: np.ndarray) -> float | None:
    if len(grid) < 4:
        return None
    phase_det = _detrended_phase(grid, gamma_grid)
    steps = np.abs(np.diff(phase_det))
    phase_scale = max(1.0, float(np.max(np.abs(np.unwrap(np.angle(gamma_grid))))))
    if steps.max() <= 32 * np.finfo(float).eps * phase_scale:
        return None
    i = int(np.argmax(steps))
    return float((grid[i] + grid[i + 1]) / 2)


def _circle_feasible(gamma_grid: np.ndarray) -> bool:
    if len(gamma_grid) < _CIRCLE_MIN_PTS:
        return False
    phase = np.unwrap(np.angle(gamma_grid))
    return float(np.max(phase) - np.min(phase)) > 0.4


def _fit_circle(gamma: np.ndarray) -> tuple[complex, float]:
    x = gamma.real
    y = gamma.imag
    A = np.column_stack([x, y, np.ones(len(x))])
    rhs = -(x**2 + y**2)
    coeffs, _, _, _ = np.linalg.lstsq(A, rhs, rcond=None)
    a, b, c = coeffs
    cx = -a / 2.0
    cy = -b / 2.0
    radius = float(np.sqrt(max(0.0, cx**2 + cy**2 - c)))
    return complex(cx, cy), radius


def _compute_fres_bloaded(freqs_hz: np.ndarray, gamma: np.ndarray) -> tuple[float, float]:
    center, _ = _fit_circle(gamma)
    theta_res_geom = float(np.angle(-center))
    raw_theta = np.angle(gamma - center)
    delta = np.unwrap(raw_theta - theta_res_geom)

    x = np.tan(delta / 2)
    w = 1.0 / (1.0 + x ** 2)
    sw = np.sqrt(w)
    A = np.column_stack([sw, sw * x])
    coeffs, _, rank, _ = np.linalg.lstsq(A, sw * freqs_hz, rcond=None)
    if rank < 2:
        raise ValueError("Cannot fit resonance frequency from circle")
    return float(coeffs[0]), 2.0 * abs(float(coeffs[1]))


def _intrinsic_bandwidth(center: complex, radius: float, bloaded: float) -> float:
    """Estimate internal bandwidth for a one-port resonance with lossless coupling."""
    distance = abs(center)
    if not (
        math.isfinite(distance)
        and distance > 0
        and math.isfinite(radius)
        and radius > 0
        and math.isfinite(bloaded)
        and bloaded > 0
    ):
        raise ValueError("Invalid circle or loaded bandwidth for intrinsic bandwidth")
    return bloaded * distance / (distance + radius)


def _resolved_circle(
    grid: np.ndarray, gamma_grid: np.ndarray, tau_s: float | None
) -> tuple[float, float] | None:
    if (
        tau_s is None
        or not math.isfinite(tau_s)
        or len(grid) < _CIRCLE_MIN_PTS
        or not np.all(np.isfinite(grid))
        or not np.all(np.isfinite(gamma_grid))
    ):
        return None
    gamma = gamma_grid * np.exp(1j * 4.0 * np.pi * grid * tau_s)
    if np.max(np.abs(gamma - gamma[0])) < 1e-8:
        return None
    try:
        center, radius = _fit_circle(gamma)
    except np.linalg.LinAlgError:
        logger.warning("Could not fit resonance circle", exc_info=True)
        return None
    if radius <= 0 or abs(center) < radius * 1e-6:
        return None
    residual = np.sqrt(np.mean((np.abs(gamma - center) - radius) ** 2))
    angles = np.unwrap(np.angle(gamma - center))
    steps = np.diff(angles)
    forward = float(np.sum(steps[steps > 0]))
    backward = float(-np.sum(steps[steps < 0]))
    if (
        residual > 0.10 * radius
        or np.ptp(angles) < 2.0
        or min(forward, backward) > _CIRCLE_MAX_REVERSE_FRACTION * max(forward, backward)
    ):
        return None
    try:
        f_res, bloaded = _compute_fres_bloaded(grid, gamma)
        if len(grid) == _CIRCLE_MIN_PTS:
            # Four noisy points can fit a circle by chance; also check the
            # expected frequency progression around the resonance circle.
            x = np.tan(np.unwrap(np.angle(gamma - center) - np.angle(-center)) / 2)
            weights = 1.0 / (1.0 + x**2)
            sw = np.sqrt(weights)
            design = np.column_stack([sw, sw * x])
            coeffs, _, _, _ = np.linalg.lstsq(design, sw * grid, rcond=None)
            error = np.sqrt(np.average((grid - (coeffs[0] + coeffs[1] * x)) ** 2,
                                       weights=weights))
            if error > 0.035 * (grid[-1] - grid[0]):
                return None
    except (ValueError, FloatingPointError, np.linalg.LinAlgError, ZeroDivisionError):
        logger.warning("Could not estimate resonance circle parameters", exc_info=True)
        return None
    if not (grid[0] <= f_res <= grid[-1] and math.isfinite(bloaded) and bloaded > 0):
        return None
    return f_res, bloaded


def _fit_circle_and_delay(
    corrected: np.ndarray,
    offset: np.ndarray,
    center: complex,
    radius: float,
    low_ns: float,
    high_ns: float,
) -> tuple[float | None, bool]:
    """Fit the circle and bounded delay with damped Gauss-Newton steps."""
    if not low_ns <= 0 <= high_ns:
        raise ValueError("Previous delay is outside the initial delay bounds")

    # Scale the delay to units of 10 ns, matching the other fit parameters.
    params = np.array([center.real, center.imag, radius, 0.0])
    lower = np.array([-np.inf, -np.inf, 0.0, low_ns / 10])
    upper = np.array([np.inf, np.inf, np.inf, high_ns / 10])
    angular_offset = 4.0 * np.pi * offset * 10
    damping = 1e-3

    def evaluate(values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        rotated = corrected * np.exp(1j * angular_offset * values[3])
        delta = rotated - complex(values[0], values[1])
        distance = np.abs(delta)
        direction = np.divide(
            delta, distance, out=np.zeros_like(delta), where=distance > 0
        )
        residual = distance - values[2]
        jacobian = np.column_stack((
            -direction.real,
            -direction.imag,
            -np.ones(len(delta)),
            (np.conj(direction) * (1j * angular_offset * rotated)).real,
        ))
        return residual, jacobian

    residual, jacobian = evaluate(params)
    cost = float(residual @ residual) / 2
    for _ in range(200):
        gradient = jacobian.T @ residual
        projected_gradient = gradient.copy()
        projected_gradient[(params <= lower) & (gradient > 0)] = 0
        projected_gradient[(params >= upper) & (gradient < 0)] = 0
        if np.max(np.abs(projected_gradient)) < 1e-12:
            break
        step, _, _, _ = np.linalg.lstsq(
            np.vstack((jacobian, math.sqrt(damping) * np.eye(4))),
            np.concatenate((-residual, np.zeros(4))),
            rcond=None,
        )
        trial = np.clip(params + step, lower, upper)
        trial_residual, trial_jacobian = evaluate(trial)
        trial_cost = float(trial_residual @ trial_residual) / 2
        if trial_cost < cost:
            improvement = cost - trial_cost
            step_size = np.linalg.norm(trial - params)
            params, residual, jacobian = trial, trial_residual, trial_jacobian
            previous_cost, cost = cost, trial_cost
            damping = max(damping / 3, 1e-15)
            if (
                improvement < 1e-10 * previous_cost
                or step_size < 1e-10 * (1e-10 + np.linalg.norm(params))
            ):
                break
        else:
            if (
                np.linalg.norm(trial - params) < 1e-10 * (1e-10 + np.linalg.norm(params))
                and np.max(np.abs(projected_gradient)) < 1e-10
            ):
                break
            damping *= 10
    else:
        raise ValueError("Delay fit did not converge within 200 iterations")

    limited = params[3] <= lower[3] or params[3] >= upper[3]
    if np.linalg.matrix_rank(jacobian) < 4:
        return None, bool(limited)
    return float(params[3] * 10), bool(limited)


def _refine_tau(
    grid: np.ndarray, gamma_grid: np.ndarray, previous_tau: float, initial_tau: float
) -> tuple[float | None, bool]:
    if len(grid) <= 4:
        logger.info("Cannot reliably fit delay from four or fewer points")
        return None, False

    max_deviation = _TAU_MAX_INITIAL_DEVIATION * abs(initial_tau)
    if max_deviation == 0:
        logger.info("Cannot refine a zero initial delay within a relative limit")
        return None, True
    low_ns = (initial_tau - max_deviation - previous_tau) * 1e9
    high_ns = (initial_tau + max_deviation - previous_tau) * 1e9

    corrected = gamma_grid * np.exp(1j * 4.0 * np.pi * grid * previous_tau)
    limit_reached = False
    try:
        center, radius = _fit_circle(corrected)
        if radius <= 0:
            logger.info("Cannot fit delay to a zero-radius circle")
            return None, False
        # A constant rotation is absorbed by the center; fit the delay in ns.
        offset = (grid - np.mean(grid)) * 1e-9

        change_ns, limit_reached = _fit_circle_and_delay(
            corrected, offset, center, radius, low_ns, high_ns
        )
        if change_ns is None:
            logger.info("Cannot estimate delay from a rank-deficient circle fit")
            return None, limit_reached
        fitted_tau = previous_tau + change_ns * 1e-9
        candidate = previous_tau + _TAU_ADJUSTMENT_FRACTION * change_ns * 1e-9
        if not math.isfinite(fitted_tau) or not math.isfinite(candidate):
            logger.warning("Resonance delay fit returned non-finite values")
            return None, limit_reached
        if _resolved_circle(grid, gamma_grid, fitted_tau) is None:
            logger.info("Fitted delay does not produce a reliable resonance circle")
            return None, limit_reached
        return candidate, limit_reached
    except (ValueError, FloatingPointError, np.linalg.LinAlgError):
        logger.warning("Could not refine resonance delay", exc_info=True)
        return None, limit_reached


def _detect_tracked(
    grid: np.ndarray, gamma_grid: np.ndarray, tau_s: float | None,
    *, prefer_fit: bool = False,
) -> tuple[float | None, bool]:
    fitted = _resolved_circle(grid, gamma_grid, tau_s)
    if fitted is not None:
        return fitted[0], True
    if prefer_fit:
        return None, False
    return _detect(grid, gamma_grid), False


def _estimate_bloaded(
    grid: np.ndarray,
    gamma_grid: np.ndarray,
    tau_s: float,
) -> float | None:
    if not _circle_feasible(gamma_grid) and _resolved_circle(
        grid, gamma_grid, tau_s
    ) is None:
        return None
    try:
        gamma_corr = gamma_grid * np.exp(1j * 4.0 * np.pi * grid * tau_s)
        _, bloaded = _compute_fres_bloaded(grid, gamma_corr)
        if not (math.isfinite(bloaded) and bloaded > 0):
            return None
        return float(bloaded)
    except (ValueError, FloatingPointError, np.linalg.LinAlgError, ZeroDivisionError):
        return None


def _estimate_intrinsic_bandwidth(
    grid: np.ndarray, gamma: np.ndarray, tau_s: float, bloaded: float
) -> float | None:
    try:
        corrected = gamma * np.exp(1j * 4.0 * np.pi * grid * tau_s)
        center, radius = _fit_circle(corrected)
        return _intrinsic_bandwidth(center, radius, bloaded)
    except (ValueError, FloatingPointError, np.linalg.LinAlgError):
        logger.warning("Could not estimate intrinsic bandwidth", exc_info=True)
        return None


# ── scanner ───────────────────────────────────────────────────────────────────

class ResonanceScanner:
    """State machine that scans for and characterises a VNA resonance.

    Usage::

        scanner = ResonanceScanner(FileDataSource("my_antenna.s1p"))
        while True:
            result = scanner.step()
            # inspect result.state_after, result.f_res, result.gamma, …
            if result.state_after == ScanState.GOOD_SCAN:
                break  # or keep going to track resonance drift
    """

    def __init__(
        self, source: DataSource, avg: int = 1, pts: int | None = None
    ) -> None:
        if avg < 1:
            raise ValueError("avg must be at least 1")
        pts = GOOD_PTS if pts is None else pts
        if not GOOD_PTS_MIN <= pts <= GOOD_PTS_MAX:
            raise ValueError(f"pts must be between {GOOD_PTS_MIN} and {GOOD_PTS_MAX}")
        self._source = source
        self._avg = avg
        self._pts = pts
        self._state = ScanState.INITIAL_SCAN
        self._reset()

    @property
    def state(self) -> ScanState:
        return self._state

    def set_averaging(self, avg: int) -> None:
        if avg < 1:
            raise ValueError("avg must be at least 1")
        if avg != self._avg:
            self._recent_sweeps = deque(self._recent_sweeps, maxlen=avg)
            self._avg = avg

    def set_points(self, pts: int) -> None:
        if not GOOD_PTS_MIN <= pts <= GOOD_PTS_MAX:
            raise ValueError(f"pts must be between {GOOD_PTS_MIN} and {GOOD_PTS_MAX}")
        if pts != self._pts:
            self._pts = pts
            if self._state == ScanState.GOOD_SCAN:
                self._update_point_spacing()

    def step(self) -> ScanResult:
        """Execute one scan and advance the state machine."""
        state = self._state
        if state == ScanState.INITIAL_SCAN:
            self._reset()
        cfg, grid, gamma = self._measure()
        if not len(gamma) or len(gamma) != len(grid) or not np.all(np.isfinite(gamma)):
            raise ValueError("Invalid resonance scan measurements")
        matched = bool(np.all(np.abs(gamma) < PARK_MAX_REFLECTION))
        if matched:
            if self._source.f_min_hz > PARK_START_HZ or self._source.f_max_hz < PARK_STOP_HZ:
                raise ValueError("Park scan range is outside the measurement or calibration range")
            if state != ScanState.PARK_SCAN:
                self._reset()
                self._state = ScanState.PARK_SCAN
            return ScanResult(state, self._state, cfg, grid, gamma, None, None, None, False)
        if state == ScanState.PARK_SCAN:
            self._state = ScanState.INITIAL_SCAN
            self._reset()
            return ScanResult(state, self._state, cfg, grid, gamma, None, None, None, False)
        if state == ScanState.INITIAL_SCAN:
            return self._step_initial(cfg, grid, gamma)
        if state == ScanState.ZOOM_SCAN:
            return self._step_zoom(cfg, grid, gamma)
        return self._step_good(cfg, grid, gamma)

    # ── state handlers ────────────────────────────────────────────────────────

    def _step_initial(
        self, cfg: SweepConfig, grid: np.ndarray, gamma: np.ndarray
    ) -> ScanResult:
        self._tau_initial = _estimate_tau_linear(grid, gamma)
        self._tau_best = self._tau_initial
        f_res = _detect(grid, gamma)

        state_before = ScanState.INITIAL_SCAN
        if f_res is not None:
            self._f_res = f_res
            self._zoom_grid_spacing = _grid_spacing_at(grid, f_res)
            self._state = ScanState.ZOOM_SCAN
            self._narrow_around(f_res, bloaded_est=None)
        # else: stay in INITIAL_SCAN until a resonance appears

        return ScanResult(
            state_before=state_before,
            state_after=self._state,
            cfg=cfg,
            grid=grid,
            gamma=gamma,
            f_res=self._f_res,
            tau_s=self._tau_best,
            bint_est=None,
            circle_ok=_circle_feasible(gamma),
            tau_initial_s=self._tau_initial,
        )

    def _step_zoom(
        self, cfg: SweepConfig, grid: np.ndarray, gamma: np.ndarray
    ) -> ScanResult:
        state_before = ScanState.ZOOM_SCAN

        tau_limit_reached = False
        if self._tau_best is not None and self._tau_initial is not None:
            refined_tau, tau_limit_reached = _refine_tau(
                grid, gamma, self._tau_best, self._tau_initial
            )
            if refined_tau is not None:
                self._tau_best = refined_tau
        f_res, circle_ok = _detect_tracked(grid, gamma, self._tau_best)
        if f_res is not None:
            self._f_res = f_res
            self._zoom_grid_spacing = _grid_spacing_at(grid, f_res)

        bloaded_est = (
            _estimate_bloaded(grid, gamma, self._tau_best)
            if circle_ok and self._f_res is not None and self._tau_best is not None
            else None
        )

        resonance_good = (
            self._scan_is_bloaded_based
            and circle_ok
            and bloaded_est is not None
            and self._zoom_grid_spacing is not None
            and self._zoom_grid_spacing <= bloaded_est / _ZOOM_POINTS_PER_BLOADED
        )

        if f_res is None:
            # resonance_lost
            self._state = ScanState.INITIAL_SCAN
            self._reset()
        elif not circle_ok or bloaded_est is None:
            self._invalid_zoom_scans += 1
            if self._invalid_zoom_scans >= _ZOOM_MAX_INVALID_SCANS:
                logger.warning(
                    "Resonance search restarted: no reliable circle after %d zoom scans",
                    self._invalid_zoom_scans,
                )
                self._state = ScanState.INITIAL_SCAN
                self._reset()
            else:
                # Refine the same window without the bandwidth-based spacing limit.
                based_on_bandwidth = self._scan_is_bloaded_based
                self._scan_is_bloaded_based = False
                self._update_point_spacing()
                self._scan_is_bloaded_based = based_on_bandwidth
        elif resonance_good:
            # transition to good_scan; keep the loaded-bandwidth window for tracking
            self._invalid_zoom_scans = 0
            self._state = ScanState.GOOD_SCAN
            if bloaded_est is not None:
                self._bloaded_last = bloaded_est
            self._narrow_around(self._f_res, self._bloaded_last)
        else:
            # zoom_in: narrow the window (using loaded bandwidth if available)
            self._invalid_zoom_scans = 0
            if bloaded_est is not None:
                self._bloaded_last = bloaded_est
            self._narrow_around(self._f_res, bloaded_est)

        bint_est = (
            _estimate_intrinsic_bandwidth(grid, gamma, self._tau_best, bloaded_est)
            if f_res is not None and self._tau_best is not None and bloaded_est is not None
            else None
        )

        return ScanResult(
            state_before=state_before,
            state_after=self._state,
            cfg=cfg,
            grid=grid,
            gamma=gamma,
            f_res=self._f_res,
            tau_s=self._tau_best,
            bint_est=bint_est,
            circle_ok=circle_ok,
            tau_limit_reached=tau_limit_reached,
            tau_initial_s=self._tau_initial,
        )

    def _step_good(
        self, cfg: SweepConfig, grid: np.ndarray, gamma: np.ndarray
    ) -> ScanResult:
        state_before = ScanState.GOOD_SCAN
        averaged_sweeps = 1

        tau_limit_reached = False
        if self._tau_best is not None and self._tau_initial is not None:
            refined_tau, tau_limit_reached = _refine_tau(
                grid, gamma, self._tau_best, self._tau_initial
            )
            if refined_tau is not None:
                self._tau_best = refined_tau
        f_res, circle_ok = _detect_tracked(
            grid, gamma, self._tau_best, prefer_fit=True
        )
        if f_res is not None:
            self._f_res = f_res

        bloaded_est = (
            _estimate_bloaded(grid, gamma, self._tau_best)
            if self._f_res is not None and self._tau_best is not None
            else None
        )
        if bloaded_est is not None:
            self._bloaded_last = bloaded_est

        if not circle_ok or f_res is None:
            # resonance_lost
            self._state = ScanState.INITIAL_SCAN
            self._reset()
            f_res = None
        else:
            scan_center = float((grid[0] + grid[-1]) / 2)
            grid_spacing = _grid_spacing_at(grid, scan_center)
            drift = f_res - scan_center
            if abs(drift) > grid_spacing:
                self._recent_sweeps.clear()
            next_center = (
                f_res if abs(drift) > grid_spacing
                else scan_center + 0.05 * drift
            )
            self._narrow_around(next_center, self._bloaded_last)
            gamma, averaged_sweeps = self._average_good_sweeps(grid, gamma)
            f_res, circle_ok = _detect_tracked(
                grid, gamma, self._tau_best, prefer_fit=True
            )
            if not circle_ok or f_res is None:
                self._state = ScanState.INITIAL_SCAN
                self._reset()
            bloaded_est = (
                _estimate_bloaded(grid, gamma, self._tau_best)
                if f_res is not None and self._tau_best is not None
                else None
            )

        bint_est = (
            _estimate_intrinsic_bandwidth(grid, gamma, self._tau_best, bloaded_est)
            if f_res is not None and self._tau_best is not None and bloaded_est is not None
            else None
        )
        return ScanResult(
            state_before=state_before,
            state_after=self._state,
            cfg=cfg,
            grid=grid,
            gamma=gamma,
            f_res=f_res,
            tau_s=self._tau_best,
            bint_est=bint_est,
            circle_ok=circle_ok,
            averaged_sweeps=averaged_sweeps,
            tau_limit_reached=tau_limit_reached,
            tau_initial_s=self._tau_initial,
        )

    # ── internals ─────────────────────────────────────────────────────────────

    def _reset(self) -> None:
        self._f_lo: float = max(F_MIN_HZ, self._source.f_min_hz)
        self._f_hi: float = min(F_MAX_HZ, self._source.f_max_hz)
        self._step_ratio: float = STEP_RATIO_INITIAL
        self._f_res: float | None = None
        self._tau_best: float | None = None
        self._tau_initial: float | None = None
        self._bloaded_last: float | None = None
        self._scan_is_bloaded_based: bool = False
        self._invalid_zoom_scans: int = 0
        self._zoom_grid_spacing: float | None = None
        self._recent_sweeps: deque[tuple[np.ndarray, np.ndarray]] = deque(
            maxlen=self._avg
        )

    def _average_good_sweeps(
        self, grid: np.ndarray, gamma: np.ndarray
    ) -> tuple[np.ndarray, int]:
        self._recent_sweeps.append((grid.copy(), gamma.copy()))
        total = np.zeros_like(gamma, dtype=complex)
        count = np.zeros(len(grid), dtype=int)
        epsilon = np.finfo(float).eps
        for old_grid, old_gamma in self._recent_sweeps:
            # Include endpoints that differ only by floating-point roundoff.
            tolerance = 8 * epsilon * max(abs(old_grid[0]), abs(old_grid[-1]))
            overlap = (
                (grid >= old_grid[0] - tolerance)
                & (grid <= old_grid[-1] + tolerance)
            )
            total[overlap] += np.interp(grid[overlap], old_grid, old_gamma)
            count[overlap] += 1
        return total / count, int(np.max(count))

    def _measure(self) -> tuple[SweepConfig, np.ndarray, np.ndarray]:
        if self._state == ScanState.PARK_SCAN:
            cfg = SweepConfig(
                segments=1,
                points_per_segment=PARK_POINTS,
                segment_starts=[float(PARK_START_HZ)],
                segment_stops=[float(PARK_STOP_HZ)],
                step_ratio_actual=1 + (PARK_STOP_HZ - PARK_START_HZ)
                / (PARK_POINTS - 1) / PARK_START_HZ,
            )
        else:
            cfg = compute_grid(self._f_lo, self._f_hi, self._step_ratio)
        grid = _vna_grid(cfg)
        gamma = self._source.measure(grid)
        return cfg, grid, gamma

    def _narrow_around(self, f_res: float, bloaded_est: float | None) -> None:
        f_raw_lo = self._source.f_min_hz
        f_raw_hi = self._source.f_max_hz

        if bloaded_est is not None:
            safety = 1.0 if self._state == ScanState.GOOD_SCAN else _BLOADED_SAFETY
            delta_f = bloaded_est / 2.0 * _ARC_TAN * safety
            f_lo = max(f_res - delta_f, f_raw_lo)
            f_hi = min(f_res + delta_f, f_raw_hi)
            self._scan_is_bloaded_based = True
        else:
            f_lo = max(f_res / self._step_ratio, f_raw_lo)
            f_hi = min(f_res * self._step_ratio, f_raw_hi)
            self._scan_is_bloaded_based = False

        # Keep symmetric so the resonance stays at the scan centre
        half = min(f_res - f_lo, f_hi - f_res)
        if self._state == ScanState.ZOOM_SCAN and self._zoom_grid_spacing is not None:
            # Preserve uncertainty and enough intervals at the next spacing.
            next_spacing = self._zoom_grid_spacing / _ZOOM_REFINEMENT_FACTOR
            half = min(
                max(
                    half,
                    self._zoom_grid_spacing,
                    (ZOOM_PTS_MIN - 1) * next_spacing / 2,
                ),
                f_res - f_raw_lo,
                f_raw_hi - f_res,
            )
        old_lo, old_hi = self._f_lo, self._f_hi
        self._f_lo = f_res - half
        self._f_hi = f_res + half
        if (
            bloaded_est is not None
            and self._state == ScanState.ZOOM_SCAN
            and self._f_hi - self._f_lo > old_hi - old_lo
        ):
            self._f_lo, self._f_hi = old_lo, old_hi
        self._update_point_spacing()

    def _update_point_spacing(self) -> None:
        if self._state == ScanState.GOOD_SCAN:
            pts = self._pts
        else:
            pts = ZOOM_PTS_MIN
            if self._zoom_grid_spacing is not None:
                resolution = self._zoom_grid_spacing / _ZOOM_REFINEMENT_FACTOR
                if self._scan_is_bloaded_based and self._bloaded_last is not None:
                    resolution = max(
                        resolution, self._bloaded_last / _ZOOM_POINTS_PER_BLOADED
                    )
                pts = min(
                    ZOOM_PTS_MAX,
                    max(
                        ZOOM_PTS_MIN,
                        math.ceil((self._f_hi - self._f_lo) / resolution) + 1,
                    ),
                )
        self._step_ratio = (self._f_hi / self._f_lo) ** (1.0 / (pts - 1))
        if self._state == ScanState.GOOD_SCAN:
            self._step_ratio = max(self._step_ratio, MIN_STEP_RATIO)


# ── test runner ───────────────────────────────────────────────────────────────


def _draw_smith_chart(ax: Axes) -> None:
    resistance_values = (0, 0.2, 0.5, 1, 2, 5)
    reactance_values = (0.25, 0.5, 1, 2)

    def gamma(z: np.ndarray | complex) -> np.ndarray | complex:
        return (z - 1) / (z + 1)

    x = np.linspace(-100.0, 100.0, 4096)
    for r in resistance_values:
        z = r + 1j * x
        p = np.asarray(gamma(z))
        ax.plot(p.real, p.imag, color=COLOR_BLACK, linewidth=0.6)

    r = np.linspace(0.0, 100.0, 4096)
    for xv in reactance_values:
        z_pos = r + 1j * xv
        z_neg = r - 1j * xv
        p_pos = np.asarray(gamma(z_pos))
        p_neg = np.asarray(gamma(z_neg))
        ax.plot(p_pos.real, p_pos.imag, color=COLOR_BLACK, linewidth=0.6)
        ax.plot(p_neg.real, p_neg.imag, color=COLOR_BLACK, linewidth=0.6)

    ax.plot([-1.0, 1.0], [0.0, 0.0], color=COLOR_BLACK, linewidth=0.8)
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlim(-1.05, 1.05)
    ax.set_ylim(-1.05, 1.05)
    ax.set_facecolor(COLOR_BG)
    ax.axis("off")


def _save_phase_swr_svg(
    grid: np.ndarray,
    gamma_grid: np.ndarray,
    f_res: float | None,
    output_path: Path,
    title: str,
) -> None:
    from matplotlib.figure import Figure

    mag = np.clip(np.abs(gamma_grid), 0.0, 1.0 - 1e-12)
    swr = (1.0 + mag) / (1.0 - mag)

    phase_det = _detrended_phase(grid, gamma_grid)
    pair_steps = np.abs(np.diff(phase_det))
    pair_freqs = 0.5 * (grid[:-1] + grid[1:])

    fig = Figure(figsize=(12, 5))
    ax1 = fig.subplots()
    ax2 = ax1.twinx()

    ax1.bar(pair_freqs, pair_steps, width=np.diff(grid) * 0.8,
            color="#2166ac", alpha=0.7, linewidth=0)
    ax1.set_xscale("log")
    ax1.set_xlabel("Frequency (Hz)")
    ax1.set_ylabel("|Δφ| detrended  (rad)", color="#2166ac")
    ax1.tick_params(axis="y", labelcolor="#2166ac")

    ax2.plot(grid, swr, color=COLOR_RED, linewidth=1.0)
    ax2.set_ylim(1.0, 6.0)
    ax2.set_ylabel("SWR", color=COLOR_RED)
    ax2.tick_params(axis="y", labelcolor=COLOR_RED)

    if f_res is not None:
        ax1.axvline(f_res, color=COLOR_GREEN, linewidth=1.2, linestyle="--", alpha=0.8)
        swr_at_res = float(np.interp(f_res, grid, swr))
        ax2.scatter([f_res], [min(swr_at_res, 6.0)], s=120, color=COLOR_GREEN,
                    zorder=5, linewidths=0)
        ax2.annotate(f"{f_res/1e6:.4f} MHz",
                     xy=(f_res, min(swr_at_res, 6.0)),
                     xytext=(10, 10), textcoords="offset points",
                     color=COLOR_GREEN, fontsize=8)

    ax1.set_title(title)
    ax1.grid(True, which="both", linestyle=":", linewidth=0.4, alpha=0.5)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(output_path, format="svg")


def _save_circle_svg(
    grid: np.ndarray,
    gamma_grid: np.ndarray,
    output_path: Path,
    title: str,
    tau_s: float,
) -> None:
    from matplotlib.figure import Figure

    gamma_corr = gamma_grid * np.exp(1j * 4.0 * np.pi * grid * tau_s)
    center, radius = _fit_circle(gamma_corr)
    f_res, bloaded = _compute_fres_bloaded(grid, gamma_corr)
    bint = _intrinsic_bandwidth(center, radius, bloaded)
    theta_res = float(np.angle(-center))

    f_dense = np.geomspace(grid[0], grid[-1], 500)
    delta_theta = 2.0 * np.arctan(2.0 * (f_dense - f_res) / bloaded)
    gamma_model = center + radius * np.exp(1j * (theta_res + delta_theta))
    mag_model = np.clip(np.abs(gamma_model), 0.0, 1.0 - 1e-12)
    swr_model = (1.0 + mag_model) / (1.0 - mag_model)

    visible = f_dense[swr_model <= 6.0]
    if len(visible) >= 2:
        f_dense = np.linspace(visible[0], visible[-1], 300)
        delta_theta = 2.0 * np.arctan(2.0 * (f_dense - f_res) / bloaded)
        gamma_model = center + radius * np.exp(1j * (theta_res + delta_theta))
        mag_model = np.clip(np.abs(gamma_model), 0.0, 1.0 - 1e-12)
        swr_model = (1.0 + mag_model) / (1.0 - mag_model)

    fig = Figure(figsize=(16, 8))
    ax_smith, ax_swr = fig.subplots(1, 2)
    fig.patch.set_facecolor(COLOR_BG)

    _draw_smith_chart(ax_smith)
    theta = np.linspace(0, 2 * np.pi, 300)
    cx = center.real + radius * np.cos(theta)
    cy = center.imag + radius * np.sin(theta)
    ax_smith.plot(cx, cy, color=COLOR_GREEN, linewidth=4.0, zorder=2)
    ax_smith.scatter(gamma_corr.real, gamma_corr.imag,
                     s=400, color=COLOR_RED, linewidths=0, zorder=4)
    dx, dy = radius * np.cos(theta_res), radius * np.sin(theta_res)
    ax_smith.plot(
        [center.real - dx, center.real + dx],
        [center.imag - dy, center.imag + dy],
        color=COLOR_BLUE, linewidth=8.0, zorder=3,
    )

    ax_swr.set_facecolor(COLOR_BG)
    for level in (1.0, 2.0, 3.0, 4.0, 5.0, 6.0):
        ax_swr.axhline(level, color=COLOR_GRID, linewidth=0.8)
    ax_swr.set_ylim(1.0, 6.0)
    ax_swr.set_xlabel("Frequency (MHz)")
    ax_swr.set_ylabel("SWR")

    swr_model_clipped = np.clip(swr_model, 1.0, 10.0)
    ax_swr.plot(f_dense / 1e6, swr_model_clipped,
                color=COLOR_GREEN, linewidth=5.0, zorder=3)
    visible = f_dense[swr_model <= 6.0]
    if len(visible) >= 2:
        margin = (visible[-1] - visible[0]) * 0.05
        ax_swr.set_xlim((visible[0] - margin) / 1e6, (visible[-1] + margin) / 1e6)
    else:
        ax_swr.set_xlim(f_dense[0] / 1e6, f_dense[-1] / 1e6)

    mag_corr = np.clip(np.abs(gamma_corr), 0.0, 1.0 - 1e-12)
    swr_meas = (1.0 + mag_corr) / (1.0 - mag_corr)
    ax_swr.scatter(grid / 1e6, swr_meas,
                   s=480, color=COLOR_RED, linewidths=0, zorder=5)

    ax_swr.axvline(f_res / 1e6, color=COLOR_BLUE, linewidth=6.0, zorder=4)
    legend_text = (f"f  = {f_res/1e6:.4f} MHz\n"
                   f"Bint = {bint/1e3:.2f} kHz")
    ax_swr.text(0.5, 0.97, legend_text,
                transform=ax_swr.transAxes,
                ha="center", va="top", fontsize=11,
                color=COLOR_BLUE,
                bbox=dict(boxstyle="round,pad=0.4", facecolor="white",
                          edgecolor=COLOR_BLUE, alpha=0.85))

    fig.suptitle(title, fontsize=9, color="black")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, format="svg", bbox_inches="tight")


def _svg_stem(step: int, result: ScanResult) -> str:
    npts = len(result.grid)
    cfg = result.cfg
    return (
        f"{step:02d}_{result.state_before.value}"
        f"_{npts}pts_{cfg.segments}_segments_{cfg.points_per_segment}_pts"
    )


def save_search_svg(result: ScanResult, step: int, output_dir: Path) -> Path:
    """Save one search sweep using the same renderers as the SVG tests."""
    output_path = output_dir / f"{_svg_stem(step, result)}.svg"
    frequency = (
        f"{result.f_res / 1e6:.6f} MHz" if result.f_res is not None else "no resonance"
    )
    title = (
        f"search step {step}  {result.state_before.value} -> "
        f"{result.state_after.value}  {frequency}  avg={result.averaged_sweeps}"
    )
    if result.circle_ok and result.tau_s is not None:
        _save_circle_svg(
            result.grid, result.gamma, output_path, title, result.tau_s
        )
    else:
        _save_phase_swr_svg(
            result.grid, result.gamma, result.f_res, output_path, title
        )
    return output_path


def test_file(s1p_path: Path, output_dir: Path) -> None:
    """Run the scanner on one S1P file; write SVGs; stop at first good_scan."""
    source = FileDataSource(s1p_path)
    scanner = ResonanceScanner(source)
    output_dir.mkdir(parents=True, exist_ok=True)

    step = 0
    while True:
        step += 1
        result = scanner.step()
        stem = _svg_stem(step, result)

        f_res_str = (
            f"{result.f_res/1e6:.4f}MHz" if result.f_res is not None else "no_resonance"
        )
        title = (
            f"{s1p_path.stem}  step {step}"
            f"  {result.state_before.value} → {result.state_after.value}"
            f"  {f_res_str}"
        )

        svg_path = output_dir / f"{stem}.svg"
        _save_phase_swr_svg(
            result.grid, result.gamma, result.f_res, svg_path, title
        )
        print(f"  {svg_path.name}")

        if result.circle_ok and result.tau_s is not None:
            circle_path = output_dir / f"{stem}_circle.svg"
            _save_circle_svg(
                result.grid, result.gamma, circle_path, title,
                tau_s=result.tau_s,
            )
            bint_info = (
                f"  Bint={result.bint_est:.0f}Hz" if result.bint_est else ""
            )
            print(f"  {circle_path.name}{bint_info}")

        if result.state_after == ScanState.GOOD_SCAN:
            print(f"  → good_scan reached, done.")
            break

        if result.state_after == ScanState.INITIAL_SCAN and step > 1:
            print(f"  → resonance_lost, stopping test.")
            break

        if step > 20:
            print(f"  → step limit reached, stopping.")
            break


def main() -> None:
    if TESTS_DIR.exists():
        shutil.rmtree(TESTS_DIR)
    TESTS_DIR.mkdir(parents=True)

    for s1p_path in sorted(RAW_DATA_DIR.glob("*.s1p")):
        out = TESTS_DIR / s1p_path.stem
        out.mkdir()
        print(s1p_path.stem)
        test_file(s1p_path, out)


if __name__ == "__main__":
    main()
