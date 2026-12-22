import io
import json
import signal
import sys
from collections import deque
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from resources import test_browser_memory


def test_browser_error_log_preserves_first_fatal_and_details() -> None:
    file = io.StringIO()
    errors = test_browser_memory.BrowserErrorLog(file)
    errors.console("ordinary serial output")
    assert file.getvalue() == ""
    errors.console("Pyodide has suffered a fatal error.")
    errors.console("The cause of the fatal error was:")
    errors.console("RuntimeError: memory access out of bounds\nStack: original frame")
    for _ in range(300):
        errors.console("Recursive call to fatal_error: NoGilError")

    contents = file.getvalue()
    assert "Pyodide has suffered a fatal error." in contents
    assert "RuntimeError: memory access out of bounds\nStack: original frame" in contents
    assert contents.count("Recursive call to fatal_error") == 47
    assert "ordinary serial output" not in contents


def test_browser_error_log_preserves_first_page_error_independently() -> None:
    file = io.StringIO()
    errors = test_browser_memory.BrowserErrorLog(file)
    errors.page_error("first uncaught browser exception")
    errors.page_error("second uncaught browser exception")
    errors.console("Pyodide has suffered a fatal error.")
    errors.console("original fatal details")

    contents = file.getvalue()
    assert "first uncaught browser exception" in contents
    assert "second uncaught browser exception" not in contents
    assert "Pyodide has suffered a fatal error." in contents
    assert "original fatal details" in contents


def test_memory_sample_records_wasm_runtime_and_browser_state() -> None:
    page = MagicMock()
    page.evaluate.return_value = {
        "wasm_memory_bytes": [130_285_568],
        "scan": "003_good_scan_8pts",
        "sweep_error": "",
        "serial_status": "connected",
        "jspi_available": False,
        "connected": True,
        "demo": False,
        "sweeping": True,
    }
    cdp = MagicMock()
    cdp.send.side_effect = [{"usedSize": 100}, {"nodes": 42}]

    sample = test_browser_memory.memory_sample(page, cdp, "vna", 60)

    assert sample["mode"] == "vna"
    assert sample["elapsed_seconds"] == 60
    assert sample["wasm_memory_bytes"] == [130_285_568]
    assert sample["runtime_heap"]["usedSize"] == 100
    assert sample["dom"]["nodes"] == 42
    assert sample["jspi_available"] is False


def test_memory_sample_rejects_missing_wasm_memory() -> None:
    page = MagicMock()
    page.evaluate.return_value = {"wasm_memory_bytes": []}

    with pytest.raises(RuntimeError, match="No WebAssembly memory"):
        test_browser_memory.memory_sample(page, MagicMock(), "demo", 0)


def test_vna_sweep_failure_is_reported_before_scan_stall() -> None:
    sample = {
        "sweeping": True,
        "connected": True,
        "demo": False,
        "sweep_error": "",
        "serial_status": "VNA sweep failed: SweepCommunicationError: TimeoutError",
    }

    with pytest.raises(RuntimeError, match="SweepCommunicationError: TimeoutError"):
        test_browser_memory.validate_sample(sample, "vna")


@pytest.mark.parametrize("mode", ["demo", "vna"])
def test_checkpoint_preserves_console_and_vna_report(tmp_path, mode) -> None:
    page = MagicMock()
    download = MagicMock()
    download.failure.return_value = None
    download.save_as.side_effect = lambda path: path.write_text('{"scan_history": []}')
    page.expect_download.return_value.__enter__.return_value = SimpleNamespace(value=download)

    test_browser_memory.save_checkpoint(page, mode, tmp_path, 2, deque(["one", "two"]))

    assert (tmp_path / "checkpoint_002.log").read_text() == "one\ntwo\n"
    report = tmp_path / "checkpoint_002.json"
    if mode == "vna":
        assert json.loads(report.read_text()) == {"scan_history": []}
    else:
        assert not report.exists()
        page.expect_download.assert_not_called()


def test_failed_download_keeps_checkpoint_console(tmp_path) -> None:
    page = MagicMock()
    download = MagicMock()
    download.failure.return_value = "download failed"
    page.expect_download.return_value.__enter__.return_value = SimpleNamespace(value=download)

    with pytest.raises(RuntimeError, match="download failed"):
        test_browser_memory.save_checkpoint(page, "vna", tmp_path, 0, deque(["last event"]))

    assert (tmp_path / "checkpoint_000.log").read_text() == "last event\n"


def test_failure_writes_a_summary(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        sys, "argv",
        ["test_browser_memory", "--mode", "demo", "--duration-seconds", "30",
         "--output-dir", str(tmp_path)],
    )
    monkeypatch.setattr(
        test_browser_memory, "run", MagicMock(side_effect=RuntimeError("memory exhausted"))
    )

    assert test_browser_memory.main() == 1
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["status"] == "failed"
    assert summary["error"] == "RuntimeError: memory exhausted"


def test_until_interrupted_creates_output_dir_and_writes_stopped_summary(
    tmp_path, monkeypatch
) -> None:
    signal_numbers = (signal.SIGINT, signal.SIGTERM)
    original_handlers = {number: signal.getsignal(number) for number in signal_numbers}
    monkeypatch.setattr(test_browser_memory, "ROOT", tmp_path)
    monkeypatch.setattr(
        sys, "argv",
        ["test_browser_memory", "--mode", "demo", "--until-interrupted"],
    )
    run = MagicMock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(
        test_browser_memory, "run", run
    )

    assert test_browser_memory.main() == 0

    output_dirs = list((tmp_path / "test_data_output").glob("browser_vna_debug_*"))
    assert len(output_dirs) == 1
    run.assert_called_once_with("demo", None, output_dirs[0], None)
    assert (
        {number: signal.getsignal(number) for number in signal_numbers}
        == original_handlers
    )
    summary = json.loads((output_dirs[0] / "summary.json").read_text())
    assert summary["status"] == "stopped"
    assert summary["error"] is None
    assert summary["duration_seconds"] is None
