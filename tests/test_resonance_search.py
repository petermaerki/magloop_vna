import warnings
from pathlib import Path

import numpy as np
import pytest
from resources import constants
from resources.calibration_sweep import CalibrationMeasurement, SweepSegment
from resources.resonance_search import ResonanceSearch
from resources.sol_calibration import SolCalibration, calculate_sol

from magloop_vna import vna_scan_peter
from magloop_vna.utils import SweepConfig, parse_s1p
from magloop_vna.vna_scan_peter import ScanState, _detrended_phase


def raw(gamma: complex) -> complex:
    ed, es, er = 0.03 + 0.01j, 0.08 - 0.02j, 0.85 + 0.05j
    return ed + er * gamma / (1 - es * gamma)


def calibration(low: int = 100_000, high: int = 100_000_000):
    frequencies = (low, high)
    return calculate_sol(
        CalibrationMeasurement(frequencies, (raw(-1),) * 2),
        CalibrationMeasurement(frequencies, (raw(1),) * 2),
        CalibrationMeasurement(frequencies, (raw(0),) * 2),
    )


def scan(search: ResonanceSearch, resonant: bool = True):
    segments = search.next_segments()
    frequencies = tuple(
        segment.start_hz + i * segment.step_hz
        for segment in segments
        for i in range(segment.points)
    )
    gamma = []
    for frequency in frequencies:
        x = 2 * (frequency - 7_100_000) / 200_000
        gamma.append(0.5 - 0.45 * (1 - 1j * x) / (1 + 1j * x) if resonant else 0.2 + 0j)
    measurement = CalibrationMeasurement(
        frequencies, tuple(raw(value) for value in gamma)
    )
    result = search.process(measurement)
    assert tuple(result.gamma) == pytest.approx(tuple(gamma))
    return result


def process_reflections(search: ResonanceSearch, values: tuple[complex, ...]):
    segments = search.next_segments()
    frequencies = tuple(
        segment.start_hz + i * segment.step_hz
        for segment in segments
        for i in range(segment.points)
    )
    assert len(values) == len(frequencies)
    return segments, search.process(CalibrationMeasurement(frequencies, values))


@pytest.mark.parametrize("state", [ScanState.INITIAL_SCAN, ScanState.ZOOM_SCAN, ScanState.GOOD_SCAN])
def test_matched_scan_enters_park_from_each_search_state(state) -> None:
    ideal = SolCalibration((100_000, 100_000_000), (0j, 0j), (0j, 0j), (1 + 0j, 1 + 0j))
    search = ResonanceSearch(ideal)
    search._state = state
    points = sum(segment.points for segment in search.next_segments())
    _, result = process_reflections(search, (0.1j,) * points)

    assert result.state_before == state
    assert result.state_after == ScanState.PARK_SCAN
    assert result.f_res is None
    assert search.next_segments() == (SweepSegment(100_000, 1_000, 11),)


def test_park_scans_until_any_swr_reaches_limit_then_restarts() -> None:
    ideal = SolCalibration((100_000, 100_000_000), (0j, 0j), (0j, 0j), (1 + 0j, 1 + 0j))
    search = ResonanceSearch(ideal)
    points = sum(segment.points for segment in search.next_segments())
    process_reflections(search, (0j,) * points)

    segments, matched = process_reflections(search, (0.19j,) * 11)
    assert segments == (SweepSegment(100_000, 1_000, 11),)
    assert matched.state_before == matched.state_after == ScanState.PARK_SCAN
    segments, unmatched = process_reflections(search, (0j,) * 10 + (0.2 + 0j,))
    assert segments == (SweepSegment(100_000, 1_000, 11),)
    assert unmatched.state_before == ScanState.PARK_SCAN
    assert unmatched.state_after == ScanState.INITIAL_SCAN
    assert search.next_segments()[0].start_hz >= constants.F_MIN_HZ


