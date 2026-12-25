"""VNA page settings validation and browser persistence."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from typing import Any

from resources import constants

# Keep the existing IndexedDB key so saved preferences survive the rename.
_STORAGE_KEYS = {"pause_between_good_scans": "pause_between_scans"}


class VnaSettingsUi:
    def __init__(
        self,
        document: Any,
        window: Any,
        set_target_resonance: Callable[[float], None],
    ) -> None:
        self.document = document
        self.window = window
        self.set_target_resonance = set_target_resonance
        self.edits: dict[str, int] = {}
        self.revisions: dict[str, int] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.errors: dict[str, str] = {}
        self.step_ratio_initial = constants.STEP_RATIO_INITIAL
        self.good_pts = constants.GOOD_PTS
        self.pause_between_good_scans = constants.PAUSE_BETWEEN_GOOD_SCANS_MS

    def validate(self, name: str, value: str) -> None:
        if not isinstance(value, str):
            raise ValueError("Expected a numeric string")
        if name == "diagram_width":
            if int(value) <= 0:
                raise ValueError("Width must be a positive whole number")
        elif name == "target_resonance":
            frequency = float(value)
            if not math.isfinite(frequency) or frequency <= 0 or not math.isfinite(frequency * 1e6):
                raise ValueError("Target resonance must be a positive finite number")
        elif name == "step_ratio_initial":
            message = (
                f"STEP_RATIO_INITIAL must be between {constants.MIN_STEP_RATIO} and {constants.MAX_STEP_RATIO}"
            )
            try:
                ratio = float(value)
            except ValueError as error:
                raise ValueError(message) from error
            if not math.isfinite(ratio) or not constants.MIN_STEP_RATIO <= ratio <= constants.MAX_STEP_RATIO:
                raise ValueError(message)
        elif name == "good_pts":
            message = (
                f"GOOD_PTS must be a whole number between {constants.GOOD_PTS_MIN} and {constants.GOOD_PTS_MAX}"
            )
            try:
                points = float(value)
            except ValueError as error:
                raise ValueError(message) from error
            if (
                not math.isfinite(points)
                or not points.is_integer()
                or not constants.GOOD_PTS_MIN <= points <= constants.GOOD_PTS_MAX
            ):
                raise ValueError(message)
        elif name == "pause_between_good_scans":
            message = (
                "PAUSE_BETWEEN_GOOD_SCANS must be a whole number between 0 and "
                f"{constants.MAX_PAUSE_BETWEEN_GOOD_SCANS_MS} ms"
            )
            try:
                pause = float(value)
            except ValueError as error:
                raise ValueError(message) from error
            if (
                not math.isfinite(pause)
                or not pause.is_integer()
                or not 0 <= pause <= constants.MAX_PAUSE_BETWEEN_GOOD_SCANS_MS
            ):
                raise ValueError(message)
        elif name == "fine_scan_filename":
            pass
        else:
            raise ValueError(f"Unknown setting: {name}")

    def apply(self, name: str, value: str) -> None:
        self.validate(name, value)
        field = self.document.getElementById(name)
        if field.value != value:
            field.value = value
        if name == "diagram_width":
            self.document.getElementById("smith_chart").style.width = f"{int(value)}px"
        elif name == "target_resonance":
            self.set_target_resonance(float(value))
        elif name == "step_ratio_initial":
            self.step_ratio_initial = float(value)
        elif name == "good_pts":
            self.good_pts = int(float(value))
        elif name == "pause_between_good_scans":
            self.pause_between_good_scans = int(float(value))

    def report_errors(self) -> None:
        self.document.getElementById("settings_storage_status").innerText = " ".join(
            self.errors.values()
        )
        self.document.getElementById("fine_scan_filename_storage_status").innerText = (
            self.errors.get("fine_scan_filename", "")
        )

    def queue_storage(self, name: str, value: str) -> None:
        revision = self.revisions.get(name, 0) + 1
        self.revisions[name] = revision
        previous = self.tasks.get(name)
        self.tasks[name] = asyncio.create_task(
            self.write_storage(name, value, revision, previous)
        )

    async def write_storage(
        self,
        name: str,
        value: str,
        revision: int,
        previous: asyncio.Task[None] | None,
    ) -> None:
        if previous is not None:
            await previous
        if self.revisions.get(name) != revision:
            return
        try:
            await self.window.calibrationStore.saveSetting(_STORAGE_KEYS.get(name, name), value)
        except Exception as error:
            message = f"{name} storage failed: {type(error).__name__}: {error}"
            print(message)
            self.errors[name] = message
        else:
            self.errors.pop(name, None)
        self.report_errors()

    async def restore(
        self,
        names: tuple[str, ...] = (
            "diagram_width", "target_resonance", "step_ratio_initial", "good_pts",
            "pause_between_good_scans", "fine_scan_filename",
        ),
    ) -> None:
        for name in names:
            if self.edits.get(name, 0):
                continue
            try:
                value = await self.window.calibrationStore.loadSetting(_STORAGE_KEYS.get(name, name))
                if self.edits.get(name, 0):
                    continue
                if value is not None and value != "":
                    self.apply(name, value)
            except Exception as error:
                if self.edits.get(name, 0):
                    continue
                message = f"{name} could not be loaded: {type(error).__name__}: {error}"
                print(message)
                self.errors[name] = message
            else:
                self.errors.pop(name, None)
            self.report_errors()
