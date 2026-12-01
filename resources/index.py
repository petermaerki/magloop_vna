import asyncio
import math
import random
from pathlib import Path

import numpy as np
from js import document, window
from pyscript import when
from resources import lazyload
from resources.calibration_store import (
    STANDARDS,
    decode_calibration_file,
    decode_measurement,
    decode_text,
    encode_calibration_file,
    encode_measurement,
    encode_text,
)
from resources.calibration_sweep import (
    CalibrationCapture,
    CalibrationMeasurement,
    IncompleteSweepError,
    calibration_grid,
    run_calibration_segment,
)
from resources.default import DIAGRAM_WIDTH_PX, TARGET_RESONANCE_MHZ
from resources.resonance_search import ResonanceSearch
from resources.smith_chart import smith_chart_svg
from resources.sol_calibration import SolCalibration, apply_sol, calculate_sol
from resources.vna_identity import read_vna_identity

from magloop_vna import main
from magloop_vna.dataclasses_SAA2 import SweepData
from magloop_vna.serial_web import WebSerial
from magloop_vna.vna_init_web import run_init_sequence
from magloop_vna.vna_scan_peter import FileDataSource, ScanResult, ScanState

web_serial: WebSerial | None = None
sweep_running = False
sweep_in_progress = False
sweep_task: asyncio.Task[None] | None = None
auto_sweep_start_pending = False
restart_after_stop = False
resonance_pause_requested = False
vna_sweep_supported = False
calibration_capture = CalibrationCapture()
calibration_measurements: dict[str, CalibrationMeasurement] = {}
latest_measurement: CalibrationMeasurement | None = None
latest_frequency_range_hz: tuple[int, int] | None = None
latest_resonance: ScanResult | None = None
sol_calibration: SolCalibration | None = None
resonance_search: ResonanceSearch | None = None
device_id: str | None = None
storage_revisions: dict[tuple[str, str], int] = {}
storage_tasks: dict[str, asyncio.Task[None]] = {}
storage_errors: dict[tuple[str, str], str] = {}
setting_edits: dict[str, int] = {}
setting_revisions: dict[str, int] = {}
setting_tasks: dict[str, asyncio.Task[None]] = {}
setting_errors: dict[str, str] = {}
target_resonance_mhz = TARGET_RESONANCE_MHZ
calibration_text_revision = 0
calibration_text_dirty = False
pending_calibration_file: dict[str, CalibrationMeasurement] | None = None
prototype_pending_id: str | None = None
prototype_dialog_busy = False
calibration_clear_in_progress = False
connection_in_progress = False
demo_source: FileDataSource | None = None
demo_measurements: dict[str, CalibrationMeasurement] = {}
demo_previous_text = ""
demo_previous_visibility = (True, True)
demo_previous_shown: dict[str, bool] = {}

DEMO_DIR = Path("demo")
DEMO_S1P = "20261102_1503_tubby_indoor_saa2_14p1MHz.s1p"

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


def update_prototype_standard_controls() -> None:
    connected = web_serial is not None
    demo = demo_source is not None
    measurements = demo_measurements if demo else calibration_measurements
    document.getElementById("prototype_vna").checked = connected
    document.getElementById("prototype_vna").disabled = prototype_dialog_busy or connection_in_progress or demo
    document.getElementById("prototype_demo").checked = demo
    document.getElementById("prototype_demo").disabled = prototype_dialog_busy or connection_in_progress or connected
    document.getElementById("prototype_vna_show_label").hidden = not connected
    document.getElementById("prototype_vna_info").hidden = (
        not connected or not document.getElementById("prototype_vna_show").checked
    )
    document.getElementById("calibration_controls").disabled = not (
        demo or (connected and vna_sweep_supported)
    )
    enabled = (demo or (connected and vna_sweep_supported)) and not prototype_dialog_busy
    for name in ("short", "open", "load"):
        document.getElementById(f"prototype_{name}").disabled = not enabled
        document.getElementById(f"prototype_{name}").checked = name in measurements
        document.getElementById(f"{name}_show_label").hidden = name not in measurements
    document.getElementById("calibration_file_save").disabled = (
        len(measurements) != 3 or prototype_dialog_busy
    )
    document.getElementById("calibration_file_load").disabled = prototype_dialog_busy or demo
    document.getElementById("calibration_clear").disabled = prototype_dialog_busy or connection_in_progress or demo
    document.getElementById("calibration_text").readOnly = demo or calibration_clear_in_progress


