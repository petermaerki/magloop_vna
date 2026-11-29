"""Log binary serial traffic for VNA communication debugging.

On the desktop the traffic is written to a file in ``serial_log/``.
In the browser (pyodide) there is no useful file system: the lines are
printed to the javascript console and kept in ``SerialLog.lines``.
"""

import sys
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import TextIO

DIRECTORY_OF_THIS_FILE = Path(__file__).parent
IS_BROWSER = sys.platform == "emscripten"


class SerialLog:
    def __init__(self) -> None:
        self._lock = Lock()
        self._file: TextIO | None = None
        self.lines: list[str] = []
        if IS_BROWSER:
            return
        log_dir = DIRECTORY_OF_THIS_FILE / "serial_log"
        log_dir.mkdir(parents=True, exist_ok=True)
        filename = datetime.now().strftime("%Y%m%d_%H%M%S_%f.txt")
        self._file = (log_dir / filename).open("x", encoding="utf-8")

    def _write(self, kind: str, message: str) -> None:
        with self._lock:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            line = f"{timestamp} {kind} {message}"
            if self._file is None:
                self.lines.append(line)
                print(line)
                return
            self._file.write(f"{line}\n")
            self._file.flush()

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
        with self._lock:
            if self._file is not None:
                self._file.flush()


SERIAL_LOG = SerialLog()
