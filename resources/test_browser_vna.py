"""Run real-VNA connection and resonance tracking checks in Chrome."""

from __future__ import annotations

import argparse
import re
import threading
from collections import deque
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PROFILE_DIR = ROOT / ".vna_browser_test_profile"
SERVER_PORT = 8001
SCAN_PATTERN = re.compile(r"^(\d+)_good_scan_")
TRACKING_SECONDS = 30
GOOD_SCAN_TIMEOUT_MS = 300_000
ACTION_TIMEOUT_MS = 120_000


def check_tracking(initial: str, changes: list[str]) -> None:
    initial_match = SCAN_PATTERN.match(initial)
    if initial_match is None:
        raise RuntimeError(f"Expected good_scan, got {initial!r}")
    scans = [initial_match.group(1)]
    for text in changes:
        match = SCAN_PATTERN.match(text)
        if match is None:
            raise RuntimeError(f"Left good_scan: {text!r}")
        scans.append(match.group(1))
    if len(set(scans)) < 2:
        raise RuntimeError("No new good_scan started during the tracking check")


def install_scan_observer(page: Page) -> None:
    page.evaluate(
        """() => {
            const element = document.getElementById("scan_info");
            window.vnaTestScans = [];
            new MutationObserver(() => {
                window.vnaTestScans.push(element.textContent);
            }).observe(element, {childList: true, characterData: true, subtree: true});
        }"""
    )


def connect_and_load(page: Page, calibration: Path) -> None:
    connect = page.locator("#prototype_vna")
    if connect.is_checked():
        raise RuntimeError("Expected the VNA to be disconnected")
    connect.click(timeout=ACTION_TIMEOUT_MS)
    result = page.wait_for_function(
        """() => {
            const connect = document.getElementById("prototype_vna");
            const info = document.getElementById("serial_device_info").textContent;
            const status = document.getElementById("serial_output").textContent;
            if (connect.checked && !connect.disabled && info.includes("Model:")) {
                return {connected: true};
            }
            if (!connect.checked && !connect.disabled &&
                (status.includes("failed") || status.startsWith("No serial port selected"))) {
                return {connected: false, status};
            }
            return false;
        }""",
        timeout=ACTION_TIMEOUT_MS,
    ).json_value()
    if not result["connected"]:
        raise RuntimeError(result["status"])
    page.locator("#calibration_file_input").set_input_files(str(calibration))
    page.wait_for_function(
        """() => {
            const status = document.getElementById("calibration_file_status").textContent;
            const calibration = document.getElementById("calibration_status").textContent;
            return status.includes("failed") || calibration.includes("SOL calibration active");
        }""",
        timeout=ACTION_TIMEOUT_MS,
    )
    status = page.locator("#calibration_file_status").text_content() or ""
    if "failed" in status:
        raise RuntimeError(status)
    page.locator("#search_resonance").check(timeout=ACTION_TIMEOUT_MS)


def check_good_scan(
    page: Page, console_errors: list[str], tracking_seconds: int = TRACKING_SECONDS
) -> None:
    marker = page.evaluate("() => window.vnaTestScans.length")
    handle = page.wait_for_function(
        """marker => {
            const scans = window.vnaTestScans;
            const latest = scans.at(-1);
            if (scans.length > marker && /^\\d+_good_scan_/.test(latest)) {
                return {offset: scans.length, initial: latest};
            }
            return false;
        }""",
        arg=marker,
        timeout=GOOD_SCAN_TIMEOUT_MS,
    )
    start = handle.json_value()
    error_marker = len(console_errors)
    initial = start["initial"]
    offset = start["offset"]
    remaining = tracking_seconds
    print(f"  {initial}: checking for {tracking_seconds} seconds", flush=True)
    while remaining > 0:
        interval = remaining if remaining < 2 * TRACKING_SECONDS else TRACKING_SECONDS
        page.wait_for_timeout(interval * 1000)
        result = page.evaluate(
            """offset => {
                window.vnaTestScans.splice(0, offset);
                return {
                    changes: window.vnaTestScans.splice(0),
                    connected: document.getElementById("prototype_vna").checked,
                    sweeping: document.getElementById("search_resonance").checked,
                    error: document.getElementById("sweep_error").textContent
                };
            }""",
            offset,
        )
        if not result["connected"] or not result["sweeping"]:
            raise RuntimeError("Connection or sweep stopped during the check")
        if result["error"]:
            raise RuntimeError(f"Sweep error: {result['error']}")
        if console_errors[error_marker:]:
            raise RuntimeError(f"Browser/serial error: {console_errors[error_marker]}")
        check_tracking(initial, result["changes"])
        initial = result["changes"][-1]
        offset = 0
        remaining -= interval
        if tracking_seconds > TRACKING_SECONDS and (
            remaining == 0 or (tracking_seconds - remaining) % 300 == 0
        ):
            print(f"  Tracking OK: {tracking_seconds - remaining}/{tracking_seconds} seconds", flush=True)