@when("change", "#prototype_demo")
async def change_demo(event) -> None:
    global demo_source, demo_previous_text, demo_previous_visibility
    global latest_frequency_range_hz, latest_measurement, latest_resonance
    global prototype_dialog_busy, resonance_search, restart_after_stop, sweep_running
    if prototype_dialog_busy or connection_in_progress or web_serial is not None:
        update_prototype_standard_controls()
        return
    requested = event.target.checked
    prototype_dialog_busy = True
    update_prototype_standard_controls()
    try:
        if requested and demo_source is None:
            measurements, text = decode_calibration_file(
                (DEMO_DIR / "demo.json").read_text(encoding="utf-8")
            )
            source = FileDataSource((DEMO_DIR / DEMO_S1P).resolve())
            search = ResonanceSearch(None, source=source)
            demo_previous_text = document.getElementById("calibration_text").value
            demo_previous_visibility = (
                document.getElementById("smith_chart").hidden,
                document.getElementById("calibration_section").hidden,
            )
            for name in STANDARDS:
                demo_previous_shown[name] = document.getElementById(f"{name}_show").checked
                document.getElementById(f"{name}_show").checked = False
            demo_measurements.clear()
            demo_measurements.update(measurements)
            demo_source = source
            resonance_search = search
            latest_measurement = None
            latest_resonance = None
            latest_frequency_range_hz = None
            document.getElementById("calibration_text").value = text
            document.getElementById("calibration_status").innerText = (
                "Demo: S11 measurements are already calibrated."
            )
            document.getElementById("search_resonance").disabled = False
            set_resonance_measurements(None)
            show_calibration()
            update_smith_chart()
            set_serial_output("Demo mode: recorded S11 measurements.")
            if document.getElementById("search_resonance").checked:
                schedule_automatic_sweep()
            else:
                document.getElementById("resonance_status").innerText = "Resonance search paused."
        elif not requested and demo_source is not None:
            restart_after_stop = False
            sweep_running = False
            if sweep_task is not None:
                await sweep_task
            demo_source = None
            demo_measurements.clear()
            latest_measurement = None
            latest_resonance = None
            latest_frequency_range_hz = None
            resonance_search = None
            document.getElementById("calibration_text").value = demo_previous_text
            for name in STANDARDS:
                document.getElementById(f"{name}_show").checked = demo_previous_shown[name]
            update_sol_calibration()
            document.getElementById("smith_chart").hidden = demo_previous_visibility[0]
            document.getElementById("calibration_section").hidden = demo_previous_visibility[1]
            set_serial_output("Demo mode stopped.")
    except (OSError, ValueError) as e:
        message = f"Demo mode failed: {type(e).__name__}: {e}"
        print(message)
        set_serial_output(message)
    finally:
        prototype_dialog_busy = False
        update_prototype_standard_controls()


@when("change", "#prototype_vna")
async def change_vna_connection(event) -> None:
    global prototype_dialog_busy, restart_after_stop, sweep_running, vna_sweep_supported, web_serial
    if prototype_dialog_busy:
        return
    connect = document.getElementById("prototype_vna")
    requested = connect.checked
    prototype_dialog_busy = True
    connect.disabled = True
    update_prototype_standard_controls()
    try:
        if requested:
            await select_serial()
        elif web_serial is not None:
            restart_after_stop = False
            vna_sweep_supported = False
            sweep_running = False
            update_prototype_standard_controls()
            if sweep_task is not None:
                await sweep_task
            await web_serial.close()
            web_serial = None
            set_serial_button(None)
            set_serial_output("VNA disconnected.")
    except Exception as e:
        action = "connection" if requested else "disconnection"
        message = f"VNA {action} failed: {type(e).__name__}: {e}"
        print(message)
        set_serial_output(message)
    finally:
        prototype_dialog_busy = False
        connect.disabled = False
        update_prototype_standard_controls()


@when("change", "#prototype_open, #prototype_short, #prototype_load")
def change_prototype_checkbox(event) -> None:
    global prototype_pending_id
    prototype_pending_id = event.target.id
    name = prototype_pending_id.removeprefix("prototype_")
    standard = name.upper()
    impedance = {"short": "0Ω", "open": "∞Ω", "load": "50Ω"}[name]
    document.getElementById("prototype_dialog_title").innerText = f"{standard} {impedance} calibration"
    document.getElementById("prototype_dialog_setup_standard").innerText = standard
    schematic = document.getElementById("prototype_dialog_schematic")
    schematic.src = f"./static/{name}-reference.png"
    schematic.alt = f"{standard} calibration reference"
    dialog = document.getElementById("prototype_dialog")
    dialog.returnValue = "cancel"
    document.getElementById("prototype_dialog_error").innerText = ""
    dialog.showModal()
    update_prototype_standard_controls()


@when("close", "#prototype_dialog")
def close_prototype_dialog(event) -> None:
    global prototype_pending_id
    if prototype_pending_id is not None:
        prototype_pending_id = None
        update_prototype_standard_controls()


@when("change", "#prototype_vna_show")
def change_prototype_vna_show(event) -> None:
    document.getElementById("prototype_vna_info").hidden = not event.target.checked


@when("cancel", "#prototype_dialog")
def cancel_prototype_dialog(event) -> None:
    if prototype_dialog_busy:
        event.preventDefault()


@when("click", "#prototype_dialog_ok")
async def confirm_prototype_dialog(event) -> None:
    global prototype_dialog_busy
    if prototype_dialog_busy:
        return
    if prototype_pending_id is None:
        return
    if demo_source is not None:
        document.getElementById("prototype_dialog").close("ok")
        return
    prototype_dialog_busy = True
    waiting = document.getElementById("prototype_dialog_wait")
    ok_button = document.getElementById("prototype_dialog_ok")
    cancel_button = document.getElementById("prototype_dialog_cancel")
    waiting.hidden = False
    ok_button.disabled = True
    cancel_button.disabled = True
    document.getElementById("prototype_vna").disabled = True
    document.getElementById("prototype_dialog_error").innerText = ""
    update_prototype_standard_controls()
    try:
        name = prototype_pending_id.removeprefix("prototype_")
        completed = await calibration_save(name, remeasure=True)
        if completed:
            document.getElementById("prototype_dialog").close("ok")
        else:
            document.getElementById("prototype_dialog_error").innerText = (
                document.getElementById("serial_output").innerText
            )
    except Exception as e:
        message = f"VNA action failed: {type(e).__name__}: {e}"
        print(message)
        set_serial_output(message)
        document.getElementById("prototype_dialog_error").innerText = message
    finally:
        prototype_dialog_busy = False
        waiting.hidden = True
        ok_button.disabled = False
        cancel_button.disabled = False
        document.getElementById("prototype_vna").disabled = False
        update_prototype_standard_controls()