def test_swr_at_limit_does_not_enter_park() -> None:
    ideal = SolCalibration((100_000, 100_000_000), (0j, 0j), (0j, 0j), (1 + 0j, 1 + 0j))
    search = ResonanceSearch(ideal)
    points = sum(segment.points for segment in search.next_segments())
    _, result = process_reflections(search, (0j,) * (points - 1) + (0.2 + 0j,))
    assert result.state_after != ScanState.PARK_SCAN


def test_park_requires_full_calibration_range() -> None:
    search = ResonanceSearch(calibration(1_500_000, 30_000_000))
    points = sum(segment.points for segment in search.next_segments())
    with pytest.raises(ValueError, match="Park scan range.*calibration"):
        process_reflections(search, (raw(0),) * points)


def test_standalone_scanner_measures_exact_park_grid() -> None:
    class Source(vna_scan_peter.DataSource):
        f_min_hz = 100_000
        f_max_hz = 100_000_000

        def measure(self, frequencies):
            return np.zeros(len(frequencies), dtype=complex)

    scanner = vna_scan_peter.ResonanceScanner(Source())
    assert scanner.step().state_after == ScanState.PARK_SCAN
    result = scanner.step()
    assert result.state_after == ScanState.PARK_SCAN
    np.testing.assert_array_equal(result.grid, np.arange(100_000, 110_001, 1_000))


def test_search_uses_corrected_data_zooms_and_tracks_then_restarts() -> None:
    search = ResonanceSearch(calibration())
    states = []
    results = []
    for _ in range(8):
        result = scan(search)
        states.append(result.state_after)
        results.append(result)
    assert states[0] == ScanState.ZOOM_SCAN
    assert ScanState.GOOD_SCAN in states
    assert states[-1] == ScanState.GOOD_SCAN
    assert all(
        len(result.grid) == constants.GOOD_PTS
        for result in results if result.state_before == ScanState.GOOD_SCAN
    )
    assert results[-1].f_res == pytest.approx(7_100_000, abs=100)
    assert results[-1].grid[-1] - results[-1].grid[0] < (
        results[0].grid[-1] - results[0].grid[0]
    )
    lost = scan(search, resonant=False)
    assert lost.state_after == ScanState.INITIAL_SCAN
    assert lost.f_res is None


@pytest.mark.parametrize("points", [4, 11, 30, 101])
def test_good_scan_uses_configured_point_count(monkeypatch, points: int) -> None:
    monkeypatch.setattr(constants, "GOOD_PTS", points)
    search = ResonanceSearch(calibration())
    search._state = ScanState.GOOD_SCAN
    search._f_lo, search._f_hi = 7_099_900.1, 7_100_100.1
    search._update_point_spacing()

    segments = search.next_segments()
    assert len(segments) == 1
    segment = segments[0]
    assert segment.points == points
    assert segment.step_hz >= 1
    first = segment.start_hz
    last = first + segment.step_hz * (points - 1)
    assert search._f_lo <= first < last <= search._f_hi
    assert (first + last) / 2 == pytest.approx((search._f_lo + search._f_hi) / 2, abs=1)
    assert search._config.points_per_segment == points
    assert search._config.segment_starts == [first]
    assert search._config.segment_stops == [last]


def test_runtime_scan_options_apply_at_next_matching_scan() -> None:
    search = ResonanceSearch(calibration())
    search.set_initial_step_ratio(1.1)
    coarse_points = sum(segment.points for segment in search.next_segments())
    search._state = ScanState.ZOOM_SCAN
    previous_ratio = search._step_ratio
    search.set_initial_step_ratio(constants.MIN_STEP_RATIO)
    assert search._step_ratio == previous_ratio
    search._state = ScanState.INITIAL_SCAN
    fine_points = sum(segment.points for segment in search.next_segments())
    assert fine_points > coarse_points * 100

    search._state = ScanState.GOOD_SCAN
    search._f_lo, search._f_hi = 7_000_000, 7_200_000
    for points in (4, 101):
        search.set_points(points)
        assert search.next_segments()[0].points == points


def test_good_scan_reports_when_requested_points_cannot_fit() -> None:
    search = ResonanceSearch(calibration())
    search._state = ScanState.GOOD_SCAN
    search._f_lo, search._f_hi = 7_100_000.1, 7_100_005.9
    search._update_point_spacing()

    with pytest.raises(ValueError, match="11.*whole-Hz"):
        search.next_segments()


