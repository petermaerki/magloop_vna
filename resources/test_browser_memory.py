"""Compare browser memory during VNA and demo resonance tracking."""

from __future__ import annotations

import argparse
import json
import signal
import tempfile
import threading
import time
from collections import deque
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FrameType
from typing import Any, TextIO

from playwright.sync_api import (
    CDPSession,
    Error as PlaywrightError,
    Page,
    sync_playwright,
)
from resources.test_browser_vna import (
    ACTION_TIMEOUT_MS,
    GOOD_SCAN_TIMEOUT_MS,
    PROFILE_DIR,
    ROOT,
    check_tracking,
    connect_and_load,
    install_scan_observer,
    stop_and_disconnect,
)

SAMPLE_SECONDS = 30
CHECKPOINT_SECONDS = 300


class BrowserErrorLog:
    def __init__(self, file: TextIO) -> None:
        self.file = file
        self.first_page_error_saved = False
        self.fatal_messages = 0

    def _write(self, kind: str, text: str) -> None:
        timestamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
        self.file.write(f"{timestamp} {kind}: {text}\n")
        self.file.flush()

    def console(self, text: str) -> None:
        fatal = text.lower()
        if self.fatal_messages == 0 and not any(
            marker in fatal
            for marker in (
                "fatal error", "fatal_error", "memory access out of bounds", "nogilerror",
            )
        ):
            return
        if self.fatal_messages < 50:
            self._write("console", text)
            self.fatal_messages += 1

    def page_error(self, text: str) -> None:
        if not self.first_page_error_saved:
            self._write("pageerror", text)
            self.first_page_error_saved = True
        self.console(text)


