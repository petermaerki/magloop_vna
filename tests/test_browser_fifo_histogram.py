import csv
import json
from struct import pack
from unittest.mock import MagicMock

import pytest
from resources import test_browser_fifo_histogram as fifo
from resources.sol_calibration import SolCalibration


def records(indices, real=10, imaginary=20):
    return b"".join(
        pack("<iiiiiihxxxxxx", 100, 0, real + index, imaginary, 0, 0, index)
        for index in indices
    )


def reference(value, points=2):
    return {
        "points": points,
        "reference_records": [
            {"index": index, "s11_calibrated": [value + index + (-0.01 if n % 2 else 0.01), 0]}
            for index in range(points)
            for n in range(fifo.REFERENCE_SAMPLES)
        ],
    }


@pytest.fixture
def calibration():
    return SolCalibration(
        (500_000, 3_000_000), (0j, 0j), (0j, 0j), (1 + 0j, 1 + 0j)
    )


def test_good_scan_grid_is_exact_and_shifted():
    scan = fifo.parse_good_scan(
        "123_good_scan_8pts_1_seg_1.94384MHz_1.953479_MHz  tau_now = 1 ns"
    )
    assert scan == fifo.Scan(1_943_840, 1_377, 8)
    assert scan.shifted().start_hz == 2_043_840
    assert scan.shifted().stop_hz == 2_053_479


@pytest.mark.parametrize(
    "text",
    ["001_zoom_scan_8pts_1_seg_1MHz_2_MHz", "001_good_scan_8pts_2_seg_1MHz_2_MHz",
     "001_good_scan_8pts_1_seg_1MHz_2_MHz"],
)
def test_rejects_nonrepresentable_scan(text):
    with pytest.raises(ValueError):
        fifo.parse_good_scan(text)


def test_reads_every_initial_record_without_reconfiguring(monkeypatch, calibration):
    serial = MagicMock()
    monkeypatch.setattr(fifo.time, "sleep", lambda _: None)
    serial.read_exactly.side_effect = [
        records([0, 1, 2, 3, 4, 5], 80, 90),
        records(range(8)),
        records(range(8)),
    ]

    measurement = fifo.measure_switch(serial, fifo.Scan(1_000_000, 10_000, 8), calibration)

    assert len(measurement["initial"]) == 22
    assert measurement["initial"][0]["s11"] == pytest.approx([0.8, 0.9])
    assert measurement["initial"][6]["s11"] == pytest.approx([0.1, 0.2])
    assert measurement["initial"][6]["s11_calibrated"] == pytest.approx([0.1, 0.2])
    writes = [call.args[0] for call in serial.write.call_args_list]
    assert writes[1:] == [
        bytes(8), bytes.fromhex("20 30 00"), bytes.fromhex("18 30 06"),
        *[bytes.fromhex("18 30 08")] * 2,
    ]


def test_reference_collects_30_samples_without_changing_scan(monkeypatch, calibration):
    serial = MagicMock()
    monkeypatch.setattr(fifo.time, "sleep", lambda _: None)
    serial.read_exactly.side_effect = [records(range(2))] * 30
    result = fifo.collect_reference(serial, fifo.Scan(1_000_000, 10_000, 2), calibration)
    assert len(result["reference_records"]) == 60
    assert all(call.args[0] == bytes.fromhex("18 30 02") for call in serial.write.call_args_list)


def test_plus4_histogram_reads_complete_batches_without_a_discard_batch(monkeypatch, calibration):
    serial = MagicMock()
    monkeypatch.setattr(fifo.time, "sleep", lambda _: None)
    serial.read_exactly.side_effect = [records(range(8))] * 3

    result = fifo.measure_switch(
        serial, fifo.Scan(1_000_000, 10_000, 8), calibration, model_key="v2-plus4"
    )

    assert len(result["initial"]) == 24
    assert result["initial"][0]["s11"] == pytest.approx([0.1, 0.2])
    assert [entry.args[0] for entry in serial.write.call_args_list[3:]] == [
        bytes.fromhex("18 30 08")
    ] * 3


def test_applies_calibration_at_record_frequency(monkeypatch):
    serial = MagicMock()
    serial.read_exactly.return_value = records([1], real=40, imaginary=20)
    monkeypatch.setattr(fifo.time, "sleep", lambda _: None)
    calibration = SolCalibration(
        (1_000_000, 2_000_000), (0.1 + 0j, 0.3 + 0j), (0j, 0j), (2 + 0j, 2 + 0j)
    )
    result = fifo.read_batch(serial, 1, fifo.Scan(1_000_000, 500_000, 2), calibration)
    assert result[0]["s11"] == pytest.approx([0.41, 0.2])
    assert result[0]["s11_calibrated"] == pytest.approx([0.105, 0.1])


