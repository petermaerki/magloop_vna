"""Transport-neutral asynchronous VNA interface and result types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class VnaCapabilities:
    minimum_frequency_hz: int | None = None
    maximum_frequency_hz: int | None = None
    maximum_points: int | None = None
    supported_points: tuple[int, ...] | None = None
    requires_usb_mode_exit_after_sweep: bool = False


@dataclass(frozen=True)
class DeviceInfo:
    model: str
    protocol: str
    firmware_version: str | None
    serial_number: str | None
    model_key: str | None = None
    variant: int | None = None
    protocol_version: int | None = None
    hardware_revision: str | None = None
    capabilities: VnaCapabilities = field(default_factory=VnaCapabilities)

    @property
    def protocol_family(self) -> str:
        return self.protocol

    @property
    def firmware(self) -> str | None:
        return self.firmware_version


@dataclass(frozen=True)
class SweepResult:
    frequency_hz: tuple[int, ...]
    s11_raw: tuple[complex, ...]

    def __post_init__(self) -> None:
        if not self.frequency_hz or len(self.frequency_hz) != len(self.s11_raw):
            raise ValueError("Sweep frequencies and S11 values must have equal non-zero lengths")
        if any(
            current <= previous
            for previous, current in zip(
                self.frequency_hz, self.frequency_hz[1:], strict=False
            )
        ):
            raise ValueError("Sweep frequencies must be strictly increasing")


class AsyncSerialIO(Protocol):
    async def write(self, data: bytes) -> None: ...

    async def read_exactly(self, size: int, timeout: float = 3.0) -> bytes: ...


class AsyncSerialTransport(AsyncSerialIO, Protocol):
    async def close(self) -> None: ...


class VnaDevice(Protocol):
    @property
    def info(self) -> DeviceInfo: ...

    async def initialize(self) -> str: ...

    async def sweep(
        self,
        *,
        start_hz: int,
        stop_hz: int,
        points: int,
        timeout_s: float | None = None,
    ) -> SweepResult: ...

    async def close(self) -> None: ...