def test_search_stays_within_calibration_and_rejects_mismatched_data() -> None:
    search = ResonanceSearch(calibration(3_000_000, 20_000_000))
    segments = search.next_segments()
    assert segments[0].start_hz >= 3_000_000
    last = segments[-1]
    assert last.start_hz + last.step_hz * (last.points - 1) <= 20_000_000
    with pytest.raises(ValueError, match="planned sweep"):
        search.process(CalibrationMeasurement((3_000_000, 20_000_000), (0j, 0j)))
    with pytest.raises(ValueError, match="does not overlap"):
        ResonanceSearch(calibration(70_000_000, 100_000_000))


@pytest.mark.parametrize(
    ("low", "high", "requested_points"),
    [
        (11_427_338.623768887, 11_427_359.848694501, 77),
        (24_968_492.91837846, 24_968_541.631052595, 51),
        (7_100_000.1, 7_100_004.9, 20),
    ],
)
def test_narrow_scan_uses_available_whole_hertz_points(low, high, requested_points) -> None:
    search = ResonanceSearch(calibration())
    search._state = ScanState.ZOOM_SCAN
    search._f_lo, search._f_hi = low, high
    search._step_ratio = (high / low) ** (1 / (requested_points - 1))

    segments = search.next_segments()
    frequencies = [
        segment.start_hz + i * segment.step_hz
        for segment in segments
        for i in range(segment.points)
    ]
    assert 4 <= len(frequencies) <= 101
    assert all(low <= frequency <= high for frequency in frequencies)
    assert all(a < b for a, b in zip(frequencies, frequencies[1:], strict=False))
    assert search._config.points_per_segment == len(frequencies)
    assert search._config.segment_starts == [frequencies[0]]
    assert search._config.segment_stops == [frequencies[-1]]


def test_detrended_phase_is_stable_for_narrow_high_frequency_sweeps() -> None:
    normalized = np.linspace(-1, 1, 33)
    phase = 0.2 * normalized + 0.1 * normalized**2 + 0.05 * normalized**3
    phase += 0.03 * np.sin(8 * normalized)
    gamma = np.exp(1j * phase)
    expected = phase - np.polyval(np.polyfit(normalized, phase, 3), normalized)

    with warnings.catch_warnings():
        warnings.simplefilter("error", np.exceptions.RankWarning)
        narrow = _detrended_phase(100_000_000 + np.arange(33, dtype=float), gamma)
        broad = _detrended_phase(np.linspace(1_000_000, 60_000_000, 33), gamma)
    np.testing.assert_allclose(narrow, expected, atol=1e-12)
    np.testing.assert_allclose(broad, expected, atol=1e-12)


def test_detrended_phase_rejects_zero_width_frequency_range() -> None:
    with pytest.raises(ValueError, match="increasing frequency range"):
        _detrended_phase(np.ones(6), np.ones(6, dtype=complex))


def test_circle_frequency_fit_uses_all_points_not_two_neighbours() -> None:
    frequencies = np.linspace(6_900_000, 7_300_000, 13)
    center = 0.5 + 0.2j
    phase = np.angle(-center) + 2 * np.arctan(
        2 * (frequencies - 7_100_000) / 120_000
    )
    gamma = center + 0.25 * np.exp(1j * phase)
    gamma[5] = center + (gamma[5] - center) * np.exp(0.15j)

    f_res, bloaded = vna_scan_peter._compute_fres_bloaded(frequencies, gamma)

    assert f_res == pytest.approx(7_100_000, abs=1_500)
    assert bloaded == pytest.approx(120_000, abs=1_000)