def test_classification_reports_outliers_invalid_and_ambiguous():
    current = {"initial": [
        {"index": 0, "s11_calibrated": [10, 0]},
        {"index": 1, "s11_calibrated": [0, 0]},
        {"index": 99, "s11_calibrated": [0, 0]},
    ] + [{"index": 0, "s11_calibrated": [10, 0]}] * 18}
    result = fifo.classify_switch(current, reference(10), reference(0))
    assert [row["classification"] for row in result[:3]] == ["ok", "outlier", "invalid"]
    ambiguous = fifo.classify_switch(current, reference(10), reference(10))
    assert ambiguous[0]["classification"] == "ambiguous"


def test_classification_uses_five_sigma_plus_absolute_tolerance():
    target = reference(10)
    means, sigmas = fifo.references_for(target)
    assert means[0] == pytest.approx(10)
    assert sigmas[0] == pytest.approx((30 * 0.01**2 / 29) ** 0.5)
    threshold = 5 * sigmas[0] + 0.01
    measurement = {"initial": [
        {"index": 0, "s11_calibrated": [10 + distance, 0]}
        for distance in ([threshold - 0.0001, threshold + 0.0001] + [0] * 19)
    ]}
    result = fifo.classify_switch(measurement, target, reference(0))
    assert [row["classification"] for row in result[:2]] == ["ok", "outlier"]
    assert result[0]["threshold"] == pytest.approx(threshold)


def test_absolute_tolerance_is_included_in_range_separation():
    measurement = {"initial": [{"index": 0, "s11_calibrated": [10.115, 0]}]}
    result = fifo.classify_switch(measurement, reference(10.115), reference(10), positions=1)
    assert result[0]["classification"] == "ambiguous"


def test_end_control_uses_same_absolute_tolerance():
    drift = fifo.control_drift(reference(10), reference(10.055))
    assert all(row["above_5sigma"] is True for row in drift)
    assert all(row["above_threshold"] is False for row in drift)
    assert all(row["threshold"] == pytest.approx(5 * row["sigma"] + 0.01) for row in drift)
    assert all(row["above_threshold"] is True
               for row in fifo.control_drift(reference(10), reference(10.07)))


def test_zero_sigma_is_not_reported_as_success():
    target = reference(10)
    for row in target["reference_records"]:
        row["s11_calibrated"] = [10 + row["index"], 0]
    measurement = {"initial": [{"index": 0, "s11_calibrated": [10, 0]}] * fifo.POSITIONS}
    assert fifo.classify_switch(measurement, target, reference(0))[0]["classification"] == "zero_sigma"


def test_histogram_excludes_unobservable_and_invalid_values(tmp_path):
    rows = [
        ("good_to_shifted", [{"classification": value}] * fifo.POSITIONS)
        for value in ("ok", "outlier", "invalid", "ambiguous")
    ]
    path = tmp_path / "histogram.csv"
    fifo.write_histogram(path, rows)
    with path.open(newline="", encoding="utf-8") as file:
        table = list(csv.DictReader(file))
    assert len(table) == 63
    assert table[0] == {
        "direction": "all", "position": "0", "ok": "1", "outlier": "1", "invalid": "1",
        "ambiguous": "1", "zero_sigma": "0", "outlier_percent": "50.0",
    }


def test_zero_forward_is_saved_as_invalid_without_losing_raw_record():
    raw = pack("<iiiiiihxxxxxx", 0, 0, 1, 2, 0, 0, 1)
    assert fifo.decode_records(raw) == [{"index": 1, "s11": None, "raw_hex": raw.hex()}]


