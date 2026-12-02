"""Browser-port connection retries for the VNA page."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from resources.vna_backend import UnsupportedVnaProtocolError

from magloop_vna.vna import AsyncSerialTransport, VnaDevice

MAX_CONNECT_ATTEMPTS = 3
CONNECT_RETRY_DELAY_S = 0.25
CONNECT_PORT_OPEN_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class VnaConnectionResult:
    device: VnaDevice | None
    attempts_made: int


async def open_and_identify_vna(
    port: Any,
    *,
    create_transport: Callable[[Any], AsyncSerialTransport],
    prepare_identification: Callable[[], Awaitable[None]],
    identify: Callable[[AsyncSerialTransport], Awaitable[VnaDevice]],
    on_port_open: Callable[[], None],
    on_attempt_failed: Callable[[int, str, Exception, bool], None],
    on_transport_closed: Callable[[], None],
    on_close_failed: Callable[[Exception], None],
) -> VnaConnectionResult:
    for attempt in range(1, MAX_CONNECT_ATTEMPTS + 1):
        transport = create_transport(port)
        stage = "port_open"
        try:
            await asyncio.wait_for(
                transport.open(), timeout=CONNECT_PORT_OPEN_TIMEOUT_S
            )
            on_port_open()
            stage = "identification"
            await prepare_identification()
            device = await identify(transport)
        except UnsupportedVnaProtocolError as caught_error:
            error = caught_error
            retry = False
        except Exception as caught_error:
            error = caught_error
            retry = attempt < MAX_CONNECT_ATTEMPTS
        else:
            return VnaConnectionResult(device, attempt)

        on_attempt_failed(attempt, stage, error, retry)
        try:
            await transport.close()
        except Exception as close_error:
            on_close_failed(close_error)
        finally:
            on_transport_closed()

        if not retry:
            return VnaConnectionResult(None, attempt)
        await asyncio.sleep(CONNECT_RETRY_DELAY_S)

    raise RuntimeError("VNA connection retry loop exited unexpectedly")