def test_joint_circle_and_delay_fit_moves_ten_percent_per_scan() -> None:
    frequencies = np.linspace(47_000_000, 53_000_000, 31)
    center = 0.5 + 0.1j
    phase = np.angle(-center) + 2 * np.arctan(
        2 * (frequencies - 50_000_000) / 1_500_000
    )
    gamma = (center + 0.3 * np.exp(1j * phase)) * np.exp(
        -1j * 4 * np.pi * frequencies * 45e-9
    )

    refined, limited = vna_scan_peter._refine_tau(frequencies, gamma, 52e-9, 52e-9)

    assert refined is not None
    assert not limited
    assert refined == pytest.approx(51.3e-9, abs=0.001e-9)
    assert vna_scan_peter._resolved_circle(frequencies, gamma, refined) is not None
    next_tau, _ = vna_scan_peter._refine_tau(frequencies, gamma, refined, 52e-9)
    assert next_tau == pytest.approx(50.67e-9, abs=0.001e-9)


@pytest.mark.parametrize(
    ("actual_ns", "initial_ns", "previous_ns", "expected_ns"),
    [(45, 60, 60, 58.8), (45, 60, 50, 49.8), (-45, -60, -60, -58.8)],
)
def test_joint_delay_fit_is_bounded_by_initial_estimate(
    actual_ns, initial_ns, previous_ns, expected_ns
) -> None:
    frequencies = np.linspace(47_000_000, 53_000_000, 31)
    center = 0.5 + 0.1j
    phase = np.angle(-center) + 2 * np.arctan(
        2 * (frequencies - 50_000_000) / 1_500_000
    )
    gamma = (center + 0.3 * np.exp(1j * phase)) * np.exp(
        -1j * 4 * np.pi * frequencies * actual_ns * 1e-9
    )

    refined, limited = vna_scan_peter._refine_tau(
        frequencies, gamma, previous_ns * 1e-9, initial_ns * 1e-9
    )
    assert limited
    assert refined == pytest.approx(expected_ns * 1e-9, abs=1e-12)


def test_zero_initial_delay_has_no_relative_adjustment_range() -> None:
    frequencies = np.linspace(6_900_000, 7_300_000, 8)
    gamma = 0.5 + 0.3 * np.exp(1j * np.linspace(0, 3, 8))
    assert vna_scan_peter._refine_tau(frequencies, gamma, 0.0, 0.0) == (None, True)


def test_joint_delay_fit_follows_even_statistically_uncertain_change() -> None:
    frequencies = np.linspace(49_500_000, 50_500_000, 8)
    center = 0.5 + 0.1j
    phase = np.angle(-center) + 2 * np.arctan(
        2 * (frequencies - 50_000_000) / 200_000
    )
    gamma = (center + 0.3 * np.exp(1j * phase)) * np.exp(
        -1j * 4 * np.pi * frequencies * 50e-9
    )
    gamma += 0.001 * (
        np.random.default_rng(4).normal(size=8)
        + 1j * np.random.default_rng(204).normal(size=8)
    )

    refined, limited = vna_scan_peter._refine_tau(frequencies, gamma, 50e-9, 50e-9)
    assert refined is not None
    assert not limited
    assert refined == pytest.approx(49.171511475e-9, abs=1e-12)


def test_joint_delay_fit_rejects_rank_deficient_input() -> None:
    gamma = 0.5 + 0.3 * np.exp(1j * np.linspace(0, 3, 8))

    assert vna_scan_peter._fit_circle_and_delay(
        gamma, np.zeros(8), 0.5 + 0j, 0.3, -10, 10
    ) == (None, False)


def test_joint_delay_fit_keeps_previous_delay_for_four_points(caplog) -> None:
    frequencies = np.linspace(6_900_000, 7_300_000, 4)
    gamma = np.array([0.1 + 0.2j, 0.2 + 0.1j, 0.3 + 0j, 0.2 - 0.1j])
    with caplog.at_level("INFO", logger=vna_scan_peter.__name__):
        assert vna_scan_peter._refine_tau(frequencies, gamma, 10e-9, 10e-9) == (None, False)
    assert "four or fewer points" in caplog.text