def storage_status(text: str) -> None:
    document.getElementById("calibration_storage_status").innerText = text


def validate_setting(name: str, value: str) -> None:
    if not isinstance(value, str):
        raise ValueError("Expected a numeric string")
    if name == "diagram_width":
        if int(value) <= 0:
            raise ValueError("Width must be a positive whole number")
    elif name == "target_resonance":
        frequency = float(value)
        if not math.isfinite(frequency) or frequency <= 0 or not math.isfinite(frequency * 1e6):
            raise ValueError("Target resonance must be a positive finite number")
    else:
        raise ValueError(f"Unknown setting: {name}")


def apply_setting(name: str, value: str) -> None:
    global target_resonance_mhz
    validate_setting(name, value)
    field = document.getElementById(name)
    if field.value != value:
        field.value = value
    if name == "diagram_width":
        document.getElementById("smith_chart").style.width = f"{int(value)}px"
    elif name == "target_resonance":
        target_resonance_mhz = float(value)


def report_setting_errors() -> None:
    document.getElementById("settings_storage_status").innerText = " ".join(
        setting_errors.values()
    )


def queue_setting_storage(name: str, value: str) -> None:
    revision = setting_revisions.get(name, 0) + 1
    setting_revisions[name] = revision
    previous = setting_tasks.get(name)
    setting_tasks[name] = asyncio.create_task(
        write_setting_storage(name, value, revision, previous)
    )


async def write_setting_storage(
    name: str, value: str, revision: int, previous: asyncio.Task[None] | None
) -> None:
    if previous is not None:
        await previous
    if setting_revisions.get(name) != revision:
        return
    try:
        await window.calibrationStore.saveSetting(name, value)
    except Exception as e:
        message = f"{name} storage failed: {type(e).__name__}: {e}"
        print(message)
        setting_errors[name] = message
    else:
        setting_errors.pop(name, None)
    report_setting_errors()


async def restore_settings() -> None:
    for name in ("diagram_width", "target_resonance"):
        if setting_edits.get(name, 0):
            continue
        try:
            value = await window.calibrationStore.loadSetting(name)
            if setting_edits.get(name, 0):
                continue
            if value is not None and value != "":
                apply_setting(name, value)
        except Exception as e:
            if setting_edits.get(name, 0):
                continue
            message = f"{name} could not be loaded: {type(e).__name__}: {e}"
            print(message)
            setting_errors[name] = message
        else:
            setting_errors.pop(name, None)
        report_setting_errors()


def report_storage_status(identity: str, text: str) -> None:
    errors = [
        message for (device, _), message in storage_errors.items() if device == identity
    ]
    storage_status(" ".join((text, *errors)))


def queue_calibration_storage(part: str, data: str | None) -> None:
    if device_id is None:
        storage_status("Calibration not stored: device ID is unavailable.")
        return
    key = (device_id, part)
    revision = storage_revisions.get(key, 0) + 1
    storage_revisions[key] = revision
    previous = storage_tasks.get(device_id)
    report_storage_status(
        device_id, f"{part.upper()}: {'deleting' if data is None else 'saving'}..."
    )
    storage_tasks[device_id] = asyncio.create_task(
        write_calibration_storage(device_id, part, revision, data, previous)
    )


async def write_calibration_storage(
    identity: str,
    part: str,
    revision: int,
    data: str | None,
    previous: asyncio.Task[None] | None,
) -> None:
    if previous is not None:
        await previous
    if storage_revisions.get((identity, part)) != revision:
        return
    try:
        if data is None:
            await window.calibrationStore.remove(identity, part)
        else:
            await window.calibrationStore.save(identity, part, data)
    except Exception as e:
        message = f"{part.upper()} storage failed: {type(e).__name__}: {e}"
        message += ". The previous value may still be stored."
        print(message)
        storage_errors[(identity, part)] = message
        if (
            device_id == identity
            and storage_revisions.get((identity, part)) == revision
        ):
            report_storage_status(identity, "")
        return
    storage_errors.pop((identity, part), None)
    if device_id == identity and storage_revisions.get((identity, part)) == revision:
        report_storage_status(
            identity,
            f"{part.upper()} {'deleted' if data is None else 'saved'} in this browser.",
        )


def set_standard_saved(name: str) -> None:
    document.getElementById(f"prototype_{name}").checked = True
    document.getElementById(f"{name}_show_label").hidden = False
    update_prototype_standard_controls()


