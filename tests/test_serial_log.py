from pathlib import Path

import pytest

from magloop_vna.serial_log import SerialLog


def test_serial_log_prints_without_creating_files(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unexpected_file_operation(*args: object, **kwargs: object) -> None:
        raise AssertionError("SerialLog must not write files")

    monkeypatch.setattr(Path, "mkdir", unexpected_file_operation)
    monkeypatch.setattr(Path, "open", unexpected_file_operation)
    log = SerialLog()
    log.tx(b"\x00\xff")
    log.rx(b"\x32")
    log.comment("one\ntwo")
    log.tx(b"")
    log.rx(b"")
    log.flush()

    lines = capsys.readouterr().out.splitlines()
    assert lines == log.lines
    assert [line.split(" ", 1)[1] for line in lines] == [
        "tx 00 FF",
        "rx 32",
        r"comment one\ntwo",
    ]
