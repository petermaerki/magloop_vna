"""VNA connection diagnostics and export formatting for the page."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from resources.build_info import BUILD_ID

VNA_INFO_TITLE = "magloop_vna HB9ISP VNA info"


def utc_timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def create_diagnostic_report(
    user_agent: str | None,
    web_serial_supported: bool,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "application": {"name": "magloop_vna", "version": "0.1.0", "build": BUILD_ID},
        "browser": {
            "user_agent": user_agent,
            "web_serial_supported": web_serial_supported,
        },
        "connection": {
            "status": "requesting",
            "description": None,
            "usb_vendor_id": None,
            "usb_product_id": None,
            "currently_connected": False,
        },
        "device_identity": None,
        "support_status": None,
        "warnings": [],
        "errors": [],
    }


def record_error(report: dict[str, Any], stage: str, message: str) -> None:
    errors = report["errors"]
    errors.append(
        {"timestamp_utc": utc_timestamp(), "stage": stage, "message": message}
    )
    del errors[:-30]


def record_warning(report: dict[str, Any], message: str) -> None:
    report["warnings"].append(message)


def serialize_diagnostic_report(
    report: dict[str, Any],
    currently_connected: bool,
    known_device_profiles: Sequence[Any],
) -> tuple[str, str]:
    exported_report = json.loads(json.dumps(report))
    exported_report["title"] = VNA_INFO_TITLE
    exported_report["exported_at_utc"] = utc_timestamp()
    exported_report["connection"]["currently_connected"] = currently_connected
    exported_report["known_device_profiles"] = [
        asdict(profile) for profile in known_device_profiles
    ]
    data = json.dumps(exported_report, indent=2, ensure_ascii=False)
    support = exported_report.get("support_status") or {}
    protocol = support.get("protocol_family", "VNA")
    filename = f"{VNA_INFO_TITLE} {protocol.replace('-', '_')}"
    return data, filename
