import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from resources import fine_resolution
from resources.calibration_sweep import CalibrationMeasurement, SweepSegment
from resources.fine_resolution import (
    DemoS1pDevice,
    FineScanCancelled,
    INNER_ZOOM_STANDARD_ERROR_LIMIT,
    MAX_INNER_ZOOM_REPETITIONS,
    MIN_INNER_ZOOM_REPETITIONS,
    OUTER_ZOOM_REPETITIONS,
    acquire_fine_scan,
    acquire_s1p_scan,
    s1p_filename,
    validate_fine_calibration,
)
from resources.overview_scan_s1p import (
    F_START_HZ,
    F_STOP_HZ,
    ZOOM_POINTS,
    overview_grid,
    zoom_grid,
)
from resources.sol_calibration import SolCalibration, apply_sol

from magloop_vna.utils import parse_s1p
from magloop_vna.vna import SweepResult
from magloop_vna.vna_scan_peter import FileDataSource, ScanState
from ui_test_support import ui as ui


def calibration() -> SolCalibration:
    return SolCalibration(
        (100_000, 100_000_000),
        (0.1 + 0j,) * 2,
        (0j,) * 2,
        (0.5 + 0j,) * 2,
    )


class Device:
    def __init__(self) -> None:
        self.calls = []
        self.initialized = False

    async def initialize(self) -> str:
        self.initialized = True
        return ""

    async def sweep(self, *, start_hz, stop_hz, points):
        self.calls.append((start_hz, stop_hz, points))
        step = (stop_hz - start_hz) // (points - 1)
        frequencies = tuple(start_hz + i * step for i in range(points))
        return SweepResult(frequencies, (0.2 + 0.05j,) * points)


def test_fine_scan_captures_inverse_frequency_segments_and_calibrated_touchstone(tmp_path) -> None:
    device = Device()
    progress = []
    corrected_segments = []
    sweep = device.sweep

    async def observed_sweep(*, start_hz, stop_hz, points):
        assert progress[-1] == (len(device.calls) + 1, 200, start_hz)
        return await sweep(start_hz=start_hz, stop_hz=stop_hz, points=points)

    device.sweep = observed_sweep
    data = asyncio.run(acquire_fine_scan(
        device, calibration(),
        progress=lambda current, total, start_hz: progress.append((current, total, start_hz)),
        on_segment=lambda current, total, frequencies, values: corrected_segments.append(
            (current, total, frequencies, values)
        ),
        cancelled=lambda: False, connected=lambda: True,
    ))
    path = tmp_path / "capture.s1p"
    path.write_text(data, encoding="utf-8")
    frequencies, values = parse_s1p(path)
    segments = overview_grid()
    assert len(segments) == len(device.calls) == 200
    assert all(points == 101 for _, _, points in device.calls)
    assert len(frequencies) == 20_200
    assert (frequencies[0], frequencies[-1]) == (1_300_000, 60_000_000)
    assert np.all(np.diff(frequencies) > 0)
    assert np.median(np.diff(frequencies[-101:])) > 100 * np.median(np.diff(frequencies[:101]))
    u0, u1 = 1 / 1_300_000, 1 / 60_000_000
    du = (u0 - u1) / (20_200 - 1)
    for index, (start, stop, points) in enumerate(device.calls):
        first = index * 101
        assert abs(start - 1 / (u0 - first * du)) <= 51
        assert abs(stop - 1 / (u0 - (first + 100) * du)) <= 51
        assert tuple(frequencies[first:first + points]) == tuple(
            start + point * (stop - start) // (points - 1) for point in range(points)
        )
    np.testing.assert_allclose(values, 0.2 + 0.1j)
    assert data.startswith(
        "! https://petermaerki.github.io/magloop_vna/\n"
        "! Download fine.s1p\n"
        "! SOL-corrected S11.\n"
        "! Fine scan: 200 linear sweeps; endpoints follow an inverse-frequency grid.\n"
        "# HZ S RI R 50\n"
    )
    assert progress == [
        (index + 1, 200, segment.start_hz) for index, segment in enumerate(segments)
    ]
    assert [segment[0] for segment in corrected_segments] == list(range(1, 201))
    np.testing.assert_array_equal(
        np.concatenate([segment[2] for segment in corrected_segments]), frequencies
    )
    np.testing.assert_allclose(
        np.concatenate([segment[3] for segment in corrected_segments]), values
    )


