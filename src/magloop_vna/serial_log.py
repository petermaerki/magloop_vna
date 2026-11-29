"""Print serial traffic and keep it in memory for VNA communication debugging."""

import sys
from datetime import datetime
from threading import Lock


class SerialLog:
    def _write(self, kind: str, message: str) -> None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        line = f"{timestamp} {kind} {message}"
        print(line)

    def rx(self, payload: bytes) -> None:
        if payload:
            self._write("rx", payload.hex(" ").upper())

    def tx(self, payload: bytes) -> None:
        if payload:
            self._write("tx", payload.hex(" ").upper())

    def comment(self, msg: str) -> None:
        safe_msg = msg.replace("\r", "\\r").replace("\n", "\\n")
        self._write("comment", safe_msg)

    def flush(self) -> None:
        sys.stdout.flush()


SERIAL_LOG = SerialLog()