async def restore_calibration(identity: str | None) -> None:
    global calibration_text_dirty, pending_calibration_file
    if identity is None:
        storage_status("Calibration not loaded: device ID is unavailable.")
        return
    if pending_calibration_file is not None and device_id == identity:
        calibration_measurements.clear()
        calibration_measurements.update(pending_calibration_file)
        pending_calibration_file = None
        for name in STANDARDS:
            queue_calibration_storage(name, encode_measurement(calibration_measurements[name]))
        queue_calibration_storage(
            "text", encode_text(document.getElementById("calibration_text").value)
        )
        calibration_text_dirty = False
        update_sol_calibration()
        update_prototype_standard_controls()
        return
    storage_status("Loading saved calibration...")
    text_revision = calibration_text_revision
    previous = storage_tasks.get(identity)
    if previous is not None:
        await previous
    loaded = False
    errors = []
    for part in (*STANDARDS, "text"):
        try:
            if part == "text" and calibration_text_dirty:
                continue
            data = await window.calibrationStore.load(identity, part)
            if data is None or data == "":
                continue
            if part == "text":
                if calibration_text_dirty or calibration_text_revision != text_revision:
                    continue
                document.getElementById("calibration_text").value = decode_text(data)
            else:
                calibration_measurements[part] = decode_measurement(data)
                set_standard_saved(part)
            loaded = True
        except Exception as e:
            errors.append(f"{part.upper()}: {type(e).__name__}: {e}")
    update_sol_calibration()
    if errors:
        message = "Calibration could not be fully loaded: " + "; ".join(errors)
        print(message)
        report_storage_status(identity, message)
    else:
        report_storage_status(
            identity,
            "Calibration loaded from this browser."
            if loaded
            else "No saved calibration for this VNA.",
        )
    if calibration_text_dirty and device_id == identity:
        queue_calibration_storage(
            "text", encode_text(document.getElementById("calibration_text").value)
        )
        calibration_text_dirty = False


def show_calibration() -> None:
    chart = document.getElementById("smith_chart")
    document.getElementById("smith_chart_plot").innerHTML = smith_chart_svg()
    document.getElementById("resistance_bar_help").hidden = True
    document.getElementById("tuning_bar_help").hidden = True
    chart.hidden = False
    document.getElementById("calibration_section").hidden = False


def update_bar_help_positions() -> None:
    chart = document.getElementById("smith_chart")
    bounds = chart.getBoundingClientRect()
    for name, bar_id in (
        ("resistance", "resonance-resistance-bar"),
        ("tuning", "resonance-tuning-bar"),
    ):
        button = document.getElementById(f"{name}_bar_help")
        bar = document.getElementById(bar_id)
        button.hidden = not bar or bounds.width == 0 or bounds.height == 0
        if not button.hidden:
            bar_bounds = bar.getBoundingClientRect()
            button.style.left = f"{100 * (bar_bounds.right - bounds.left) / bounds.width}%"
            button.style.top = f"{100 * (bar_bounds.top - bounds.top) / bounds.height}%"


def update_smith_chart() -> None:
    measurements = demo_measurements if demo_source is not None else calibration_measurements
    selected = {
        name: measurement
        for name, measurement in measurements.items()
        if document.getElementById(f"{name}_show").checked
    }
    live = latest_measurement.s11_raw if latest_measurement is not None else None
    if demo_source is None and sol_calibration is not None and latest_measurement is not None:
        try:
            live = apply_sol(sol_calibration, latest_measurement)
        except ValueError as e:
            live = None
            document.getElementById(
                "calibration_status"
            ).innerText = f"S11 correction failed: {e}. Live trace not shown."
        else:
            document.getElementById(
                "calibration_status"
            ).innerText = "SOL calibration active (live S11 corrected)."
    frequencies = latest_measurement.frequencies_hz if live is not None else None
    try:
        svg = smith_chart_svg(
            live, selected, frequencies_hz=frequencies, resonance=latest_resonance,
            frequency_range_hz=latest_frequency_range_hz,
            target_frequency_hz=target_resonance_mhz * 1e6,
        )
    except ValueError as e:
        if latest_resonance is None:
            raise
        document.getElementById("resonance_status").innerText = (
            f"Resonance display failed: {e}. Showing measured values."
        )
        svg = smith_chart_svg(
            live, selected, frequencies_hz=frequencies,
            frequency_range_hz=latest_frequency_range_hz,
        )
    else:
        status = document.getElementById("resonance_status")
        if status.innerText.startswith("Resonance display failed:"):
            status.innerText = (
                "Resonance search paused."
                if not document.getElementById("search_resonance").checked
                else "Resonance search running." if sweep_running else "Resonance search stopped."
            )
    document.getElementById("smith_chart_plot").innerHTML = svg
    update_bar_help_positions()


def update_sol_calibration() -> None:
    global latest_resonance, resonance_search, restart_after_stop, sol_calibration
    resonance_search = None
    latest_resonance = None
    sol_calibration = None
    set_resonance_measurements(None)
    status = document.getElementById("calibration_status")
    resonance_status = document.getElementById("resonance_status")
    if len(calibration_measurements) == 3:
        try:
            sol_calibration = calculate_sol(
                calibration_measurements["short"],
                calibration_measurements["open"],
                calibration_measurements["load"],
            )
        except ValueError as e:
            status.innerText = f"SOL calibration failed: {e}. Live S11 is uncalibrated."
        else:
            status.innerText = "SOL calibration active (live S11 corrected)."
            resonance_status.innerText = (
                "Resonance search waiting for sweep."
                if document.getElementById("search_resonance").checked
                else "Resonance search paused."
            )
    else:
        status.innerText = "SOL calibration inactive (live S11 is uncalibrated)."
    if sol_calibration is None:
        restart_after_stop = False
        resonance_status.innerText = "Resonance search inactive."
    document.getElementById("search_resonance").disabled = sol_calibration is None
    update_smith_chart()
    if sol_calibration is not None and not document.getElementById("search_resonance").checked:
        pause_resonance_search()
    if (
        sol_calibration is not None
        and document.getElementById("search_resonance").checked
        and not sweep_running
        and web_serial is not None
        and vna_sweep_supported
    ):
        schedule_automatic_sweep()


def set_resonance_measurements(
    frequency_hz: float | None, bandwidth_hz: float | None = None
) -> None:
    document.getElementById("resonance_found").innerText = (
        f"{frequency_hz / 1e6:.6f}" if frequency_hz is not None else "-"
    )
    document.getElementById("bint_measured").innerText = (
        f"{bandwidth_hz / 1e3:.3f}"
        if frequency_hz is not None and bandwidth_hz is not None else "-"
    )