def test_joint_delay_fit_reports_optimizer_failure(monkeypatch, caplog) -> None:
    frequencies = np.linspace(6_900_000, 7_300_000, 8)
    gamma = 0.5 + 0.3 * np.exp(1j * np.linspace(0, 3, 8))

    def fail_fit(*args):
        raise ValueError("iteration limit")

    monkeypatch.setattr(vna_scan_peter, "_fit_circle_and_delay", fail_fit)
    with caplog.at_level("WARNING", logger=vna_scan_peter.__name__):
        assert vna_scan_peter._refine_tau(frequencies, gamma, 10e-9, 10e-9) == (None, False)
    assert "iteration limit" in caplog.text


def test_each_tracking_scan_starts_with_previous_delay(monkeypatch) -> None:
    search = ResonanceSearch(calibration())
    starts = []

    def refine(frequencies, gamma, previous_tau, initial_tau):
        starts.append((previous_tau, initial_tau))
        return previous_tau * 0.99, False

    monkeypatch.setattr(vna_scan_peter, "_refine_tau", refine)
    first = scan(search)
    results = [scan(search) for _ in range(6)]

    assert any(result.state_before == ScanState.ZOOM_SCAN for result in results)
    assert any(result.state_before == ScanState.GOOD_SCAN for result in results)
    assert [start[0] for start in starts] == [first.tau_s] + [
        result.tau_s for result in results[:-1]
    ]
    assert all(start[1] == first.tau_s for start in starts)
    assert all(result.tau_initial_s == first.tau_s for result in results)


def test_initial_delay_anchor_is_replaced_on_restart(monkeypatch) -> None:
    search = ResonanceSearch(calibration())
    first = scan(search)
    assert search._tau_initial == first.tau_s
    assert first.tau_initial_s == first.tau_s

    monkeypatch.setattr(vna_scan_peter, "_estimate_tau_linear", lambda *args: 20e-9)
    search._state = ScanState.INITIAL_SCAN
    restarted = scan(search)
    assert restarted.tau_s == 20e-9
    assert restarted.tau_initial_s == 20e-9
    assert search._tau_initial == 20e-9


def test_joint_delay_fit_tracks_moving_resonance() -> None:
    class MovingSource(vna_scan_peter.DataSource):
        f_min_hz = 1_500_000
        f_max_hz = 30_000_000
        resonance_hz = 7_100_000

        def measure(self, frequencies):
            x = 2 * (frequencies - self.resonance_hz) / 200_000
            gamma = 0.5 - 0.45 * (1 - 1j * x) / (1 + 1j * x)
            return gamma * np.exp(-1j * 4 * np.pi * frequencies * 50e-9)

    source = MovingSource()
    scanner = vna_scan_peter.ResonanceScanner(source)
    tracking_scans = 0
    for _ in range(25):
        if scanner.state == ScanState.GOOD_SCAN:
            source.resonance_hz += 1_000
        result = scanner.step()
        if result.state_before == ScanState.GOOD_SCAN:
            tracking_scans += 1
            assert result.state_after == ScanState.GOOD_SCAN
            assert result.f_res == pytest.approx(source.resonance_hz, abs=100)
    assert tracking_scans >= 20


def test_recorded_zoom_accepts_small_reverse_steps_and_reaches_good() -> None:
    frequencies, gamma = parse_s1p(Path(__file__).parent / "data/zoom_49mhz.s1p")
    search = ResonanceSearch(calibration())
    search._state = ScanState.ZOOM_SCAN
    search._tau_best = 7.749878091527734e-9
    search._f_lo, search._f_hi = frequencies[0], frequencies[-1]
    search._scan_is_bloaded_based = True
    search._bloaded_last = 1_907_363
    cfg = SweepConfig(1, len(frequencies), [frequencies[0]], [frequencies[-1]], 1.01)

    result = search._step_zoom(cfg, frequencies, gamma)

    assert result.circle_ok
    assert result.state_after == ScanState.GOOD_SCAN
    assert result.f_res == pytest.approx(49_599_329, abs=10)