@pytest.mark.parametrize(
    ("f_res_hz", "supported_points"),
    [(14_000_000, None), (1_310_000, None), (59_990_000, None),
     (14_001_111, (11, 51, 101)), (14_001_111, (11, 51))],
)
def test_zoom_scan_merges_two_grids_with_safe_spacing(tmp_path, f_res_hz, supported_points) -> None:
    bint_hz = 20_000
    segments, (inner, outer) = zoom_grid(f_res_hz, bint_hz, supported_points)

    def frequencies(segment):
        return tuple(segment.start_hz + segment.step_hz * point for point in range(segment.points))

    inner_frequencies = frequencies(inner)
    outer_frequencies = frequencies(outer)
    inner_stop = inner_frequencies[-1]
    kept_outer = tuple(
        frequency for frequency in outer_frequencies
        if frequency < inner.start_hz - inner.step_hz or frequency > inner_stop + inner.step_hz
    )
    coarse = tuple(frequency for segment in segments for frequency in frequencies(segment))
    expected = sorted((*coarse, *inner_frequencies, *kept_outer))
    assert inner.points == outer.points == (51 if supported_points == (11, 51) else ZOOM_POINTS)
    for segment, multiple in ((inner, 2), (outer, 12)):
        assert segment.start_hz == max(F_START_HZ, round(f_res_hz - multiple * bint_hz))
        stop = min(F_STOP_HZ, round(f_res_hz + multiple * bint_hz))
        assert segment.step_hz == (stop - segment.start_hz) // (segment.points - 1)
    assert kept_outer
    assert all(a < b for a, b in zip(expected, expected[1:], strict=False))
    assert all(min(abs(f - endpoint) for endpoint in (inner_frequencies[0], inner_stop)) > inner.step_hz
               for f in kept_outer)
    zoom_start = min(inner.start_hz, outer.start_hz)
    zoom_stop = max(inner_stop, outer_frequencies[-1])
    assert all(f < zoom_start - outer.step_hz or f > zoom_stop + outer.step_hz for f in coarse)
    tagged = sorted(
        [(f, segment.step_hz) for segment in segments for f in frequencies(segment)]
        + [(f, inner.step_hz) for f in inner_frequencies]
        + [(f, outer.step_hz) for f in kept_outer]
    )
    assert all(
        second[0] - first[0] >= min(first[1], second[1])
        for first, second in zip(tagged, tagged[1:], strict=False)
    )
    if supported_points:
        assert all(segment.points in supported_points for segment in (*segments, inner, outer))

    device = Device()
    data = asyncio.run(acquire_s1p_scan(
        device, calibration(), segments, zoom_segments=(inner, outer),
        comments=("VNA info: test\n1 2 3\x00é",),
        progress=lambda *_: None, on_segment=lambda *_: None,
        cancelled=lambda: False, connected=lambda: True,
    ))
    path = tmp_path / "zoom.s1p"
    path.write_text(data, encoding="utf-8")
    saved_frequencies, values = parse_s1p(path)
    assert data.startswith(
        "! https://petermaerki.github.io/magloop_vna/\n"
        "! Download zoom.s1p\n"
        "! SOL-corrected S11.\n"
        f"! Zoom scan: inner grid measured {MIN_INNER_ZOOM_REPETITIONS + 1} times "
        f"(5–{MAX_INNER_ZOOM_REPETITIONS} repetitions; 95th-percentile "
        f"complex S11 standard error ≤{INNER_ZOOM_STANDARD_ERROR_LIMIT:g} "
        "for two consecutive checks; 0–20 ms random pause); outer grid "
        f"measured {OUTER_ZOOM_REPETITIONS} times; arithmetic mean of "
        "SOL-corrected complex S11 used per frequency.\n"
        f"! Inner sweep: {inner.start_hz} to {inner_frequencies[-1]} Hz, {inner.points} points.\n"
        f"! Outer sweep: {outer.start_hz} to {outer_frequencies[-1]} Hz, {outer.points} points.\n"
        f"! Coarse scan: {len(segments)} linear sweeps; overlapping points omitted.\n"
    )
    for index, segment in enumerate(segments, start=1):
        assert (
            f"! Coarse sweep {index}: {segment.start_hz} to "
            f"{segment.start_hz + segment.step_hz * (segment.points - 1)} Hz, "
            f"{segment.points} points, step {segment.step_hz} Hz.\n"
        ) in data
    assert "! VNA info: test 1 2 3 \\xe9\n# HZ S RI R 50\n" in data
    assert list(saved_frequencies) == expected
    assert len(device.calls) == (
        len(segments) + MIN_INNER_ZOOM_REPETITIONS + 1 + OUTER_ZOOM_REPETITIONS
    )
    np.testing.assert_allclose(values, 0.2 + 0.1j)


