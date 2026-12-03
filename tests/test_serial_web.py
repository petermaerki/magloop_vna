import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from magloop_vna.serial_web import WebSerial


@pytest.mark.parametrize("failure", [None, "cancel", "close"])
def test_close_releases_reader_and_port_even_after_device_loss(failure) -> None:
    async def run():
        reading = asyncio.Event()
        stopped = asyncio.Event()

        async def read():
            reading.set()
            await stopped.wait()
            return SimpleNamespace(done=True)

        reader = SimpleNamespace(
            read=read,
            cancel=AsyncMock(side_effect=lambda: stopped.set()),
            releaseLock=MagicMock(),
        )
        port = SimpleNamespace(
            open=AsyncMock(),
            readable=SimpleNamespace(getReader=lambda: reader),
            close=AsyncMock(),
        )
        if failure == "cancel":
            reader.cancel.side_effect = OSError("The device has been lost")
        elif failure == "close":
            port.close.side_effect = OSError("The device has been lost")
        serial = WebSerial(port, serial_log=MagicMock())
        await serial.open()
        await reading.wait()
        read_task = serial._read_task

        if failure is None:
            await serial.close()
        else:
            with pytest.raises(OSError, match="The device has been lost"):
                await serial.close()

        reader.releaseLock.assert_called_once()
        port.close.assert_awaited_once()
        assert read_task is not None and read_task.done()
        assert serial._reader is None
        assert serial._read_task is None

    asyncio.run(run())