def test_circle_rejects_large_reverse_motion_even_with_few_reversals() -> None:
    frequencies = np.linspace(6_900_000, 7_300_000, 41)
    phase = np.angle(-0.5 + 0j) + 2 * np.arctan(
        2 * (frequencies - 7_100_000) / 120_000
    )
    gamma = 0.5 + 0.3 * np.exp(1j * phase)
    gamma[20] = gamma[15]
    assert vna_scan_peter._resolved_circle(frequencies, gamma, 0.0) is None


@pytest.mark.parametrize(("backward_angle", "accepted"), [(0.20, True), (0.30, False)])
def test_circle_tolerates_moderate_reverse_motion(backward_angle, accepted) -> None:
    frequencies = np.linspace(6_900_000, 7_300_000, 41)
    phase = np.angle(-0.5 + 0j) + 2 * np.arctan(
        2 * (frequencies - 7_100_000) / 120_000
    )
    gamma = 0.5 + 0.3 * np.exp(1j * phase)
    gamma[20] = 0.5 + (gamma[19] - 0.5) * np.exp(-1j * backward_angle)

    assert (vna_scan_peter._resolved_circle(frequencies, gamma, 0.0) is not None) == accepted


@pytest.mark.parametrize(("distortion", "accepted"), [(0.18, True), (0.22, False)])
def test_circle_tolerates_moderate_radial_distortion(distortion, accepted) -> None:
    frequencies = np.linspace(6_900_000, 7_300_000, 41)
    phase = np.angle(-0.5 + 0j) + 2 * np.arctan(
        2 * (frequencies - 7_100_000) / 120_000
    )
    gamma = 0.5 + 0.3 * (1 + distortion * np.cos(3 * phase)) * np.exp(1j * phase)

    fitted = vna_scan_peter._resolved_circle(frequencies, gamma, 0.0)

    assert (fitted is not None) == accepted
    if fitted is not None:
        assert fitted[0] == pytest.approx(7_100_000, abs=1_000)


def test_zoom_bandwidth_estimate_does_not_expand_window() -> None:
    search = ResonanceSearch(calibration())
    search._state = ScanState.ZOOM_SCAN
    search._f_lo, search._f_hi = 7_000_000, 7_200_000
    search._narrow_around(7_100_000, 1_000_000)

    assert (search._f_lo, search._f_hi) == (7_000_000, 7_200_000)

    search._state = ScanState.GOOD_SCAN
    search._narrow_around(7_100_000, 1_000_000)
    assert search._f_lo < 7_000_000
    assert search._f_hi > 7_200_000


def test_invalid_zoom_retries_without_expanding_then_restarts(monkeypatch, caplog) -> None:
    search = ResonanceSearch(calibration())
    scan(search)
    original_range = (search._f_lo, search._f_hi)
    monkeypatch.setattr(
        vna_scan_peter, "_detect_tracked", lambda *args: (7_100_000.0, False)
    )

    def reject_bandwidth(*args):
        raise AssertionError("invalid circle must not determine bandwidth")

    monkeypatch.setattr(vna_scan_peter, "_estimate_bloaded", reject_bandwidth)
    previous_spacing = None
    for _ in range(3):
        result = scan(search)
        assert result.state_after == ScanState.ZOOM_SCAN
        assert (search._f_lo, search._f_hi) == original_range
        spacing = result.grid[1] - result.grid[0]
        if previous_spacing is not None:
            assert spacing < previous_spacing
        previous_spacing = spacing
    result = scan(search)
    assert result.state_after == ScanState.INITIAL_SCAN
    assert "restarted" in caplog.text


def test_valid_zoom_resets_invalid_retry_count(monkeypatch) -> None:
    search = ResonanceSearch(calibration())
    scan(search)
    detections = iter([(7_100_000.0, False)] * 3 + [(7_100_000.0, True)]
                      + [(7_100_000.0, False)] * 3)
    monkeypatch.setattr(vna_scan_peter, "_detect_tracked", lambda *args: next(detections))
    monkeypatch.setattr(vna_scan_peter, "_estimate_bloaded", lambda *args: 200_000.0)

    for _ in range(7):
        assert scan(search).state_after == ScanState.ZOOM_SCAN


