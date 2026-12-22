"""Continuously test the three authorized VNAs in the browser, one at a time."""

from __future__ import annotations

import json
import logging
import signal
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FrameType
from typing import Any
from urllib.parse import urlencode

from playwright.sync_api import (
    Error as PlaywrightError,
    Page,
    sync_playwright,
)
from resources.calibration_store import decode_calibration_file
from resources.test_browser_vna import (
    ACTION_TIMEOUT_MS,
    GOOD_SCAN_TIMEOUT_MS,
    PROFILE_DIR,
    ROOT,
    SERVER_PORT,
    check_tracking,
    install_scan_observer,
    stop_and_disconnect,
)

TRACKING_SECONDS = 60
SAMPLE_SECONDS = 30
RETRY_SECONDS = 10
CALIBRATION_FILES = (
    ("NanoVNA H4", "20261220_205508_H4_kurzes_sma_kabel_zum_coax_switch.json"),
    ("NanoVNA V2 Plus4", "20261222_082156_nanovna_v2_plus4.json"),
    ("NanoVNA SAA2 bert", "20261222_083414_saa2_bert.json"),
)
CONTROLLER_PATH = "/__vna_round_robin"
SELECT_AUTHORIZED_PORT = """(() => {
    const index = new URL(location.href).searchParams.get("vna_port_index");
    if (index === null) return;
    const serial = navigator.serial;
    window.vnaTestGetPorts = serial.getPorts = async () => [];
    window.vnaTestRequestPort = serial.requestPort = async () => {
        const ports = window.opener?.vnaTestPorts;
        const port = ports?.[Number(index)];
        if (!port || !port.connected) {
            throw new Error("The selected authorized VNA is no longer connected");
        }
        return port;
    };
    window.vnaTestPortIndex = Number(index);
})()"""


@dataclass(frozen=True)
class Calibration:
    label: str
    path: Path
    model_key: str
    protocol: str
    calibration_id: str


class TestHTTPRequestHandler(SimpleHTTPRequestHandler):
    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        if str(code).startswith(("4", "5")):
            super().log_request(code, size)


def load_calibrations() -> dict[str, Calibration]:
    result: dict[str, Calibration] = {}
    for label, name in CALIBRATION_FILES:
        path = ROOT / "test_data_raw" / name
        data = path.read_text(encoding="utf-8")
        decode_calibration_file(data)
        identity = json.loads(data)["vna_identity"]
        model_key = identity["model_key"]
        protocol = identity["protocol"]
        calibration_id = identity["calibration_id"]
        if not all(isinstance(value, str) and value for value in (
            model_key, protocol, calibration_id
        )):
            raise ValueError(f"{name}: calibration identity is incomplete")
        if model_key in result:
            raise ValueError(f"{name}: duplicate calibration model {model_key}")
        result[model_key] = Calibration(label, path, model_key, protocol, calibration_id)
    return result


def match_calibration(
    report: dict[str, Any], calibrations: dict[str, Calibration]
) -> Calibration:
    identity = report.get("device_identity")
    connection = report.get("connection")
    if not isinstance(identity, dict) or not isinstance(connection, dict):
        raise ValueError("VNA diagnostic report has no device identity")
    model_key = identity.get("model_key")
    if not isinstance(model_key, str) or model_key not in calibrations:
        raise ValueError(f"No calibration for detected VNA model {model_key!r}")
    calibration = calibrations[model_key]
    if identity.get("protocol") != calibration.protocol:
        raise ValueError(f"{calibration.label}: calibration protocol does not match")
    serial = identity.get("serial_number")
    if serial:
        device_id = serial
    else:
        vendor, product = connection.get("usb_vendor_id"), connection.get("usb_product_id")
        if not isinstance(vendor, int) or not isinstance(product, int):
            raise ValueError(f"{calibration.label}: cannot identify the device")
        device_id = (
            f"fallback:usb:{vendor:04x}:{product:04x}:"
            f"protocol:{calibration.protocol}:model:{calibration.model_key}"
        )
    if device_id != calibration.calibration_id:
        raise ValueError(f"{calibration.label}: calibration belongs to a different device")
    return calibration


def read_device_report(page: Page) -> dict[str, Any]:
    with page.expect_download(timeout=ACTION_TIMEOUT_MS) as download_info:
        page.locator("#download_vna_info").click(timeout=ACTION_TIMEOUT_MS)
    download = download_info.value
    if failure := download.failure():
        raise RuntimeError(f"VNA diagnostic download failed: {failure}")
    path = download.path()
    if path is None:
        raise RuntimeError("VNA diagnostic download has no local path")
    report = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(report, dict):
        raise ValueError("Invalid VNA diagnostic report")
    return report


