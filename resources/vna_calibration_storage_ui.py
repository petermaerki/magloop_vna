"""VNA calibration browser storage and restoration for the page."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from resources.calibration_store import (
    STANDARDS,
    decode_measurement,
    decode_text,
    encode_measurement,
    encode_text,
)
from resources.calibration_sweep import CalibrationMeasurement


class VnaCalibrationStorageUi:
    def __init__(
        self,
        document: Any,
        window: Any,
        measurements: dict[str, CalibrationMeasurement],
        *,
        get_device_id: Callable[[], str | None],
        get_text_dirty: Callable[[], bool],
        set_text_dirty: Callable[[bool], None],
        get_text_revision: Callable[[], int],
        get_pending_file: Callable[[], dict[str, CalibrationMeasurement] | None],
        set_pending_file: Callable[[dict[str, CalibrationMeasurement] | None], None],
        update_standard_controls: Callable[[], None],
        update_sol_calibration: Callable[[], None],
    ) -> None:
        self.document = document
        self.window = window
        self.measurements = measurements
        self.get_device_id = get_device_id
        self.get_text_dirty = get_text_dirty
        self.set_text_dirty = set_text_dirty
        self.get_text_revision = get_text_revision
        self.get_pending_file = get_pending_file
        self.set_pending_file = set_pending_file
        self.update_standard_controls = update_standard_controls
        self.update_sol_calibration = update_sol_calibration
        self.revisions: dict[tuple[str, str], int] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.errors: dict[tuple[str, str], str] = {}

    def storage_status(self, text: str) -> None:
        self.document.getElementById("calibration_storage_status").innerText = text

    def report_storage_status(self, identity: str, text: str) -> None:
        errors = [
            message
            for (device, _), message in self.errors.items()
            if device == identity
        ]
        self.storage_status(" ".join((text, *errors)))

    def queue_storage(self, part: str, data: str | None) -> None:
        identity = self.get_device_id()
        if identity is None:
            self.storage_status("Calibration not stored: device ID is unavailable.")
            return
        key = (identity, part)
        revision = self.revisions.get(key, 0) + 1
        self.revisions[key] = revision
        previous = self.tasks.get(identity)
        self.report_storage_status(
            identity, f"{part.upper()}: {'deleting' if data is None else 'saving'}..."
        )
        self.tasks[identity] = asyncio.create_task(
            self.write_storage(identity, part, revision, data, previous)
        )

    async def write_storage(
        self,
        identity: str,
        part: str,
        revision: int,
        data: str | None,
        previous: asyncio.Task[None] | None,
    ) -> None:
        if previous is not None:
            await previous
        if self.revisions.get((identity, part)) != revision:
            return
        try:
            if data is None:
                await self.window.calibrationStore.remove(identity, part)
            else:
                await self.window.calibrationStore.save(identity, part, data)
        except Exception as error:
            message = f"{part.upper()} storage failed: {type(error).__name__}: {error}"
            message += ". The previous value may still be stored."
            print(message)
            self.errors[(identity, part)] = message
            if (
                self.get_device_id() == identity
                and self.revisions.get((identity, part)) == revision
            ):
                self.report_storage_status(identity, "")
            return
        self.errors.pop((identity, part), None)
        if (
            self.get_device_id() == identity
            and self.revisions.get((identity, part)) == revision
        ):
            self.report_storage_status(
                identity,
                f"{part.upper()} {'deleted' if data is None else 'saved'} in this browser.",
            )

    def set_standard_saved(self, name: str) -> None:
        self.document.getElementById(f"prototype_{name}").checked = True
        self.document.getElementById(f"{name}_show_label").hidden = False
        self.update_standard_controls()

    async def restore(self, identity: str | None) -> None:
        if identity is None:
            self.storage_status("Calibration not loaded: device ID is unavailable.")
            return
        pending_file = self.get_pending_file()
        if pending_file is not None and self.get_device_id() == identity:
            self.measurements.clear()
            self.measurements.update(pending_file)
            self.set_pending_file(None)
            for name in STANDARDS:
                self.queue_storage(name, encode_measurement(self.measurements[name]))
            self.queue_storage(
                "text",
                encode_text(self.document.getElementById("calibration_text").value),
            )
            self.set_text_dirty(False)
            self.update_sol_calibration()
            self.update_standard_controls()
            return
        self.storage_status("Loading saved calibration...")
        text_revision = self.get_text_revision()
        previous = self.tasks.get(identity)
        if previous is not None:
            await previous
        loaded = False
        errors = []
        for part in (*STANDARDS, "text"):
            try:
                if part == "text" and self.get_text_dirty():
                    continue
                data = await self.window.calibrationStore.load(identity, part)
                if data is None or data == "":
                    continue
                if part == "text":
                    if (
                        self.get_text_dirty()
                        or self.get_text_revision() != text_revision
                    ):
                        continue
                    self.document.getElementById("calibration_text").value = (
                        decode_text(data)
                    )
                else:
                    self.measurements[part] = decode_measurement(data)
                    self.set_standard_saved(part)
                loaded = True
            except Exception as error:
                errors.append(f"{part.upper()}: {type(error).__name__}: {error}")
        self.update_sol_calibration()
        if errors:
            message = "Calibration could not be fully loaded: " + "; ".join(errors)
            print(message)
            self.report_storage_status(identity, message)
        else:
            self.report_storage_status(
                identity,
                "Calibration loaded from this browser."
                if loaded
                else "No saved calibration for this VNA.",
            )
        if self.get_text_dirty() and self.get_device_id() == identity:
            self.queue_storage(
                "text",
                encode_text(self.document.getElementById("calibration_text").value),
            )
            self.set_text_dirty(False)