@pytest.mark.parametrize("coupling", [0.25, 1.0, 3.0])
@pytest.mark.parametrize("phase", [0.0, 0.7])
def test_intrinsic_bandwidth_accounts_for_coupling(coupling: float, phase: float) -> None:
    f_res, intrinsic = 7_100_000.0, 100_000.0
    frequencies = np.linspace(f_res - 400_000, f_res + 400_000, 41)
    detuning = 2 * (frequencies - f_res) / intrinsic
    gamma = (1 - coupling + 1j * detuning) / (1 + coupling + 1j * detuning) * np.exp(1j * phase)
    center, radius = vna_scan_peter._fit_circle(gamma)
    fitted_frequency, loaded = vna_scan_peter._compute_fres_bloaded(frequencies, gamma)

    assert fitted_frequency == pytest.approx(f_res)
    assert loaded == pytest.approx(intrinsic * (1 + coupling))
    assert vna_scan_peter._intrinsic_bandwidth(center, radius, loaded) == pytest.approx(intrinsic)


def test_good_scan_reports_intrinsic_not_loaded_bandwidth() -> None:
    search = ResonanceSearch(calibration())
    search._state = ScanState.GOOD_SCAN
    search._f_lo, search._f_hi = 7_000_000, 7_200_000
    search._tau_best = 0.0
    search._update_point_spacing()

    result = scan(search)

    assert result.state_after == ScanState.GOOD_SCAN
    assert result.bint_est == pytest.approx(200_000 * 0.5 / 0.95, abs=1)


@pytest.mark.parametrize(
    ("center", "radius", "loaded"),
    [(0j, 0.5, 100_000), (0.5 + 0j, 0, 100_000), (0.5 + 0j, 0.5, float("nan"))],
)
def test_intrinsic_bandwidth_rejects_invalid_circle(center, radius, loaded) -> None:
    with pytest.raises(ValueError, match="Invalid circle or loaded bandwidth"):
        vna_scan_peter._intrinsic_bandwidth(center, radius, loaded)


def test_good_scan_loses_resonance_if_averaged_circle_is_invalid(monkeypatch) -> None:
    search = ResonanceSearch(calibration())
    search._state = ScanState.GOOD_SCAN
    search._f_lo, search._f_hi = 7_000_000, 7_200_000
    search._update_point_spacing()
    detections = iter([(7_100_000.0, True), (None, False)])
    monkeypatch.setattr(
        vna_scan_peter, "_detect_tracked", lambda *args, **kwargs: next(detections)
    )
    monkeypatch.setattr(vna_scan_peter, "_estimate_bloaded", lambda *_: 200_000.0)

    result = scan(search)

    assert result.state_after == ScanState.INITIAL_SCAN
    assert result.f_res is None


@pytest.mark.parametrize("second_peak", [0.01, 0.019])
def test_detection_uses_strongest_peak_even_with_competing_peaks(
    monkeypatch, second_peak: float
) -> None:
    steps = np.array([
        0.0002, 0.0003, 0.0001, 0.0002, 0.0003, 0.002, 0.012, 0.02,
        0.015, 0.011, 0.002, 0.0001, 0.0002, 0.0001, 0.0003,
        second_peak, 0.0002, 0.0001, 0.0003, 0.0002,
    ])
    phase = np.r_[0, np.cumsum(steps)]
    monkeypatch.setattr(vna_scan_peter, "_detrended_phase", lambda *_: phase)
    grid = np.arange(len(phase), dtype=float)
    assert vna_scan_peter._detect(grid, np.ones(len(grid), complex)) == 7.5


def test_detection_accepts_peak_at_edge_and_rejects_flat_signal(monkeypatch) -> None:
    grid = np.arange(81, dtype=float)
    phase = np.r_[0, np.cumsum(np.r_[0.02, np.full(79, 0.0002)])]
    monkeypatch.setattr(vna_scan_peter, "_detrended_phase", lambda *_: phase)
    assert vna_scan_peter._detect(grid, np.ones(len(grid), complex)) == 0.5
    monkeypatch.undo()
    assert vna_scan_peter._detect(grid, np.full(len(grid), 0.5 + 0j)) is None
