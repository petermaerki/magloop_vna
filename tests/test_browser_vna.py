import sys
from collections import deque
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from resources import test_browser_vna
from resources.test_browser_vna import check_tracking


def test_tracking_accepts_new_good_scans() -> None:
    check_tracking(
        "001_good_scan_8pts_1_seg",
        ["001_good_scan_8pts_1_seg  tau_now = 1 ns", "002_good_scan_8pts_1_seg"],
    )


@pytest.mark.parametrize(
    ("initial", "changes", "message"),
    [
        ("001_zoom_scan_8pts", [], "Expected good_scan"),
        ("001_good_scan_8pts", ["002_zoom_scan_8pts", "003_good_scan_8pts"], "Left good_scan"),
        ("001_good_scan_8pts", ["001_good_scan_8pts  tau_now = 1 ns"], "No new good_scan"),
    ],
)
def test_tracking_rejects_lost_or_stalled_scans(initial, changes, message) -> None:
    with pytest.raises(RuntimeError, match=message):
        check_tracking(initial, changes)


@pytest.mark.parametrize(
    ("arguments", "cycles", "tracking_seconds"),
    [([], 3, 30), (["--cycles", "12", "--tracking-seconds", "1800"], 12, 1800)],
)
def test_main_uses_requested_cycle_count(
    tmp_path, monkeypatch, arguments, cycles, tracking_seconds
) -> None:
    calibration = tmp_path / "sol.json"
    calibration.touch()
    monkeypatch.setattr(sys, "argv", ["test_browser_vna", str(calibration), *arguments])
    calls = []
    monkeypatch.setattr(
        test_browser_vna, "run",
        lambda path, count, seconds: calls.append((path, count, seconds)) or 0,
    )
    assert test_browser_vna.main() == 0
    assert calls == [(calibration, cycles, tracking_seconds)]


def test_main_rejects_zero_cycles(monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["test_browser_vna", "sol.json", "--cycles", "0"])
    with pytest.raises(SystemExit) as error:
        test_browser_vna.main()
    assert error.value.code == 2


def test_main_rejects_tracking_duration_under_30_seconds(monkeypatch) -> None:
    monkeypatch.setattr(
        sys, "argv", ["test_browser_vna", "sol.json", "--tracking-seconds", "29"]
    )
    with pytest.raises(SystemExit) as error:
        test_browser_vna.main()
    assert error.value.code == 2


def test_long_tracking_checks_progress_in_intervals() -> None:
    page = MagicMock()
    page.wait_for_function.return_value.json_value.return_value = {
        "offset": 1, "initial": "001_good_scan_8pts"
    }
    page.evaluate.side_effect = [
        0,
        {"changes": ["002_good_scan_8pts"], "connected": True, "sweeping": True, "error": ""},
        {"changes": ["003_good_scan_8pts"], "connected": True, "sweeping": True, "error": ""},
    ]

    test_browser_vna.check_good_scan(page, [], 75)

    assert [call.args[0] for call in page.wait_for_timeout.call_args_list] == [30000, 45000]


def test_long_tracking_stops_when_a_scan_interval_stalls() -> None:
    page = MagicMock()
    page.wait_for_function.return_value.json_value.return_value = {
        "offset": 1, "initial": "001_good_scan_8pts"
    }
    page.evaluate.side_effect = [
        0,
        {"changes": ["002_good_scan_8pts"], "connected": True, "sweeping": True, "error": ""},
        {"changes": ["002_good_scan_8pts"], "connected": True, "sweeping": True, "error": ""},
    ]

    with pytest.raises(RuntimeError, match="No new good_scan"):
        test_browser_vna.check_good_scan(page, [], 75)


def test_failure_diagnostics_save_download_and_console(tmp_path) -> None:
    page = MagicMock()
    download = MagicMock()
    download.failure.return_value = None
    download.save_as.side_effect = lambda path: path.write_text('{"errors": []}')
    page.expect_download.return_value.__enter__.return_value = SimpleNamespace(value=download)
    test_browser_vna.save_failure_diagnostics(page, tmp_path, 5, deque(["tx 0D", "timeout"]))
    assert (tmp_path / "cycle_05.json").read_text() == '{"errors": []}'
    assert (tmp_path / "cycle_05.log").read_text() == "tx 0D\ntimeout\n"


