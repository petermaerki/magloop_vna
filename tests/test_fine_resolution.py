import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from resources.fine_resolution import (
    FineScanCancelled,
    acquire_fine_scan,
    fine_grid,
    s1p_filename,
)
from resources.sol_calibration import SolCalibration

from magloop_vna.utils import parse_s1p
from magloop_vna.vna import SweepResult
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


def test_fine_scan_captures_full_log_grid_and_calibrated_touchstone(tmp_path) -> None:
    device = Device()
    progress = []
    data = asyncio.run(acquire_fine_scan(
        device, calibration(), progress=lambda current, total: progress.append((current, total)),
        cancelled=lambda: False, connected=lambda: True,
    ))
    path = tmp_path / "capture.s1p"
    path.write_text(data, encoding="utf-8")
    frequencies, values = parse_s1p(path)
    segments = fine_grid()
    assert len(segments) == len(device.calls) == 230
    assert all(points == 101 for _, _, points in device.calls)
    assert len(frequencies) == 23_230
    assert (frequencies[0], frequencies[-1]) == (500_000, 60_000_000)
    assert np.all(np.diff(frequencies) > 0)
    assert np.median(np.diff(frequencies[-101:])) > 100 * np.median(np.diff(frequencies[:101]))
    np.testing.assert_allclose(values, 0.2 + 0.1j)
    assert data.startswith("# HZ S RI R 50\n")
    assert progress[-1] == (230, 230)


def test_fine_scan_cancels_after_inflight_segment() -> None:
    device = Device()
    with pytest.raises(FineScanCancelled):
        asyncio.run(acquire_fine_scan(
            device, calibration(), progress=lambda *_: None,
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
            device, calibration(), progress=lambda *_: None,
            cancelled=lambda: False, connected=lambda: True,
        ))


@pytest.mark.parametrize("filename", ["", "../bad.s1p", "bad/name", "bad\\name", "bad?.s1p"])
def test_fine_scan_rejects_invalid_filename(filename) -> None:
    with pytest.raises(ValueError):
        s1p_filename(filename)


def test_fine_scan_adds_extension_when_needed() -> None:
    assert s1p_filename(" antenna xy ") == "antenna xy.s1p"
    assert s1p_filename("antenna.S1P") == "antenna.S1P"


@pytest.mark.parametrize("frequencies", [(), (500_001, 60_000_000), (500_000, 59_999_999)])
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

    assert "must cover 0.5–60 MHz" in element("fine_scan_status").innerText
    assert module.sweep_running
    assert not device.initialized
    assert not module.fine_scan_active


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
    assert len(device.calls) == 230
    data, filename = module.window.calibrationFiles.saveS1p.call_args.args
    assert filename == "antenna_xy.s1p"
    assert len(data.splitlines()) == 23_231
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
