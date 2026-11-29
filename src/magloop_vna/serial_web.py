"""Async serial port for the browser (pyodide) on top of the Web Serial API.

All traffic is logged to ``SERIAL_LOG`` (see ``serial_log.py``), which allows
to sniff what is exchanged with the VNA.

Specification: https://wicg.github.io/serial/
"""

from __future__ import annotations

import asyncio
from typing import Any

from js import Object
from pyodide.ffi import to_js

from .serial_log import SERIAL_LOG, SerialLog


class WebSerial:
    def __init__(self, port: Any, serial_log: SerialLog = SERIAL_LOG) -> None:
        """'port' is the SerialPort returned by 'navigator.serial.requestPort()'."""
        self._port = port
        self._log = serial_log
        self._rx: asyncio.Queue[bytes] = asyncio.Queue()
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

    async def read(self) -> bytes:
        """Wait for the next chunk of received data."""
        return await self._rx.get()

    async def write(self, data: bytes) -> None:
        writer = self._port.writable.getWriter()
        try:
            await writer.write(to_js(data))
            self._log.tx(data)
        finally:
            writer.releaseLock()

    async def close(self) -> None:
        if self._reader is not None:
            await self._reader.cancel()
            if self._read_task is not None:
                await self._read_task
            self._reader.releaseLock()
            self._reader = None
        await self._port.close()
        self._log.comment("close")
