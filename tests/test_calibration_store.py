import json
import shutil
from pathlib import Path

import pytest
from resources.calibration_store import (
    decode_calibration_file,
    decode_measurement,
    decode_text,
    encode_calibration_file,
    encode_measurement,
    encode_text,
)
from resources.calibration_sweep import CalibrationMeasurement


def test_s1p_prefix_and_description_survive_browser_reload() -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome or Chromium is required for IndexedDB tests")
    resources = Path(__file__).resolve().parents[1] / "resources"
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True, executable_path=chrome)
        page = browser.new_page(timezone_id="Europe/Zurich")
        page.goto((resources / "page_vna.html").as_uri())
        page.add_script_tag(path=str(resources / "calibration_store.js"))
        page.clock.set_fixed_time("2026-12-25T09:19:00Z")
        assert page.evaluate("calibrationFiles.suggestS1pPrefix('zoom', '1p9')") == (
            "20261225_1019_zoom_1p9MHz_"
        )
        assert page.evaluate("calibrationFiles.suggestS1pPrefix('fine', '')") == "20261225_1019_fine_"
        page.evaluate("calibrationStore.saveSetting('fine_scan_filename', 'antenna xy')")
        page.reload()
        page.add_script_tag(path=str(resources / "calibration_store.js"))
        assert page.evaluate("calibrationStore.loadSetting('fine_scan_filename')") == "antenna xy"
        browser.close()


def test_measurement_and_text_round_trip_separately() -> None:
    measurement = CalibrationMeasurement((100_000, 100_000_000), (-0.8 + 0.1j,) * 2)
    record = json.loads(encode_measurement(measurement))
    assert set(record) == {"version", "frequencies_hz", "s11_raw"}
    assert record["s11_raw"][0] == [-0.8, 0.1]
    assert decode_measurement(json.dumps(record)) == measurement
    assert decode_text(encode_text("")) == ""
    assert decode_text(encode_text("feedpoint")) == "feedpoint"


@pytest.mark.parametrize(
    "modify",
    [
        lambda record: record.update(version=2),
        lambda record: record.update(frequencies_hz=[1, 1]),
        lambda record: record.update(s11_raw=[[0, 0]]),
        lambda record: record["s11_raw"].__setitem__(0, [float("nan"), 0]),
    ],
)
def test_invalid_measurement_is_rejected(modify) -> None:
    measurement = CalibrationMeasurement((1, 3), (-1 + 0j,) * 2)
    record = json.loads(encode_measurement(measurement))
    modify(record)
    with pytest.raises(ValueError):
        decode_measurement(json.dumps(record))


def test_invalid_text_is_rejected() -> None:
    with pytest.raises(ValueError):
        decode_text('{"version":1,"text":null}')


def calibration_file_record() -> dict:
    measurements = {
        "short": CalibrationMeasurement((100_000, 100_000_000), (-0.8 + 0.1j,) * 2),
        "open": CalibrationMeasurement((100_000, 100_000_000), (0.9 - 0.1j,) * 2),
        "load": CalibrationMeasurement((100_000, 100_000_000), (0.02 + 0.01j,) * 2),
    }
    return json.loads(
        encode_calibration_file(
            measurements,
            "antenna feedpoint",
            vna_identity={
                "model": "S-A-A-2 / NanoVNA V2",
                "serial_number": "1234-5678",
            },
        )
    )


@pytest.mark.parametrize("text", ["antenna feedpoint", ""])
def test_complete_calibration_file_round_trip(text) -> None:
    record = calibration_file_record()
    record["text"] = text
    measurements, restored_text = decode_calibration_file(json.dumps(record))
    exported = json.loads(
        encode_calibration_file(
            measurements,
            restored_text,
            vna_identity=record["vna_identity"],
        )
    )
    assert exported == record
    assert set(exported["standards"]) == {"short", "open", "load"}
    assert measurements["short"].s11_raw == (-0.8 + 0.1j,) * 2
    assert measurements["open"].frequencies_hz == (100_000, 100_000_000)
    assert restored_text == text


@pytest.mark.parametrize(
    "modify",
    [
        lambda r: r.update(version=1),
        lambda r: r.update(text=None),
        lambda r: r["standards"].pop("load"),
        lambda r: r["standards"]["load"].update(frequencies_hz=[100_001, 100_000_000]),
        lambda r: r["standards"]["open"].update(s11_raw=[[float("nan"), 0]] * 2),
        lambda r: r["standards"].update(open=r["standards"]["short"]),
        lambda r: r.pop("vna_identity"),
    ],
)
def test_invalid_complete_file_is_rejected(modify) -> None:
    record = calibration_file_record()
    modify(record)
    with pytest.raises(ValueError):
        decode_calibration_file(json.dumps(record))


def test_file_export_requires_all_standards() -> None:
    with pytest.raises(ValueError, match="requires SHORT, OPEN and LOAD"):
        encode_calibration_file({}, "feedpoint")


def test_calibration_file_requires_vna_identity() -> None:
    record = calibration_file_record()
    measurements = {
        name: decode_measurement(json.dumps(record["standards"][name]))
        for name in ("short", "open", "load")
    }
    identity = {
        "model": "S-A-A-2 / NanoVNA V2",
        "serial_number": "1234-5678",
    }

    exported = json.loads(
        encode_calibration_file(
            measurements,
            "antenna feedpoint",
            vna_identity=identity,
        )
    )

    assert exported["vna_identity"] == identity
    assert decode_calibration_file(json.dumps(exported)) == (
        measurements,
        "antenna feedpoint",
    )

    with pytest.raises(ValueError, match="requires a VNA identity"):
        encode_calibration_file(measurements, "antenna feedpoint")

    with pytest.raises(
        ValueError, match="requires a VNA model, serial number or calibration ID"
    ):
        encode_calibration_file(
            measurements,
            "antenna feedpoint",
            vna_identity={"model": " ", "serial_number": None},
        )
