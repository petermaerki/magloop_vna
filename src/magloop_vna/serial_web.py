"""Async serial port for the browser (pyodide) on top of the Web Serial API.

All traffic is logged to ``SERIAL_LOG`` (see ``serial_log.py``), which allows
to sniff what is exchanged with the VNA.

Specification: https://wicg.github.io/serial/
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

try:
    from js import Object
    from pyodide.ffi import to_js
except ImportError:
    class Object:
        @staticmethod
        def fromEntries(entries: Any) -> Any:
            return dict(entries)

    def to_js(value: Any, **kwargs: Any) -> Any:
        if isinstance(value, bytes):
            return value
        return value

from .serial_log import SERIAL_LOG, SerialLog


class WebSerial:
    def __init__(self, port: Any, serial_log: SerialLog = SERIAL_LOG) -> None:
        """'port' is the SerialPort returned by 'navigator.serial.requestPort()'."""
        self._port = port
        self._log = serial_log
        self._rx: asyncio.Queue[bytes] = asyncio.Queue()
        self._buffer = bytearray()
        self._reader: Any = None
        self._read_task: asyncio.Task[None] | None = None

    async def open(self, baudrate: int = 115200) -> None:
        await self._port.open(
            to_js({"baudRate": baudrate}, dict_converter=Object.fromEntries)
        )
        self._log.comment(f"open baudrate={baudrate}")
        self._reader = self._port.readable.getReader()
        self._read_task = asyncio.ensure_future(self._read_loop())

    async def _read_loop(self) -> None:
        try:
            while True:
                result = await self._reader.read()
                if result.done:
                    return
                data: bytes = result.value.to_bytes()
                self._log.rx(data)
                self._rx.put_nowait(data)
        except Exception as e:  # noqa: BLE001 - for example: device unplugged
            self._log.comment(f"read error: {e}")

    async def read_exactly(self, size: int, timeout: float = 3.0) -> bytes:
        """Wait for 'size' bytes. Raises TimeoutError if they do not arrive in time."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while len(self._buffer) < size:
            chunk = await asyncio.wait_for(self._rx.get(), deadline - loop.time())
            self._buffer += chunk
        data = bytes(self._buffer[:size])
        del self._buffer[:size]
        return data

    async def write(self, data: bytes) -> None:
        writer = self._port.writable.getWriter()
        try:
            await writer.write(to_js(data))
            self._log.tx(data)
        finally:
            writer.releaseLock()

    async def close(self) -> None:
        try:
            if self._reader is not None:
                try:
                    await self._reader.cancel()
                finally:
                    try:
                        if self._read_task is not None:
                            self._read_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await self._read_task
                    finally:
                        self._reader.releaseLock()
        finally:
            self._reader = None
            self._read_task = None
            await self._port.close()
        self._log.comment("close")
