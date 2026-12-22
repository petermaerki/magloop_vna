import csv
import json
from unittest.mock import MagicMock, call

import pytest
from resources import (
    test_browser_fifo_histogram as fifo,
    test_browser_h4_histogram as h4,
)
from resources.sol_calibration import SolCalibration


@pytest.fixture
def calibration():
    return SolCalibration((1_000_000, 2_000_000), (0j, 0j), (0j, 0j), (1 + 0j, 1 + 0j))


def reference(value, points=2):
    return {
        "points": points,
        "reference_records": [
            {"index": index, "s11_calibrated": [value + index + (-0.01 if n % 2 else 0.01), 0]}
            for index in range(points)
            for n in range(fifo.REFERENCE_SAMPLES)
        ],
    }


def test_h4_scan_matches_app_commands_and_calibrates(monkeypatch, calibration):
    execute = MagicMock(side_effect=[
        ["1000000", "1010000"], ["0.1 0.2 0 0", "0.3 0.4 0 0"],
    ])
    monkeypatch.setattr(h4, "execute_command", execute)
    serial = MagicMock()

    measurement = h4.measure_scan(serial, fifo.Scan(1_000_000, 10_000, 2), calibration)

    assert execute.call_args_list == [
        call(serial, "scan 1000000 1010000 2 0b001", 5.0),
        call(serial, "scan 1000000 1010000 2 0b110", 5.0),
    ]
    assert measurement["initial"][1]["s11_calibrated"] == pytest.approx([0.3, 0.4])
    assert measurement["data_lines"] == ["0.1 0.2 0 0", "0.3 0.4 0 0"]


def test_h4_rejects_mismatched_frequencies(monkeypatch, calibration):
    monkeypatch.setattr(h4, "execute_command", MagicMock(side_effect=[
        ["1000000", "1020000"], ["0.1 0.2 0 0", "0.3 0.4 0 0"],
    ]))
    with pytest.raises(ValueError, match="frequency grid"):
        h4.measure_scan(MagicMock(), fifo.Scan(1_000_000, 10_000, 2), calibration)


def test_h4_checks_firmware_before_using_scan_mask():
    report = {"device_identity": {"model_key": "nanovna-h4", "firmware_version": "1.2.52"}}
    h4.ensure_supported_h4(report)
    report["device_identity"]["firmware_version"] = "0.6.0"
    with pytest.raises(ValueError, match="scan-mask"):
        h4.ensure_supported_h4(report)


def test_h4_collects_30_full_reference_scans(monkeypatch, calibration):
    measurement = {"initial": [
        {"index": 0, "s11_calibrated": [0.1, 0]},
        {"index": 1, "s11_calibrated": [0.2, 0]},
    ]}
    measure = MagicMock(return_value=measurement)
    monkeypatch.setattr(h4, "measure_scan", measure)
    scan = fifo.Scan(1_000_000, 10_000, 2)
    serial = MagicMock()

    result = h4.collect_reference(serial, scan, calibration)

    assert measure.call_args_list == [call(serial, scan, calibration)] * 30
    assert len(result["scans"]) == 30
    assert len(result["reference_records"]) == 60


def test_h4_closes_port_after_measurement_failure(tmp_path, monkeypatch, calibration):
    serial = MagicMock()
    monkeypatch.setattr(h4, "BrowserSerial", lambda *_: serial)
    monkeypatch.setattr(h4, "execute_command", MagicMock(return_value=[]))
    monkeypatch.setattr(h4, "measure_scan", MagicMock(side_effect=RuntimeError("read failed")))

    with pytest.raises(RuntimeError, match="read failed"):
        h4.run_h4_test(MagicMock(), 0, fifo.Scan(1_000_000, 10_000, 2),
                       "h4", tmp_path, 2, calibration, "sol.json")
    serial.close.assert_called_once()


def test_h4_reports_only_scan_points_and_preserves_controls(tmp_path, monkeypatch, calibration):
    serial = MagicMock()
    monkeypatch.setattr(h4, "BrowserSerial", lambda *_: serial)
    monkeypatch.setattr(h4, "execute_command", MagicMock(return_value=[]))
    left = reference(0)
    right = reference(10)
    left_scan = {"initial": [{"index": n, "s11_calibrated": [n, 0]} for n in range(2)]}
    right_scan = {"initial": [{"index": n, "s11_calibrated": [10 + n, 0]} for n in range(2)]}
    monkeypatch.setattr(h4, "measure_scan", MagicMock(side_effect=[
        left_scan, right_scan, left_scan, right_scan, left_scan,
    ]))
    monkeypatch.setattr(h4, "collect_reference", MagicMock(side_effect=[left, right, right, left]))

    h4.run_h4_test(MagicMock(), 0, fifo.Scan(1_000_000, 10_000, 2),
                   "h4", tmp_path, 2, calibration, "sol.json")

    entries = [json.loads(line) for line in (tmp_path / "h4.jsonl").read_text().splitlines()]
    assert [entry["type"] for entry in entries] == [
        "metadata", "baseline", "baseline", "switch", "switch", "control", "control",
    ]
    assert entries[0]["discarded_points"] == 0
    assert entries[0]["absolute_s11_tolerance"] == 0.01
    with (tmp_path / "h4.csv").open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 6
    assert [row["position"] for row in rows if row["direction"] == "all"] == ["0", "1"]
    assert (tmp_path / "h4.svg").exists()
    serial.close.assert_called_once()
