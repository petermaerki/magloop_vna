"""Serialize calibration raw measurements for browser storage and JSON files."""

import json
import math
from collections.abc import Mapping

from resources.calibration_sweep import CalibrationMeasurement
from resources.sol_calibration import calculate_sol, validate_measurement

STANDARDS = ("short", "open", "load")


def _read_record(data: str, *, version: int = 1) -> dict:
    try:
        record = json.loads(data)
    except (TypeError, json.JSONDecodeError) as e:
        raise ValueError("Invalid calibration JSON") from e
    if (
        not isinstance(record, dict)
        or type(record.get("version")) is not int
        or record["version"] != version
    ):
        raise ValueError("Unsupported calibration record")
    return record


def _validate_vna_identity(identity: object) -> None:
    if not isinstance(identity, dict):
        raise ValueError("Calibration file requires a VNA identity")
    model = identity.get("model")
    serial_number = identity.get("serial_number")
    calibration_id = identity.get("calibration_id")
    if (
        (model is not None and not isinstance(model, str))
        or (serial_number is not None and not isinstance(serial_number, str))
        or (calibration_id is not None and not isinstance(calibration_id, str))
        or not (
            (isinstance(model, str) and model.strip())
            or (isinstance(serial_number, str) and serial_number.strip())
            or (isinstance(calibration_id, str) and calibration_id.strip())
        )
    ):
        raise ValueError(
            "Calibration file requires a VNA model, serial number or calibration ID"
        )


def encode_measurement(measurement: CalibrationMeasurement) -> str:
    validate_measurement(measurement)
    data = json.dumps(
        {
            "version": 1,
            "frequencies_hz": measurement.frequencies_hz,
            "s11_raw": [[value.real, value.imag] for value in measurement.s11_raw],
        },
        allow_nan=False,
        separators=(",", ":"),
    )
    decode_measurement(data)
    return data


def _decode_measurement(entry: dict, name: str) -> CalibrationMeasurement:
    if not isinstance(entry, dict):
        raise ValueError(f"Invalid {name} measurement")
    frequencies = entry.get("frequencies_hz")
    values = entry.get("s11_raw")
    if (
        not isinstance(frequencies, list)
        or not isinstance(values, list)
        or not 2 <= len(frequencies) <= 10_000
        or len(frequencies) != len(values)
        or any(type(f) is not int or not 0 < f < 2**64 for f in frequencies)
    ):
        raise ValueError(f"Invalid {name} frequency grid")
    complex_values = []
    for pair in values:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError(f"Invalid {name} S11 value")
        try:
            if any(type(x) not in (int, float) or not math.isfinite(x) for x in pair):
                raise ValueError(f"Invalid {name} S11 value")
            complex_values.append(complex(*pair))
        except OverflowError as e:
            raise ValueError(f"Invalid {name} S11 value") from e
    measurement = CalibrationMeasurement(tuple(frequencies), tuple(complex_values))
    validate_measurement(measurement)
    return measurement


def decode_measurement(data: str) -> CalibrationMeasurement:
    return _decode_measurement(_read_record(data), "calibration")


def encode_text(text: str) -> str:
    if not isinstance(text, str):
        raise ValueError("Invalid calibration text")
    return json.dumps({"version": 1, "text": text}, separators=(",", ":"))


def decode_text(data: str) -> str:
    text = _read_record(data).get("text")
    if not isinstance(text, str):
        raise ValueError("Invalid calibration text")
    return text


def encode_calibration_file(
    measurements: Mapping[str, CalibrationMeasurement],
    text: str,
    *,
    vna_identity: Mapping[str, object] | None = None,
    metadata: Mapping[str, str] | None = None,
) -> str:
    if set(measurements) != set(STANDARDS):
        raise ValueError("A calibration file requires SHORT, OPEN and LOAD")
    if vna_identity is None:
        raise ValueError("Calibration file requires a VNA identity")
    identity = dict(vna_identity)
    _validate_vna_identity(identity)
    record: dict[str, object] = {}
    if metadata is not None:
        record["metadata"] = dict(metadata)
    record.update({
        "version": 2,
        "text": text,
        "standards": {
            name: json.loads(encode_measurement(measurements[name]))
            for name in STANDARDS
        },
        "vna_identity": identity,
    })
    data = json.dumps(record, allow_nan=False, indent=2)
    decode_calibration_file(data)
    return data


def decode_calibration_file(
    data: str,
) -> tuple[dict[str, CalibrationMeasurement], str]:
    record = _read_record(data, version=2)
    _validate_vna_identity(record.get("vna_identity"))
    standards = record.get("standards")
    if not isinstance(standards, dict) or set(standards) != set(STANDARDS):
        raise ValueError("A calibration file requires SHORT, OPEN and LOAD")
    text = record.get("text")
    if not isinstance(text, str):
        raise ValueError("Invalid calibration text")
    measurements = {
        name: decode_measurement(json.dumps(standards[name])) for name in STANDARDS
    }
    calculate_sol(
        measurements["short"], measurements["open"], measurements["load"]
    )
    return measurements, text