def _stop_on_signal(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def _prepare_output_dir(requested: Path | None) -> Path:
    if requested is not None:
        return requested
    root = ROOT / "test_data_output"
    root.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    output_dir = root / f"browser_vna_debug_{run_id}"
    output_dir.mkdir()
    return output_dir


WASM_MEMORY_OBSERVER = """(() => {
    const memories = [];
    const original = WebAssembly.Memory;
    WebAssembly.Memory = new Proxy(original, {
        construct(target, args, newTarget) {
            const memory = Reflect.construct(target, args, newTarget);
            memories.push(new WeakRef(memory));
            return memory;
        }
    });
    window.vnaTestWasmMemorySizes = () => memories.flatMap(ref => {
        const memory = ref.deref();
        return memory ? [memory.buffer.byteLength] : [];
    });
})()"""

def memory_sample(page: Page, cdp: CDPSession, mode: str, elapsed: float) -> dict[str, Any]:
    state = page.evaluate(
        """() => ({
            wasm_memory_bytes: window.vnaTestWasmMemorySizes(),
            scan: document.getElementById("scan_info").textContent,
            sweep_error: document.getElementById("sweep_error").textContent,
            serial_status: document.getElementById("serial_output").textContent,
            jspi_available: typeof WebAssembly.Suspending === "function",
            connected: document.getElementById("prototype_vna").checked,
            demo: document.getElementById("prototype_demo").checked,
            sweeping: document.getElementById("search_resonance").checked
        })"""
    )
    if not state["wasm_memory_bytes"]:
        raise RuntimeError("No WebAssembly memory was observed")
    return {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mode": mode,
        "elapsed_seconds": round(elapsed, 2),
        "runtime_heap": cdp.send("Runtime.getHeapUsage"),
        "dom": cdp.send("Memory.getDOMCounters"),
        **state,
    }


def validate_sample(sample: dict[str, Any], mode: str) -> None:
    if not sample["sweeping"] or (
        mode == "vna" and not sample["connected"]
    ) or (mode == "demo" and not sample["demo"]):
        raise RuntimeError("Connection or sweep stopped")
    if sample["sweep_error"]:
        raise RuntimeError(f"Sweep error: {sample['sweep_error']}")
    if mode == "vna" and sample["serial_status"].startswith("VNA sweep failed:"):
        raise RuntimeError(sample["serial_status"])


def save_checkpoint(
    page: Page, mode: str, directory: Path, number: int, console_log: deque[str]
) -> None:
    console_path = directory / f"checkpoint_{number:03d}.log"
    with console_path.open("x", encoding="utf-8") as file:
        file.write("\n".join(console_log) + "\n")
    if mode == "demo":
        return
    with page.expect_download(timeout=10_000) as download_info:
        page.locator("#download_vna_info").click()
    download = download_info.value
    failure = download.failure()
    if failure:
        raise RuntimeError(f"Diagnostic download failed: {failure}")
    path = directory / f"checkpoint_{number:03d}.json"
    if path.exists():
        raise FileExistsError(f"Diagnostic already exists: {path}")
    download.save_as(path)


def run(
    mode: str,
    duration: int | None,
    directory: Path,
    calibration: Path | None,
) -> None:
    port = 8002 if mode == "demo" else 8001
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT))
    with (
        tempfile.TemporaryDirectory(prefix="vna-memory-demo-") as demo_profile,
        ThreadingHTTPServer(("127.0.0.1", port), handler) as server,
        (directory / "browser_errors.log").open("x", encoding="utf-8") as error_file,
    ):
        browser_errors = BrowserErrorLog(error_file)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright:
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir=demo_profile if mode == "demo" else str(PROFILE_DIR),
                    channel="chrome",
                    headless=False,
                )
                console_log: deque[str] = deque(maxlen=200)
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    page.add_init_script(WASM_MEMORY_OBSERVER)
                    def record_console(message) -> None:
                        console_log.append(message.text)
                        browser_errors.console(message.text)

                    page.on("console", record_console)
                    page.on(
                        "pageerror",
                        lambda error: browser_errors.page_error(error.stack or str(error)),
                    )
                    cdp = context.new_cdp_session(page)
                    page.goto(f"http://127.0.0.1:{port}/?memory_test={time.time_ns()}")
                    page.locator("#prototype_vna").wait_for(timeout=ACTION_TIMEOUT_MS)
                    install_scan_observer(page)
                    if mode == "demo":
                        page.locator("#prototype_demo").click(timeout=ACTION_TIMEOUT_MS)
                        page.wait_for_function(
                            """() => document.getElementById("serial_output").textContent
                                .startsWith("Demo mode:")""",
                            timeout=ACTION_TIMEOUT_MS,
                        )
                    else:
                        if calibration is None:
                            raise ValueError("A calibration file is required for the VNA test")
                        connect_and_load(page, calibration)
                    page.wait_for_function(
                        """() => /^\\d+_good_scan_/.test(
                            document.getElementById("scan_info").textContent
                        )""",
                        timeout=GOOD_SCAN_TIMEOUT_MS,
                    )
                    initial = page.evaluate(
                        """() => {
                            window.vnaTestScans.length = 0;
                            return document.getElementById("scan_info").textContent;
                        }"""
                    )
                    start = time.monotonic()
                    checkpoint_number = 0
                    next_checkpoint = 0.0
                    changes: list[str] = []
                    previous_interval = 0.0
                    with (directory / "memory.jsonl").open("x", encoding="utf-8") as file:
                        while True:
                            elapsed = time.monotonic() - start
                            sample = memory_sample(page, cdp, mode, elapsed)
                            file.write(json.dumps(sample, ensure_ascii=False) + "\n")
                            file.flush()
                            duration_text = (
                                "until stopped" if duration is None else f"{duration} s"
                            )
                            print(
                                f"{mode}: {elapsed:.0f}/{duration_text}, "
                                f"WASM bytes {sample['wasm_memory_bytes']}, "
                                f"JS heap {sample['runtime_heap']['usedSize']}",
                                flush=True,
                            )
                            if elapsed >= next_checkpoint:
                                save_checkpoint(page, mode, directory, checkpoint_number, console_log)
                                checkpoint_number += 1
                                next_checkpoint += CHECKPOINT_SECONDS
                            try:
                                validate_sample(sample, mode)
                                if previous_interval >= 10:
                                    check_tracking(initial, changes)
                            except RuntimeError:
                                try:
                                    save_checkpoint(
                                        page, mode, directory, checkpoint_number, console_log
                                    )
                                except (OSError, PlaywrightError, RuntimeError) as error:
                                    print(f"Failure checkpoint failed: {error}", flush=True)
                                raise
                            if changes:
                                initial = changes[-1]
                            if duration is not None and elapsed >= duration:
                                break
                            remaining = (
                                SAMPLE_SECONDS
                                if duration is None
                                else duration - elapsed
                            )
                            previous_interval = min(SAMPLE_SECONDS, remaining)
                            page.wait_for_timeout(previous_interval * 1000)
                            changes = page.evaluate("() => window.vnaTestScans.splice(0)")
                    if mode == "demo":
                        page.locator("#prototype_demo").click(timeout=ACTION_TIMEOUT_MS)
                        page.wait_for_function(
                            """() => document.getElementById("serial_output").textContent
                                === "Demo mode stopped." """,
                            timeout=ACTION_TIMEOUT_MS,
                        )
                    else:
                        stop_and_disconnect(page)
                except KeyboardInterrupt:
                    if mode == "vna" and page.locator(
                        "#prototype_vna"
                    ).is_checked():
                        stop_and_disconnect(page)
                    raise
                except (OSError, PlaywrightError, RuntimeError, ValueError):
                    with (directory / "failure.log").open("x", encoding="utf-8") as file:
                        file.write("\n".join(console_log) + "\n")
                    raise
                finally:
                    context.close()
        finally:
            server.shutdown()
            thread.join()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("demo", "vna"), required=True)
    duration_group = parser.add_mutually_exclusive_group()
    duration_group.add_argument("--duration-seconds", type=int, default=7200)
    duration_group.add_argument(
        "--until-interrupted",
        action="store_true",
        help="run until Ctrl+C, SIGINT, or SIGTERM",
    )
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--calibration", type=Path)
    args = parser.parse_args()
    if not args.until_interrupted and args.duration_seconds < 30:
        parser.error("--duration-seconds must be at least 30")
    if args.mode == "vna" and (args.calibration is None or not args.calibration.is_file()):
        parser.error("--calibration must name an existing file in vna mode")
    output_dir = _prepare_output_dir(args.output_dir)
    if not output_dir.is_dir():
        parser.error("--output-dir must be an existing directory")
    summary_path = output_dir / "summary.json"
    if summary_path.exists() or (output_dir / "memory.jsonl").exists():
        parser.error("--output-dir already contains a memory test")
    started = datetime.now().astimezone().isoformat(timespec="seconds")
    started_monotonic = time.monotonic()
    status = "passed"
    error_message = None
    previous_handlers = {
        signal.SIGINT: signal.signal(signal.SIGINT, _stop_on_signal),
        signal.SIGTERM: signal.signal(signal.SIGTERM, _stop_on_signal),
    }
    try:
        try:
            duration = None if args.until_interrupted else args.duration_seconds
            run(args.mode, duration, output_dir, args.calibration)
        except KeyboardInterrupt:
            status = "stopped"
            print("Memory test stopped by user.", flush=True)
        except (OSError, PlaywrightError, RuntimeError, ValueError) as error:
            status = "failed"
            error_message = f"{type(error).__name__}: {error}"
            print(f"Memory test failed: {error_message}", flush=True)
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
    with summary_path.open("x", encoding="utf-8") as file:
        json.dump(
            {
                "mode": args.mode,
                "started": started,
                "finished": datetime.now().astimezone().isoformat(timespec="seconds"),
                "duration_seconds": (
                    None if args.until_interrupted else args.duration_seconds
                ),
                "elapsed_seconds": round(time.monotonic() - started_monotonic, 2),
                "status": status,
                "error": error_message,
            },
            file,
            indent=2,
        )
    return 0 if status in {"passed", "stopped"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