def schedule_automatic_sweep() -> None:
    global auto_sweep_start_pending, restart_after_stop
    if sweep_in_progress:
        restart_after_stop = True
    elif not auto_sweep_start_pending:
        auto_sweep_start_pending = True
        asyncio.create_task(start_automatic_sweep())


async def start_automatic_sweep() -> None:
    global auto_sweep_start_pending
    auto_sweep_start_pending = False
    if (
        (sol_calibration is not None or demo_source is not None)
        and document.getElementById("search_resonance").checked
        and (demo_source is not None or (web_serial is not None and vna_sweep_supported))
    ):
        if sweep_in_progress:
            if not sweep_running:
                schedule_automatic_sweep()
        else:
            await run_sweep()


def pause_resonance_search() -> None:
    global resonance_pause_requested, restart_after_stop, sweep_running
    restart_after_stop = False
    if sweep_in_progress:
        resonance_pause_requested = True
        sweep_running = False
        button = document.getElementById("test_vna_init")
        button.innerText = "Pausing..."
        button.disabled = True
    document.getElementById("resonance_status").innerText = "Resonance search paused."


@when("change", "#search_resonance")
def change_resonance_search(event) -> None:
    global latest_resonance, resonance_search
    if sol_calibration is None and demo_source is None:
        return
    if not document.getElementById("search_resonance").checked:
        pause_resonance_search()
    else:
        resonance_search = None
        latest_resonance = None
        set_resonance_measurements(None)
        update_smith_chart()
        document.getElementById("resonance_status").innerText = "Resonance search waiting for sweep."
        if (demo_source is not None or (web_serial is not None and vna_sweep_supported)) and not sweep_running:
            schedule_automatic_sweep()


@when("input", "#diagram_width")
def change_diagram_width(event) -> None:
    name = "diagram_width"
    setting_edits[name] = setting_edits.get(name, 0) + 1
    value = document.getElementById(name).value
    try:
        validate_setting(name, value)
    except ValueError:
        document.getElementById("diagram_width_status").innerText = (
            "Diagram width must be a positive whole number."
        )
        return
    document.getElementById("diagram_width_status").innerText = ""
    apply_setting(name, value)
    queue_setting_storage(name, value)


@when("input", "#target_resonance")
def change_target_resonance(event) -> None:
    name = "target_resonance"
    setting_edits[name] = setting_edits.get(name, 0) + 1
    value = document.getElementById(name).value
    try:
        validate_setting(name, value)
    except ValueError:
        document.getElementById("target_resonance_status").innerText = (
            "Target resonance must be a positive finite number."
        )
        return
    document.getElementById("target_resonance_status").innerText = ""
    apply_setting(name, value)
    queue_setting_storage(name, value)
    if latest_resonance is not None:
        update_smith_chart()


def reset_calibrations() -> None:
    global latest_resonance, resonance_search, restart_after_stop, sol_calibration
    resonance_search = None
    latest_resonance = None
    restart_after_stop = False
    sol_calibration = None
    document.getElementById("search_resonance").disabled = True
    set_resonance_measurements(None)
    calibration_measurements.clear()
    if pending_calibration_file is not None:
        calibration_measurements.update(pending_calibration_file)
    document.getElementById("calibration_status").innerText = ""
    document.getElementById("calibration_storage_status").innerText = ""
    document.getElementById("resonance_status").innerText = ""
    for name in ("short", "open", "load"):
        document.getElementById(f"prototype_{name}").checked = False
        document.getElementById(f"{name}_show_label").hidden = True
        document.getElementById(f"{name}_show").checked = False
    update_prototype_standard_controls()
    text = document.getElementById("calibration_text")
    if not calibration_text_dirty:
        text.value = text.defaultValue


def describe_port(port) -> str:
    info = port.getInfo()
    vendor_id = getattr(info, "usbVendorId", None)
    product_id = getattr(info, "usbProductId", None)
    if vendor_id is None or product_id is None:
        return "Serial port selected (not a USB device, no id available)"
    name = KNOWN_USB_DEVICES.get((vendor_id, product_id), "unknown device")
    return f"USB {vendor_id:04x}:{product_id:04x} ({name})"


def set_serial_button(port) -> None:
    global device_id, latest_frequency_range_hz, latest_measurement, vna_sweep_supported
    device_info = document.getElementById("serial_device_info")
    if port is None:
        vna_sweep_supported = False
        device_id = None
        latest_measurement = None
        latest_frequency_range_hz = None
        reset_calibrations()
        document.getElementById("calibration_section").hidden = True
        chart = document.getElementById("smith_chart")
        chart.hidden = True
        document.getElementById("smith_chart_plot").innerHTML = ""
        document.getElementById("resistance_bar_help").hidden = True
        document.getElementById("tuning_bar_help").hidden = True
        device_info.innerText = ""
        document.getElementById("prototype_vna_show").checked = False
    else:
        device_info.innerText = f"{describe_port(port)}. Firmware version not read."
    update_prototype_standard_controls()


async def open_port() -> bool:
    """Let the user select a serial port and open it. Returns True on success."""
    global connection_in_progress
    if connection_in_progress:
        set_serial_output("A VNA connection is already in progress.")
        return False
    if demo_source is not None:
        set_serial_output("Turn off demo mode before connecting a VNA.")
        return False
    connection_in_progress = True
    update_prototype_standard_controls()
    try:
        return await _open_port()
    finally:
        connection_in_progress = False
        update_prototype_standard_controls()


