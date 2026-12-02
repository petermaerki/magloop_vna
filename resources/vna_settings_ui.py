"""VNA page settings validation and browser persistence."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from typing import Any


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

    def report_errors(self) -> None:
        self.document.getElementById("settings_storage_status").innerText = " ".join(
            self.errors.values()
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
            await self.window.calibrationStore.saveSetting(name, value)
        except Exception as error:
            message = f"{name} storage failed: {type(error).__name__}: {error}"
            print(message)
            self.errors[name] = message
        else:
            self.errors.pop(name, None)
        self.report_errors()

    async def restore(self) -> None:
        for name in ("diagram_width", "target_resonance"):
            if self.edits.get(name, 0):
                continue
            try:
                value = await self.window.calibrationStore.loadSetting(name)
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