def connect_and_identify(page: Page, calibrations: dict[str, Calibration]) -> Calibration:
    connect = page.locator("#prototype_vna")
    connect.wait_for(timeout=ACTION_TIMEOUT_MS)
    page.wait_for_function(
        "() => !document.getElementById('prototype_vna').disabled",
        timeout=ACTION_TIMEOUT_MS,
    )
    install_scan_observer(page)
    connect.click(timeout=ACTION_TIMEOUT_MS)
    state = page.wait_for_function(
        """() => {
            const connect = document.getElementById("prototype_vna");
            const info = document.getElementById("serial_device_info").textContent;
            const status = document.getElementById("serial_output").textContent;
            const error = document.getElementById("sweep_error").textContent;
            if (error || (!connect.checked && !connect.disabled &&
                /failed|not supported|No serial port selected/i.test(status))) {
                return {ok: false, status, error};
            }
            if (connect.checked && !connect.disabled && info.includes("Model:")) {
                return {ok: true};
            }
            return false;
        }""",
        timeout=ACTION_TIMEOUT_MS,
    ).json_value()
    if not state["ok"]:
        raise RuntimeError(f"{state['status']} {state['error']}")
    return match_calibration(read_device_report(page), calibrations)


def load_calibration(page: Page, calibration: Calibration) -> None:
    page.locator("#calibration_file_input").set_input_files(str(calibration.path))
    state = page.wait_for_function(
        """() => {
            const input = document.getElementById("calibration_file_input");
            const status = document.getElementById("calibration_file_status").textContent;
            const calibration = document.getElementById("calibration_status").textContent;
            if (status.includes("failed")) return {ok: false, status};
            if (!input.files.length && calibration.includes("SOL calibration active")) {
                return {ok: true};
            }
            return false;
        }""",
        timeout=ACTION_TIMEOUT_MS,
    ).json_value()
    if not state["ok"]:
        raise RuntimeError(state["status"])
    sweep = page.locator("#search_resonance")
    page.wait_for_function(
        "() => !document.getElementById('search_resonance').disabled",
        timeout=ACTION_TIMEOUT_MS,
    )
    if not sweep.is_checked():
        sweep.click(timeout=ACTION_TIMEOUT_MS)


def track_good_scan(
    page: Page, label: str, logger: logging.Logger, browser_errors: list[str]
) -> None:
    initial = page.wait_for_function(
        """() => {
            const scan = document.getElementById("scan_info").textContent;
            const error = document.getElementById("sweep_error").textContent;
            if (error) throw new Error(`Sweep error: ${error}`);
            if (/^\\d+_good_scan_/.test(scan)) {
                window.vnaTestScans.length = 0;
                return scan;
            }
            return false;
        }""",
        timeout=GOOD_SCAN_TIMEOUT_MS,
    ).json_value()
    logger.info("%s: good_scan erreicht; prüfe 60 Sekunden", label)
    deadline = time.monotonic() + TRACKING_SECONDS
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        page.wait_for_timeout(min(SAMPLE_SECONDS, remaining) * 1000)
        state = page.evaluate(
            """() => ({
                changes: window.vnaTestScans.splice(0),
                connected: document.getElementById("prototype_vna").checked,
                sweeping: document.getElementById("search_resonance").checked,
                error: document.getElementById("sweep_error").textContent
            })"""
        )
        if not state["connected"] or not state["sweeping"]:
            raise RuntimeError("Connection or sweep stopped during good_scan")
        if state["error"]:
            raise RuntimeError(f"Sweep error: {state['error']}")
        if browser_errors:
            raise RuntimeError(f"Browser/serial error: {browser_errors[0]}")
        check_tracking(initial, state["changes"])
        initial = state["changes"][-1]
        elapsed = min(TRACKING_SECONDS, TRACKING_SECONDS - max(0, deadline - time.monotonic()))
        if elapsed < TRACKING_SECONDS:
            logger.info("%s: good_scan %.0f/%d s", label, elapsed, TRACKING_SECONDS)
    logger.info("%s: 1 min OK (%s)", label, initial)


def snapshot_ports(controller: Page) -> list[dict[str, int]]:
    return controller.evaluate(
        """async () => {
            const ports = await navigator.serial.getPorts();
            window.vnaTestPorts = ports.filter(port => {
                const info = port.getInfo();
                return port.connected && (
                    (info.usbVendorId === 0x0483 && info.usbProductId === 0x5740) ||
                    (info.usbVendorId === 0x04b4 && info.usbProductId === 0x0008)
                );
            });
            return window.vnaTestPorts.map(port => port.getInfo());
        }"""
    )


