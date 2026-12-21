import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from resources.fine_resolution import (
    FineScanCancelled,
    acquire_fine_scan,
    s1p_filename,
    validate_fine_calibration,
)
from resources.overview_scan_s1p import overview_grid
from resources.sol_calibration import SolCalibration

from magloop_vna.utils import parse_s1p
from magloop_vna.vna import SweepResult
from magloop_vna.vna_scan_peter import ScanState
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
    assert data.startswith("# HZ S RI R 50\n")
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


def test_s1p_name_uses_last_valid_vna_good_scan(ui) -> None:
    module, element = ui
    element("fine_scan_dialog").showModal = MagicMock()
    module.window.calibrationFiles = SimpleNamespace(
        suggestS1pName=lambda frequency: f"20261206_0246_antenna_xy_{frequency}MHz.s1p"
    )
    module.web_serial = object()

    def suggested_filename() -> str:
        module.open_fine_scan_dialog(None)
        return element("fine_scan_filename").value

    assert suggested_filename() == "20261206_0246_antenna_xy_14p1MHz.s1p"
    result = SimpleNamespace(
        state_before=ScanState.GOOD_SCAN, state_after=ScanState.GOOD_SCAN,
        f_res=14_072_069.4, bint_est=20_000, circle_ok=True, tau_s=0, tau_limit_reached=False,
    )
    module.publish_resonance_result(result)
    assert suggested_filename() == "20261206_0246_antenna_xy_14p1MHz.s1p"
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
    assert suggested_filename() == "20261206_0246_antenna_xy_14p1MHz.s1p"
    module.demo_source = None
    result.f_res = 7_000_000
    module.publish_resonance_result(result)
    assert suggested_filename() == "20261206_0246_antenna_xy_7p0MHz.s1p"
    result.f_res = 10_160_000
    module.publish_resonance_result(result)
    assert suggested_filename() == "20261206_0246_antenna_xy_10p2MHz.s1p"


@pytest.mark.parametrize("frequencies", [(), (1_300_001, 60_000_000), (1_300_000, 59_999_999)])
def test_fine_scan_rejects_missing_calibration_range_before_pausing(ui, frequencies) -> None:
    module, element = ui
    device = Device()
    module.vna_device = device
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = SolCalibration(frequencies, (), (), ())
    module.sweep_running = True
    element("fine_scan_filename").value = "antenna.s1p"

    asyncio.run(module.start_fine_scan(None))

    assert "must cover 1.3–60 MHz" in element("fine_scan_status").innerText
    assert module.sweep_running
    assert not device.initialized
    assert not module.fine_scan_active


def test_fine_scan_accepts_calibration_covering_exact_scan_range() -> None:
    validate_fine_calibration(SolCalibration((1_300_000, 60_000_000), (), (), ()))


def test_fine_scan_pauses_and_resumes_running_sweep(ui, monkeypatch) -> None:
    module, element = ui
    device = Device()
    module.vna_device = device
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = calibration()
    module.window.calibrationFiles = SimpleNamespace(saveS1p=MagicMock())
    element("fine_scan_filename").value = "antenna_xy"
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
        await module.start_fine_scan(None)

    asyncio.run(run())
    assert device.initialized
    assert len(device.calls) == 200
    data, filename = module.window.calibrationFiles.saveS1p.call_args.args
    assert filename == "antenna_xy.s1p"
    assert len(data.splitlines()) == 20_201
    chart_calls = module.smith_chart_data.call_args_list
    assert len(chart_calls) == 21
    for call, count in zip(chart_calls, [1, *range(10, 201, 10)], strict=True):
        assert len(call.args[0]) == count * 101
        assert call.args[0] == pytest.approx((0.2 + 0.1j,) * (count * 101))
        assert len(call.kwargs["frequencies_hz"]) == count * 101
        assert call.kwargs["frequency_range_hz"] == (1_300_000, 60_000_000)
    assert element("fine_scan_chart").innerHTML == "<svg/>"
    element("fine_scan_dialog").classList.add.assert_called_with("fine-scan-measuring")
    schedule.assert_called_once()
    assert element("fine_scan_dialog").close.called
    assert not module.fine_scan_active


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
    module.window.calibrationFiles = SimpleNamespace(saveS1p=MagicMock())
    element("fine_scan_filename").value = "antenna.s1p"
    schedule = MagicMock()
    monkeypatch.setattr(module, "schedule_automatic_sweep", schedule)

    asyncio.run(module.start_fine_scan(None))
    module.window.calibrationFiles.saveS1p.assert_not_called()
    schedule.assert_not_called()
    assert "disconnected" in element("fine_scan_status").innerText
    assert not element("search_resonance").checked
    assert not module.fine_scan_active


def test_cancelling_inflight_fine_scan_resumes_without_download(ui, monkeypatch) -> None:
    module, element = ui
    device = Device()
    module.vna_device = device
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sol_calibration = calibration()
    module.sweep_running = True
    module.window.calibrationFiles = SimpleNamespace(saveS1p=MagicMock())
    element("fine_scan_filename").value = "antenna.s1p"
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
        task = asyncio.create_task(module.start_fine_scan(None))
        await started.wait()
        assert element("fine_scan_status").innerText == (
            "Scanning segment 1 of 200: 1.300000 MHz..."
        )
        assert element("fine_scan_chart").innerHTML == ""
        assert element("fine_scan_start").disabled
        assert element("fine_scan_filename").disabled
        assert not element("fine_scan_cancel").disabled
        module.request_fine_scan_cancel()
        assert not task.done()
        finish.set()
        await task

    asyncio.run(run())
    assert len(device.calls) == 1
    module.window.calibrationFiles.saveS1p.assert_not_called()
    schedule.assert_called_once()
    assert "cancelled" in element("fine_scan_status").innerText
    assert not module.fine_scan_active
    assert not element("fine_scan_start").disabled
    assert not element("fine_scan_filename").disabled
