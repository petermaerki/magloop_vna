import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from resources.calibration_sweep import (
    CalibrationMeasurement,
    IncompleteSweepError,
    SweepSegment,
)

from magloop_vna.utils import SweepConfig
from magloop_vna.vna_scan_peter import ScanResult, ScanState
from ui_test_support import (
    install_binary_v2_test_device,
    patch_vna_test_backend,
    ui as ui,
)


def make_scan_result(
    state_before: ScanState,
    state_after: ScanState,
    *,
    f_res: float | None,
    bint_est: float | None,
    circle_ok: bool,
    tau_s: float | None,
) -> ScanResult:
    return ScanResult(
        state_before=state_before,
        state_after=state_after,
        cfg=SweepConfig(1, 2, [1_500_000], [2_500_000], 2_500_000 / 1_500_000),
        grid=np.array([1_500_000, 2_500_000]),
        gamma=np.array([0.25 + 0j] * 2),
        f_res=f_res,
        tau_s=tau_s,
        bint_est=bint_est,
        circle_ok=circle_ok,
    )


@pytest.mark.parametrize(
    ("frequency_hz", "displayed", "copied"),
    [(14_123_456.4, "14.123456", "14123456"),
     (14_123_456.8, "14.123457", "14123457")],
)
def test_copy_measured_frequency_as_displayed_whole_hertz(
    ui, frequency_hz, displayed, copied
) -> None:
    module, element = ui
    clipboard = SimpleNamespace(writeText=AsyncMock())
    module.window.navigator.clipboard = clipboard
    module.set_resonance_measurements(frequency_hz)
    element("copy_resonance_status").innerText = "Previous error"

    assert element("resonance_found").innerText == displayed
    assert not element("copy_resonance_frequency").disabled
    asyncio.run(module.copy_resonance_frequency(None))
    clipboard.writeText.assert_awaited_once_with(copied)
    assert element("copy_resonance_status").innerText == ""

    module.set_resonance_measurements(None)
    assert element("copy_resonance_frequency").disabled
    assert element("copy_resonance_status").innerText == ""
    asyncio.run(module.copy_resonance_frequency(None))
    assert element("copy_resonance_status").innerText == "No measured frequency to copy."
    clipboard.writeText.assert_awaited_once()


def test_copy_measured_frequency_reports_clipboard_errors(ui) -> None:
    module, element = ui
    module.set_resonance_measurements(14_123_456)
    asyncio.run(module.copy_resonance_frequency(None))
    assert "Clipboard unavailable" in element("copy_resonance_status").innerText

    module.window.navigator.clipboard = SimpleNamespace(
        writeText=AsyncMock(side_effect=module.JsException("Permission denied"))
    )
    asyncio.run(module.copy_resonance_frequency(None))
    assert "Permission denied" in element("copy_resonance_status").innerText


@pytest.mark.parametrize("frequency", [None, float("nan"), float("inf"), 0])
def test_copy_measured_frequency_disabled_without_valid_measurement(ui, frequency) -> None:
    module, element = ui
    module.set_resonance_measurements(frequency)
    assert element("copy_resonance_frequency").disabled