def test_connection_failure_stops_before_another_port_prompt(tmp_path, monkeypatch) -> None:
    connect = MagicMock(side_effect=RuntimeError("identification failed"))
    save = MagicMock()
    disconnect = MagicMock()
    monkeypatch.setattr(test_browser_vna, "connect_and_load", connect)
    monkeypatch.setattr(test_browser_vna, "save_failure_diagnostics", save)
    monkeypatch.setattr(test_browser_vna, "stop_and_disconnect", disconnect)
    result = test_browser_vna.run_cycles(
        MagicMock(), tmp_path / "sol.json", 20, [], deque(), tmp_path
    )
    assert result == 1
    connect.assert_called_once()
    save.assert_called_once()
    disconnect.assert_called_once()


def test_connect_and_load_clicks_the_asynchronous_connection_control(tmp_path) -> None:
    page = MagicMock()
    connect = page.locator.return_value
    connect.is_checked.return_value = False
    connect.text_content.return_value = ""
    page.wait_for_function.return_value.json_value.return_value = {"connected": True}

    test_browser_vna.connect_and_load(page, tmp_path / "sol.json")

    connect.click.assert_called_once_with(timeout=test_browser_vna.ACTION_TIMEOUT_MS)


def test_disconnect_clicks_and_waits_for_asynchronous_connection_control() -> None:
    page = MagicMock()
    sweep, connect = MagicMock(), MagicMock()
    sweep.is_checked.return_value = False
    connect.is_checked.return_value = True
    page.locator.side_effect = lambda name: {
        "#search_resonance": sweep, "#prototype_vna": connect,
    }[name]
    page.wait_for_function.return_value.json_value.return_value = {"ok": True}

    test_browser_vna.stop_and_disconnect(page)

    connect.click.assert_called_once_with(timeout=test_browser_vna.ACTION_TIMEOUT_MS)
    connect.uncheck.assert_not_called()
    page.wait_for_function.assert_called_once()


def test_disconnect_surfaces_asynchronous_failure() -> None:
    page = MagicMock()
    sweep, connect = MagicMock(), MagicMock()
    sweep.is_checked.return_value = False
    connect.is_checked.return_value = True
    page.locator.side_effect = lambda name: {
        "#search_resonance": sweep, "#prototype_vna": connect,
    }[name]
    page.wait_for_function.return_value.json_value.return_value = {
        "ok": False, "status": "VNA disconnection failed: Error",
    }

    with pytest.raises(RuntimeError, match="VNA disconnection failed"):
        test_browser_vna.stop_and_disconnect(page)


def test_run_uses_persistent_profile_and_fixed_origin(tmp_path, monkeypatch) -> None:
    server = MagicMock()
    server_context = MagicMock()
    server_context.__enter__.return_value = server
    server_factory = MagicMock(return_value=server_context)
    thread = MagicMock()
    browser_context = MagicMock()
    page = MagicMock()
    browser_context.pages = [page]
    playwright = MagicMock()
    playwright.chromium.launch_persistent_context.return_value = browser_context
    playwright_context = MagicMock()
    playwright_context.__enter__.return_value = playwright
    monkeypatch.setattr(test_browser_vna, "ThreadingHTTPServer", server_factory)
    monkeypatch.setattr(test_browser_vna.threading, "Thread", MagicMock(return_value=thread))
    monkeypatch.setattr(test_browser_vna, "sync_playwright", MagicMock(return_value=playwright_context))
    monkeypatch.setattr(test_browser_vna, "install_scan_observer", MagicMock())
    monkeypatch.setattr(test_browser_vna, "run_cycles", MagicMock(return_value=0))
    monkeypatch.setattr(test_browser_vna, "PROFILE_DIR", tmp_path / "profile")

    assert test_browser_vna.run(tmp_path / "sol.json", 3) == 0

    assert server_factory.call_args.args[0] == ("127.0.0.1", 8001)
    playwright.chromium.launch_persistent_context.assert_called_once_with(
        user_data_dir=str(tmp_path / "profile"), channel="chrome", headless=False
    )
    page.goto.assert_called_once()
    assert page.goto.call_args.args[0].startswith("http://127.0.0.1:8001/?browser_vna_test=")
    browser_context.close.assert_called_once()