async def _open_port() -> bool:
    global device_id, restart_after_stop, sweep_running, web_serial, vna_sweep_supported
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

    if sweep_task is not None and sweep_task is not asyncio.current_task():
        restart_after_stop = False
        sweep_running = False
        await sweep_task
    if web_serial is not None:
        await web_serial.close()
        web_serial = None
        set_serial_button(None)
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
    await restore_settings()
    set_serial_button(port)
    info = port.getInfo()
    usb_id = (getattr(info, "usbVendorId", None), getattr(info, "usbProductId", None))
    if usb_id not in ((0x0483, 0x5740), (0x04B4, 0x0008)):
        document.getElementById("serial_device_info").innerText = (
            f"{describe_port(port)}. Firmware and serial number not read: "
            "device not recognized as NanoVNA."
        )
        if usb_id in KNOWN_USB_DEVICES:
            show_calibration()
        return True

    try:
        identity = await read_vna_identity(web_serial)
    except (TimeoutError, ValueError) as e:
        message = (
            f"VNA identification failed: {type(e).__name__}: {e}. "
            "Reconnect before using the device."
        )
        document.getElementById("serial_device_info").innerText = message
        set_serial_output(message)
        await web_serial.close()
        web_serial = None
        set_serial_button(None)
        document.getElementById("serial_device_info").innerText = message
        return False

    serial_number = identity.serial_number or "unavailable"
    document.getElementById(
        "serial_device_info"
    ).innerText = (
        f"{describe_port(port)}. FW: {identity.firmware}. SN: {serial_number}."
    )
    if identity.firmware.startswith("Bootloader "):
        set_serial_output("Sweep unavailable: VNA is in bootloader mode.")
        return True
    device_id = identity.serial_number
    await restore_calibration(device_id)
    vna_sweep_supported = True
    show_calibration()
    update_prototype_standard_controls()
    return True


async def calibration_save(name: str, *, remeasure: bool = False) -> bool:
    show_label = document.getElementById(f"{name}_show_label")
    if name in calibration_measurements and not remeasure:
        del calibration_measurements[name]
        show_label.hidden = True
        document.getElementById(f"{name}_show").checked = False
        document.getElementById(f"prototype_{name}").checked = False
        update_sol_calibration()
        queue_calibration_storage(name, None)
        return True

    if not sweep_running:
        if web_serial is None or not vna_sweep_supported:
            set_serial_output("Connect a supported VNA before measuring a calibration standard.")
            return False
        if sweep_task is not None:
            await sweep_task
    try:
        request = calibration_capture.request()
    except RuntimeError as e:
        set_serial_output(str(e))
        return False

    if not sweep_in_progress and not sweep_running:
        asyncio.create_task(run_sweep())

    for standard in ("short", "open", "load"):
        document.getElementById(f"prototype_{standard}").disabled = True
    try:
        measurement = await request
    except RuntimeError as e:
        set_serial_output(f"{name.upper()} measurement failed: {e}")
        return False
    finally:
        update_prototype_standard_controls()

    calibration_measurements[name] = measurement
    set_standard_saved(name)
    update_sol_calibration()
    try:
        data = encode_measurement(measurement)
    except (ValueError, TypeError) as e:
        storage_status(f"{name.upper()} not stored: {e}")
    else:
        queue_calibration_storage(name, data)
    return True


@when("change", "#short_show, #open_show, #load_show")
def show_calibration_measurement(event) -> None:
    update_smith_chart()


@when("input", "#calibration_text")
def change_calibration_text(event) -> None:
    global calibration_text_dirty, calibration_text_revision
    if demo_source is not None or calibration_clear_in_progress:
        return
    calibration_text_revision += 1
    calibration_text_dirty = device_id is None
    if device_id is not None:
        queue_calibration_storage(
            "text", encode_text(document.getElementById("calibration_text").value)
        )


@when("click", "#calibration_file_save")
def save_calibration_file(event) -> None:
    status = document.getElementById("calibration_file_status")
    try:
        text = document.getElementById("calibration_text").value
        measurements = demo_measurements if demo_source is not None else calibration_measurements
        data = encode_calibration_file(measurements, text)
        window.calibrationFiles.save(data, text)
    except Exception as e:
        message = f"Calibration file save failed: {type(e).__name__}: {e}"
        print(message)
        status.innerText = message
    else:
        status.innerText = "Calibration file download started."


@when("click", "#calibration_file_load")
def choose_calibration_file(event) -> None:
    document.getElementById("calibration_file_input").click()


@when("click", "#calibration_clear")
async def clear_calibration(event) -> None:
    global calibration_clear_in_progress, calibration_text_dirty, calibration_text_revision
    global pending_calibration_file, prototype_dialog_busy
    if prototype_dialog_busy or connection_in_progress:
        return
    if demo_source is not None or web_serial is None or not vna_sweep_supported:
        storage_status("Connect a supported VNA to clear its calibration.")
        return
    prototype_dialog_busy = True
    calibration_clear_in_progress = True
    update_prototype_standard_controls()
    try:
        identity = device_id
        pending_calibration_file = None
        calibration_measurements.clear()
        calibration_text_revision += 1
        calibration_text_dirty = False
        document.getElementById("calibration_text").value = ""
        for name in STANDARDS:
            document.getElementById(f"{name}_show").checked = False
        if identity is not None:
            for part in (*STANDARDS, "text"):
                queue_calibration_storage(part, None)
        update_sol_calibration()
        update_prototype_standard_controls()
        if identity is None:
            storage_status("Calibration cleared in memory; VNA ID is unavailable, so saved data could not be checked.")
        else:
            await storage_tasks[identity]
            if any((identity, part) in storage_errors for part in (*STANDARDS, "text")):
                report_storage_status(identity, "Calibration could not be fully cleared from this browser.")
            else:
                report_storage_status(identity, "Calibration cleared from this browser.")
    finally:
        calibration_clear_in_progress = False
        prototype_dialog_busy = False
        update_prototype_standard_controls()