@pytest.mark.parametrize("clicked_at", [1, 5, 10])
@pytest.mark.parametrize("timing", ["during_segment", "between_segments"])
def test_capture_restarts_with_a_complete_new_segmented_sweep(
    ui, monkeypatch: pytest.MonkeyPatch, clicked_at: int, timing: str
) -> None:
    module, element = ui
    order = []
    displayed = []
    displayed_ranges = []
    saved_during_partial = []
    saved_task = None
    update_chart = module.update_smith_chart
    segments = module.calibration_grid()
    segment_count = len(segments)
    points = segments[0].points

    async def init(_serial):
        return []

    async def segment(_serial, config):
        nonlocal saved_task
        order.append(config)
        if timing == "during_segment" and len(order) == clicked_at:
            saved_task = asyncio.create_task(module.calibration_save("short"))
            await asyncio.sleep(0)
        value = -0.8 if len(order) <= clicked_at else -0.7
        return CalibrationMeasurement(
            tuple(config.start_hz + i * config.step_hz for i in range(config.points)),
            (complex(value),) * config.points,
        )

    def chart():
        nonlocal saved_task
        update_chart()
        if module.latest_measurement is not None:
            displayed.append(len(module.latest_measurement.frequencies_hz))
            displayed_ranges.append(
                module.smith_chart_data.call_args.kwargs["frequency_range_hz"]
            )
        if (
            timing == "between_segments"
            and len(order) == clicked_at
            and saved_task is None
        ):
            saved_task = asyncio.create_task(module.calibration_save("short"))
        if saved_task is not None and len(order) < clicked_at + segment_count:
            saved_during_partial.append("short" in module.calibration_measurements)
        if len(order) == clicked_at + segment_count:
            module.sweep_running = False

    patch_vna_test_backend(monkeypatch, init, segment)
    monkeypatch.setattr(module, "update_smith_chart", chart)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True

    async def run():
        await module.run_sweep()
        await saved_task

    asyncio.run(run())
    assert len(order) == clicked_at + segment_count
    assert order[:clicked_at] == order[clicked_at : clicked_at * 2]
    assert tuple(order[clicked_at:]) == segments
    original_updates = clicked_at - (timing == "during_segment")
    expected_displayed = list(range(points, points * (original_updates + 1), points)) + list(
        range(points, points * (segment_count + 1), points)
    )
    assert displayed[: len(expected_displayed)] == expected_displayed
    assert displayed_ranges[: len(expected_displayed)] == (
        [(100_000, 100_000_000)] * len(expected_displayed)
    )
    assert saved_during_partial and not any(saved_during_partial)
    measurement = module.calibration_measurements["short"]
    assert measurement == module.latest_measurement
    assert len(measurement.frequencies_hz) == sum(segment.points for segment in segments)
    assert measurement.frequencies_hz[0] == 100_000
    assert measurement.frequencies_hz[-1] == 100_000_000
    assert measurement.s11_raw == (-0.7 + 0j,) * len(measurement.frequencies_hz)
    assert element("prototype_short").checked
    assert not element("short_show_label").hidden