def test_port(
    controller: Page,
    index: int,
    calibrations: dict[str, Calibration],
    seen: set[str],
    logger: logging.Logger,
) -> bool:
    url = f"http://127.0.0.1:{SERVER_PORT}/?{urlencode({'vna_port_index': index})}"
    page: Page | None = None
    label = f"Port {index + 1}"
    passed = False
    browser_errors: list[str] = []

    def record_error(message: str) -> None:
        browser_errors.append(message)
        logger.error("%s: Browserfehler: %s", label, message)

    try:
        logger.info("%s: verbinde", label)
        with controller.expect_popup(timeout=ACTION_TIMEOUT_MS) as popup:
            controller.evaluate("() => window.open('about:blank', '_blank')")
        page = popup.value
        page.on("pageerror", lambda error: record_error(str(error)))
        page.on(
            "console",
            lambda message: record_error(message.text)
            if message.type == "error" or "read error:" in message.text.lower()
            else None,
        )
        page.goto(url, wait_until="domcontentloaded", timeout=ACTION_TIMEOUT_MS)
        instrumented = page.evaluate(
            """index => window.vnaTestPortIndex === index &&
                navigator.serial.getPorts === window.vnaTestGetPorts &&
                navigator.serial.requestPort === window.vnaTestRequestPort &&
                !!window.opener?.vnaTestPorts?.[index]?.connected""",
            index,
        )
        if not instrumented:
            raise RuntimeError("Authorized port selection was not initialized")
        calibration = connect_and_identify(page, calibrations)
        label = calibration.label
        if calibration.calibration_id in seen:
            raise ValueError(f"{label}: Gerät wurde in dieser Runde bereits getestet")
        seen.add(calibration.calibration_id)
        logger.info("%s: verbunden; lade Kalibrierung %s", label, calibration.path.name)
        load_calibration(page, calibration)
        logger.info("%s: warte auf good_scan (höchstens 5 Minuten)", label)
        track_good_scan(page, label, logger, browser_errors)
        passed = True
    except (OSError, PlaywrightError, RuntimeError, ValueError, KeyError) as error:
        logger.error("%s: FEHLER: %s: %s", label, type(error).__name__, error)
    finally:
        if page is not None and not page.is_closed():
            try:
                if page.locator("#prototype_vna").count():
                    stop_and_disconnect(page)
            except (PlaywrightError, RuntimeError) as error:
                logger.error("%s: Trennen fehlgeschlagen: %s", label, error)
            finally:
                page.close()
                logger.info("%s: Browserseite geschlossen", label)
    return passed


def run_browser(calibrations: dict[str, Calibration], logger: logging.Logger) -> None:
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR), channel="chrome", headless=False
        )
        try:
            context.add_init_script(SELECT_AUTHORIZED_PORT)
            context.route("**/favicon.ico", lambda route: route.fulfill(status=204, body=""))
            controller = context.new_page()
            controller.route(
                f"**{CONTROLLER_PATH}",
                lambda route: route.fulfill(
                    status=200, content_type="text/html", body="<title>VNA Dauertest</title>"
                ),
            )
            controller.goto(f"http://127.0.0.1:{SERVER_PORT}{CONTROLLER_PATH}")
            round_number = 0
            while True:
                round_number += 1
                ports = snapshot_ports(controller)
                logger.info("Runde %d: %d freigegebene VNA-Ports", round_number, len(ports))
                seen: set[str] = set()
                all_passed = bool(ports)
                for index in range(len(ports)):
                    if not test_port(controller, index, calibrations, seen, logger):
                        all_passed = False
                for calibration in calibrations.values():
                    if calibration.calibration_id not in seen:
                        logger.warning("%s: in dieser Runde nicht erkannt", calibration.label)
                if not all_passed:
                    logger.info("Neuer Versuch in %d Sekunden", RETRY_SECONDS)
                    time.sleep(RETRY_SECONDS)
        finally:
            context.close()


def stop_on_signal(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def main() -> int:
    output = ROOT / "test_data_output"
    output.mkdir(parents=True, exist_ok=True)
    log_path = output / f"vna_round_robin_{datetime.now():%Y%m%d_%H%M%S_%f}.log"
    logger = logging.getLogger("vna_round_robin")
    logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    for handler in (logging.StreamHandler(sys.stdout), logging.FileHandler(log_path, encoding="utf-8")):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    previous_handlers = {
        number: signal.signal(number, stop_on_signal)
        for number in (signal.SIGINT, signal.SIGTERM)
    }
    logger.info("Dauertest gestartet; Logdatei: %s", log_path)
    handler = partial(TestHTTPRequestHandler, directory=str(ROOT))
    try:
        while True:
            try:
                calibrations = load_calibrations()
                with ThreadingHTTPServer(("127.0.0.1", SERVER_PORT), handler) as server:
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    try:
                        run_browser(calibrations, logger)
                    finally:
                        server.shutdown()
                        thread.join()
            except (OSError, PlaywrightError, RuntimeError, ValueError, KeyError) as error:
                logger.error("Testlauf fehlgeschlagen: %s: %s", type(error).__name__, error)
                logger.info("Neuer Versuch in %d Sekunden", RETRY_SECONDS)
                time.sleep(RETRY_SECONDS)
    except KeyboardInterrupt:
        logger.info("Dauertest durch Benutzer beendet")
    finally:
        for number, previous in previous_handlers.items():
            signal.signal(number, previous)
        for handler in logger.handlers[:]:
            handler.close()
            logger.removeHandler(handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