def stop_and_disconnect(page: Page) -> None:
    sweep = page.locator("#search_resonance")
    if sweep.is_checked() and sweep.is_enabled():
        sweep.uncheck(timeout=ACTION_TIMEOUT_MS)
    connect = page.locator("#prototype_vna")
    if connect.is_checked():
        connect.click(timeout=ACTION_TIMEOUT_MS)
        result = page.wait_for_function(
            """() => {
                const connect = document.getElementById("prototype_vna");
                const status = document.getElementById("serial_output").textContent;
                if (!connect.disabled && status.startsWith("VNA disconnection failed:")) {
                    return {ok: false, status};
                }
                if (!connect.checked && !connect.disabled && status === "VNA disconnected.") {
                    return {ok: true};
                }
                return false;
            }""",
            timeout=ACTION_TIMEOUT_MS,
        ).json_value()
        if not result["ok"]:
            raise RuntimeError(result["status"])
    elif connect.is_disabled():
        raise RuntimeError("Connection attempt is still in progress")


def save_failure_diagnostics(
    page: Page, directory: Path, cycle: int, console_log: deque[str]
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    report_path = directory / f"cycle_{cycle:02d}.json"
    log_path = directory / f"cycle_{cycle:02d}.log"
    if report_path.exists() or log_path.exists():
        raise FileExistsError(f"Diagnostics already exist for cycle {cycle}")
    log_path.write_text("\n".join(console_log) + "\n", encoding="utf-8")
    print(f"  Console log: {log_path}", flush=True)
    with page.expect_download(timeout=10_000) as download_info:
        page.locator("#download_vna_info").click()
    download = download_info.value
    failure = download.failure()
    if failure:
        raise RuntimeError(f"Diagnostic download failed: {failure}")
    download.save_as(report_path)
    print(f"  Diagnostic report: {report_path}", flush=True)


def run_cycles(
    page: Page,
    calibration: Path,
    cycles: int,
    errors: list[str],
    console_log: deque[str],
    report_dir: Path,
    tracking_seconds: int = TRACKING_SECONDS,
) -> int:
    failures: list[str] = []
    for cycle in range(1, cycles + 1):
        print(f"Cycle {cycle}/{cycles}: connecting", flush=True)
        if cycle == 1:
            print("  If Chrome asks, select and approve the VNA.", flush=True)
        cycle_failed = False
        connection_ready = False
        try:
            connect_and_load(page, calibration)
            connection_ready = True
            check_good_scan(page, errors, tracking_seconds)
        except (PlaywrightError, RuntimeError) as error:
            cycle_failed = True
            failures.append(f"Cycle {cycle}: {error}")
            print(f"Cycle {cycle}/{cycles}: FAIL: {error}", flush=True)
            try:
                save_failure_diagnostics(page, report_dir, cycle, console_log)
            except (OSError, PlaywrightError, RuntimeError) as report_error:
                failures.append(f"Cycle {cycle} diagnostics: {report_error}")
                print(f"  Diagnostics failed: {report_error}", flush=True)
        try:
            stop_and_disconnect(page)
        except (PlaywrightError, RuntimeError) as error:
            failures.append(f"Cycle {cycle} cleanup: {error}")
            print(f"Disconnect failed: {error}", flush=True)
            break
        if not connection_ready:
            print("Stopping: connection or calibration unavailable.", flush=True)
            break
        if not cycle_failed:
            print(f"Cycle {cycle}/{cycles}: PASS", flush=True)
    print("Finished." if not failures else "Finished with failures.")
    return 1 if failures else 0


def run(calibration: Path, cycles: int, tracking_seconds: int = TRACKING_SECONDS) -> int:
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT))
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    report_dir = ROOT / "test_data_output" / ("browser_vna_" + run_id)
    with ThreadingHTTPServer(("127.0.0.1", SERVER_PORT), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir=str(PROFILE_DIR), channel="chrome", headless=False
                )
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    errors: list[str] = []
                    console_log: deque[str] = deque(maxlen=200)

                    def collect_error(message) -> None:
                        text = message.text
                        console_log.append(text)
                        if message.type == "error" or "read error:" in text.lower():
                            errors.append(text)

                    page.on("console", collect_error)
                    page.goto(f"http://127.0.0.1:{SERVER_PORT}/?browser_vna_test={run_id}")
                    page.locator("#prototype_vna").wait_for(timeout=ACTION_TIMEOUT_MS)
                    install_scan_observer(page)
                    return run_cycles(
                        page, calibration, cycles, errors, console_log, report_dir,
                        tracking_seconds,
                    )
                finally:
                    context.close()
        finally:
            server.shutdown()
            thread.join()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("calibration", type=Path, help="SOL calibration JSON file")
    parser.add_argument("--cycles", type=int, default=3, help="number of cycles (default: 3)")
    parser.add_argument(
        "--tracking-seconds", type=int, default=TRACKING_SECONDS,
        help="tracking duration per cycle in seconds (minimum: 30, default: 30)",
    )
    args = parser.parse_args()
    if args.cycles < 1:
        parser.error("--cycles must be at least 1")
    if args.tracking_seconds < TRACKING_SECONDS:
        parser.error("--tracking-seconds must be at least 30")
    calibration = args.calibration.expanduser().resolve()
    if not calibration.is_file():
        parser.error(f"Calibration file not found: {calibration}")
    try:
        return run(calibration, args.cycles, args.tracking_seconds)
    except (OSError, PlaywrightError, RuntimeError) as error:
        print(f"Test failed: {error}", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
