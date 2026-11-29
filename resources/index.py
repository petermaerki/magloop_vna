import asyncio

from js import document, window
from pyscript import when
from resources import lazyload

from magloop_vna import main
from magloop_vna.dataclasses_SAA2 import SweepData
from magloop_vna.serial_web import WebSerial
from magloop_vna.vna_init_web import run_init_sequence, run_sweep_sequence

web_serial: WebSerial | None = None
sweep_running = False

# The buttons must exist before the handlers are registered with @when.
lazyload.load("div#page_vna", "./resources/page_vna.html")

# The Web Serial API does not reveal the tty name (for example /dev/ttyACM0),
# only the USB vendor and product id.
KNOWN_USB_DEVICES = {
    (0x0483, 0x5740): "NanoVNA",
    (0x16C0, 0x0483): "AVNA",
    (0x04B4, 0x0008): "NanoVNA-V2",
}


def set_serial_output(text: str) -> None:
    document.getElementById("serial_output").innerText = text


def describe_port(port) -> str:
    info = port.getInfo()
    vendor_id = getattr(info, "usbVendorId", None)
    product_id = getattr(info, "usbProductId", None)
    if vendor_id is None or product_id is None:
        return "Serial port selected (not a USB device, no id available)"
    name = KNOWN_USB_DEVICES.get((vendor_id, product_id), "unknown device")
    return f"Serial port selected: USB {vendor_id:04x}:{product_id:04x} ({name})"


async def open_port() -> bool:
    """Let the user select a serial port and open it. Returns True on success."""
    global web_serial
    serial = getattr(window.navigator, "serial", None)
    if serial is None:
        set_serial_output(
            "Web Serial is not supported by this browser. Use Chrome or Edge."
        )
        return False
    try:
        port = await serial.requestPort()
    except Exception as e:
        set_serial_output(f"No serial port selected: {e}")
        return False
    set_serial_output(describe_port(port))

    if web_serial is not None:
        await web_serial.close()
    web_serial = WebSerial(port)
    try:
        await web_serial.open()
    except Exception as e:
        web_serial = None
        set_serial_output(f"{describe_port(port)}. Could not open: {e}")
        return False
    set_serial_output(
        f"{describe_port(port)}. Opened, traffic is logged to the console."
    )
    return True


@when("click", "#select_serial")
async def select_serial(event) -> None:
    select_button = document.getElementById("select_serial")
    sweep_button = document.getElementById("test_vna_init")
    select_button.disabled = True
    sweep_button.disabled = True
    try:
        await open_port()
    finally:
        select_button.disabled = False
        sweep_button.disabled = False


@when("click", "#test_vna_init")
async def test_vna_init(event) -> None:
    global sweep_running
    sweep_button = document.getElementById("test_vna_init")
    select_button = document.getElementById("select_serial")
    if sweep_running:
        sweep_running = False
        sweep_button.innerText = "Stopping..."
        sweep_button.disabled = True
        return

    sweep_running = True
    sweep_button.disabled = True
    select_button.disabled = True
    try:
        if web_serial is None and not await open_port():
            return
        assert web_serial is not None
        answers = await run_init_sequence(web_serial)
        result = " | ".join(answer.hex(" ").upper() for answer in answers)
        print(f"VNA init answers: {result}")
        sweep_button.innerText = "Stop sweep"
        sweep_button.disabled = False

        chart = document.getElementById("smith_chart")
        loop = asyncio.get_running_loop()
        while sweep_running:
            started = loop.time()
            sweep_payload = await run_sweep_sequence(web_serial)
            sd = SweepData.factory(payload=sweep_payload)
            svg = sd.smith_chart_svg()
            chart.innerHTML = svg
            print(f"Sweep payload: {len(sweep_payload)} bytes")
            # print(repr(sd))
            set_serial_output(
                f"VNA init answers: {result}. "
                f"Sweep payload received: {len(sweep_payload)} bytes"
                # f"\n{repr(sd)}"
            )
            if sweep_running:
                await asyncio.sleep(max(0, 2.0 - (loop.time() - started)))
    except Exception as e:
        set_serial_output(f"VNA sweep failed: {type(e).__name__}: {e}")
    finally:
        sweep_running = False
        sweep_button.innerText = "Test VNA init"
        sweep_button.disabled = False
        select_button.disabled = False


main.main()


def testxy():
    hexload = "00 00 00 40 00 00 00 00 00 92 07 9A 80 F3 BC 12 6D 62 FF FF 43 D9 00 00 00 00 00 00 00 00 00 00"
    payload = bytes.fromhex(hexload)
    sd = SweepData.factory(payload=payload)
    print(sd)


testxy()

document.getElementById("output").innerText = "magloop_vna.main.main() executed"

loading = document.getElementById("loading")
if loading is not None:
    loading.close()
