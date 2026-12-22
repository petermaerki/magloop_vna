"""Compare H4 text-shell scan points after changing the frequency range."""

from __future__ import annotations

import json
from pathlib import Path

from playwright.sync_api import Page
from resources.sol_calibration import SolCalibration, apply_sol_point
from resources.test_browser_fifo_histogram import (
    ABSOLUTE_S11_TOLERANCE,
    BrowserSerial,
    REFERENCE_SAMPLES,
    SHIFT_HZ,
    SIGMA_FACTOR,
    Scan,
    classify_switch,
    control_drift,
    reference_summary,
    write_histogram,
    write_histogram_svg,
)
from resources.vna_text_shell import (
    _frequency_axis,
    _parse_version,
    _s11_values,
    _sweep_mode,
)


def ensure_supported_h4(report: dict) -> None:
    identity = report.get("device_identity")
    if not isinstance(identity, dict) or identity.get("model_key") != "nanovna-h4":
        raise ValueError("A confirmed NanoVNA-H4 is required")
    firmware = identity.get("firmware_version")
    if not isinstance(firmware, str):
        raise ValueError("H4 firmware version is unavailable")
    _, version = _parse_version([firmware])
    if version is None or _sweep_mode("nanovna-h4", version) != "scan-mask":
        raise ValueError("This H4 test requires a firmware supporting scan-mask")


def execute_command(serial: BrowserSerial, command: str, timeout: float = 5) -> list[str]:
    serial.write(command.encode("ascii") + b"\r")
    response = serial.page.evaluate(
        """async timeout => {
            const serial = window.fifoTestSerial;
            const deadline = performance.now() + timeout * 1000;
            while (true) {
                for (let i = 0; i + 2 < serial.pending.length; i++) {
                    if (serial.pending[i] === 99 && serial.pending[i + 1] === 104 &&
                        serial.pending[i + 2] === 62) {
                        return serial.pending.splice(0, i + 3);
                    }
                }
                if (serial.pending.length > 256 * 1024) {
                    throw new Error("H4 response exceeded the size limit");
                }
                const remaining = deadline - performance.now();
                if (remaining <= 0) throw new Error("H4 response timed out");
                let timer;
                let result;
                try {
                    result = await Promise.race([
                        serial.reader.read(),
                        new Promise((_, reject) => {
                            timer = setTimeout(
                                () => reject(new Error("H4 response timed out")), remaining
                            );
                        })
                    ]);
                } finally {
                    clearTimeout(timer);
                }
                if (result.done) throw new Error("H4 disconnected while reading");
                serial.pending.push(...result.value);
            }
        }""",
        timeout,
    )
    body = bytes(response).rsplit(b"ch>", 1)[0].decode("ascii")
    return [
        line.strip()
        for line in body.replace("\r", "").split("\n")
        if line.strip() and line.strip() != command
    ]


def measure_scan(serial: BrowserSerial, scan: Scan, calibration: SolCalibration) -> dict:
    prefix = f"scan {scan.start_hz} {scan.stop_hz} {scan.points}"
    timeout = max(5.0, scan.points * 0.1)
    frequency_lines = execute_command(serial, f"{prefix} 0b001", timeout)
    data_lines = execute_command(serial, f"{prefix} 0b110", timeout)
    frequencies = _frequency_axis(frequency_lines, scan.points, masked_scan=True)
    expected = tuple(scan.start_hz + i * scan.step_hz for i in range(scan.points))
    if frequencies != expected:
        raise ValueError("H4 returned a frequency grid different from the requested scan")
    values = _s11_values(data_lines, scan.points, masked_scan=True)
    records = []
    for index, (frequency, raw) in enumerate(zip(frequencies, values, strict=True)):
        record = {"index": index, "s11": [raw.real, raw.imag], "s11_calibrated": None}
        try:
            corrected = apply_sol_point(calibration, frequency, raw)
        except ValueError as error:
            record["calibration_error"] = str(error)
        else:
            record["s11_calibrated"] = [corrected.real, corrected.imag]
        records.append(record)
    return {
        "start_hz": scan.start_hz, "step_hz": scan.step_hz, "points": scan.points,
        "frequency_lines": frequency_lines, "data_lines": data_lines, "initial": records,
    }


def collect_reference(
    serial: BrowserSerial, scan: Scan, calibration: SolCalibration
) -> dict:
    scans = [measure_scan(serial, scan, calibration) for _ in range(REFERENCE_SAMPLES)]
    return {
        "points": scan.points, "scans": scans,
        "reference_records": [record for scan_result in scans for record in scan_result["initial"]],
    }


def run_h4_test(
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
                "range_separation_factor": 2, "protocol": "text-shell scan-mask",
                "discarded_points": 0,
            }) + "\n")
            file.flush()
            serial.open()
            execute_command(serial, "")
            ranges = {"good": scan, "shifted": scan.shifted()}
            references = {}
            for name, reference_scan in ranges.items():
                print(f"{label}: Ruhemessung {name}: {REFERENCE_SAMPLES} Scans", flush=True)
                preparation = measure_scan(serial, reference_scan, calibration)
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
                current = measure_scan(serial, ranges[target], calibration)
                classification = classify_switch(
                    current, references[target], references[source], scan.points
                )
                direction = f"{source}_to_{target}"
                file.write(json.dumps({
                    "type": "switch", "number": number, "direction": direction,
                    "measurement": current, "classification": classification,
                }) + "\n")
                file.flush()
                observations.append((direction, classification))
                write_histogram(csv_path, observations, scan.points)
                if number % 10 == 0:
                    write_histogram_svg(svg_path, label, observations, scan.points, fifo=False)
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
                    preparation = measure_scan(serial, ranges[name], calibration)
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
                write_histogram(csv_path, observations, scan.points)
                write_histogram_svg(svg_path, label, observations, scan.points, fifo=False)
    print(f"{label}: Histogramm {svg_path}, {csv_path}; Rohdaten {json_path}", flush=True)
