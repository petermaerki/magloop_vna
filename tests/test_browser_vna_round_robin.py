import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from resources import test_browser_vna_round_robin as round_robin
from resources.test_browser_vna_round_robin import Calibration


@pytest.fixture
def calibrations():
    return {
        "h4": Calibration(
            "H4", Path("h4.json"), "h4", "text-shell",
            "fallback:usb:0483:5740:protocol:text-shell:model:h4",
        ),
        "v2": Calibration("V2", Path("v2.json"), "v2", "binary-v2", "serial-one"),
    }


def report(model, protocol, serial, vendor=0x04B4, product=0x0008):
    return {
        "device_identity": {"model_key": model, "protocol": protocol, "serial_number": serial},
        "connection": {"usb_vendor_id": vendor, "usb_product_id": product},
    }


def test_identifies_devices_using_serial_or_h4_fallback(calibrations):
    assert round_robin.match_calibration(
        report("v2", "binary-v2", "serial-one"), calibrations
    ) == calibrations["v2"]
    assert round_robin.match_calibration(
        report("h4", "text-shell", None, 0x0483, 0x5740), calibrations
    ) == calibrations["h4"]


@pytest.mark.parametrize(
    "device",
    [
        report("v2", "binary-v2", "serial-other"),
        report("v2", "binary-v2", None),
        report("v2", "text-shell", "serial-one"),
        report("h4", "text-shell", None, 0x04B4, 0x0008),
        report("unknown", "binary-v2", "serial-one"),
    ],
)
def test_rejects_mismatched_or_unidentified_devices(calibrations, device):
    with pytest.raises(ValueError):
        round_robin.match_calibration(device, calibrations)


def tracking_page(monkeypatch, changes):
    page = MagicMock()
    page.wait_for_function.return_value.json_value.return_value = "001_good_scan_8pts"
    page.evaluate.side_effect = [
        {"changes": [change], "connected": True, "sweeping": True, "error": ""}
        for change in changes
    ]
    clock = [0.0]
    monkeypatch.setattr(round_robin.time, "monotonic", lambda: clock[0])
    page.wait_for_timeout.side_effect = lambda milliseconds: clock.__setitem__(
        0, clock[0] + milliseconds / 1000
    )
    return page, clock


def test_good_scan_is_checked_for_full_minute(monkeypatch):
    page, clock = tracking_page(monkeypatch, ["002_good_scan_8pts", "003_good_scan_8pts"])
    round_robin.track_good_scan(page, "V2", logging.getLogger(__name__), [])
    assert clock[0] == 60
    assert [call.args[0] for call in page.wait_for_timeout.call_args_list] == [30000, 30000]


def test_good_scan_loss_is_not_reported_as_success(monkeypatch):
    page, _ = tracking_page(monkeypatch, ["002_zoom_scan_8pts"])
    with pytest.raises(RuntimeError, match="Left good_scan"):
        round_robin.track_good_scan(page, "V2", logging.getLogger(__name__), [])


def test_browser_errors_are_not_reported_as_success(monkeypatch):
    page, _ = tracking_page(monkeypatch, ["002_good_scan_8pts"])
    with pytest.raises(RuntimeError, match="Browser/serial error"):
        round_robin.track_good_scan(page, "V2", logging.getLogger(__name__), ["read error"])


def test_failed_device_does_not_prevent_testing_next(monkeypatch, calibrations):
    context = MagicMock()
    playwright = MagicMock()
    playwright.chromium.launch_persistent_context.return_value = context
    playwright_manager = MagicMock()
    playwright_manager.__enter__.return_value = playwright
    monkeypatch.setattr(round_robin, "sync_playwright", lambda: playwright_manager)
    monkeypatch.setattr(
        round_robin, "snapshot_ports", MagicMock(side_effect=[[{}, {}], KeyboardInterrupt()])
    )
    test_port = MagicMock(side_effect=[False, True])
    monkeypatch.setattr(round_robin, "test_port", test_port)
    sleep = MagicMock()
    monkeypatch.setattr(round_robin.time, "sleep", sleep)

    with pytest.raises(KeyboardInterrupt):
        round_robin.run_browser(calibrations, logging.getLogger(__name__))

    assert [call.args[1] for call in test_port.call_args_list] == [0, 1]
    sleep.assert_called_once_with(round_robin.RETRY_SECONDS)
    context.close.assert_called_once()


def test_port_selection_must_be_installed_before_connecting(monkeypatch, calibrations):
    controller = MagicMock()
    page = MagicMock()
    page.is_closed.return_value = False
    page.evaluate.return_value = False
    controller.expect_popup.return_value.__enter__.return_value = SimpleNamespace(value=page)
    connect = MagicMock()
    monkeypatch.setattr(round_robin, "connect_and_identify", connect)
    monkeypatch.setattr(round_robin, "stop_and_disconnect", MagicMock())

    assert not round_robin.test_port(
        controller, 1, calibrations, set(), logging.getLogger(__name__)
    )

    controller.evaluate.assert_called_once_with("() => window.open('about:blank', '_blank')")
    page.goto.assert_called_once_with(
        "http://127.0.0.1:8001/?vna_port_index=1",
        wait_until="domcontentloaded",
        timeout=round_robin.ACTION_TIMEOUT_MS,
    )
    connect.assert_not_called()
    page.close.assert_called_once()