def test_zoom_scan_averages_corrected_complex_values_at_each_frequency(tmp_path) -> None:
    segments = (
        SweepSegment(1_300_000, 1000, 3),
        SweepSegment(59_000_000, 1000, 3),
    )
    inner = SweepSegment(14_000_000, 1000, 3)
    outer = SweepSegment(13_990_000, 10_000, 3)
    device = Device()
    corrected_scans = {inner.start_hz: [], outer.start_hz: []}
    callbacks = []
    progress = []
    sol = SolCalibration(
        (100_000, 100_000_000),
        (0.1 + 0j,) * 2, (0.6 + 0.2j,) * 2, (0.5 + 0j,) * 2,
    )
    async def varying_sweep(*, start_hz, stop_hz, points):
        device.calls.append((start_hz, stop_hz, points))
        frequencies = tuple(start_hz + i * (stop_hz - start_hz) // (points - 1) for i in range(points))
        count = len(corrected_scans.get(start_hz, ())) + 1
        outlier = 1.2 - 0.9j if count == 2 else 0j
        raw = tuple(
            0.15 + 0.01 * count + outlier
            + (0.015 * i - 0.004 * count) * 1j
            for i in range(points)
        )
        if start_hz in corrected_scans:
            corrected_scans[start_hz].append(apply_sol(sol, CalibrationMeasurement(frequencies, raw)))
        return SweepResult(frequencies, raw)

    device.sweep = varying_sweep
    data = asyncio.run(acquire_s1p_scan(
        device, sol, segments, zoom_segments=(inner, outer),
        progress=lambda *args: progress.append(args),
        on_segment=lambda *args: callbacks.append(args),
        cancelled=lambda: False, connected=lambda: True,
    ))
    path = tmp_path / "averaged.s1p"
    path.write_text(data, encoding="utf-8")
    frequencies, values = parse_s1p(path)
    assert len(device.calls) == (
        len(segments) + MAX_INNER_ZOOM_REPETITIONS + OUTER_ZOOM_REPETITIONS
    )
    assert [call[0] for call in device.calls] == [
        *([inner.start_hz] * MAX_INNER_ZOOM_REPETITIONS),
        *([outer.start_hz] * OUTER_ZOOM_REPETITIONS),
        segments[0].start_hz, segments[1].start_hz,
    ]
    by_frequency = dict(zip(frequencies, values, strict=True))
    for segment in (inner, outer):
        averaged_values = np.mean(corrected_scans[segment.start_hz], axis=0)
        indexes = range(3) if segment == inner else (0, 2)
        for index in indexes:
            assert by_frequency[segment.start_hz + index * segment.step_hz] == pytest.approx(averaged_values[index])
        first = 0 if segment == inner else MAX_INNER_ZOOM_REPETITIONS
        repetitions = (
            MAX_INNER_ZOOM_REPETITIONS if segment == inner else OUTER_ZOOM_REPETITIONS
        )
        for repetition, callback in enumerate(callbacks[first:first + repetitions], start=1):
            expected = np.mean(
                corrected_scans[segment.start_hz][:repetition], axis=0
            )
            np.testing.assert_allclose(callback[3], expected[list(indexes)])
    assert [item[0] for item in progress] == list(range(1, len(device.calls) + 1))
    assert all(item[1] == len(device.calls) for item in progress + callbacks)


def test_zoom_inner_repeats_have_randomized_pauses(monkeypatch) -> None:
    device = Device()
    pauses = []

    async def record_pause(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(fine_resolution.asyncio, "sleep", record_pause)
    asyncio.run(acquire_s1p_scan(
        device,
        calibration(),
        (),
        zoom_segments=(
            SweepSegment(14_000_000, 1000, 3),
            SweepSegment(13_990_000, 10_000, 3),
        ),
        progress=lambda *_: None,
        on_segment=lambda *_: None,
        cancelled=lambda: False,
        connected=lambda: True,
    ))

    assert len(pauses) == MIN_INNER_ZOOM_REPETITIONS
    assert all(0.0 <= pause <= 0.020 for pause in pauses)


@pytest.mark.parametrize("failure", ["cancel", "grid"])
@pytest.mark.parametrize("stop_at", [4, 14, 21])
def test_zoom_scan_stops_if_repeated_sweep_is_cancelled_or_has_wrong_grid(failure, stop_at) -> None:
    device = Device()
    inner = SweepSegment(14_000_000, 1000, 3)
    outer = SweepSegment(13_990_000, 10_000, 3)
    sweep = device.sweep

    async def interrupted_sweep(**kwargs):
        result = await sweep(**kwargs)
        if failure == "grid" and len(device.calls) == stop_at:
            return SweepResult(tuple(f + 1 for f in result.frequency_hz), result.s11_raw)
        value = 0.2 + (len(device.calls) % 2) * 0.1 + 0.05j
        return SweepResult(result.frequency_hz, (value,) * kwargs["points"])

    device.sweep = interrupted_sweep
    exception = FineScanCancelled if failure == "cancel" else ValueError
    with pytest.raises(exception):
        asyncio.run(acquire_s1p_scan(
            device, calibration(), (SweepSegment(1_300_000, 1000, 3),), zoom_segments=(inner, outer),
            progress=lambda *_: None, on_segment=lambda *_: None,
            cancelled=lambda: failure == "cancel" and len(device.calls) == stop_at,
            connected=lambda: True,
        ))
    assert len(device.calls) == stop_at


@pytest.mark.parametrize(
    ("f_res_hz", "bint_hz"),
    [(float("nan"), 1000), (1_000_000, 0), (1_000_000, 1)],
)
def test_zoom_grid_rejects_invalid_resonance_or_bandwidth(f_res_hz, bint_hz) -> None:
    with pytest.raises(ValueError):
        zoom_grid(f_res_hz, bint_hz)


def test_zoom_grid_rejects_outer_grid_without_distinct_points() -> None:
    with pytest.raises(ValueError, match="outer zoom scan has no distinct points"):
        zoom_grid(30_000_000, 100_000_000)


def test_fine_scan_cancels_after_inflight_segment() -> None:
    device = Device()
    with pytest.raises(FineScanCancelled):
        asyncio.run(acquire_fine_scan(
            device, calibration(), progress=lambda *_: None, on_segment=lambda *_: None,
            cancelled=lambda: bool(device.calls), connected=lambda: True,
        ))
    assert len(device.calls) == 1


def test_fine_scan_rejects_unexpected_frequency_grid() -> None:
    device = Device()

    async def wrong_grid(*, start_hz, stop_hz, points):
        return SweepResult(tuple(start_hz + i for i in range(points)), (0j,) * points)

    device.sweep = wrong_grid
    with pytest.raises(ValueError, match="unexpected frequency grid"):
        asyncio.run(acquire_fine_scan(
            device, calibration(), progress=lambda *_: None, on_segment=lambda *_: None,
            cancelled=lambda: False, connected=lambda: True,
        ))


@pytest.mark.parametrize("filename", ["", "../bad.s1p", "bad/name", "bad\\name", "bad?.s1p"])
def test_fine_scan_rejects_invalid_filename(filename) -> None:
    with pytest.raises(ValueError):
        s1p_filename(filename)


def test_fine_scan_adds_extension_when_needed() -> None:
    assert s1p_filename(" antenna xy ") == "antenna xy.s1p"
    assert s1p_filename("antenna.S1P") == "antenna.S1P"


def test_s1p_name_uses_last_valid_vna_good_scan(ui, monkeypatch) -> None:
    module, element = ui
    element("fine_scan_dialog").showModal = MagicMock()
    module.window.calibrationFiles = SimpleNamespace(
        suggestS1pPrefix=lambda mode, frequency: (
            f"20261206_0246_{mode}_{frequency + 'MHz_' if frequency else ''}"
        )
    )
    module.web_serial = object()

    async def no_measurement():
        module.fine_scan_measuring = False

    monkeypatch.setattr(module, "start_fine_scan", no_measurement)

    def suggested_filename() -> str:
        asyncio.run(module.open_fine_scan_dialog(None))
        value = element("fine_scan_filename_prefix").innerText
        module.request_fine_scan_cancel()
        return value

    assert suggested_filename() == "20261206_0246_fine_"
    result = SimpleNamespace(
        state_before=ScanState.GOOD_SCAN, state_after=ScanState.GOOD_SCAN,
        f_res=14_072_069.4, bint_est=20_000, circle_ok=True, tau_s=0, tau_limit_reached=False,
    )
    module.publish_resonance_result(result)
    assert suggested_filename() == "20261206_0246_fine_14p1MHz_"
    result.state_before = ScanState.ZOOM_SCAN
    result.f_res = 7_000_000
    module.publish_resonance_result(result)
    result.state_before = ScanState.GOOD_SCAN
    result.state_after = ScanState.INITIAL_SCAN
    module.publish_resonance_result(result)
    result.state_after = ScanState.GOOD_SCAN
    result.f_res = float("nan")
    module.publish_resonance_result(result)
    module.demo_source = object()
    result.f_res = 28_000_000
    module.publish_resonance_result(result)
    assert suggested_filename() == "20261206_0246_demo_fine_28p0MHz_"
    module.demo_source = None
    result.f_res = 7_000_000
    module.publish_resonance_result(result)
    assert suggested_filename() == "20261206_0246_fine_7p0MHz_"
    result.f_res = 10_160_000
    module.publish_resonance_result(result)
    assert suggested_filename() == "20261206_0246_fine_10p2MHz_"
    result.circle_ok = False
    result.f_res = 21_000_000
    module.publish_resonance_result(result)
    assert suggested_filename() == "20261206_0246_fine_10p2MHz_"


@pytest.mark.parametrize(
    ("text", "filename"),
    [("", "20261225_1019_fine_.s1p"), ("  antenna  ", "20261225_1019_fine_antenna.s1p")],
)
def test_s1p_filename_keeps_fixed_prefix_and_extension(ui, text, filename) -> None:
    module, element = ui
    module.fine_scan_data = "# HZ S RI R 50\n"
    module.fine_scan_measuring = False
    module.window.calibrationFiles = SimpleNamespace(saveS1p=MagicMock())
    element("fine_scan_filename_prefix").innerText = "20261225_1019_fine_"
    element("fine_scan_filename").value = text

    module.save_fine_scan(None)

    module.window.calibrationFiles.saveS1p.assert_called_once_with(module.fine_scan_data, filename)


@pytest.mark.parametrize("mode", ["fine", "zoom"])
def test_filename_can_be_edited_and_persisted_during_scan(ui, monkeypatch, mode) -> None:
    module, element = ui
    saved_settings = {}
    module.web_serial = object()
    module.vna_device = object()
    module.sol_calibration = calibration()
    module.vna_sweep_supported = True
    module.sweep_running = True
    element("fine_scan_filename_label").hidden = True
    element("fine_scan_dialog").showModal = MagicMock()
    module.window.calibrationFiles = SimpleNamespace(
        saveS1p=MagicMock(), suggestS1pPrefix=lambda kind, _frequency: f"{kind}_"
    )

    async def save_setting(name, value):
        saved_settings[name] = value

    module.window.calibrationStore = SimpleNamespace(saveSetting=save_setting)
    monkeypatch.setattr(module, "zoom_scan_parameters", lambda: (14_000_000, 20_000))
    monkeypatch.setattr(module, "schedule_automatic_sweep", lambda: None)
    monkeypatch.setattr(
        module, "prepare_s1p_scan", lambda _mode: (module.vna_device, module.sol_calibration, (), ())
    )

    async def run():
        started = asyncio.Event()
        finish = asyncio.Event()

        async def measure(*_args):
            started.set()
            await finish.wait()
            return "# HZ S RI R 50\n"

        monkeypatch.setattr(module, "measure_s1p_scan", measure)
        open_dialog = module.open_fine_scan_dialog if mode == "fine" else module.open_zoom_scan_dialog
        task = asyncio.create_task(open_dialog(None))
        await started.wait()
        element("fine_scan_dialog").classList.toggle.assert_called_with(
            "fine-scan-zoom", mode == "zoom"
        )
        assert not element("fine_scan_filename_label").hidden
        assert element("fine_scan_save").disabled
        module.save_fine_scan(None)
        module.window.calibrationFiles.saveS1p.assert_not_called()
        element("fine_scan_filename").value = "antenna"
        module.change_fine_scan_filename(None)
        await module.setting_tasks["fine_scan_filename"]
        finish.set()
        await task
        assert element("fine_scan_filename").value == "antenna"
        assert not element("fine_scan_save").disabled
        module.save_fine_scan(None)

    asyncio.run(run())
    assert saved_settings["fine_scan_filename"] == "antenna"
    module.window.calibrationFiles.saveS1p.assert_called_once_with(
        "# HZ S RI R 50\n", f"{mode}_antenna.s1p"
    )


@pytest.mark.parametrize("mode", ["fine", "zoom"])
def test_demo_download_uses_recorded_calibrated_values(ui, monkeypatch, tmp_path, mode) -> None:
    module, element = ui
    monkeypatch.setattr(module, "DEMO_DIR", Path(__file__).parents[1] / "demo")
    schedule = MagicMock()
    monkeypatch.setattr(module, "schedule_automatic_sweep", schedule)
    monkeypatch.setattr(
        "resources.fine_resolution.apply_sol",
        MagicMock(side_effect=AssertionError("Demo data must not be SOL-corrected twice")),
    )
    module.window.calibrationFiles = SimpleNamespace(
        saveS1p=MagicMock(),
        suggestS1pPrefix=lambda kind, frequency: (
            f"20261225_1019_{kind}_{frequency + 'MHz_' if frequency else ''}"
        ),
    )
    element("fine_scan_dialog").showModal = MagicMock()
    element("search_resonance").checked = True
    target = element("prototype_demo")
    target.checked = True

    async def run():
        await module.change_demo(SimpleNamespace(target=target))
        module.sweep_running = True
        for _ in range(20):
            module.run_demo_sweep_cycle(module.demo_source)
            if module.zoom_scan_parameters() is not None:
                break
        assert module.zoom_scan_parameters() is not None
        module.sweep_in_progress = True

        async def running_sweep():
            while module.sweep_running:
                await asyncio.sleep(0)
            module.sweep_in_progress = False
            module.sweep_task = None

        module.sweep_task = asyncio.create_task(running_sweep())
        schedule.reset_mock()
        if mode == "fine":
            await module.open_fine_scan_dialog(None)
        else:
            await module.open_zoom_scan_dialog(None)
        assert not element("fine_scan_save").disabled
        assert not module.sweep_running
        element("fine_scan_filename").value = "antenna"
        module.save_fine_scan(None)
        schedule.assert_called_once()

    asyncio.run(run())
    data, filename = module.window.calibrationFiles.saveS1p.call_args.args
    assert f"_demo_{mode}_" in filename
    assert "! DEMO: interpolated recorded data; not a new VNA measurement.\n" in data
    assert f"! Demo source recording: {module.DEMO_S1P}\n" in data
    assert "! VNA info: Demo VNA\n" in data
    assert f"! Source: {module.SOURCE_URL}\n" in data
    assert f"! Commit: {module.GIT_COMMIT}\n" in data
    if mode == "zoom":
        assert (
            f"! Zoom scan: inner grid evaluated {MIN_INNER_ZOOM_REPETITIONS + 1} times and "
            f"outer grid {OUTER_ZOOM_REPETITIONS} times from the same recording.\n"
        ) in data
    path = tmp_path / "demo.s1p"
    path.write_text(data, encoding="utf-8")
    frequencies, values = parse_s1p(path)
    assert frequencies[0] == 1_300_000
    assert frequencies[-1] == 60_000_000
    assert np.all(np.diff(frequencies) > 0)
    if mode == "fine":
        assert len(frequencies) == 20_200
    np.testing.assert_allclose(
        values, module.demo_source.measure(frequencies), rtol=0, atol=1e-14
    )


def test_demo_zoom_pauses_and_restarts_real_demo_sweep(ui, monkeypatch) -> None:
    module, element = ui
    monkeypatch.setattr(module, "DEMO_DIR", Path(__file__).parents[1] / "demo")
    module.window.calibrationFiles = SimpleNamespace(
        saveS1p=MagicMock(), suggestS1pPrefix=lambda kind, _frequency: f"{kind}_"
    )
    element("fine_scan_dialog").showModal = MagicMock()
    target = element("prototype_demo")
    target.checked = True

    async def wait_for(predicate):
        async with asyncio.timeout(5):
            while not predicate():
                await asyncio.sleep(0.01)

    async def run():
        await module.change_demo(SimpleNamespace(target=target))
        await wait_for(lambda: module.zoom_scan_parameters() is not None)
        await module.open_zoom_scan_dialog(None)
        assert not module.sweep_running and not module.sweep_in_progress
        assert not element("fine_scan_save").disabled
        module.save_fine_scan(None)
        await wait_for(lambda: module.sweep_running)
        target.checked = False
        await module.change_demo(SimpleNamespace(target=target))
        assert module.demo_source is None
        assert not module.sweep_running

    asyncio.run(run())
    module.window.calibrationFiles.saveS1p.assert_called_once()


@pytest.mark.parametrize(
    ("start_hz", "stop_hz"), [(1_299_999, 1_300_000), (60_000_000, 60_000_001)]
)
def test_demo_sweep_rejects_frequencies_outside_recording(start_hz, stop_hz) -> None:
    path = (
        Path(__file__).parents[1]
        / "demo/20261224_1035_dekagon_slackline_par_haus_ub_5m746_H51_14MHz.s1p"
    )
    device = DemoS1pDevice(FileDataSource(path))
    with pytest.raises(ValueError, match="outside the recorded range"):
        asyncio.run(device.sweep(start_hz=start_hz, stop_hz=stop_hz, points=2))


def test_s1p_scan_requires_correct_calibration_for_its_source() -> None:
    path = (
        Path(__file__).parents[1]
        / "demo/20261224_1035_dekagon_slackline_par_haus_ub_5m746_H51_14MHz.s1p"
    )
    demo = DemoS1pDevice(FileDataSource(path))
    for device, sol, message in (
        (demo, calibration(), "already calibrated"),
        (Device(), None, "SOL calibration is required"),
    ):
        with pytest.raises(ValueError, match=message):
            asyncio.run(acquire_s1p_scan(
                device, sol, (),
                progress=lambda *_: None, on_segment=lambda *_: None,
                cancelled=lambda: False, connected=lambda: True,
            ))


@pytest.mark.parametrize("frequencies", [(), (1_300_001, 60_000_000), (1_300_000, 59_999_999)])
def test_fine_scan_rejects_missing_calibration_range(ui, frequencies, monkeypatch) -> None:
    module, element = ui
    device = Device()
    module.vna_device = device
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = SolCalibration(frequencies, (), (), ())
    module.sweep_running = True
    module.window.calibrationFiles = SimpleNamespace(suggestS1pPrefix=lambda mode, frequency: "fine_")
    element("fine_scan_dialog").showModal = MagicMock()
    schedule = MagicMock()
    monkeypatch.setattr(module, "schedule_automatic_sweep", schedule)

    asyncio.run(module.open_fine_scan_dialog(None))

    assert "must cover 1.3–60 MHz" in element("fine_scan_status").innerText
    assert not device.initialized
    assert module.fine_scan_active
    assert element("fine_scan_save").disabled
    module.request_fine_scan_cancel()
    assert not module.fine_scan_active
    schedule.assert_called_once()


def test_fine_scan_accepts_calibration_covering_exact_scan_range() -> None:
    validate_fine_calibration(SolCalibration((1_300_000, 60_000_000), (), (), ()))


def test_fine_scan_pauses_and_resumes_running_sweep(ui, monkeypatch) -> None:
    module, element = ui
    device = Device()
    module.vna_device = device
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = calibration()
    element("serial_device_info").innerText = "USB 1234:5678. Model: H4. FW: 1.2.3. SN: 12345."
    module.window.navigator = SimpleNamespace(
        userAgentData=SimpleNamespace(platform="Linux"),
        platform="Linux x86_64", userAgent="Browser 123",
    )
    module.document.querySelector.return_value = SimpleNamespace(
        src="https://pyscript.net/releases/2025.8.1/core.js"
    )
    monkeypatch.setattr(module, "version", lambda name: "9.8.7")
    monkeypatch.setattr(module.pyodide, "__version__", "0.28.1", raising=False)
    module.window.calibrationFiles = SimpleNamespace(
        saveS1p=MagicMock(), suggestS1pPrefix=lambda mode, frequency: "fine_"
    )
    element("fine_scan_dialog").showModal = MagicMock()
    element("fine_scan_dialog").close = MagicMock()
    schedule = MagicMock()
    monkeypatch.setattr(module, "schedule_automatic_sweep", schedule)

    async def run():
        module.sweep_running = True
        module.sweep_in_progress = True

        async def running_sweep():
            while module.sweep_running:
                await asyncio.sleep(0)
            module.sweep_in_progress = False
            module.sweep_task = None

        module.sweep_task = asyncio.create_task(running_sweep())
        await module.open_fine_scan_dialog(None)

    asyncio.run(run())
    assert device.initialized
    assert len(device.calls) == 200
    module.window.calibrationFiles.saveS1p.assert_not_called()
    schedule.assert_not_called()
    assert module.fine_scan_active
    assert not module.fine_scan_measuring
    assert not element("fine_scan_filename_label").hidden
    assert not element("fine_scan_save").disabled
    element("fine_scan_filename").value = "../invalid"
    module.save_fine_scan(None)
    assert "valid filename" in element("fine_scan_status").innerText
    module.window.calibrationFiles.saveS1p.assert_not_called()
    schedule.assert_not_called()
    assert module.fine_scan_active
    element("fine_scan_filename").value = "antenna_xy"
    module.save_fine_scan(None)
    data, filename = module.window.calibrationFiles.saveS1p.call_args.args
    assert filename == "fine_antenna_xy.s1p"
    assert "! VNA info: USB 1234:5678. Model: H4. FW: 1.2.3. SN: 12345.\n" in data
    assert "! Browser-reported OS platform: Linux\n" in data
    assert "! Browser user agent: Browser 123\n" in data
    assert f"! magloop_vna package version: 9.8.7; page build: {module.BUILD_ID}\n" in data
    assert "! PyScript source: https://pyscript.net/releases/2025.8.1/core.js\n" in data
    assert "; Pyodide: 0.28.1; NumPy: " in data
    assert len([line for line in data.splitlines() if not line.startswith("!")]) == 20_201
    chart_calls = module.smith_chart_data.call_args_list
    assert len(chart_calls) == 21
    for call, count in zip(chart_calls, [1, *range(10, 201, 10)], strict=True):
        assert len(call.args[0]) == count * 101
        assert call.args[0] == pytest.approx((0.2 + 0.1j,) * (count * 101))
        assert len(call.kwargs["frequencies_hz"]) == count * 101
        assert call.kwargs["frequency_range_hz"] == (1_300_000, 60_000_000)
    assert element("fine_scan_chart").innerHTML == "<svg/>"
    element("fine_scan_dialog").classList.add.assert_any_call("fine-scan-measuring")
    element("fine_scan_dialog").classList.add.assert_called_with("fine-scan-complete")
    schedule.assert_called_once()
    assert element("fine_scan_dialog").close.called
    assert not module.fine_scan_active


def test_scan_progress_tracks_completed_segments_and_resets(ui, monkeypatch) -> None:
    module, element = ui
    device = Device()
    module.vna_device = device
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = calibration()
    module.window.calibrationFiles = SimpleNamespace(suggestS1pPrefix=lambda mode, frequency: "fine_")
    dialog = element("fine_scan_dialog")
    dialog.showModal = MagicMock()
    segments = overview_grid()[:2]
    monkeypatch.setattr(module, "overview_grid", lambda: segments)

    async def run():
        second_started = asyncio.Event()
        finish = asyncio.Event()
        sweep = device.sweep

        async def delayed_sweep(**kwargs):
            if len(device.calls) == 1:
                second_started.set()
                await finish.wait()
            return await sweep(**kwargs)

        device.sweep = delayed_sweep
        task = asyncio.create_task(module.open_fine_scan_dialog(None))
        await second_started.wait()
        assert dialog.style.setProperty.call_args_list == [
            (("--fine-scan-progress", "0%"),),
            (("--fine-scan-progress", "50.0000%"),),
        ]
        dialog.classList.add.assert_any_call("fine-scan-progress")
        dialog.classList.add.assert_any_call("fine-scan-measuring")
        assert not any(
            call.args == ("fine-scan-complete",) for call in dialog.classList.add.call_args_list
        )
        finish.set()
        await task

    asyncio.run(run())
    dialog.style.setProperty.assert_called_with("--fine-scan-progress", "100.0000%")
    dialog.classList.remove.assert_called_with("fine-scan-progress")
    dialog.classList.add.assert_called_with("fine-scan-complete")
    module.request_fine_scan_cancel()

    async def reopen():
        started = asyncio.Event()
        finish = asyncio.Event()
        sweep = device.sweep

        async def delayed_sweep(**kwargs):
            started.set()
            await finish.wait()
            return await sweep(**kwargs)

        device.sweep = delayed_sweep
        dialog.style.setProperty.reset_mock()
        task = asyncio.create_task(module.open_fine_scan_dialog(None))
        await started.wait()
        dialog.classList.remove.assert_called_with("fine-scan-complete")
        dialog.style.setProperty.assert_called_once_with("--fine-scan-progress", "0%")
        module.request_fine_scan_cancel()
        finish.set()
        await task

    asyncio.run(reopen())


def test_zoom_button_downloads_scan_from_current_good_scan(ui, tmp_path, monkeypatch) -> None:
    module, element = ui
    device = Device()
    expected_segments, (inner, outer) = zoom_grid(14_000_000, 20_000)
    sweep = device.sweep
    zoom_counts = {inner.start_hz: 0, outer.start_hz: 0}
    statuses = []

    async def varying_sweep(**kwargs):
        statuses.append(element("fine_scan_status").innerText)
        result = await sweep(**kwargs)
        if kwargs["start_hz"] in zoom_counts:
            zoom_counts[kwargs["start_hz"]] += 1
            count = zoom_counts[kwargs["start_hz"]]
            raw = 0.2 + 0.01 * count + (0.05 - 0.005 * count) * 1j
            return SweepResult(result.frequency_hz, (raw,) * kwargs["points"])
        return result

    device.sweep = varying_sweep
    module.vna_device = device
    device.info = SimpleNamespace(
        capabilities=SimpleNamespace(supported_points=None)
    )
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = calibration()
    module.sweep_running = True
    module.window.navigator = SimpleNamespace(platform="Win32", userAgent="Browser 123")
    monkeypatch.setattr(module, "version", MagicMock(side_effect=module.PackageNotFoundError))
    element("search_resonance").checked = True
    module.window.calibrationFiles = SimpleNamespace(
        suggestS1pPrefix=lambda mode, frequency: f"20261225_1019_{mode}_{frequency}MHz_",
        saveS1p=MagicMock(),
    )
    element("fine_scan_dialog").showModal = MagicMock()
    module.latest_resonance = SimpleNamespace(
        state_after=ScanState.GOOD_SCAN, circle_ok=True,
        f_res=14_000_000, bint_est=20_000,
    )
    module.resonance_search = SimpleNamespace(state=ScanState.GOOD_SCAN)
    schedule = MagicMock()
    monkeypatch.setattr(module, "schedule_automatic_sweep", schedule)

    asyncio.run(module.open_zoom_scan_dialog(None))
    assert module.fine_scan_mode == "zoom"
    assert element("fine_scan_title").innerText == "Download zoom.s1p"
    assert "zoom ±2/±12 Bint" in element("fine_scan_description").innerText
    module.window.calibrationFiles.saveS1p.assert_not_called()
    schedule.assert_not_called()
    assert module.fine_scan_active
    element("fine_scan_filename").value = "antenna"

    module.save_fine_scan(None)

    data, filename = module.window.calibrationFiles.saveS1p.call_args.args
    coarse_frequencies = tuple(
        segment.start_hz + segment.step_hz * point
        for segment in expected_segments
        for point in range(segment.points)
    )
    inner_frequencies = tuple(inner.start_hz + inner.step_hz * i for i in range(inner.points))
    outer_frequencies = tuple(
        outer.start_hz + outer.step_hz * i for i in range(outer.points)
        if (
            outer.start_hz + outer.step_hz * i < inner_frequencies[0] - inner.step_hz
            or outer.start_hz + outer.step_hz * i > inner_frequencies[-1] + inner.step_hz
        )
    )
    expected_frequencies = tuple(sorted((*coarse_frequencies, *inner_frequencies, *outer_frequencies)))
    path = tmp_path / "zoom.s1p"
    path.write_text(data, encoding="utf-8")
    frequencies, values = parse_s1p(path)
    assert filename == "20261225_1019_zoom_14p0MHz_antenna.s1p"
    assert "! VNA info: unavailable\n" in data
    assert f"! Source: {module.SOURCE_URL}\n" in data
    assert f"! Commit: {module.GIT_COMMIT}\n" in data
    assert "! Browser-reported OS platform: Win32\n" in data
    assert "! magloop_vna package version: unavailable (package metadata not installed);" in data
    assert tuple(frequencies) == expected_frequencies
    assert device.calls == [
        (segment.start_hz, segment.start_hz + segment.step_hz * (segment.points - 1), segment.points)
        for segment in (inner, outer, *expected_segments)
        for _ in range(
            MAX_INNER_ZOOM_REPETITIONS if segment == inner
            else OUTER_ZOOM_REPETITIONS if segment == outer
            else 1
        )
    ]
    assert len(statuses) == len(device.calls)
    assert all(status.startswith("Scanning sweep ") for status in statuses)
    chart_calls = module.smith_chart_data.call_args_list
    assert len(chart_calls) == len(device.calls)
    for call in chart_calls:
        displayed_frequencies = call.kwargs["frequencies_hz"]
        assert all(a < b for a, b in zip(displayed_frequencies, displayed_frequencies[1:], strict=False))
    for repetition, call in enumerate(chart_calls[:MAX_INNER_ZOOM_REPETITIONS], start=1):
        assert call.kwargs["frequencies_hz"] == inner_frequencies
        mean_position = (repetition + 1) / 2
        expected = 0.2 + 0.02 * mean_position + (0.1 - 0.01 * mean_position) * 1j
        np.testing.assert_allclose(call.args[0], expected)
    outer_start = MAX_INNER_ZOOM_REPETITIONS
    outer_stop = outer_start + OUTER_ZOOM_REPETITIONS
    for repetition, call in enumerate(chart_calls[outer_start:outer_stop], start=1):
        assert call.kwargs["frequencies_hz"] == tuple(sorted((*inner_frequencies, *outer_frequencies)))
        displayed = dict(zip(call.kwargs["frequencies_hz"], call.args[0], strict=True))
        mean_position = (repetition + 1) / 2
        expected = 0.2 + 0.02 * mean_position + (0.1 - 0.01 * mean_position) * 1j
        np.testing.assert_allclose([displayed[f] for f in outer_frequencies], expected)
    assert chart_calls[-1].kwargs["frequencies_hz"] == expected_frequencies
    np.testing.assert_allclose(values, chart_calls[-1].args[0])
    element("fine_scan_dialog").style.setProperty.assert_called_with("--fine-scan-progress", "100.0000%")
    schedule.assert_called_once()


def test_cancel_after_completed_scan_discards_result_and_resumes(ui, monkeypatch) -> None:
    module, element = ui
    module.vna_device = Device()
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = calibration()
    module.sweep_running = True
    module.window.calibrationFiles = SimpleNamespace(
        saveS1p=MagicMock(), suggestS1pPrefix=lambda mode, frequency: "fine_"
    )
    element("fine_scan_dialog").showModal = MagicMock()
    schedule = MagicMock()
    monkeypatch.setattr(module, "schedule_automatic_sweep", schedule)

    asyncio.run(module.open_fine_scan_dialog(None))

    assert module.fine_scan_data is not None
    assert module.fine_scan_active
    schedule.assert_not_called()
    module.request_fine_scan_cancel()
    module.window.calibrationFiles.saveS1p.assert_not_called()
    assert module.fine_scan_data is None
    assert not module.fine_scan_active
    schedule.assert_called_once()


def test_save_failure_keeps_result_and_does_not_start_stopped_sweep(ui, monkeypatch) -> None:
    module, element = ui
    module.vna_device = Device()
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = calibration()
    module.window.calibrationFiles = SimpleNamespace(
        saveS1p=MagicMock(side_effect=RuntimeError("download failed")),
        suggestS1pPrefix=lambda mode, frequency: "fine_",
    )
    element("fine_scan_dialog").showModal = MagicMock()
    schedule = MagicMock()
    monkeypatch.setattr(module, "schedule_automatic_sweep", schedule)

    asyncio.run(module.open_fine_scan_dialog(None))
    module.save_fine_scan(None)

    assert "download failed" in element("fine_scan_status").innerText
    assert module.fine_scan_active
    assert module.fine_scan_data is not None
    element("fine_scan_dialog").close.assert_not_called()
    module.request_fine_scan_cancel()
    schedule.assert_not_called()


def test_fine_scan_failure_does_not_download_or_restart(ui, monkeypatch) -> None:
    module, element = ui
    device = Device()

    async def fail(**_kwargs):
        raise OSError("disconnected")

    device.sweep = fail
    module.vna_device = device
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = calibration()
    module.sweep_running = True
    module.window.calibrationFiles = SimpleNamespace(
        saveS1p=MagicMock(), suggestS1pPrefix=lambda mode, frequency: "fine_"
    )
    element("fine_scan_dialog").showModal = MagicMock()
    schedule = MagicMock()
    monkeypatch.setattr(module, "schedule_automatic_sweep", schedule)

    asyncio.run(module.open_fine_scan_dialog(None))
    module.window.calibrationFiles.saveS1p.assert_not_called()
    schedule.assert_not_called()
    assert "disconnected" in element("fine_scan_status").innerText
    assert not element("search_resonance").checked
    assert module.fine_scan_active
    assert not module.fine_scan_measuring
    element("fine_scan_dialog").classList.remove.assert_called_with("fine-scan-progress")
    assert not any(
        call.args == ("fine-scan-complete",)
        for call in element("fine_scan_dialog").classList.add.call_args_list
    )
    event = SimpleNamespace(preventDefault=MagicMock())
    module.cancel_fine_scan_dialog(event)
    event.preventDefault.assert_called_once()
    assert not module.fine_scan_active


def test_cancelling_inflight_fine_scan_resumes_without_download(ui, monkeypatch) -> None:
    module, element = ui
    device = Device()
    module.vna_device = device
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = calibration()
    module.sweep_running = True
    module.window.calibrationFiles = SimpleNamespace(
        saveS1p=MagicMock(), suggestS1pPrefix=lambda mode, frequency: "fine_"
    )
    element("fine_scan_dialog").showModal = MagicMock()
    element("fine_scan_chart").innerHTML = "previous scan"
    schedule = MagicMock()
    monkeypatch.setattr(module, "schedule_automatic_sweep", schedule)

    async def run():
        started = asyncio.Event()
        finish = asyncio.Event()
        sweep = device.sweep

        async def delayed_sweep(**kwargs):
            started.set()
            await finish.wait()
            return await sweep(**kwargs)

        device.sweep = delayed_sweep
        task = asyncio.create_task(module.open_fine_scan_dialog(None))
        await started.wait()
        assert element("fine_scan_status").innerText == (
            "Scanning sweep 1 of up to 200: 1.300000 MHz..."
        )
        assert element("fine_scan_chart").innerHTML == ""
        assert element("fine_scan_save").disabled
        assert not element("fine_scan_filename_label").hidden
        assert not element("fine_scan_cancel").disabled
        module.request_fine_scan_cancel()
        assert not task.done()
        finish.set()
        await task

    asyncio.run(run())
    assert len(device.calls) == 1
    module.window.calibrationFiles.saveS1p.assert_not_called()
    schedule.assert_called_once()
    element("fine_scan_dialog").close.assert_called_once()
    assert not module.fine_scan_active
    assert not module.fine_scan_measuring


def test_error_during_cancel_closes_dialog_without_resuming(ui, monkeypatch) -> None:
    module, element = ui
    device = Device()
    module.vna_device = device
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = calibration()
    module.sweep_running = True
    module.window.calibrationFiles = SimpleNamespace(
        saveS1p=MagicMock(), suggestS1pPrefix=lambda mode, frequency: "fine_"
    )
    element("fine_scan_dialog").showModal = MagicMock()
    schedule = MagicMock()
    monkeypatch.setattr(module, "schedule_automatic_sweep", schedule)

    async def run():
        started = asyncio.Event()
        finish = asyncio.Event()

        async def fail(**_kwargs):
            started.set()
            await finish.wait()
            raise OSError("disconnected")

        device.sweep = fail
        task = asyncio.create_task(module.open_fine_scan_dialog(None))
        await started.wait()
        module.request_fine_scan_cancel()
        finish.set()
        await task

    asyncio.run(run())
    element("fine_scan_dialog").close.assert_called_once()
    assert "disconnected" in element("serial_output").innerText
    module.window.calibrationFiles.saveS1p.assert_not_called()
    schedule.assert_not_called()
    assert not module.fine_scan_active