@when("change", "#calibration_file_input")
async def load_calibration_file(event) -> None:
    global calibration_text_dirty, calibration_text_revision
    global pending_calibration_file, prototype_dialog_busy
    file_input = document.getElementById("calibration_file_input")
    if file_input.files.length == 0:
        return
    status = document.getElementById("calibration_file_status")
    if prototype_dialog_busy or demo_source is not None:
        status.innerText = "Finish the current VNA action before loading a calibration file."
        file_input.value = ""
        return
    if web_serial is None or not vna_sweep_supported:
        status.innerText = "Connect a supported VNA before loading a calibration file."
        file_input.value = ""
        return
    prototype_dialog_busy = True
    document.getElementById("prototype_vna").disabled = True
    update_prototype_standard_controls()
    status.innerText = "Loading calibration file..."
    text_revision = calibration_text_revision
    try:
        file = file_input.files.item(0)
        measurements, text = decode_calibration_file(await file.text())
        if calibration_text_revision != text_revision:
            raise ValueError("Calibration text changed while reading the file; load it again.")
        calibration_measurements.clear()
        calibration_measurements.update(measurements)
        document.getElementById("calibration_text").value = text
        calibration_text_revision += 1
        calibration_text_dirty = device_id is None
        pending_calibration_file = measurements if device_id is None else None
        show_calibration()
        update_sol_calibration()
        if device_id is not None:
            for name in STANDARDS:
                queue_calibration_storage(name, encode_measurement(measurements[name]))
            queue_calibration_storage("text", encode_text(text))
        status.innerText = ""
    except Exception as e:
        message = f"Calibration file load failed: {type(e).__name__}: {e}"
        print(message)
        status.innerText = message
    finally:
        file_input.value = ""
        prototype_dialog_busy = False
        document.getElementById("prototype_vna").disabled = False
        update_prototype_standard_controls()


async def select_serial() -> bool:
    if not await open_port():
        return False
    if vna_sweep_supported:
        ready: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        asyncio.create_task(run_sweep(ready))
        return await ready
    return True


@when("click", "#test_vna_init")
async def test_vna_init(event) -> None:
    await run_sweep()


class SweepCommunicationError(RuntimeError):
    pass


def publish_resonance_result(scan_result: ScanResult) -> None:
    global latest_resonance
    latest_resonance = (
        scan_result
        if scan_result.state_after == ScanState.GOOD_SCAN
        and scan_result.circle_ok
        and scan_result.tau_s is not None
        else None
    )
    if scan_result.state_after == ScanState.GOOD_SCAN:
        set_resonance_measurements(scan_result.f_res, scan_result.bint_est)
    else:
        set_resonance_measurements(None)
    frequency = (
        f" Resonance: {scan_result.f_res / 1e6:.6f} MHz."
        if scan_result.f_res is not None
        else " No resonance detected."
    )
    document.getElementById(
        "resonance_status"
    ).innerText = f"Resonance search: {scan_result.state_after.value}.{frequency}"


def run_demo_sweep_cycle(source: FileDataSource) -> None:
    global latest_frequency_range_hz, latest_measurement, resonance_search
    if resonance_search is None:
        resonance_search = ResonanceSearch(None, source=source)
    search = resonance_search
    segments = search.next_segments()
    frequencies = tuple(
        part.start_hz + i * part.step_hz
        for part in segments
        for i in range(part.points)
    )
    sample_frequencies = np.asarray(frequencies, dtype=float)
    if search.state == ScanState.GOOD_SCAN:
        shift = random.uniform(-0.2, 0.2) * segments[0].step_hz
        shift = max(source.f_min_hz - frequencies[0], min(shift, source.f_max_hz - frequencies[-1]))
        sample_frequencies += shift
    if sample_frequencies[0] < source.f_min_hz or sample_frequencies[-1] > source.f_max_hz:
        raise ValueError("Demo sweep exceeds the recorded frequency range")
    measurement = CalibrationMeasurement(frequencies, tuple(source.measure(sample_frequencies)))
    publish_resonance_result(search.process(measurement))
    latest_measurement = measurement
    latest_frequency_range_hz = None
    update_smith_chart()


