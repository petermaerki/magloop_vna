"""Measure Binary-V2 FIFO/H4 scan points and write a histogram report."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import signal
import struct
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

from playwright.sync_api import Error as PlaywrightError, Page, sync_playwright
from resources.calibration_store import decode_calibration_file
from resources.calibration_sweep import DISCARDED_FIFO_POINTS, PROTOCOL_WRITE_DELAY_S
from resources.sol_calibration import SolCalibration, apply_sol_point, calculate_sol
from resources.test_browser_vna import (
    ACTION_TIMEOUT_MS,
    GOOD_SCAN_TIMEOUT_MS,
    PROFILE_DIR,
    ROOT,
    SERVER_PORT,
    stop_and_disconnect,
)
from resources.test_browser_vna_round_robin import (
    CONTROLLER_PATH,
    Calibration,
    SELECT_AUTHORIZED_PORT,
    TestHTTPRequestHandler,
    connect_and_identify,
    load_calibration,
    load_calibrations,
    read_device_report,
    snapshot_ports,
    stop_on_signal,
)
from resources.vna_support import binary_v2_discarded_points, get_vna_device_profile

from magloop_vna.dataclasses_SAA2 import SweepDatapoint
from magloop_vna.vna_init_web import (
    FIFO_PREPARE_COMMAND,
    FIFO_START_COMMAND,
    INIT_SEQUENCE,
    SWEEP_DATAPOINT_SIZE,
)

POSITIONS = 21
SHIFT_HZ = 100_000
REFERENCE_SAMPLES = 30
MAX_REFERENCE_BATCHES = REFERENCE_SAMPLES + 8
SIGMA_FACTOR = 5
ABSOLUTE_S11_TOLERANCE = 0.01


@dataclass(frozen=True)
class Scan:
    start_hz: int
    step_hz: int
    points: int

    def shifted(self) -> Scan:
        return Scan(self.start_hz + SHIFT_HZ, self.step_hz, self.points)

    @property
    def stop_hz(self) -> int:
        return self.start_hz + self.step_hz * (self.points - 1)


def parse_good_scan(text: str) -> Scan:
    match = re.match(
        r"^\d+_good_scan_(\d+)pts_(\d+)_seg_(\d+(?:\.\d+)?)MHz_"
        r"(\d+(?:\.\d+)?)_MHz(?:\s|$)",
        text,
    )
    if match is None:
        raise ValueError(f"Cannot parse good_scan: {text!r}")
    points, segments = int(match[1]), int(match[2])
    start = int(Decimal(match[3]) * 1_000_000)
    stop = int(Decimal(match[4]) * 1_000_000)
    if segments != 1 or not 2 <= points <= 255 or stop <= start:
        raise ValueError("FIFO test requires one good_scan segment with 2–255 points")
    span = stop - start
    if span % (points - 1):
        raise ValueError("good_scan frequencies do not form an integer-Hz grid")
    return Scan(start, span // (points - 1), points)


class BrowserSerial:
    def __init__(self, page: Page, port_index: int):
        self.page = page
        self.port_index = port_index

    def open(self) -> None:
        self.page.evaluate(
            """async index => {
                const port = window.vnaTestPorts[index];
                if (!port?.connected) throw new Error("VNA disconnected");
                window.fifoTestSerial = {port, reader: null, writer: null, pending: []};
                await port.open({baudRate: 115200});
                window.fifoTestSerial.reader = port.readable.getReader();
                window.fifoTestSerial.writer = port.writable.getWriter();
            }""",
            self.port_index,
        )

    def write(self, data: bytes) -> None:
        self.page.evaluate(
            "data => window.fifoTestSerial.writer.write(Uint8Array.from(data))",
            list(data),
        )

    def read_exactly(self, size: int, timeout: float = 30) -> bytes:
        values = self.page.evaluate(
            """async ({size, timeout}) => {
                const serial = window.fifoTestSerial;
                const deadline = performance.now() + timeout * 1000;
                while (serial.pending.length < size) {
                    const remaining = deadline - performance.now();
                    if (remaining <= 0) throw new Error("Serial read timed out");
                    let timer;
                    let result;
                    try {
                        result = await Promise.race([
                            serial.reader.read(),
                            new Promise((_, reject) => {
                                timer = setTimeout(
                                    () => reject(new Error("Serial read timed out")), remaining
                                );
                            })
                        ]);
                    } finally {
                        clearTimeout(timer);
                    }
                    if (result.done) throw new Error("Serial port closed while reading");
                    serial.pending.push(...result.value);
                }
                return serial.pending.splice(0, size);
            }""",
            {"size": size, "timeout": timeout},
        )
        return bytes(values)

    def close(self) -> None:
        self.page.evaluate(
            """async () => {
                const serial = window.fifoTestSerial;
                if (!serial) return;
                try {
                    if (serial.writer) serial.writer.releaseLock();
                    if (serial.reader) {
                        try { await serial.reader.cancel(); }
                        finally { serial.reader.releaseLock(); }
                    }
                } finally {
                    if (serial.port.readable || serial.port.writable) await serial.port.close();
                    delete window.fifoTestSerial;
                }
            }"""
        )


def initialize(serial: BrowserSerial) -> None:
    for _, command, answer_size in INIT_SEQUENCE:
        serial.write(command)
        serial.read_exactly(answer_size)


def decode_records(payload: bytes) -> list[dict]:
    if len(payload) % SWEEP_DATAPOINT_SIZE:
        raise ValueError("Incomplete FIFO record")
    result = []
    for offset in range(0, len(payload), SWEEP_DATAPOINT_SIZE):
        raw = payload[offset : offset + SWEEP_DATAPOINT_SIZE]
        index = struct.unpack_from("<h", raw, 24)[0]
        try:
            point = SweepDatapoint.factory(raw)
            s11 = [point.s11_raw.real, point.s11_raw.imag]
        except ZeroDivisionError:
            s11 = None
        result.append({"index": index, "s11": s11, "raw_hex": raw.hex()})
    return result


def read_batch(
    serial: BrowserSerial, count: int, scan: Scan, calibration: SolCalibration
) -> list[dict]:
    serial.write(bytes((0x18, 0x30, count)))
    time.sleep(PROTOCOL_WRITE_DELAY_S)
    records = decode_records(serial.read_exactly(count * SWEEP_DATAPOINT_SIZE))
    for record in records:
        index, raw = record["index"], record["s11"]
        record["s11_calibrated"] = None
        if not 0 <= index < scan.points or raw is None:
            continue
        try:
            corrected = apply_sol_point(
                calibration, scan.start_hz + index * scan.step_hz, complex(*raw)
            )
        except ValueError as error:
            record["calibration_error"] = str(error)
        else:
            record["s11_calibrated"] = [corrected.real, corrected.imag]
    return records


def measure_switch(
    serial: BrowserSerial, scan: Scan, calibration: SolCalibration, *, model_key: str | None = None
) -> dict:
    command = (
        b"\x23\x00"
        + scan.start_hz.to_bytes(8, "little")
        + b"\x23\x10"
        + scan.step_hz.to_bytes(8, "little")
        + b"\x21\x20"
        + scan.points.to_bytes(2, "little")
        + b"\x21\x22\x01\x00"
    )
    for command_part in (command, FIFO_PREPARE_COMMAND, FIFO_START_COMMAND):
        serial.write(command_part)
        time.sleep(PROTOCOL_WRITE_DELAY_S)

    discarded = binary_v2_discarded_points(model_key)
    initial = read_batch(serial, discarded or scan.points, scan, calibration)
    while len(initial) < POSITIONS:
        initial.extend(read_batch(serial, scan.points, scan, calibration))

    return {"start_hz": scan.start_hz, "step_hz": scan.step_hz, "points": scan.points,
            "initial": initial}


def collect_reference(serial: BrowserSerial, scan: Scan, calibration: SolCalibration) -> dict:
    records: list[dict] = []
    counts = [0] * scan.points
    for _ in range(MAX_REFERENCE_BATCHES):
        batch = read_batch(serial, scan.points, scan, calibration)
        records.extend(batch)
        for record in batch:
            if 0 <= record["index"] < scan.points and record["s11_calibrated"] is not None:
                counts[record["index"]] += 1
        if min(counts) >= REFERENCE_SAMPLES:
            return {"points": scan.points, "reference_records": records}
    raise ValueError(f"Missing reference samples per frequency: {counts}")


def references_for(measurement: dict) -> tuple[list[complex], list[float]]:
    grouped: list[list[complex]] = [[] for _ in range(measurement["points"])]
    for record in measurement["reference_records"]:
        index, s11 = record["index"], record["s11_calibrated"]
        if 0 <= index < len(grouped) and s11 is not None:
            grouped[index].append(complex(*s11))
    if any(len(values) < REFERENCE_SAMPLES for values in grouped):
        raise ValueError("Insufficient reference values")
    centers = [
        complex(math.fsum(v.real for v in group) / len(group),
                math.fsum(v.imag for v in group) / len(group))
        for group in grouped
    ]
    sigmas = [
        0.0 if all(value == group[0] for value in group) else math.sqrt(
            math.fsum(abs(value - center) ** 2 for value in group) / (len(group) - 1)
        )
        for group, center in zip(grouped, centers, strict=True)
    ]
    return centers, sigmas


def classify_switch(
    measurement: dict, target_reference: dict, previous_reference: dict, positions: int = POSITIONS
) -> list[dict]:
    target, sigma = references_for(target_reference)
    old, old_sigma = references_for(previous_reference)
    result = []
    for position, record in enumerate(measurement["initial"][:positions]):
        index, value = record["index"], record["s11_calibrated"]
        if not 0 <= index < len(target) or value is None:
            result.append({"position": position, "classification": "invalid"})
            continue
        if sigma[index] == 0:
            result.append({"position": position, "classification": "zero_sigma"})
            continue
        threshold = SIGMA_FACTOR * sigma[index] + ABSOLUTE_S11_TOLERANCE
        separation = min(abs(target[index] - old_value) for old_value in old)
        observable = separation > 2 * max(
            threshold, SIGMA_FACTOR * max(old_sigma) + ABSOLUTE_S11_TOLERANCE
        )
        difference = abs(complex(*value) - target[index])
        result.append({
            "position": position,
            "classification": (
                "ambiguous" if not observable else "outlier" if difference > threshold else "ok"
            ),
            "difference": difference,
            "sigma": sigma[index],
            "threshold": threshold,
            "separation": separation,
        })
    if len(result) != positions:
        raise ValueError("Not enough initial measurement records")
    return result


def histogram_rows(
    observations: list[tuple[str, list[dict]]], positions: int = POSITIONS
) -> list[dict]:
    rows = []
    for direction in ("all", "good_to_shifted", "shifted_to_good"):
        selected = [
            values for observed_direction, values in observations
            if direction == "all" or direction == observed_direction
        ]
        for position in range(positions):
            classes = [observation[position]["classification"] for observation in selected]
            ok, outlier = classes.count("ok"), classes.count("outlier")
            rows.append({
                "direction": direction, "position": position, "ok": ok, "outlier": outlier,
                "invalid": classes.count("invalid"), "ambiguous": classes.count("ambiguous"),
                "zero_sigma": classes.count("zero_sigma"),
                "outlier_percent": 100 * outlier / (ok + outlier) if ok + outlier else None,
            })
    return rows


def write_histogram(
    path: Path, observations: list[tuple[str, list[dict]]], positions: int = POSITIONS
) -> None:
    rows = histogram_rows(observations, positions)
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def write_histogram_svg(
    path: Path, label: str, observations: list[tuple[str, list[dict]]],
    positions: int = POSITIONS, *, fifo: bool = True,
) -> None:
    from matplotlib.figure import Figure

    rows = [row for row in histogram_rows(observations, positions) if row["direction"] == "all"]
    figure = Figure(figsize=(12, 4), layout="constrained")
    axes = figure.subplots()
    valid = [row for row in rows if row["outlier_percent"] is not None]
    missing = [row for row in rows if row["outlier_percent"] is None]
    axes.bar([row["position"] for row in valid], [row["outlier_percent"] for row in valid])
    for row in missing:
        axes.text(row["position"], 3, "?", ha="center", va="bottom")
    if fifo:
        discarded = binary_v2_discarded_points(label)
        if discarded:
            axes.axvline(discarded - 0.5, color="red", linestyle="--",
                         label=f"{discarded} Datensätze verworfen")
            axes.legend(loc="upper right")
        else:
            axes.text(0.99, 0.98, "0 Datensätze verworfen", transform=axes.transAxes,
                      ha="right", va="top")
    axes.set(title=f"{label}: {'FIFO' if fifo else 'Scanpunkt'}-Auffälligkeiten",
             xlabel="FIFO-Position n" if fifo else "Scanpunkt n",
             ylabel="Auffällige / auswertbare Werte (%)", ylim=(0, 100),
             xticks=list(range(positions)))
    figure.savefig(path, format="svg")


def reference_summary(reference: dict) -> dict:
    means, sigmas = references_for(reference)
    return {
        "means": [[value.real, value.imag] for value in means],
        "sigmas": sigmas,
    }


def control_drift(reference: dict, control: dict) -> list[dict]:
    means, sigmas = references_for(reference)
    control_means, control_sigmas = references_for(control)
    return [
        {
            "index": index,
            "difference": abs(after - before),
            "sigma": sigma,
            "control_sigma": control_sigma,
            "above_5sigma": abs(after - before) > SIGMA_FACTOR * sigma if sigma else None,
            "threshold": SIGMA_FACTOR * sigma + ABSOLUTE_S11_TOLERANCE,
            "above_threshold": (
                abs(after - before) > SIGMA_FACTOR * sigma + ABSOLUTE_S11_TOLERANCE
                if sigma else None
            ),
        }
        for index, (before, sigma, after, control_sigma) in enumerate(
            zip(means, sigmas, control_means, control_sigmas, strict=True)
        )
    ]


def run_fifo_test(
    controller: Page, index: int, scan: Scan, label: str, output: Path, cycles: int,
    calibration: SolCalibration, calibration_name: str,
) -> None:
    serial = BrowserSerial(controller, index)
    observations: list[tuple[str, list[dict]]] = []
    json_path, csv_path = output / f"{label}.jsonl", output / f"{label}.csv"
    svg_path = output / f"{label}.svg"
    with json_path.open("w", encoding="utf-8") as file:
        try:
            file.write(json.dumps({
                "type": "metadata", "device_model_key": label, "shift_hz": SHIFT_HZ,
                "calibration_file": calibration_name, "comparison": "calibrated_s11",
                "reference_samples": REFERENCE_SAMPLES, "sigma_factor": SIGMA_FACTOR,
                "absolute_s11_tolerance": ABSOLUTE_S11_TOLERANCE,
                "sigma_definition": "complex sample standard deviation, sqrt(sum(abs(x-mean)^2)/(n-1))",
                "range_separation_factor": 2,
                "discarded_points": binary_v2_discarded_points(label),
            }) + "\n")
            file.flush()
            serial.open()
            initialize(serial)
            ranges = {"good": scan, "shifted": scan.shifted()}
            references = {}
            for name, reference_scan in ranges.items():
                print(f"{label}: Ruhemessung {name}: {REFERENCE_SAMPLES} Werte pro Index", flush=True)
                preparation = measure_switch(serial, reference_scan, calibration, model_key=label)
                reference = collect_reference(serial, reference_scan, calibration)
                references[name] = reference
                file.write(json.dumps({
                    "type": "baseline", "range": name, "preparation": preparation,
                    "reference": reference, "summary": reference_summary(reference),
                }) + "\n")
                file.flush()
            for number in range(1, cycles + 1):
                target = "good" if number % 2 else "shifted"
                source = "shifted" if number % 2 else "good"
                current = measure_switch(serial, ranges[target], calibration, model_key=label)
                classification = classify_switch(current, references[target], references[source])
                direction = f"{source}_to_{target}"
                file.write(json.dumps({
                    "type": "switch", "number": number, "direction": direction,
                    "measurement": current,
                    "classification": classification,
                }) + "\n")
                file.flush()
                observations.append((direction, classification))
                write_histogram(csv_path, observations)
                if number % 10 == 0:
                    write_histogram_svg(svg_path, label, observations)
                outliers = sum(row["classification"] == "outlier" for row in classification)
                ambiguous = sum(row["classification"] == "ambiguous" for row in classification)
                invalid = sum(row["classification"] == "invalid" for row in classification)
                zero_sigma = sum(row["classification"] == "zero_sigma" for row in classification)
                print(
                    f"{label}: Wechsel {number}/{cycles}: {outliers} auffällig, "
                    f"{ambiguous} nicht unterscheidbar, {invalid} ungültig, "
                    f"{zero_sigma} ohne messbare Streuung",
                    flush=True,
                )
            current_range = "good" if cycles % 2 else "shifted"
            for name in (current_range, "shifted" if current_range == "good" else "good"):
                preparation = None
                if name != current_range:
                    preparation = measure_switch(serial, ranges[name], calibration, model_key=label)
                control = collect_reference(serial, ranges[name], calibration)
                drift = control_drift(references[name], control)
                file.write(json.dumps({
                    "type": "control", "range": name, "preparation": preparation,
                    "reference": control, "summary": reference_summary(control), "drift": drift,
                }) + "\n")
                file.flush()
                changed = sum(row["above_threshold"] is True for row in drift)
                zero_sigma = sum(row["above_threshold"] is None for row in drift)
                print(
                    f"{label}: Kontrolle {name}: {changed}/{scan.points} Referenzen "
                    f"mehr als {SIGMA_FACTOR}σ + {ABSOLUTE_S11_TOLERANCE:g} verschoben, "
                    f"{zero_sigma} ohne messbare Streuung",
                    flush=True,
                )
        finally:
            try:
                serial.close()
            finally:
                write_histogram(csv_path, observations)
                write_histogram_svg(svg_path, label, observations)
    print(f"{label}: Histogramm {svg_path}, {csv_path}; Rohdaten {json_path}", flush=True)


def run_device(
    controller: Page, index: int, calibration: Calibration, scan: Scan,
    output: Path, cycles: int,
) -> None:
    profile = get_vna_device_profile(calibration.model_key, calibration.protocol)
    if profile is None or profile.maximum_frequency_hz is None:
        raise ValueError(f"{calibration.label}: maximum frequency is unknown")
    if scan.shifted().stop_hz > profile.maximum_frequency_hz:
        raise ValueError(f"{calibration.label}: shifted sweep exceeds the device frequency limit")
    standards, _ = decode_calibration_file(calibration.path.read_text(encoding="utf-8"))
    sol = calculate_sol(standards["short"], standards["open"], standards["load"])
    if scan.start_hz < sol.frequencies_hz[0] or scan.shifted().stop_hz > sol.frequencies_hz[-1]:
        raise ValueError(f"{calibration.label}: test sweep exceeds the calibration range")
    print(
        f"{calibration.label}: good_scan {scan.start_hz}–{scan.stop_hz} Hz, "
        f"{scan.points} Punkte; Test läuft",
        flush=True,
    )
    if calibration.protocol == "text-shell":
        from resources.test_browser_h4_histogram import run_h4_test

        run_h4_test(controller, index, scan, calibration.model_key, output, cycles,
                    sol, calibration.path.name)
    else:
        run_fifo_test(controller, index, scan, calibration.model_key, output, cycles,
                      sol, calibration.path.name)


def run_browser(output: Path, selected: set[str], cycles: int) -> int:
    calibrations = load_calibrations()
    remaining = set(selected)
    failures = False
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
                    status=200, content_type="text/html", body="<title>FIFO Histogramm</title>"
                ),
            )
            controller.goto(f"http://127.0.0.1:{SERVER_PORT}{CONTROLLER_PATH}")
            ports = snapshot_ports(controller)
            for index, info in enumerate(ports):
                ids = info.get("usbVendorId"), info.get("usbProductId")
                if ids == (0x0483, 0x5740) and "nanovna-h4" not in remaining:
                    continue
                if ids == (0x04B4, 0x0008) and not (remaining & {"saa2-v2", "v2-plus4"}):
                    continue
                if ids not in ((0x0483, 0x5740), (0x04B4, 0x0008)):
                    continue
                page: Page | None = None
                calibration: Calibration | None = None
                try:
                    with controller.expect_popup(timeout=ACTION_TIMEOUT_MS) as popup:
                        controller.evaluate("() => window.open('about:blank', '_blank')")
                    page = popup.value
                    url = f"http://127.0.0.1:{SERVER_PORT}/?{urlencode({'vna_port_index': index})}"
                    page.goto(url, wait_until="domcontentloaded", timeout=ACTION_TIMEOUT_MS)
                    if not page.evaluate(
                        """index => window.vnaTestPortIndex === index &&
                            navigator.serial.getPorts === window.vnaTestGetPorts &&
                            navigator.serial.requestPort === window.vnaTestRequestPort &&
                            !!window.opener?.vnaTestPorts?.[index]?.connected""", index,
                    ):
                        raise RuntimeError("Authorized port selection was not initialized")
                    calibration = connect_and_identify(page, calibrations)
                    if calibration.model_key not in remaining:
                        continue
                    if calibration.protocol == "text-shell":
                        from resources.test_browser_h4_histogram import (
                            ensure_supported_h4,
                        )

                        ensure_supported_h4(read_device_report(page))
                    print(f"{calibration.label}: lade Kalibrierung", flush=True)
                    load_calibration(page, calibration)
                    good = page.wait_for_function(
                        """() => {
                            const text = document.getElementById("scan_info").textContent;
                            const error = document.getElementById("sweep_error").textContent;
                            if (error) throw new Error(error);
                            return /^\\d+_good_scan_/.test(text) ? text : false;
                        }""",
                        timeout=GOOD_SCAN_TIMEOUT_MS,
                    ).json_value()
                    scan = parse_good_scan(good)
                    report_limit = page.evaluate(
                        "() => document.getElementById('serial_device_info').textContent"
                    )
                    print(f"{calibration.label}: {report_limit}", flush=True)
                    stop_and_disconnect(page)
                    page.close()
                    page = None
                    run_device(controller, index, calibration, scan, output, cycles)
                    remaining.remove(calibration.model_key)
                except (OSError, PlaywrightError, RuntimeError, ValueError, KeyError) as error:
                    name = calibration.label if calibration is not None else f"Port {index + 1}"
                    print(f"{name}: FEHLER: {type(error).__name__}: {error}", flush=True)
                    failures = True
                finally:
                    if page is not None and not page.is_closed():
                        try:
                            if page.locator("#prototype_vna").count():
                                stop_and_disconnect(page)
                        except (PlaywrightError, RuntimeError) as error:
                            print(f"Port {index + 1}: Trennen fehlgeschlagen: {error}", flush=True)
                            failures = True
                        finally:
                            page.close()
                if not remaining:
                    break
        finally:
            context.close()
    if remaining:
        print(f"Nicht getestet: {', '.join(sorted(remaining))}", flush=True)
    return int(failures or bool(remaining))


def write_report(output: Path, selected: set[str], cycles: int, exit_code: int) -> Path:
    status = "vollständig" if exit_code == 0 else "ABGEBROCHEN / FEHLER"
    lines = [
        "# Rapport: FIFO-Anfangswerte und H4-Scanpunkte", "",
        f"Erstellt: {datetime.now():%Y-%m-%d %H:%M:%S}. Laufstatus: **{status}**.",
        f"Geplant: {cycles} Bereichswechsel je Gerät.", "",
        "## Methode", "",
        "- Wechsel zwischen dem gerätespezifischen `good_scan`-Raster und +100 kHz.",
        "- Mindestens 30 Referenzwerte je Raster und Frequenzindex; beim H4 "
        "30 vollständige Scans desselben Rasters.",
        "- Vergleich der SOL-kalibrierten komplexen S11-Werte: "
        "`σ = sqrt(sum(abs(S11 - Mittelwert)²) / (n - 1))`.",
        "- Auffällig bedeutet: Abstand zum passenden Mittelwert grösser als die "
        "beim jeweiligen Gerät angegebene Schwelle. Die feste Toleranz ist eine "
        "absolute Distanz in der komplexen S11-Ebene, kein relativer Prozentwert.",
        "- Ungültige Werte, nicht unterscheidbare Bereiche und Referenzen ohne "
        "messbare Streuung werden separat gezählt, nicht als fehlerfrei.",
        "- CSV enthält beide Wechselrichtungen getrennt; JSONL enthält Messwerte "
        "und Referenzen.", "",
    ]
    for model in sorted(selected):
        lines += [f"## {model}", ""]
        source = output / f"{model}.jsonl"
        if not source.exists():
            lines += ["**Nicht gemessen: keine Messdaten vorhanden.**", ""]
            continue
        entries = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines()]
        metadata = next(entry for entry in entries if entry["type"] == "metadata")
        tolerance = metadata.get("absolute_s11_tolerance", 0)
        threshold_label = f"{metadata.get('sigma_factor', 5)}σ + {tolerance:g}"
        switches = [entry for entry in entries if entry["type"] == "switch"]
        controls = [entry for entry in entries if entry["type"] == "control"]
        complete = len(switches) == cycles and {e["range"] for e in controls} == {"good", "shifted"}
        lines += [
            f"Messstatus: **{'vollständig' if complete else 'UNVOLLSTÄNDIG'}**; "
            f"{len(switches)} / {cycles} Bereichswechsel.",
            f"Kalibrierdatei: `{metadata['calibration_file']}`.", "",
            f"Auffälligkeitsschwelle: **{threshold_label}**.", "",
        ]
        is_fifo = model != "nanovna-h4"
        discarded = metadata.get("discarded_points", DISCARDED_FIFO_POINTS if is_fifo else 0)
        lines += [f"In der App verworfen: **{discarded} "
                  f"{'FIFO-Datensätze' if is_fifo else 'Scanpunkte'}**.", ""]
        if not is_fifo:
            lines += [
                "**Kein FIFO-Test:** Wie die App sendet der Test zuerst `scan ... 0b001` "
                "für Frequenzen und danach `scan ... 0b110` für S11/S21. Falls bereits "
                "der Frequenzbefehl einen Sweep auslöst, werden dessen physikalisch "
                "erste Messwerte nicht separat untersucht.", "",
            ]
        if switches:
            scan = switches[0]["measurement"]
            lines += [
                f"Raster beim ersten Wechsel: Start {scan['start_hz']} Hz, "
                f"Schritt {scan['step_hz']} Hz, {scan['points']} Punkte.",
                f"Wechselrichtungen: {sum(e['direction'] == 'good_to_shifted' for e in switches)} "
                "good → shifted, "
                f"{sum(e['direction'] == 'shifted_to_good' for e in switches)} shifted → good.", "",
            ]
            positions = len(switches[0]["classification"])
            rows = histogram_rows(
                [(e["direction"], e["classification"]) for e in switches], positions
            )[:positions]
            outliers = sum(row["outlier"] for row in rows)
            eligible = sum(row["ok"] + row["outlier"] for row in rows)
            lines += [f"**Auffällig: {outliers} / {eligible} auswertbare Werte.**", ""]
            if is_fifo:
                retained = rows[discarded:]
                lines += [
                    "Nach der Verwerfungsgrenze: "
                    f"{sum(r['outlier'] for r in retained)} / "
                    f"{sum(r['ok'] + r['outlier'] for r in retained)} auffällig.", "",
                ]
            lines += [
                "| Position | Auffällig / auswertbar | Anteil | Ungültig | "
                "Nicht unterscheidbar | Ohne Streuung |",
                "|---:|---:|---:|---:|---:|---:|",
            ]
            for row in rows:
                percent = row["outlier_percent"]
                rate = "nicht auswertbar" if percent is None else f"{percent:.2f} %"
                lines.append(
                    f"| {row['position']} | {row['outlier']} / {row['ok'] + row['outlier']} "
                    f"| {rate} | {row['invalid']} | {row['ambiguous']} | {row['zero_sigma']} |"
                )
            lines.append("")
        for control in controls:
            drift = control["drift"]
            flags = [
                row["above_threshold"] if "above_threshold" in row else row["above_5sigma"]
                for row in drift
            ]
            lines += [
                f"Endkontrolle {control['range']}: "
                f"{sum(flag is True for flag in flags)} / {len(drift)} "
                f"Referenzmittelwerte um mehr als {threshold_label} verschoben; "
                f"{sum(flag is None for flag in flags)} ohne messbare Streuung.",
            ]
        lines.append("")
        for suffix, label in (("svg", "Histogramm"), ("csv", "Zahlen"), ("jsonl", "Messdaten")):
            name = f"{model}.{suffix}"
            if (output / name).is_file():
                lines += [f"![{label}]({name})" if suffix == "svg" else f"[{label}]({name})", ""]
    lines += [
        "## Grenzen", "",
        "Die Messung setzt eine stabile Antenne und zum Aufbau passende Kalibrierungen voraus. "
        "Die Modelle nutzen eigene Frequenzraster. FIFO-Positionen und H4-Scanpunkte "
        "sind nicht direkt vergleichbar. Die SAA2-Zuordnung bezeichnet die erkannte "
        "Geräteklasse, keine eindeutige Hardwareidentität. Auffälligkeiten beweisen "
        "keinen Firmwarefehler; ein unauffälliger Lauf garantiert keine Fehlerfreiheit "
        "unter anderen Bedingungen. Breakpoints während der Messung verändern das Timing.",
    ]
    path = output / "rapport.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", choices=("all", "saa2-v2", "v2-plus4", "nanovna-h4"), default="all")
    parser.add_argument("--cycles", type=int, default=40, help="number of range changes per VNA")
    args = parser.parse_args()
    if args.cycles < 1:
        parser.error("--cycles must be positive")
    selected = {"saa2-v2", "v2-plus4", "nanovna-h4"} if args.device == "all" else {args.device}
    output = ROOT / "test_data_output" / f"fifo_histogram_{datetime.now():%Y%m%d_%H%M%S_%f}"
    output.mkdir(parents=True)
    print(f"FIFO-Test: Ergebnisse unter {output}", flush=True)
    previous_handlers = {
        number: signal.signal(number, stop_on_signal) for number in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        handler = partial(TestHTTPRequestHandler, directory=str(ROOT))
        with ThreadingHTTPServer(("127.0.0.1", SERVER_PORT), handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                result = run_browser(output, selected, args.cycles)
            finally:
                server.shutdown()
                thread.join()
    except KeyboardInterrupt:
        print("FIFO-Test durch Benutzer beendet; vorhandene Ergebnisse bleiben erhalten.", flush=True)
        result = 130
    finally:
        for number, previous in previous_handlers.items():
            signal.signal(number, previous)
    report = write_report(output, selected, args.cycles, result)
    print(f"FIFO-Test: Rapport {report}", flush=True)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
