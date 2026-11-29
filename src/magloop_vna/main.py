"""A simplified VnaSaver for magloop users."""

from __future__ import annotations

import sys
from typing import Annotated, TYPE_CHECKING

import typer

if TYPE_CHECKING:
    from NanoVNASaver.Hardware.VNA import VNA


def auto_connect() -> VNA | None:
    """Connect to the VNA, but only if exactly one device is detected."""
    # NanoVNASaver (and Qt) is not available in the browser: import lazily.
    from NanoVNASaver.Hardware.Hardware import get_VNA, get_interfaces

    interfaces = get_interfaces()
    if len(interfaces) != 1:
        print(
            f"Auto connect: expected exactly one VNA, found {len(interfaces)}",
            file=sys.stderr,
        )
        return None

    interface = interfaces[0]
    interface.open()
    interface.timeout = 0.05
    return get_VNA(interface)


def main(
    auto_connect_flag: Annotated[
        bool,
        typer.Option(
            "--auto-connect",
            "-a",
            help="Auto connect if one device detected",
        ),
    ] = True,
) -> None:
    """A simplified VnaSaver for magloop users."""
    if not auto_connect_flag:
        return

    vna = auto_connect()
    if vna is None:
        raise typer.Exit(code=1)

    print(f"Connected to {vna.serial} ({vna.name}), firmware {vna.version}")
    vna.disconnect()


if __name__ == "__main__":
    typer.run(main)