async def run_sweep_cycle(serial: WebSerial, init_result: str) -> None:
    global latest_frequency_range_hz, latest_measurement, latest_resonance, resonance_search
    request = calibration_capture.begin_sweep()
    calibration = sol_calibration
    search = None
    if calibration is None or request is not None:
        segments = calibration_grid()
        last_segment = segments[-1]
        frequency_range_hz = (
            segments[0].start_hz,
            last_segment.start_hz + last_segment.step_hz * (last_segment.points - 1),
        )
    else:
        frequency_range_hz = None
        if resonance_search is None:
            resonance_search = ResonanceSearch(calibration)
            set_resonance_measurements(None)
        search = resonance_search
        segments = search.next_segments()
        document.getElementById(
            "resonance_status"
        ).innerText = f"Resonance search: {search.state.value}."
    frequencies: list[int] = []
    values: list[complex] = []
    for index, segment in enumerate(segments):
        if (
            not sweep_running
            or sol_calibration is not calibration
            or calibration_capture.begin_sweep() is not request
        ):
            return
        try:
            part = await run_calibration_segment(serial, segment)
        except IncompleteSweepError:
            raise
        except Exception as e:
            raise SweepCommunicationError(f"{type(e).__name__}: {e}") from e
        if (
            not sweep_running
            or sol_calibration is not calibration
            or calibration_capture.begin_sweep() is not request
        ):
            return
        frequencies.extend(part.frequencies_hz)
        values.extend(part.s11_raw)
        if search is None and index < len(segments) - 1:
            latest_measurement = CalibrationMeasurement(tuple(frequencies), tuple(values))
            latest_frequency_range_hz = frequency_range_hz
            latest_resonance = None
            update_smith_chart()
            await asyncio.sleep(0)
    if (
        not sweep_running
        or sol_calibration is not calibration
        or calibration_capture.begin_sweep() is not request
    ):
        return
    measurement = CalibrationMeasurement(tuple(frequencies), tuple(values))
    if search is not None:
        publish_resonance_result(search.process(measurement))
    else:
        latest_resonance = None
    latest_measurement = measurement
    latest_frequency_range_hz = frequency_range_hz
    calibration_capture.complete_sweep(request, measurement)
    update_smith_chart()
    set_serial_output(
        f"{'Resonance' if search is not None else 'Calibration'} sweep: "
        f"{measurement.frequencies_hz[0]}-{measurement.frequencies_hz[-1]} Hz "
        f"({len(measurement.frequencies_hz)} points, {len(segments)} segments). "
        f"VNA init answers: {init_result}."
    )


async def run_sweep(ready: asyncio.Future[bool] | None = None) -> None:
    global latest_resonance
    global resonance_pause_requested
    global resonance_search, restart_after_stop
    global sweep_in_progress, sweep_running, sweep_task
    sweep_button = document.getElementById("test_vna_init")
    if sweep_in_progress:
        if sweep_running:
            sweep_running = False
            sweep_button.innerText = "Stopping..."
            sweep_button.disabled = True
        if ready is not None:
            ready.set_result(False)
        return

    if (
        (sol_calibration is not None or demo_source is not None)
        and not document.getElementById("search_resonance").checked
        and calibration_capture.begin_sweep() is None
    ):
        document.getElementById("resonance_status").innerText = "Resonance search paused."
        if ready is not None:
            ready.set_result(True)
        return

    sweep_task = asyncio.current_task()
    sweep_in_progress = True
    sweep_running = True
    sweep_button.disabled = True
    capture_error = "Sweep stopped before the calibration measurement completed."
    document.getElementById("sweep_error").innerText = ""
    try:
        source = demo_source
        result = ""
        if source is None:
            if web_serial is None and not await open_port():
                return
            if not vna_sweep_supported:
                set_serial_output("Sweep unavailable: NanoVNA V2 protocol not confirmed.")
                return
            assert web_serial is not None
            answers = await run_init_sequence(web_serial)
            result = " | ".join(answer.hex(" ").upper() for answer in answers)
            print(f"VNA init answers: {result}")
        sweep_button.innerText = "Stop sweep"
        sweep_button.disabled = False
        if ready is not None:
            ready.set_result(True)

        while sweep_running:
            try:
                if source is not None:
                    run_demo_sweep_cycle(source)
                else:
                    assert web_serial is not None
                    await run_sweep_cycle(web_serial, result)
            except SweepCommunicationError:
                raise
            except Exception as e:
                message = f"Last sweep error: {type(e).__name__}: {e}"
                document.getElementById("sweep_error").innerText = message
                print(message)
                resonance_search = None
                latest_resonance = None
                set_resonance_measurements(None)
                await asyncio.sleep(1)
            else:
                if sweep_running:
                    await asyncio.sleep(0.3 if source is not None else 0)
    except Exception as e:
        capture_error = f"VNA sweep failed: {type(e).__name__}: {e}"
        set_serial_output(capture_error)
        if resonance_search is not None:
            document.getElementById(
                "resonance_status"
            ).innerText = f"Resonance search failed: {type(e).__name__}: {e}"
    finally:
        sweep_running = False
        sweep_in_progress = False
        sweep_task = None
        if ready is not None and not ready.done():
            ready.set_result(False)
        paused = (
            resonance_pause_requested
            and (sol_calibration is not None or demo_source is not None)
            and capture_error == "Sweep stopped before the calibration measurement completed."
        )
        if resonance_search is not None and capture_error == (
            "Sweep stopped before the calibration measurement completed."
        ):
            document.getElementById("resonance_status").innerText = (
                "Resonance search waiting for sweep."
                if paused and document.getElementById("search_resonance").checked
                else "Resonance search paused." if paused else "Resonance search stopped."
            )
        if not paused:
            resonance_search = None
        resonance_pause_requested = False
        calibration_capture.fail_pending(capture_error)
        sweep_button.innerText = "Test VNA init"
        sweep_button.disabled = False
        if restart_after_stop:
            restart_after_stop = False
            if (
                (sol_calibration is not None or demo_source is not None)
                and document.getElementById("search_resonance").checked
                and (demo_source is not None or (web_serial is not None and vna_sweep_supported))
            ):
                schedule_automatic_sweep()


apply_setting("diagram_width", str(DIAGRAM_WIDTH_PX))
apply_setting("target_resonance", str(TARGET_RESONANCE_MHZ))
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
