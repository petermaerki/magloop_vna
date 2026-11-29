"""A simplified VnaSaver for magloop users."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from NanoVNASaver.Hardware.VNA import VNA


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-a",
        "--auto-connect",
        action="store_true",
        help="Auto connect if one device detected",
    )
    return parser.parse_args(argv)


def auto_connect() -> VNA | None:
    """Connect to the VNA, but only if exactly one device is detected."""
    # NanoVNASaver (and Qt) is not available in the browser: import lazily.
    from NanoVNASaver.Hardware.Hardware import get_VNA, get_interfaces

    interfaces = get_interfaces()
    if len(interfaces) != 1:
        print(f"Auto connect: expected exactly one VNA, found {len(interfaces)}", file=sys.stderr)
        return None

    interface = interfaces[0]
    interface.open()
    interface.timeout = 0.05
    return get_VNA(interface)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.auto_connect:
        return 0

    vna = auto_connect()
    if vna is None:
        return 1

    print(f"Connected to {vna.serial} ({vna.name}), firmware {vna.version}")
    vna.disconnect()
    return 0


if __name__ == "__main__":
    sys.exit(main())