def test_sweep_restarts_without_fixed_delay_and_yields_to_other_tasks(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, _ = ui
    module.settings_ui.pause_between_good_scans = 0
    sweeps = 0
    yielded = []

    async def run():
        first_sweep = asyncio.Event()
        other_task_ran = asyncio.Event()

        async def init(_serial):
            return []

        async def segment(_serial, config):
            return CalibrationMeasurement(
                (config.start_hz, config.start_hz + config.step_hz), (0j, 0j)
            )

        async def other_task():
            await first_sweep.wait()
            other_task_ran.set()

        def chart():
            nonlocal sweeps
            sweeps += 1
            if sweeps == 1:
                first_sweep.set()
            else:
                yielded.append(other_task_ran.is_set())
                module.sweep_running = False

        patch_vna_test_backend(monkeypatch, init, segment)
        monkeypatch.setattr(
            module, "calibration_grid", lambda: (SweepSegment(1, 1, 2),)
        )
        monkeypatch.setattr(module, "update_smith_chart", chart)
        module.web_serial = object()
        install_binary_v2_test_device(module)
        module.vna_sweep_supported = True
        worker = asyncio.create_task(other_task())
        await asyncio.wait_for(module.run_sweep(), timeout=1)
        await worker

    asyncio.run(run())
    assert sweeps == 2
    assert yielded == [True]


@pytest.mark.parametrize(
    ("pause_ms", "before", "after", "expected_seconds"),
    [
        (0, ScanState.GOOD_SCAN, ScanState.GOOD_SCAN, 0),
        (300, ScanState.GOOD_SCAN, ScanState.GOOD_SCAN, 0.3),
        (1500, ScanState.GOOD_SCAN, ScanState.GOOD_SCAN, 1.5),
        (300, ScanState.INITIAL_SCAN, ScanState.ZOOM_SCAN, 0),
        (300, ScanState.ZOOM_SCAN, ScanState.GOOD_SCAN, 0),
        (300, ScanState.GOOD_SCAN, ScanState.INITIAL_SCAN, 0),
        (0, ScanState.PARK_SCAN, ScanState.PARK_SCAN, 1.0),
        (1500, ScanState.PARK_SCAN, ScanState.PARK_SCAN, 1.0),
        (300, ScanState.PARK_SCAN, ScanState.INITIAL_SCAN, 0),
        (300, None, None, 0),
    ],
)
def test_sweep_waits_only_between_good_or_park_scans(
    ui, monkeypatch, pause_ms, before, after, expected_seconds
) -> None:
    module, _ = ui
    waits = []
    scans = 0

    def scan(_source):
        nonlocal scans
        scans += 1
        if scans == 2:
            module.sweep_running = False
        return None if before is None else SimpleNamespace(state_before=before, state_after=after)

    async def wait(seconds, _stop_event):
        waits.append(seconds)

    module.demo_source = object()
    module.settings_ui.pause_between_good_scans = pause_ms
    monkeypatch.setattr(module, "run_demo_sweep_cycle", scan)
    monkeypatch.setattr(module, "wait_between_scans", wait)

    asyncio.run(module.run_sweep())

    assert scans == 2
    assert waits == [expected_seconds]


def test_long_pause_stops_promptly_when_sweep_stops(ui) -> None:
    module, _ = ui

    async def run():
        event = asyncio.Event()
        module.sweep_running = True
        module.sweep_stop_event = event
        task = asyncio.create_task(module.wait_between_scans(1000, event))
        await asyncio.sleep(0)
        assert not task.done()
        module.request_sweep_stop()
        await asyncio.wait_for(task, timeout=1)
        assert not module.sweep_running

    asyncio.run(run())


def test_pause_expires_and_new_sweep_gets_a_fresh_stop_event(ui, monkeypatch) -> None:
    module, element = ui
    entered = asyncio.Event()
    events = []
    original_wait = module.wait_between_scans

    async def wait(seconds, event):
        events.append(event)
        entered.set()
        await original_wait(seconds, event)

    module.demo_source = object()
    module.settings_ui.pause_between_good_scans = 60_000
    monkeypatch.setattr(
        module, "run_demo_sweep_cycle",
        lambda _: SimpleNamespace(state_before=ScanState.GOOD_SCAN, state_after=ScanState.GOOD_SCAN),
    )
    monkeypatch.setattr(module, "wait_between_scans", wait)

    async def run():
        await asyncio.wait_for(original_wait(0.01, asyncio.Event()), timeout=1)
        for _ in range(2):
            element("search_resonance").checked = True
            entered.clear()
            task = asyncio.create_task(module.run_sweep())
            await asyncio.wait_for(entered.wait(), timeout=1)
            module.pause_resonance_search()
            await asyncio.wait_for(task, timeout=1)
        assert events[0] is not events[1]
        assert all(event.is_set() for event in events)

    asyncio.run(run())


def test_stopping_mid_sweep_does_not_save_partial_calibration(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, element = ui
    saved_task = None
    count = 0

    async def init(_serial):
        return []

    async def segment(_serial, config):
        nonlocal saved_task, count
        count += 1
        if count == 1:
            saved_task = asyncio.create_task(module.calibration_save("short"))
            await asyncio.sleep(0)
        if count == 3:
            module.sweep_running = False
        return CalibrationMeasurement(
            tuple(config.start_hz + i * config.step_hz for i in range(config.points)),
            (-0.8 + 0j,) * config.points,
        )

    patch_vna_test_backend(monkeypatch, init, segment)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True

    async def run():
        await module.run_sweep()
        await saved_task

    asyncio.run(run())
    assert count == 3
    assert "short" not in module.calibration_measurements
    assert len(module.latest_measurement.frequencies_hz) == module.calibration_grid()[0].points
    assert module.latest_frequency_range_hz == (100_000, 100_000_000)
    module.update_smith_chart()
    assert module.smith_chart_data.call_args.kwargs["frequency_range_hz"] == (
        100_000,
        100_000_000,
    )
    assert "measurement failed" in element("serial_output").innerText


def test_incomplete_sweep_is_reported_and_retried_without_saving_partial(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, element = ui
    order = []
    saved_task = None

    async def init(_serial):
        return []

    async def segment(_serial, config):
        nonlocal saved_task
        order.append(config.start_hz)
        if len(order) == 1:
            saved_task = asyncio.create_task(module.calibration_save("short"))
            await asyncio.sleep(0)
        if len(order) == 3:
            raise IncompleteSweepError("missing frequency index 1")
        value = -0.5 if len(order) >= 4 else -0.8
        return CalibrationMeasurement(
            (config.start_hz, config.start_hz + config.step_hz), (complex(value),) * 2
        )

    def chart():
        if len(order) == 5 and len(module.latest_measurement.frequencies_hz) == 4:
            module.sweep_running = False

    patch_vna_test_backend(monkeypatch, init, segment)
    monkeypatch.setattr(
        module,
        "calibration_grid",
        lambda: (SweepSegment(1, 1, 2), SweepSegment(3, 1, 2)),
    )
    monkeypatch.setattr(module, "update_smith_chart", chart)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True

    async def run():
        await asyncio.wait_for(module.run_sweep(), timeout=3)
        await saved_task

    asyncio.run(run())
    assert order == [1, 1, 3, 1, 3]
    assert module.calibration_measurements["short"].s11_raw == (-0.5 + 0j,) * 4
    assert "missing frequency index 1" in element("sweep_error").innerText
    assert "Calibration sweep:" in element("serial_output").innerText


def test_serial_timeout_stops_sweep_without_retrying_unsynchronized_data(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, element = ui
    calls = 0

    async def init(_serial):
        return []

    async def segment(_serial, _config):
        nonlocal calls
        calls += 1
        raise TimeoutError("serial timeout")

    patch_vna_test_backend(monkeypatch, init, segment)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    asyncio.run(module.run_sweep())

    assert calls == 1
    assert not module.sweep_running
    assert "serial timeout" in element("serial_output").innerText


@pytest.mark.parametrize(
    ("state", "frequency_hz", "bandwidth_hz", "found", "bandwidth"),
    [
        (ScanState.INITIAL_SCAN, 14_123_456.7, 12_345.6, "-", "-"),
        (ScanState.ZOOM_SCAN, 14_123_456.7, 12_345.6, "-", "-"),
        (
            ScanState.GOOD_SCAN,
            14_123_456.7,
            12_345.6,
            "14.123457",
            "12.346",
        ),
        (ScanState.GOOD_SCAN, 14_123_456.7, None, "14.123457", "-"),
        (ScanState.GOOD_SCAN, None, 12_345.6, "-", "-"),
    ],
)
def test_search_starts_on_saved_calibration_and_discards_stale_cycle(
    ui,
    monkeypatch: pytest.MonkeyPatch,
    state,
    frequency_hz,
    bandwidth_hz,
    found,
    bandwidth,
) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    search = MagicMock()
    search.state.value = "initial_scan"
    search.next_segments.return_value = (SweepSegment(1_500_000, 1_000_000, 2),)
    search.process.return_value = make_scan_result(
        state_before=state,
        state_after=state,
        f_res=frequency_hz,
        bint_est=bandwidth_hz,
        circle_ok=True,
        tau_s=0.0,
    )
    calls = []
    statuses = []

    async def init(_serial):
        return []

    async def segment(_serial, config):
        calls.append(config)
        if len(calls) == 1:
            module.update_sol_calibration()
            module.set_resonance_measurements(7_100_000, 10_000)
        return CalibrationMeasurement(
            tuple(config.start_hz + i * config.step_hz for i in range(config.points)),
            (0.25 + 0j,) * config.points,
        )

    def chart():
        statuses.append(element("resonance_status").innerText)
        if search.process.called:
            module.sweep_running = False

    patch_vna_test_backend(monkeypatch, init, segment)
    monkeypatch.setattr(module, "ResonanceSearch", lambda calibration: search)
    monkeypatch.setattr(module, "update_smith_chart", chart)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    module.latest_frequency_range_hz = (100_000, 100_000_000)

    asyncio.run(asyncio.wait_for(module.run_sweep(), timeout=3))

    assert len(calls) == 2
    search.process.assert_called_once()
    assert len(module.latest_measurement.frequencies_hz) == 2
    assert module.latest_frequency_range_hz is None
    assert statuses and all("Resonance search:" not in text for text in statuses)
    assert "VNA init answers" not in element("serial_output").innerText
    assert element("resonance_found").innerText == found
    assert element("bint_measured").innerText == bandwidth
    assert element("resonance_status").innerText == "Resonance search stopped."
    module.reset_calibrations()
    assert element("resonance_found").innerText == "-"
    assert element("bint_measured").innerText == "-"


def test_search_continues_when_text_is_edited_mid_scan(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    module.update_sol_calibration()
    module.set_resonance_measurements(14_123_456, 12_345)
    search = MagicMock()
    search.state.value = "initial_scan"
    search.next_segments.return_value = (SweepSegment(1_500_000, 1_000_000, 2),)
    search.process.return_value = make_scan_result(
        state_before=ScanState.GOOD_SCAN,
        state_after=ScanState.GOOD_SCAN,
        f_res=14_123_456,
        bint_est=12_345,
        circle_ok=False,
        tau_s=None,
    )
    calls = []

    async def init(_serial):
        return []

    async def segment(_serial, config):
        calls.append(config)
        if len(calls) == 1:
            element("calibration_text").value = "edited while measuring"
            module.change_calibration_text(None)
        return CalibrationMeasurement(
            tuple(config.start_hz + i * config.step_hz for i in range(config.points)),
            (0.25 + 0j,) * config.points,
        )

    def chart():
        if search.process.called:
            module.sweep_running = False

    patch_vna_test_backend(monkeypatch, init, segment)
    monkeypatch.setattr(module, "ResonanceSearch", lambda calibration: search)
    monkeypatch.setattr(module, "update_smith_chart", chart)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    asyncio.run(asyncio.wait_for(module.run_sweep(), timeout=3))

    search.process.assert_called_once()
    assert len(calls) == 1
    assert len(module.latest_measurement.frequencies_hz) == 2
    assert element("resonance_status").innerText == "Resonance search stopped."
    assert element("resonance_found").innerText == "14.123456"
    assert element("bint_measured").innerText == "12.345"


@pytest.mark.parametrize(
    ("state", "circle_ok", "has_model"),
    [
        (ScanState.ZOOM_SCAN, True, False),
        (ScanState.GOOD_SCAN, False, False),
        (ScanState.GOOD_SCAN, True, True),
    ],
)
def test_search_passes_only_good_circle_to_chart(
    ui, monkeypatch: pytest.MonkeyPatch, state, circle_ok, has_model
) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    module.update_sol_calibration()
    result = make_scan_result(
        state_before=ScanState.ZOOM_SCAN,
        state_after=state,
        f_res=2_000_000.0,
        bint_est=10_000.0,
        circle_ok=circle_ok,
        tau_s=0.0,
    )
    search = MagicMock()
    search.state.value = "zoom_scan"
    search.next_segments.return_value = (SweepSegment(1_500_000, 1_000_000, 2),)
    search.process.return_value = result

    async def init(_serial):
        return []

    async def segment(_serial, config):
        return CalibrationMeasurement(
            (config.start_hz, config.start_hz + config.step_hz), (0.25 + 0j,) * 2
        )

    update_chart = module.update_smith_chart

    def chart():
        update_chart()
        if search.process.called:
            module.sweep_running = False

    patch_vna_test_backend(monkeypatch, init, segment)
    monkeypatch.setattr(module, "ResonanceSearch", lambda calibration: search)
    monkeypatch.setattr(module, "update_smith_chart", chart)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    asyncio.run(asyncio.wait_for(module.run_sweep(), timeout=3))

    assert module.smith_chart_data.call_args.kwargs["resonance"] is (
        result if has_model else None
    )
    if has_model:
        element("short_show").checked = True
        module.show_calibration_measurement(None)
        assert module.smith_chart_data.call_args.kwargs["resonance"] is result
        assert module.smith_chart_data.call_args.args[1] == {
            "short": module.calibration_measurements["short"]
        }
    module.reset_calibrations()
    assert module.latest_resonance is None


def test_invalid_resonance_model_reports_error_and_shows_measurements(ui) -> None:
    module, element = ui
    module.latest_measurement = CalibrationMeasurement((1, 2), (0.1j, 0.2j))
    module.latest_resonance = object()

    def render(*args, **kwargs):
        if kwargs.get("resonance") is not None:
            raise ValueError("invalid fit")
        return "<svg/>"

    module.smith_chart_data.side_effect = render
    module.update_smith_chart()
    assert "invalid fit" in element("resonance_status").innerText
    assert element("smith_chart_plot").innerHTML == "<svg/>"
    assert module.smith_chart_data.call_args.kwargs["frequencies_hz"] == (1, 2)
    module.smith_chart_data.side_effect = None
    element("search_resonance").checked = False
    module.update_smith_chart()
    assert element("resonance_status").innerText == "Resonance search paused."


def test_complete_calibration_starts_sweep_if_stopped(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, _ = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    started = []

    async def run_sweep():
        started.append(True)

    monkeypatch.setattr(module, "run_sweep", run_sweep)
    module.web_serial = object()
    module.vna_sweep_supported = True

    async def run():
        module.update_sol_calibration()
        await asyncio.sleep(0)

    asyncio.run(run())
    assert started == [True]


@pytest.mark.parametrize("resume_before_stop", [False, True])
def test_checkbox_restarts_initial_search(ui, monkeypatch, resume_before_stop) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    module.update_sol_calibration()
    old_search = MagicMock()
    old_search.state = ScanState.GOOD_SCAN
    old_search.next_segments.return_value = (SweepSegment(6_900_000, 100_000, 2),)
    new_search = MagicMock()
    new_search.state = ScanState.INITIAL_SCAN
    new_search.next_segments.return_value = (SweepSegment(1_500_000, 1_000_000, 2),)
    new_search.process.return_value = make_scan_result(
        state_before=ScanState.ZOOM_SCAN,
        state_after=ScanState.ZOOM_SCAN,
        f_res=2_000_000.0,
        bint_est=None,
        circle_ok=True,
        tau_s=None,
    )
    factory = MagicMock(side_effect=[old_search, new_search])
    monkeypatch.setattr(module, "ResonanceSearch", factory)
    module.web_serial = object()
    module.vna_sweep_supported = True

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()
        completed = asyncio.Event()

        async def init(_serial):
            return []

        async def segment(_serial, config):
            if not started.is_set():
                started.set()
                await release.wait()
            return CalibrationMeasurement(
                tuple(
                    config.start_hz + i * config.step_hz for i in range(config.points)
                ),
                (0.25 + 0j,) * config.points,
            )

        def chart():
            if new_search.process.called:
                module.sweep_running = False
                completed.set()

        patch_vna_test_backend(monkeypatch, init, segment)
        monkeypatch.setattr(module, "update_smith_chart", chart)
        install_binary_v2_test_device(module)
        first = asyncio.create_task(module.run_sweep())
        await asyncio.wait_for(started.wait(), 2)
        module.latest_resonance = object()
        module.set_resonance_measurements(7_100_000, 12_345)
        element("search_resonance").checked = False
        module.change_resonance_search(None)
        assert not module.sweep_running
        assert "paused" in element("resonance_status").innerText
        if resume_before_stop:
            element("search_resonance").checked = True
            module.change_resonance_search(None)
            assert module.latest_resonance is None
            assert element("resonance_found").innerText == "-"
            assert element("bint_measured").innerText == "-"
        release.set()
        await first
        if not resume_before_stop:
            assert module.resonance_search is old_search
            old_search.process.assert_not_called()
            element("search_resonance").checked = True
            module.change_resonance_search(None)
            assert module.latest_resonance is None
            assert element("resonance_found").innerText == "-"
            assert element("bint_measured").innerText == "-"
        await asyncio.wait_for(completed.wait(), 2)
        assert factory.call_count == 2
        old_search.next_segments.assert_called_once()
        old_search.process.assert_not_called()
        new_search.next_segments.assert_called_once()
        new_search.process.assert_called_once()

    asyncio.run(run())


def test_unchecked_search_does_not_start_after_calibration(ui) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    element("search_resonance").checked = False
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.update_sol_calibration()
    asyncio.run(module.run_sweep())
    assert module.sol_calibration is not None
    assert not module.sweep_running
    assert "paused" in element("resonance_status").innerText