@pytest.mark.parametrize(("model", "discarded"), [("saa2-v2", 6), ("v2-plus4", 0)])
def test_test_run_saves_references_controls_and_both_directions(
    tmp_path, monkeypatch, calibration, model, discarded
):
    serial = MagicMock()
    monkeypatch.setattr(fifo, "BrowserSerial", lambda *_: serial)
    monkeypatch.setattr(fifo, "initialize", lambda _: None)
    left = reference(0)
    right = reference(10)
    left_measure = {
        "start_hz": 1_000_000, "step_hz": 10_000, "points": 2,
        "initial": [{"index": 0, "s11_calibrated": [0, 0]}] * fifo.POSITIONS,
    }
    right_measure = {
        **left_measure, "start_hz": 1_100_000,
        "initial": [{"index": 0, "s11_calibrated": [10, 0]}] * fifo.POSITIONS,
    }
    measure = MagicMock(side_effect=[left_measure, right_measure, left_measure, right_measure, left_measure])
    monkeypatch.setattr(fifo, "measure_switch", measure)
    monkeypatch.setattr(fifo, "collect_reference", MagicMock(side_effect=[left, right, right, left]))

    fifo.run_fifo_test(MagicMock(), 0, fifo.Scan(1_000_000, 10_000, 2), model, tmp_path, 2,
                       calibration, "sol.json")

    lines = [json.loads(line) for line in (tmp_path / f"{model}.jsonl").read_text().splitlines()]
    assert [entry["type"] for entry in lines] == ["metadata", "baseline", "baseline", "switch",
                                                   "switch", "control", "control"]
    assert [entry["direction"] for entry in lines[3:5]] == ["shifted_to_good", "good_to_shifted"]
    assert lines[0]["absolute_s11_tolerance"] == 0.01
    assert lines[0]["discarded_points"] == discarded
    assert lines[3]["measurement"] == left_measure
    assert (tmp_path / f"{model}.csv").is_file()
    assert (tmp_path / f"{model}.svg").is_file()
    assert all(entry.kwargs["model_key"] == model for entry in measure.call_args_list)
    serial.close.assert_called_once()

    report = fifo.write_report(tmp_path, {model}, 2, 0).read_text()
    assert "Laufstatus: **vollständig**" in report
    assert "Auffälligkeitsschwelle: **5σ + 0.01**" in report
    assert f"{discarded} FIFO-Datensätze" in report
    assert "Auffällig: 0 / 42" in report
    assert f"Nach der Verwerfungsgrenze: 0 / {(21 - discarded) * 2}" in report
    assert "1 good → shifted, 1 shifted → good" in report
    assert "Start 1000000 Hz, Schritt 10000 Hz, 2 Punkte" in report
    assert "Endkontrolle good: 0 / 2" in report
    assert f"![Histogramm]({model}.svg)" in report


def test_report_distinguishes_h4_and_marks_incomplete_and_missing_measurements(tmp_path):
    entries = [
        {"type": "metadata", "calibration_file": "h4.json", "discarded_points": 0},
        {"type": "switch", "direction": "shifted_to_good",
         "measurement": {"start_hz": 1_000_000, "step_hz": 1000, "points": 5},
         "classification": [
             {"classification": value}
             for value in ("ok", "outlier", "invalid", "ambiguous", "zero_sigma")
         ]},
    ]
    (tmp_path / "nanovna-h4.jsonl").write_text(
        "".join(json.dumps(entry) + "\n" for entry in entries)
    )

    report = fifo.write_report(tmp_path, {"nanovna-h4", "v2-plus4"}, 40, 130).read_text()

    assert "ABGEBROCHEN / FEHLER" in report
    assert "Auffälligkeitsschwelle: **5σ + 0**" in report
    assert "Messstatus: **UNVOLLSTÄNDIG**; 1 / 40" in report
    assert "0 Scanpunkte" in report
    assert "**Kein FIFO-Test:**" in report
    assert "Auffällig: 1 / 2" in report
    assert "| 1 | 1 / 1 | 100.00 %" in report
    assert "| 2 | 0 / 0 | nicht auswertbar | 1 | 0 | 0 |" in report
    assert "| 3 | 0 / 0 | nicht auswertbar | 0 | 1 | 0 |" in report
    assert "| 4 | 0 / 0 | nicht auswertbar | 0 | 0 | 1 |" in report
    assert "## v2-plus4\n\n**Nicht gemessen" in report
    assert "Nach der Verwerfungsgrenze" not in report
    assert "![Histogramm]" not in report


@pytest.mark.parametrize("outcome", [0, 1, KeyboardInterrupt()])
def test_main_automatically_writes_report_and_preserves_exit_code(tmp_path, monkeypatch, outcome):
    monkeypatch.setattr(fifo, "ROOT", tmp_path)
    monkeypatch.setattr("sys.argv", ["fifo-test", "--device", "nanovna-h4", "--cycles", "2"])
    monkeypatch.setattr(fifo, "ThreadingHTTPServer", MagicMock())
    monkeypatch.setattr(fifo.threading, "Thread", MagicMock())
    run = MagicMock(side_effect=outcome) if isinstance(outcome, BaseException) else MagicMock(
        return_value=outcome
    )
    monkeypatch.setattr(fifo, "run_browser", run)

    result = fifo.main()

    assert result == (130 if isinstance(outcome, BaseException) else outcome)
    reports = list((tmp_path / "test_data_output").glob("*/rapport.md"))
    assert len(reports) == 1
    assert "## nanovna-h4" in reports[0].read_text()
    assert "Nicht gemessen" in reports[0].read_text()
