import asyncio
import math
import random
import sys
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from decimal import Decimal
from importlib.metadata import PackageNotFoundError, version
from itertools import count
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pyodide
from js import document, window
from pyodide.ffi import JsException
from pyscript import when
from resources import constants, lazyload
from resources.build_info import BUILD_ID, GIT_COMMIT, SOURCE_URL
from resources.calibration_store import (
    STANDARDS,
    decode_calibration_file,
    encode_calibration_file,
    encode_measurement,
    encode_text,
)
from resources.calibration_sweep import (
    CalibrationCancelled,
    CalibrationCapture,
    CalibrationMeasurement,
    IncompleteSweepError,
    SweepSegment,
    calibration_grid,
)
from resources.default import DIAGRAM_WIDTH_PX, TARGET_RESONANCE_MHZ
from resources.fine_resolution import (
    DemoS1pDevice,
    FineScanCancelled,
    INNER_ZOOM_STANDARD_ERROR_LIMIT,
    MAX_INNER_ZOOM_REPETITIONS,
    MIN_INNER_ZOOM_REPETITIONS,
    OUTER_ZOOM_REPETITIONS,
    acquire_s1p_scan,
    s1p_filename,
    validate_fine_calibration,
)
from resources.overview_scan_s1p import F_START_HZ, F_STOP_HZ, overview_grid, zoom_grid
from resources.resonance_search import ResonanceSearch
from resources.smith_chart import smith_chart_data
from resources.sol_calibration import SolCalibration, apply_sol, calculate_sol
from resources.vna_backend import UnsupportedVnaProtocolError, connect_vna
from resources.vna_calibration_storage_ui import VnaCalibrationStorageUi
from resources.vna_connection_ui import (
    CONNECT_PORT_OPEN_TIMEOUT_S,
    MAX_CONNECT_ATTEMPTS,
    open_and_identify_vna,
)
from resources.vna_diagnostics_ui import (
    create_diagnostic_report,
    record_error,
    record_warning,
    serialize_diagnostic_report,
)
from resources.vna_settings_ui import VnaSettingsUi
from resources.vna_support import VNA_DEVICE_PROFILES, get_vna_support_status
from resources.vna_text_shell import TextShellResponseError

from magloop_vna import main
from magloop_vna.dataclasses_SAA2 import SweepData
from magloop_vna.serial_web import WebSerial
from magloop_vna.vna import DeviceInfo, VnaDevice
from magloop_vna.vna_scan_peter import FileDataSource, ScanResult, ScanState

web_serial: WebSerial | None = None
vna_device: VnaDevice | None = None
vna_diagnostic_report: dict[str, Any] | None = None
MAX_SCAN_HISTORY = 3
scan_history: deque[dict[str, Any]] = deque(maxlen=MAX_SCAN_HISTORY)
scan_sequence = count(1)
scan_info_number = -1
scan_info_text = "-"
scan_info_tau_s: float | None = None
scan_info_tau_initial_s: float | None = None
scan_info_context: tuple[str, str | None, int | None] | None = None
connection_sequence = count(1)
active_connection_number: int | None = None
sweep_running = False
sweep_in_progress = False
sweep_task: asyncio.Task[None] | None = None
sweep_stop_event: asyncio.Event | None = None
auto_sweep_start_pending = False
restart_after_stop = False
resonance_pause_requested = False
vna_sweep_supported = False
initial_vna_sweep_pending = False
INITIAL_SWEEP_RECONNECT_ATTEMPTS = 3
INITIAL_SWEEP_RECONNECT_DELAY_S = 0.3
calibration_capture = CalibrationCapture()
calibration_measurements: dict[str, CalibrationMeasurement] = {}
latest_measurement: CalibrationMeasurement | None = None
latest_frequency_range_hz: tuple[int, int] | None = None
latest_resonance: ScanResult | None = None
last_good_scan_frequency_hz: float | None = None
displayed_resonance_hz: int | None = None
sol_calibration: SolCalibration | None = None
resonance_search: ResonanceSearch | None = None
device_id: str | None = None
target_resonance_mhz = TARGET_RESONANCE_MHZ
calibration_text_revision = 0
calibration_text_dirty = False
pending_calibration_file: dict[str, CalibrationMeasurement] | None = None
prototype_pending_id: str | None = None
prototype_dialog_busy = False
calibration_cancel_requested = False
calibration_clear_in_progress = False
connection_in_progress = False
demo_source: FileDataSource | None = None
demo_measurements: dict[str, CalibrationMeasurement] = {}
previously_used_port: Any | None = None
previous_port_lookup_ready = False
demo_previous_text = ""
demo_previous_visibility = (True, True)
demo_previous_shown: dict[str, bool] = {}
fine_scan_active = False
fine_scan_measuring = False
fine_scan_cancel_requested = False
fine_scan_mode: Literal["fine", "zoom"] = "fine"
fine_scan_data: str | None = None
fine_scan_resume = False
fine_scan_safe_to_resume = False
fine_scan_device: VnaDevice | None = None
fine_scan_calibration: SolCalibration | None = None
fine_scan_demo_source: FileDataSource | None = None


def demo_mode_active() -> bool:
    return demo_source is not None


def vna_connection_active() -> bool:
    return web_serial is not None


def supported_vna_available() -> bool:
    return vna_connection_active() and vna_sweep_supported


def sweep_source_available() -> bool:
    return demo_mode_active() or supported_vna_available()


def resonance_sweep_calibration_available() -> bool:
    return sol_calibration is not None or demo_mode_active()


def active_calibration_measurements() -> dict[str, CalibrationMeasurement]:
    return demo_measurements if demo_mode_active() else calibration_measurements


def _set_target_resonance(value: float) -> None:
    global target_resonance_mhz
    target_resonance_mhz = value


settings_ui = VnaSettingsUi(document, window, _set_target_resonance)
setting_edits = settings_ui.edits
setting_revisions = settings_ui.revisions
setting_tasks = settings_ui.tasks
setting_errors = settings_ui.errors

DEMO_DIR = Path("demo")
DEMO_S1P = "20261224_1035_dekagon_slackline_par_haus_ub_5m746_H51_14MHz.s1p"

# The buttons must exist before the handlers are registered with @when.
lazyload.load("div#page_vna", "./resources/page_vna.html")
document.getElementById("application_build").innerText = f"Build: {BUILD_ID}"

# The Web Serial API does not reveal the tty name (for example /dev/ttyACM0),
# only the USB vendor and product id.
KNOWN_USB_DEVICES = {
    (0x0483, 0x5740): "NanoVNA",
    (0x16C0, 0x0483): "AVNA",
    (0x04B4, 0x0008): "NanoVNA-V2",
}
LAST_VNA_PORT_SETTING = "last_vna_port_usb_ids"
PORT_LOOKUP_TIMEOUT_SECONDS = 3

def set_serial_output(text: str) -> None:
    document.getElementById("serial_output").innerText = text


def _usb_port_key(port: Any) -> str | None:
    info = port.getInfo()
    vendor_id = getattr(info, "usbVendorId", None)
    product_id = getattr(info, "usbProductId", None)
    if vendor_id is None or product_id is None:
        return None
    vendor_id = int(vendor_id)
    product_id = int(product_id)
    if not (0 <= vendor_id <= 0xFFFF and 0 <= product_id <= 0xFFFF):
        return None
    return f"{vendor_id:04x}:{product_id:04x}"


def _calibration_device_id(
    identity: DeviceInfo, usb_port_key: str | None
) -> str | None:
    if identity.serial_number:
        return identity.serial_number
    if usb_port_key is None or not identity.model_key:
        return None
    return (
        f"fallback:usb:{usb_port_key}:protocol:{identity.protocol}:"
        f"model:{identity.model_key}"
    )


async def _find_previously_used_port(
    serial: Any, *, report_errors: bool = True
) -> Any | None:
    store = getattr(window, "calibrationStore", None)
    load_setting = getattr(store, "loadSetting", None)
    get_ports = getattr(serial, "getPorts", None)
    if not callable(load_setting) or not callable(get_ports):
        return None
    try:
        previous_key = await load_setting(LAST_VNA_PORT_SETTING)
        if not previous_key:
            return None
        matching_ports = [
            port
            for port in await get_ports()
            if bool(getattr(port, "connected", True))
            and _usb_port_key(port) == previous_key
        ]
    except Exception as error:
        if report_errors:
            message = (
                f"Could not look up the previously used VNA port: "
                f"{type(error).__name__}: {error}"
            )
            _record_vna_diagnostic_warning(message)
        return None
    if len(matching_ports) == 1:
        return matching_ports[0]
    if len(matching_ports) > 1:
        _record_vna_diagnostic_warning(
            "Several authorized serial ports match the previously used USB "
            "vendor/product IDs; showing the port picker."
        )
    return None


async def _preload_previously_used_port() -> None:
    global previously_used_port, previous_port_lookup_ready
    try:
        serial = getattr(window.navigator, "serial", None)
        if serial is not None:
            previously_used_port = await asyncio.wait_for(
                _find_previously_used_port(serial, report_errors=False),
                timeout=PORT_LOOKUP_TIMEOUT_SECONDS,
            )
    except TimeoutError:
        _record_vna_diagnostic_warning(
            "Looking up the previously used VNA port timed out; "
            "select a port when connecting."
        )
    finally:
        previous_port_lookup_ready = True
        update_prototype_standard_controls()


def _schedule_previous_port_lookup() -> None:
    global previous_port_lookup_ready
    try:
        asyncio.get_running_loop().create_task(_preload_previously_used_port())
    except RuntimeError:
        previous_port_lookup_ready = True


async def _remember_previously_used_port(port_key: str | None) -> None:
    if port_key is None:
        return
    store = getattr(window, "calibrationStore", None)
    save_setting = getattr(store, "saveSetting", None)
    if not callable(save_setting):
        return
    try:
        await save_setting(LAST_VNA_PORT_SETTING, port_key)
    except Exception as error:
        message = (
            f"Could not remember the VNA port: {type(error).__name__}: {error}"
        )
        _record_vna_diagnostic_warning(message)


_schedule_previous_port_lookup()


def _start_vna_diagnostics() -> None:
    global vna_diagnostic_report
    navigator = window.navigator
    vna_diagnostic_report = create_diagnostic_report(
        getattr(navigator, "userAgent", None),
        getattr(navigator, "serial", None) is not None,
    )
    vna_diagnostic_report["connection"]["number"] = next(connection_sequence)
    update_prototype_standard_controls()


def _record_vna_diagnostic_error(stage: str, message: str) -> None:
    global vna_diagnostic_report
    if vna_diagnostic_report is None:
        _start_vna_diagnostics()
    record_error(vna_diagnostic_report, stage, message)


def _record_vna_diagnostic_warning(message: str) -> None:
    global vna_diagnostic_report
    if vna_diagnostic_report is None:
        _start_vna_diagnostics()
    record_warning(vna_diagnostic_report, message)


def zoom_scan_parameters() -> tuple[float, float] | None:
    result = latest_resonance
    if (
        not sweep_running
        or not document.getElementById("search_resonance").checked
        or result is None
        or resonance_search is None
        or resonance_search.state != ScanState.GOOD_SCAN
        or result.state_after != ScanState.GOOD_SCAN
        or not result.circle_ok
        or result.f_res is None
        or result.bint_est is None
        or not math.isfinite(result.f_res)
        or not math.isfinite(result.bint_est)
        or result.f_res <= 0
        or result.bint_est <= 0
    ):
        return None
    return result.f_res, result.bint_est


def update_prototype_standard_controls() -> None:
    connected = vna_connection_active()
    demo = demo_mode_active()
    measurements = active_calibration_measurements()
    highlight_source_choices = (
        not connected and not demo and not connection_in_progress
    )
    for label_id in ("connect_label", "demo_label"):
        document.getElementById(label_id).classList.toggle(
            "bg-yellow-300", highlight_source_choices
        )
    document.getElementById("prototype_vna").checked = connected
    document.getElementById("prototype_vna").disabled = (
        not previous_port_lookup_ready or prototype_dialog_busy or connection_in_progress or demo
    )
    document.getElementById("prototype_demo").checked = demo
    document.getElementById("prototype_demo").disabled = prototype_dialog_busy or connection_in_progress or connected
    document.getElementById("prototype_vna_show_label").hidden = False
    vna_info_toggle = document.getElementById("prototype_vna_show")
    vna_info_toggle.disabled = not connected
    document.getElementById("prototype_vna_info").hidden = (
        not connected or not vna_info_toggle.checked
    )
    document.getElementById("calibration_controls").disabled = not sweep_source_available()
    enabled = sweep_source_available() and not prototype_dialog_busy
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
    download_button = document.getElementById("download_vna_info")
    download_button.hidden = False
    download_button.disabled = vna_diagnostic_report is None
    s1p_download_available = demo or (connected and vna_device is not None)
    document.getElementById("s1p_download_label").hidden = False
    s1p_scan_enabled = (
        s1p_download_available
        and not prototype_dialog_busy
        and not connection_in_progress
        and sweep_running
        and zoom_scan_parameters() is not None
    )
    fine_scan_button = document.getElementById("fine_scan_open")
    fine_scan_button.hidden = False
    fine_scan_button.disabled = not s1p_scan_enabled
    zoom_scan_button = document.getElementById("zoom_scan_open")
    zoom_scan_button.hidden = False
    zoom_scan_button.disabled = not s1p_scan_enabled


@when("change", "#prototype_demo")
async def change_demo(event) -> None:
    global demo_source, demo_previous_text, demo_previous_visibility
    global latest_frequency_range_hz, latest_measurement, latest_resonance
    global prototype_dialog_busy, resonance_search, restart_after_stop
    if prototype_dialog_busy or connection_in_progress or vna_connection_active():
        update_prototype_standard_controls()
        return
    requested = event.target.checked
    prototype_dialog_busy = True
    update_prototype_standard_controls()
    try:
        if settings_restore_task is not None:
            await settings_restore_task
        if requested and not demo_mode_active():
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
        elif not requested and demo_mode_active():
            restart_after_stop = False
            request_sweep_stop()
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
    global prototype_dialog_busy, restart_after_stop
    global vna_device, vna_sweep_supported, web_serial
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
        elif vna_connection_active():
            restart_after_stop = False
            vna_sweep_supported = False
            request_sweep_stop()
            update_prototype_standard_controls()
            if sweep_task is not None:
                await sweep_task
            try:
                if vna_device is not None:
                    await vna_device.close()
                else:
                    await web_serial.close()
            finally:
                # A lost USB device must not keep the UI connected if close fails.
                web_serial = None
                set_serial_button(None)
            set_serial_output("VNA disconnected.")
    except Exception as e:
        action = "connection" if requested else "disconnection"
        message = f"VNA {action} failed: {type(e).__name__}: {e}"
        print(message)
        _record_vna_diagnostic_error(action, message)
        set_serial_output(message)
    finally:
        if not requested and not vna_connection_active() and vna_diagnostic_report is not None:
            vna_diagnostic_report["connection"]["status"] = "disconnected"
            vna_diagnostic_report["connection"]["currently_connected"] = False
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
    schematic_url = f"./static/{name}-reference.png"
    if BUILD_ID != "local (development)":
        schematic_url += f"?v={BUILD_ID}"
    schematic.src = schematic_url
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
        request_calibration_cancel(event)


@when("click", "#prototype_dialog_cancel")
def request_calibration_cancel(event) -> None:
    global calibration_cancel_requested
    if prototype_dialog_busy:
        event.preventDefault()
        calibration_cancel_requested = True
        document.getElementById("prototype_dialog_cancel").disabled = True
        document.getElementById("prototype_dialog_progress").innerText = (
            "Cancelling after the current segment..."
        )


@when("click", "#prototype_dialog_ok")
async def confirm_prototype_dialog(event) -> None:
    global calibration_cancel_requested, latest_frequency_range_hz, latest_measurement
    global latest_resonance, prototype_dialog_busy
    if prototype_dialog_busy:
        return
    if prototype_pending_id is None:
        return
    if demo_mode_active():
        document.getElementById("prototype_dialog").close("ok")
        return
    prototype_dialog_busy = True
    calibration_cancel_requested = False
    previous_chart = (latest_measurement, latest_frequency_range_hz, latest_resonance)
    waiting = document.getElementById("prototype_dialog_wait")
    setup = document.getElementById("prototype_dialog_setup")
    chart = document.getElementById("smith_chart")
    chart_width = chart.style.width
    dialog = document.getElementById("prototype_dialog")
    ok_button = document.getElementById("prototype_dialog_ok")
    cancel_button = document.getElementById("prototype_dialog_cancel")
    document.getElementById("prototype_dialog_progress").innerText = "Please wait"
    setup.hidden = True
    waiting.hidden = False
    dialog.classList.add("calibration-measuring")
    chart.style.width = "100%"
    document.getElementById("prototype_dialog_chart").appendChild(chart)
    ok_button.disabled = True
    cancel_button.disabled = False
    document.getElementById("prototype_vna").disabled = True
    document.getElementById("prototype_dialog_error").innerText = ""
    update_prototype_standard_controls()
    try:
        window.updateLiveSvgChart(
            document.getElementById("smith_chart_plot"), smith_chart_data()
        )
        update_bar_help_positions()
        name = prototype_pending_id.removeprefix("prototype_")
        completed = await calibration_save(name, remeasure=True)
        if calibration_cancel_requested:
            document.getElementById("prototype_dialog").close("cancel")
        elif completed:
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
        if calibration_cancel_requested:
            latest_measurement, latest_frequency_range_hz, latest_resonance = previous_chart
        calibration_cancel_requested = False
        prototype_dialog_busy = False
        document.getElementById("smith_chart_home").appendChild(chart)
        chart.style.width = chart_width
        dialog.classList.remove("calibration-measuring")
        setup.hidden = False
        waiting.hidden = True
        ok_button.disabled = False
        cancel_button.disabled = False
        document.getElementById("prototype_vna").disabled = False
        update_prototype_standard_controls()
        update_smith_chart()


def storage_status(text: str) -> None:
    calibration_storage_ui.storage_status(text)


def validate_setting(name: str, value: str) -> None:
    settings_ui.validate(name, value)


def apply_setting(name: str, value: str) -> None:
    settings_ui.apply(name, value)


def report_setting_errors() -> None:
    settings_ui.report_errors()


def queue_setting_storage(name: str, value: str) -> None:
    settings_ui.queue_storage(name, value)


async def write_setting_storage(
    name: str, value: str, revision: int, previous: asyncio.Task[None] | None
) -> None:
    await settings_ui.write_storage(name, value, revision, previous)


async def restore_settings() -> None:
    await settings_ui.restore()


def report_storage_status(identity: str, text: str) -> None:
    calibration_storage_ui.report_storage_status(identity, text)


def queue_calibration_storage(part: str, data: str | None) -> None:
    calibration_storage_ui.queue_storage(part, data)


async def write_calibration_storage(
    identity: str,
    part: str,
    revision: int,
    data: str | None,
    previous: asyncio.Task[None] | None,
) -> None:
    await calibration_storage_ui.write_storage(
        identity, part, revision, data, previous
    )


def set_standard_saved(name: str) -> None:
    calibration_storage_ui.set_standard_saved(name)


async def restore_calibration(identity: str | None) -> None:
    await calibration_storage_ui.restore(identity)


def show_calibration() -> None:
    chart = document.getElementById("smith_chart")
    window.updateLiveSvgChart(
        document.getElementById("smith_chart_plot"), smith_chart_data()
    )
    document.getElementById("coupling_bar_help").hidden = True
    document.getElementById("tuning_bar_help").hidden = True
    document.getElementById("loaded_bandwidth_help").hidden = True
    document.getElementById("intrinsic_bandwidth_help").hidden = True
    chart.hidden = False
    document.getElementById("calibration_section").hidden = False


def update_bar_help_positions() -> None:
    chart = document.getElementById("smith_chart")
    bounds = chart.getBoundingClientRect()
    for button_id, anchor_id in (
        ("coupling_bar_help", "resonance-coupling-help-anchor"),
        ("tuning_bar_help", "resonance-tuning-help-anchor"),
        ("loaded_bandwidth_help", "resonance-loaded-bandwidth"),
        ("intrinsic_bandwidth_help", "resonance-bandwidth"),
    ):
        button = document.getElementById(button_id)
        anchor = document.getElementById(anchor_id)
        if not anchor or not bounds.width or not bounds.height:
            button.hidden = True
            continue
        bar_bounds = anchor.getBoundingClientRect()
        if not bar_bounds.width or not bar_bounds.height:
            button.hidden = True
            continue
        if button_id == "loaded_bandwidth_help":
            horizontal_anchor = bar_bounds.left
            button.style.transform = "translate(0, -100%)"
        else:
            horizontal_anchor = bar_bounds.right
        button.style.left = f"{100 * (horizontal_anchor - bounds.left) / bounds.width}%"
        button.style.top = f"{100 * (bar_bounds.top - bounds.top) / bounds.height}%"
        button.hidden = False


def update_smith_chart() -> None:
    measurements = active_calibration_measurements()
    calibrating = prototype_dialog_busy and prototype_pending_id is not None
    selected = {
        name: measurement
        for name, measurement in measurements.items()
        if document.getElementById(f"{name}_show").checked
    }
    live = latest_measurement.s11_raw if latest_measurement is not None else None
    if (
        not calibrating and not demo_mode_active()
        and sol_calibration is not None and latest_measurement is not None
    ):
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
    elif calibrating and sol_calibration is not None:
        document.getElementById("calibration_status").innerText = (
            "SOL calibration active (calibration sweep shows raw S11)."
        )
    frequencies = latest_measurement.frequencies_hz if live is not None else None
    resonance = None if calibrating else latest_resonance
    park_scan = (
        not calibrating and resonance_search is not None
        and resonance_search.state == ScanState.PARK_SCAN
    )
    try:
        chart_data = smith_chart_data(
            live, selected, frequencies_hz=frequencies, resonance=resonance,
            frequency_range_hz=latest_frequency_range_hz,
            park_scan=park_scan,
            target_frequency_hz=target_resonance_mhz * 1e6,
        )
    except ValueError as e:
        if resonance is None:
            raise
        document.getElementById("resonance_status").innerText = (
            f"Resonance display failed: {e}. Showing measured values."
        )
        chart_data = smith_chart_data(
            live, selected, frequencies_hz=frequencies,
            frequency_range_hz=latest_frequency_range_hz,
            park_scan=park_scan,
        )
    else:
        status = document.getElementById("resonance_status")
        if status.innerText.startswith("Resonance display failed:"):
            status.innerText = (
                "Resonance search paused."
                if not document.getElementById("search_resonance").checked
                else ""
            )
    active = document.activeElement
    park_help_focused = active is not None and active.id == "park_scan_help"
    window.updateLiveSvgChart(document.getElementById("smith_chart_plot"), chart_data)
    update_bar_help_positions()
    if park_help_focused:
        park_help = document.getElementById("park_scan_help")
        if park_help:
            park_help.focus()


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
        and supported_vna_available()
    ):
        schedule_automatic_sweep()


def set_resonance_measurements(
    frequency_hz: float | None, bandwidth_hz: float | None = None
) -> None:
    global displayed_resonance_hz
    displayed = (
        f"{frequency_hz / 1e6:.6f}" if frequency_hz is not None else "-"
    )
    document.getElementById("resonance_found").innerText = displayed
    displayed_resonance_hz = (
        int(Decimal(displayed) * 1_000_000)
        if frequency_hz is not None and math.isfinite(frequency_hz) and frequency_hz > 0
        else None
    )
    document.getElementById("copy_resonance_frequency").disabled = (
        displayed_resonance_hz is None
    )
    if displayed_resonance_hz is None:
        document.getElementById("copy_resonance_status").innerText = ""
    document.getElementById("bint_measured").innerText = (
        f"{bandwidth_hz / 1e3:.3f}"
        if frequency_hz is not None and bandwidth_hz is not None else "-"
    )


@when("click", "#copy_resonance_frequency")
async def copy_resonance_frequency(event) -> None:
    status = document.getElementById("copy_resonance_status")
    frequency_hz = displayed_resonance_hz
    if frequency_hz is None:
        status.innerText = "No measured frequency to copy."
        return
    clipboard = getattr(window.navigator, "clipboard", None)
    if clipboard is None:
        status.innerText = "Clipboard unavailable; use a secure browser context."
        return
    try:
        await clipboard.writeText(str(frequency_hz))
    except JsException as error:
        status.innerText = f"Could not copy frequency: {error}"
    else:
        status.innerText = ""


def schedule_automatic_sweep() -> None:
    global auto_sweep_start_pending, restart_after_stop
    if fine_scan_active:
        return
    if sweep_in_progress:
        restart_after_stop = True
    elif not auto_sweep_start_pending:
        auto_sweep_start_pending = True
        asyncio.create_task(start_automatic_sweep())


async def start_automatic_sweep() -> None:
    global auto_sweep_start_pending
    auto_sweep_start_pending = False
    if fine_scan_active:
        return
    if (
        resonance_sweep_calibration_available()
        and document.getElementById("search_resonance").checked
        and sweep_source_available()
    ):
        if sweep_in_progress:
            if not sweep_running:
                schedule_automatic_sweep()
        else:
            await run_sweep()


def pause_resonance_search() -> None:
    global resonance_pause_requested, restart_after_stop
    restart_after_stop = False
    if sweep_in_progress:
        resonance_pause_requested = True
        request_sweep_stop()
    document.getElementById("resonance_status").innerText = "Resonance search paused."


@when("change", "#search_resonance")
def change_resonance_search(event) -> None:
    global latest_resonance, resonance_search
    if not resonance_sweep_calibration_available():
        return
    if not document.getElementById("search_resonance").checked:
        pause_resonance_search()
    else:
        resonance_search = None
        latest_resonance = None
        set_resonance_measurements(None)
        update_smith_chart()
        document.getElementById("resonance_status").innerText = "Resonance search waiting for sweep."
        if sweep_source_available() and not sweep_running:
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


def change_scan_option(name: str) -> None:
    setting_edits[name] = setting_edits.get(name, 0) + 1
    value = document.getElementById(name).value
    try:
        validate_setting(name, value)
    except ValueError as error:
        document.getElementById(f"{name}_status").innerText = str(error)
        return
    document.getElementById(f"{name}_status").innerText = ""
    apply_setting(name, value)
    queue_setting_storage(name, value)


@when("input", "#step_ratio_initial")
def change_step_ratio_initial(event) -> None:
    change_scan_option("step_ratio_initial")


@when("input", "#good_pts")
def change_good_pts(event) -> None:
    change_scan_option("good_pts")


@when("input", "#pause_between_good_scans")
def change_pause_between_good_scans(event) -> None:
    change_scan_option("pause_between_good_scans")


@when("click", "#reset_scan_options")
def reset_scan_options(event) -> None:
    for name, value in (
        ("step_ratio_initial", constants.STEP_RATIO_INITIAL),
        ("good_pts", constants.GOOD_PTS),
        ("pause_between_good_scans", constants.PAUSE_BETWEEN_GOOD_SCANS_MS),
    ):
        document.getElementById(name).value = str(value)
        change_scan_option(name)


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
    global active_connection_number, device_id, latest_frequency_range_hz, latest_measurement
    global vna_device, vna_sweep_supported
    device_info = document.getElementById("serial_device_info")
    if port is None:
        active_connection_number = None
        vna_device = None
        vna_sweep_supported = False
        device_id = None
        latest_measurement = None
        latest_frequency_range_hz = None
        reset_calibrations()
        document.getElementById("calibration_section").hidden = True
        chart = document.getElementById("smith_chart")
        chart.hidden = True
        document.getElementById("smith_chart_plot").innerHTML = ""
        document.getElementById("coupling_bar_help").hidden = True
        document.getElementById("tuning_bar_help").hidden = True
        document.getElementById("loaded_bandwidth_help").hidden = True
        document.getElementById("intrinsic_bandwidth_help").hidden = True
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
    if demo_mode_active():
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
    global active_connection_number, device_id, restart_after_stop, vna_device, web_serial
    global initial_vna_sweep_pending, previously_used_port, previous_port_lookup_ready
    global vna_sweep_supported
    _start_vna_diagnostics()
    serial = getattr(window.navigator, "serial", None)
    if serial is None:
        message = "Web Serial is not supported by this browser. Use Chrome or Edge."
        _record_vna_diagnostic_error("browser", message)
        set_serial_output(message)
        return False
    try:
        port = previously_used_port if previous_port_lookup_ready else None
        if port is not None and not bool(getattr(port, "connected", True)):
            port = None
            previously_used_port = None
        reused_previous_port = port is not None
        if port is None:
            port = await serial.requestPort()
    except Exception as e:
        message = f"No serial port selected: {type(e).__name__}: {e}"
        _record_vna_diagnostic_error("port_selection", message)
        set_serial_output(message)
        return False
    description = describe_port(port)
    info = port.getInfo()
    usb_vendor_id = getattr(info, "usbVendorId", None)
    usb_product_id = getattr(info, "usbProductId", None)
    vna_diagnostic_report["connection"].update(
        {
            "description": description,
            "usb_vendor_id": usb_vendor_id,
            "usb_product_id": usb_product_id,
            "status": "port_selected",
            "port_selection_method": (
                "previously_authorized" if reused_previous_port else "user_selected"
            ),
        }
    )
    set_serial_output(description)

    if sweep_task is not None and sweep_task is not asyncio.current_task():
        restart_after_stop = False
        request_sweep_stop()
        await sweep_task
    if vna_connection_active():
        if vna_device is not None:
            await vna_device.close()
        else:
            await web_serial.close()
        web_serial = None
        set_serial_button(None)
    last_failure_message = ""

    def create_transport(selected_port):
        global web_serial
        web_serial = WebSerial(selected_port)
        return web_serial

    def on_port_open() -> None:
        vna_diagnostic_report["connection"]["status"] = "port_open"
        vna_diagnostic_report["connection"]["currently_connected"] = True
        set_serial_output(
            f"{description}. Opened, traffic is logged to the console."
        )

    async def prepare_identification() -> None:
        if settings_restore_task is not None:
            await settings_restore_task
        await restore_settings()
        set_serial_button(port)

    def on_attempt_failed(
        attempt: int, stage: str, failure: Exception, retry: bool
    ) -> None:
        global vna_device
        nonlocal last_failure_message
        message = (
            f"{description}. Could not open: "
            f"{type(failure).__name__}: {failure}"
            if stage == "port_open"
            else (
                f"VNA identification failed: {type(failure).__name__}: "
                f"{failure}."
            )
        )
        if isinstance(failure, UnsupportedVnaProtocolError):
            message += " The selected device is not supported by the current VNA protocol."
        elif not retry:
            message += (
                f" Connection failed after {MAX_CONNECT_ATTEMPTS} attempts."
            )
        last_failure_message = message
        _record_vna_diagnostic_error(stage, f"Attempt {attempt}: {message}")
        vna_diagnostic_report["connection"]["status"] = (
            "open_failed" if stage == "port_open" else "identification_failed"
        )
        vna_diagnostic_report["connection"]["currently_connected"] = False
        vna_device = None
        if retry:
            vna_diagnostic_report["connection"]["status"] = "retrying"
            set_serial_output(
                f"{message} Retrying connection "
                f"({attempt + 1}/{MAX_CONNECT_ATTEMPTS})."
            )

    def on_transport_closed() -> None:
        global web_serial
        web_serial = None

    def on_close_failed(close_error: Exception) -> None:
        close_message = (
            f"Serial port cleanup failed: {type(close_error).__name__}: "
            f"{close_error}"
        )
        _record_vna_diagnostic_error("port_close", close_message)

    connection = await open_and_identify_vna(
        port,
        create_transport=create_transport,
        prepare_identification=prepare_identification,
        identify=connect_vna,
        on_port_open=on_port_open,
        on_attempt_failed=on_attempt_failed,
        on_transport_closed=on_transport_closed,
        on_close_failed=on_close_failed,
    )
    if connection.device is None:
        if reused_previous_port:
            previously_used_port = None
            previous_port_lookup_ready = True
            last_failure_message += (
                " The saved port did not respond. Click Connect again to "
                "choose a port."
            )
        document.getElementById("serial_device_info").innerText = (
            last_failure_message
        )
        set_serial_output(last_failure_message)
        set_serial_button(None)
        return False

    vna_device = connection.device
    active_connection_number = vna_diagnostic_report["connection"]["number"]
    if connection.attempts_made > 1:
        _record_vna_diagnostic_warning(
            f"VNA connection succeeded on attempt {connection.attempts_made} "
            f"of {MAX_CONNECT_ATTEMPTS}."
        )
    identity = vna_device.info
    usb_port_key = _usb_port_key(port)
    calibration_device_id = _calibration_device_id(identity, usb_port_key)
    support = get_vna_support_status(
        identity.protocol_family,
        identity.model_key,
    )
    vna_diagnostic_report["device_identity"] = asdict(identity)
    vna_diagnostic_report["support_status"] = support.as_dict()
    vna_diagnostic_report["connection"]["status"] = "identified"
    document.getElementById(
        "serial_device_info"
    ).innerText = (
        f"{description}. Model: {support.model_name}. "
        f"FW: {identity.firmware_version or 'unavailable'}. "
        f"SN: {identity.serial_number or 'unavailable'}."
        + (
            " Calibration uses a USB/model fallback ID; identical devices "
            "may share it."
            if identity.serial_number is None and calibration_device_id is not None
            else ""
        )
    )
    if not support.protocol_implemented:
        message = f"Unsupported VNA protocol: {support.protocol_family}."
        vna_diagnostic_report["connection"]["status"] = "unsupported_protocol"
        _record_vna_diagnostic_error("protocol", message)
        set_serial_output(message)
        vna_diagnostic_report["connection"]["currently_connected"] = False
        await vna_device.close()
        web_serial = None
        set_serial_button(None)
        return False

    await _remember_previously_used_port(usb_port_key)
    previously_used_port = port
    previous_port_lookup_ready = True

    if (identity.firmware_version or "").startswith("Bootloader "):
        vna_diagnostic_report["connection"]["status"] = "bootloader"
        set_serial_output("Sweep unavailable: VNA is in bootloader mode.")
        return True
    device_id = calibration_device_id
    await restore_calibration(device_id)
    vna_sweep_supported = True
    initial_vna_sweep_pending = True
    show_calibration()
    if not support.hardware_tested:
        warning = (
            f"Untested VNA model: {support.model_name}. "
            "Use is possible, but nothing is guaranteed."
        )
        _record_vna_diagnostic_warning(warning)
        set_serial_output(warning)
    else:
        set_serial_output(f"Connected to {support.model_name}.")
    update_prototype_standard_controls()
    return True


async def reconnect_after_initial_sweep_error(port: Any, identity: DeviceInfo) -> bool:
    global active_connection_number, connection_in_progress, vna_device
    global vna_sweep_supported, web_serial
    previous_device = vna_device
    connection_in_progress = True
    vna_sweep_supported = False
    update_prototype_standard_controls()
    transport = None
    transport_opened = False
    reconnected = False
    try:
        if previous_device is not None:
            try:
                await previous_device.close()
            except (TimeoutError, OSError, JsException) as error:
                raise RuntimeError(f"Could not close the VNA connection: {error}") from error
        web_serial = None
        vna_device = None
        if not sweep_running:
            return False
        transport = WebSerial(port)
        await asyncio.wait_for(transport.open(), timeout=CONNECT_PORT_OPEN_TIMEOUT_S)
        transport_opened = True
        device = await connect_vna(transport)
        if device.info != identity:
            raise RuntimeError("VNA identity changed during automatic reconnection.")
        await device.initialize()
        web_serial = transport
        vna_device = device
        vna_sweep_supported = True
        active_connection_number = next(connection_sequence)
        if vna_diagnostic_report is not None:
            vna_diagnostic_report["connection"].update(
                number=active_connection_number, status="identified", currently_connected=True
            )
        reconnected = True
        return True
    finally:
        cleanup_error = None
        if not reconnected:
            if transport is not None:
                try:
                    await transport.close()
                except Exception as error:
                    cleanup_error = error
                    print(f"Serial port cleanup failed: {type(error).__name__}: {error}")
                    _record_vna_diagnostic_error(
                        "port_close",
                        f"Serial port cleanup failed: {type(error).__name__}: {error}",
                    )
            web_serial = None
            vna_device = None
            active_connection_number = None
            if vna_diagnostic_report is not None:
                vna_diagnostic_report["connection"].update(
                    status="disconnected", currently_connected=False
                )
        connection_in_progress = False
        update_prototype_standard_controls()
        if cleanup_error is not None and transport_opened:
            raise RuntimeError(
                f"Serial port cleanup failed: {cleanup_error}"
            ) from cleanup_error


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
        if not supported_vna_available():
            set_serial_output("Connect a supported VNA before measuring a calibration standard.")
            return False
        if sweep_task is not None:
            await sweep_task
    if calibration_cancel_requested:
        set_serial_output(f"{name.upper()} calibration cancelled.")
        return False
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
    except CalibrationCancelled:
        set_serial_output(f"{name.upper()} calibration cancelled.")
        return False
    except RuntimeError as e:
        set_serial_output(f"{name.upper()} measurement failed: {e}")
        return False
    finally:
        update_prototype_standard_controls()

    if calibration_cancel_requested:
        set_serial_output(f"{name.upper()} calibration cancelled.")
        return False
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
    if demo_mode_active() or calibration_clear_in_progress:
        return
    calibration_text_revision += 1
    calibration_text_dirty = device_id is None
    if device_id is not None:
        queue_calibration_storage(
            "text", encode_text(document.getElementById("calibration_text").value)
        )


def collect_export_metadata() -> dict[str, str]:
    try:
        app_version = version("magloop-vna")
    except PackageNotFoundError:
        app_version = "unavailable (package metadata not installed)"
    navigator = window.navigator
    agent_data = getattr(navigator, "userAgentData", None)
    browser_platform = (
        getattr(agent_data, "platform", None)
        or getattr(navigator, "platform", None)
        or "unavailable"
    )
    pyscript_script = document.querySelector('script[src*="pyscript.net/releases/"][src*="/core.js"]')
    return {
        "vna_info": (
            "Demo VNA" if demo_mode_active()
            else document.getElementById("serial_device_info").innerText or "unavailable"
        ),
        "browser_platform": browser_platform,
        "browser_user_agent": getattr(navigator, "userAgent", None) or "unavailable",
        "package_version": app_version,
        "page_build": BUILD_ID,
        "pyscript_source": getattr(pyscript_script, "src", None) or "unavailable",
        "python_version": sys.version.split()[0],
        "pyodide_version": getattr(pyodide, "__version__", "unavailable"),
        "numpy_version": np.__version__,
        "source": SOURCE_URL,
        "commit": GIT_COMMIT,
    }


def s1p_metadata_comments(metadata: Mapping[str, str]) -> tuple[str, ...]:
    return (
        f"VNA info: {metadata['vna_info']}",
        f"Browser-reported OS platform: {metadata['browser_platform']}",
        f"Browser user agent: {metadata['browser_user_agent']}",
        f"magloop_vna package version: {metadata['package_version']}; page build: {metadata['page_build']}",
        f"PyScript source: {metadata['pyscript_source']}",
        f"Python: {metadata['python_version']}; Pyodide: {metadata['pyodide_version']}; "
        f"NumPy: {metadata['numpy_version']}",
        f"Source: {metadata['source']}",
        f"Commit: {metadata['commit']}",
    )


@when("click", "#calibration_file_save")
def save_calibration_file(event) -> None:
    status = document.getElementById("calibration_file_status")
    try:
        text = document.getElementById("calibration_text").value
        measurements = active_calibration_measurements()
        vna_identity: dict[str, object] | None = None
        if demo_mode_active():
            vna_identity = {
                "model": "Demo VNA",
                "protocol": "demo",
                "serial_number": None,
            }
        else:
            if vna_device is not None:
                info = vna_device.info
                vna_identity = {
                    "model": info.model,
                    "model_key": info.model_key,
                    "protocol": info.protocol,
                    "firmware_version": info.firmware_version,
                    "hardware_revision": info.hardware_revision,
                    "serial_number": info.serial_number,
                    "calibration_id": device_id,
                    "variant": info.variant,
                    "protocol_version": info.protocol_version,
                }
            elif device_id is not None:
                vna_identity = {
                    "serial_number": None,
                    "calibration_id": device_id,
                }
        data = encode_calibration_file(
            measurements, text, vna_identity=vna_identity, metadata=collect_export_metadata()
        )
        window.calibrationFiles.save(data, text)
    except Exception as e:
        message = f"Calibration file save failed: {type(e).__name__}: {e}"
        print(message)
        status.innerText = message
    else:
        status.innerText = "Calibration file download started."


@when("click", "#download_vna_info")
def download_vna_info(event) -> None:
    status = document.getElementById("vna_info_status")
    if vna_diagnostic_report is None:
        status.innerText = "Connect or attempt to connect a VNA before downloading its info."
        return
    try:
        metadata = collect_export_metadata()
        report = {
            "metadata": {
                key: value for key, value in metadata.items()
                if key not in {
                    "vna_info", "browser_user_agent", "package_version", "page_build"
                }
            },
            **vna_diagnostic_report,
            "scan_history": list(scan_history),
        }
        report["application"] = {
            **report["application"],
            "version": metadata["package_version"],
            "build": metadata["page_build"],
        }
        data, filename = serialize_diagnostic_report(
            report,
            vna_connection_active(),
            VNA_DEVICE_PROFILES,
        )
        window.calibrationFiles.save(data, filename)
    except Exception as e:
        message = f"VNA info download failed: {type(e).__name__}: {e}"
        _record_vna_diagnostic_error("report_download", message)
        status.innerText = message
        return
    status.innerText = "VNA info JSON download started."


@when("click", "#fine_scan_open")
async def open_fine_scan_dialog(event) -> None:
    global fine_scan_mode
    if prototype_dialog_busy or connection_in_progress:
        return
    fine_scan_mode = "fine"
    document.getElementById("fine_scan_title").innerText = "Download fine .s1p"
    document.getElementById("fine_scan_duration").innerText = (
        "Demo: interpolated, already calibrated recording."
        if demo_mode_active()
        else "The scan will take about 3 minutes. Actual duration depends on the VNA."
    )
    document.getElementById("fine_scan_description").innerText = (
        "1.3–60 MHz, 200 segments of 101 points. "
        "Frequency spacing increases approximately with f²."
    )
    await _open_fine_scan_dialog()


@when("click", "#zoom_scan_open")
async def open_zoom_scan_dialog(event) -> None:
    global fine_scan_mode
    if (
        prototype_dialog_busy or connection_in_progress or not sweep_running
        or zoom_scan_parameters() is None
    ):
        return
    fine_scan_mode = "zoom"
    document.getElementById("fine_scan_title").innerText = "Download zoom.s1p"
    document.getElementById("fine_scan_duration").innerText = (
        f"Demo: inner {MIN_INNER_ZOOM_REPETITIONS}–{MAX_INNER_ZOOM_REPETITIONS}; "
        f"outer {OUTER_ZOOM_REPETITIONS} evaluations."
        if demo_mode_active()
        else f"Inner {MIN_INNER_ZOOM_REPETITIONS}–{MAX_INNER_ZOOM_REPETITIONS} "
        f"sweeps (SE ≤{INNER_ZOOM_STANDARD_ERROR_LIMIT:g} at 95% twice); "
        f"outer {OUTER_ZOOM_REPETITIONS}."
    )
    document.getElementById("fine_scan_description").innerText = (
        "Up to 300 coarse points (1.3–60 MHz); zoom ±2/±12 Bint."
    )
    await _open_fine_scan_dialog()


async def _open_fine_scan_dialog() -> None:
    global fine_scan_active, fine_scan_measuring, fine_scan_cancel_requested
    global fine_scan_data, fine_scan_resume, fine_scan_safe_to_resume
    global fine_scan_device, fine_scan_calibration, fine_scan_demo_source, prototype_dialog_busy
    fine_scan_active = True
    fine_scan_measuring = True
    fine_scan_cancel_requested = False
    fine_scan_data = None
    fine_scan_resume = sweep_running or auto_sweep_start_pending or restart_after_stop
    fine_scan_safe_to_resume = True
    fine_scan_device = vna_device
    fine_scan_calibration = sol_calibration
    fine_scan_demo_source = demo_source
    prototype_dialog_busy = True
    zoom_parameters = zoom_scan_parameters() if fine_scan_mode == "zoom" else None
    demo_frequency = (
        latest_resonance.f_res
        if demo_mode_active() and latest_resonance is not None
        and latest_resonance.f_res is not None
        and math.isfinite(latest_resonance.f_res) and latest_resonance.f_res > 0
        else None
    )
    frequency_hz = (
        zoom_parameters[0] if zoom_parameters is not None
        else demo_frequency if demo_mode_active()
        else last_good_scan_frequency_hz
    )
    frequency = f"{frequency_hz / 1e6:.1f}".replace(".", "p") if frequency_hz is not None else ""
    document.getElementById("fine_scan_filename_prefix").innerText = (
        window.calibrationFiles.suggestS1pPrefix(
            f"demo_{fine_scan_mode}" if demo_mode_active() else fine_scan_mode,
            frequency,
        )
    )
    document.getElementById("fine_scan_status").innerText = ""
    document.getElementById("fine_scan_chart").innerHTML = ""
    document.getElementById("fine_scan_filename_label").hidden = False
    document.getElementById("fine_scan_save").disabled = True
    dialog = document.getElementById("fine_scan_dialog")
    dialog.classList.remove("fine-scan-complete")
    dialog.style.setProperty("--fine-scan-progress", "0%")
    dialog.classList.toggle("fine-scan-zoom", fine_scan_mode == "zoom")
    dialog.classList.add("fine-scan-progress")
    dialog.classList.add("fine-scan-measuring")
    dialog.showModal()
    update_prototype_standard_controls()
    await start_fine_scan()


@when("cancel", "#fine_scan_dialog")
def cancel_fine_scan_dialog(event) -> None:
    event.preventDefault()
    request_fine_scan_cancel()


@when("click", "#fine_scan_cancel")
def request_fine_scan_cancel(event=None) -> None:
    global fine_scan_cancel_requested
    if fine_scan_measuring:
        fine_scan_cancel_requested = True
        document.getElementById("fine_scan_status").innerText = "Cancelling after the current segment..."
    else:
        close_fine_scan_dialog()


def close_fine_scan_dialog() -> None:
    global fine_scan_active, fine_scan_data, prototype_dialog_busy
    if not fine_scan_active or fine_scan_measuring:
        return
    document.getElementById("fine_scan_dialog").close()
    fine_scan_data = None
    fine_scan_active = False
    prototype_dialog_busy = False
    update_prototype_standard_controls()
    if (
        fine_scan_resume and fine_scan_safe_to_resume
        and (
            (fine_scan_demo_source is not None and demo_source is fine_scan_demo_source)
            or (
                fine_scan_demo_source is None and not demo_mode_active()
                and vna_device is fine_scan_device and vna_connection_active()
                and sol_calibration is fine_scan_calibration
            )
        )
        and document.getElementById("search_resonance").checked
    ):
        schedule_automatic_sweep()


@when("click", "#fine_scan_save")
def save_fine_scan(event) -> None:
    if fine_scan_measuring or fine_scan_data is None:
        return
    status = document.getElementById("fine_scan_status")
    try:
        prefix = document.getElementById("fine_scan_filename_prefix").innerText
        text = document.getElementById("fine_scan_filename").value.strip()
        filename = s1p_filename(f"{prefix}{text}.s1p")
        window.calibrationFiles.saveS1p(fine_scan_data, filename)
    except Exception as error:
        status.innerText = f"Could not save S1P: {type(error).__name__}: {error}"
        return
    set_serial_output(f"S1P download started: {filename}")
    close_fine_scan_dialog()


@when("input", "#fine_scan_filename")
def change_fine_scan_filename(event) -> None:
    name = "fine_scan_filename"
    setting_edits[name] = setting_edits.get(name, 0) + 1
    queue_setting_storage(name, document.getElementById(name).value)


def prepare_s1p_scan(
    scan_mode: Literal["fine", "zoom"],
) -> tuple[VnaDevice, SolCalibration | None, tuple[SweepSegment, ...], tuple[SweepSegment, ...]]:
    device: VnaDevice
    calibration: SolCalibration | None
    if demo_mode_active():
        if demo_source.f_min_hz > F_START_HZ or demo_source.f_max_hz < F_STOP_HZ:
            raise ValueError("The demo recording must cover 1.3–60 MHz.")
        device = DemoS1pDevice(demo_source)
        calibration = None
    else:
        if not supported_vna_available() or vna_device is None:
            raise ValueError("Connect a supported VNA before starting the S1P scan.")
        if sol_calibration is None:
            raise ValueError("SOL calibration is required for the S1P scan.")
        device = vna_device
        calibration = sol_calibration
        validate_fine_calibration(calibration)
    if scan_mode == "zoom":
        if not sweep_running:
            raise ValueError("The zoom scan requires the resonance sweep to be running.")
        parameters = zoom_scan_parameters()
        if parameters is None:
            raise ValueError("A valid resonance in good_scan is required for the zoom scan.")
        segments, zoom_segments = zoom_grid(
            parameters[0],
            parameters[1],
            device.info.capabilities.supported_points,
        )
    else:
        segments = overview_grid()
        zoom_segments = ()
    if calibration_capture.begin_sweep() is not None:
        raise ValueError("Wait for the current calibration measurement to finish.")
    return device, calibration, segments, zoom_segments


async def measure_s1p_scan(
    device: VnaDevice,
    calibration: SolCalibration | None,
    segments: tuple[SweepSegment, ...],
    zoom_segments: tuple[SweepSegment, ...],
) -> str:
    status = document.getElementById("fine_scan_status")
    completed_segments: dict[tuple[int, ...], tuple[complex, ...]] = {}

    def show_segment(
        current: int, total: int, segment_frequencies: tuple[int, ...],
        corrected: tuple[complex, ...],
    ) -> None:
        completed_segments[segment_frequencies] = corrected
        document.getElementById("fine_scan_dialog").style.setProperty(
            "--fine-scan-progress", f"{current / total * 100:.4f}%"
        )
        if zoom_segments or current == 1 or current % 10 == 0 or current == total:
            points = sorted(
                (frequency, value)
                for segment_frequencies, segment_values in completed_segments.items()
                for frequency, value in zip(segment_frequencies, segment_values, strict=True)
            )
            frequencies = tuple(frequency for frequency, _ in points)
            values = tuple(value for _, value in points)
            window.updateLiveSvgChart(
                document.getElementById("fine_scan_chart"),
                smith_chart_data(
                    values, frequencies_hz=frequencies,
                    frequency_range_hz=(F_START_HZ, F_STOP_HZ),
                ),
            )

    status.innerText = "Pausing the current sweep..."
    pause_resonance_search()
    if sweep_task is not None:
        await sweep_task
    if fine_scan_cancel_requested:
        raise FineScanCancelled()
    def connected() -> bool:
        if isinstance(device, DemoS1pDevice):
            return demo_source is device.source and not vna_connection_active()
        return (
            not demo_mode_active() and vna_device is device and vna_connection_active()
            and sol_calibration is calibration
        )

    if not connected():
        raise RuntimeError("VNA or calibration changed before the fine scan.")
    await device.initialize()
    comments = s1p_metadata_comments(collect_export_metadata())
    if isinstance(device, DemoS1pDevice):
        comments += (f"Demo source recording: {DEMO_S1P}",)

    def show_progress(current: int, total: int, start_hz: int) -> None:
        status.innerText = (
            f"Scanning sweep {current} of up to {total}: {start_hz / 1e6:.6f} MHz..."
        )

    return await acquire_s1p_scan(
        device,
        calibration,
        segments,
        zoom_segments=zoom_segments,
        comments=comments,
        progress=show_progress,
        on_segment=show_segment,
        cancelled=lambda: fine_scan_cancel_requested,
        connected=connected,
    )


async def start_fine_scan() -> None:
    global fine_scan_measuring, fine_scan_data, fine_scan_safe_to_resume
    status = document.getElementById("fine_scan_status")
    scan_mode = fine_scan_mode
    try:
        device, calibration, segments, zoom_segments = prepare_s1p_scan(scan_mode)
    except ValueError as error:
        pause_resonance_search()
        status.innerText = str(error)
        document.getElementById("fine_scan_dialog").classList.remove("fine-scan-progress")
        fine_scan_measuring = False
        return
    fine_scan_safe_to_resume = False
    try:
        fine_scan_data = await measure_s1p_scan(device, calibration, segments, zoom_segments)
        fine_scan_safe_to_resume = True
        document.getElementById("fine_scan_save").disabled = False
        status.innerText = "Scan complete. Review the result and save or cancel."
        dialog = document.getElementById("fine_scan_dialog")
        dialog.style.setProperty("--fine-scan-progress", "100.0000%")
        dialog.classList.remove("fine-scan-progress")
        dialog.classList.add("fine-scan-complete")
    except FineScanCancelled:
        fine_scan_safe_to_resume = True
    except Exception as error:
        document.getElementById("fine_scan_dialog").classList.remove("fine-scan-progress")
        scan_label = "zoom" if scan_mode == "zoom" else "fine"
        message = f"{scan_label.capitalize()} scan failed: {type(error).__name__}: {error}"
        print(message)
        _record_vna_diagnostic_error(f"{scan_mode}_scan", message)
        status.innerText = message
        set_serial_output(message)
        if fine_scan_resume:
            document.getElementById("search_resonance").checked = False
            document.getElementById("resonance_status").innerText = (
                "Resonance sweep stopped after S1P scan failure; check the VNA before restarting."
            )
    finally:
        fine_scan_measuring = False
        if fine_scan_cancel_requested:
            close_fine_scan_dialog()


@when("click", "#calibration_file_load")
def choose_calibration_file(event) -> None:
    document.getElementById("calibration_file_input").click()


@when("click", "#calibration_clear")
async def clear_calibration(event) -> None:
    global calibration_clear_in_progress, calibration_text_dirty, calibration_text_revision
    global pending_calibration_file, prototype_dialog_busy
    if prototype_dialog_busy or connection_in_progress:
        return
    if demo_mode_active() or not supported_vna_available():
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
    if prototype_dialog_busy or demo_mode_active():
        status.innerText = "Finish the current VNA action before loading a calibration file."
        file_input.value = ""
        return
    if not supported_vna_available():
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


class SweepCommunicationError(RuntimeError):
    pass


def record_resonance_scan(
    state: ScanState,
    segments: tuple[SweepSegment, ...],
    *,
    source: Literal["vna", "demo"],
) -> dict[str, Any]:
    global scan_info_number, scan_info_text, scan_info_tau_s, scan_info_tau_initial_s
    global scan_info_context
    last = segments[-1]
    entry: dict[str, Any] = {
        "number": next(scan_sequence),
        "scan": state.value,
        "source": source,
        "device_id": device_id if source == "vna" else None,
        "connection_number": active_connection_number if source == "vna" else None,
        "start_hz": segments[0].start_hz,
        "stop_hz": last.start_hz + last.step_hz * (last.points - 1),
        "points": sum(segment.points for segment in segments),
        "segments": len(segments),
        "frequencies_hz": [],
        "s11_raw": [],
        "s11_processed": None,
    }
    context = (source, entry["device_id"], entry["connection_number"])
    if context != scan_info_context:
        scan_info_tau_s = None
        scan_info_tau_initial_s = None
        scan_info_context = context
    scan_history.append(entry)
    scan_info_number = (
        0 if state == ScanState.INITIAL_SCAN else scan_info_number + 1
    )
    start_mhz = f"{entry['start_hz'] / 1e6:.6f}".rstrip("0").rstrip(".")
    stop_mhz = f"{entry['stop_hz'] / 1e6:.6f}".rstrip("0").rstrip(".")
    scan_info_text = (
        f"{scan_info_number:03d}_{state.value}_{entry['points']}pts_"
        f"{entry['segments']}_seg_{start_mhz}MHz_{stop_mhz}_MHz"
    )
    update_scan_info()
    return entry


def update_scan_info() -> None:
    delay = (
        f"  tau_initial = {scan_info_tau_initial_s * 1e9:.2f} ns"
        f"  tau_now = {scan_info_tau_s * 1e9:.2f} ns"
        if scan_info_tau_initial_s is not None and scan_info_tau_s is not None else ""
    )
    document.getElementById("scan_info").innerText = scan_info_text + delay


def record_scan_measurement(
    entry: dict[str, Any], frequencies: Sequence[int], values: Sequence[complex]
) -> None:
    for frequency, value in zip(frequencies, values, strict=True):
        entry["frequencies_hz"].append(int(frequency))
        entry["s11_raw"].append([float(value.real), float(value.imag)])


def record_scan_result(entry: dict[str, Any], result: ScanResult) -> None:
    global scan_info_tau_s, scan_info_tau_initial_s
    entry["s11_processed"] = [
        [float(value.real), float(value.imag)] for value in result.gamma
    ]
    scan_info_tau_s = result.tau_s
    scan_info_tau_initial_s = result.tau_initial_s
    update_scan_info()


def play_resonance_beep(scan_result: ScanResult) -> None:
    if (
        not document.getElementById("resonance_beep").checked
        or scan_result.state_before != ScanState.GOOD_SCAN
        or scan_result.state_after != ScanState.GOOD_SCAN
    ):
        return
    frequency = scan_result.f_res
    bandwidth = scan_result.bint_est
    status = document.getElementById("resonance_beep_status")
    if (
        frequency is None
        or not math.isfinite(frequency)
        or bandwidth is None
        or not math.isfinite(bandwidth)
        or bandwidth <= 0
    ):
        status.innerText = "Beep unavailable: resonance frequency or Bint missing."
        return
    beep = getattr(window, "resonanceBeep", None)
    if beep is None:
        status.innerText = "Beep unavailable: audio module not loaded."
        return
    status.innerText = ""
    delta = (frequency - target_resonance_mhz * 1e6) / bandwidth
    beep.play(max(-1, min(1, delta)))


def publish_resonance_result(scan_result: ScanResult) -> None:
    global last_good_scan_frequency_hz, latest_resonance
    if (
        scan_result.state_before == ScanState.GOOD_SCAN
        and scan_result.state_after == ScanState.GOOD_SCAN
        and scan_result.circle_ok
        and scan_result.f_res is not None
        and math.isfinite(scan_result.f_res)
        and scan_result.f_res > 0
    ):
        window.clearPyScriptErrors()
    if (
        vna_connection_active() and not demo_mode_active()
        and scan_result.state_before == ScanState.GOOD_SCAN
        and scan_result.state_after == ScanState.GOOD_SCAN
        and scan_result.circle_ok
        and scan_result.f_res is not None
        and math.isfinite(scan_result.f_res)
        and scan_result.f_res > 0
    ):
        last_good_scan_frequency_hz = scan_result.f_res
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
    play_resonance_beep(scan_result)
    status = document.getElementById("resonance_status")
    delay_warning = (
        "Initial delay is zero; the ±20% limit prevents delay adjustment."
        if scan_result.tau_s == 0
        else "Delay fit reached its ±20% limit around the initial estimate."
    )
    if (
        scan_result.state_before == ScanState.ZOOM_SCAN
        and scan_result.state_after == ScanState.INITIAL_SCAN
    ):
        status.innerText = "No reliable resonance or circle; restarting search."
        if scan_result.tau_limit_reached:
            status.innerText += f" {delay_warning}"
    elif scan_result.tau_limit_reached:
        if (
            scan_result.state_after == ScanState.ZOOM_SCAN
            and status.innerText.startswith("No reliable resonance or circle;")
        ):
            status.innerText = f"No reliable resonance or circle; restarting search. {delay_warning}"
        else:
            status.innerText = delay_warning
    elif (
        scan_result.state_after in (ScanState.GOOD_SCAN, ScanState.PARK_SCAN)
        or not status.innerText.startswith("No reliable resonance or circle;")
    ):
        status.innerText = ""
    update_prototype_standard_controls()


def run_demo_sweep_cycle(source: FileDataSource) -> None:
    global latest_frequency_range_hz, latest_measurement, resonance_search
    if resonance_search is None:
        resonance_search = ResonanceSearch(None, source=source)
    search = resonance_search
    search.set_initial_step_ratio(settings_ui.step_ratio_initial)
    search.set_points(settings_ui.good_pts)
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
    entry = record_resonance_scan(search.state, segments, source="demo")
    measurement = CalibrationMeasurement(frequencies, tuple(source.measure(sample_frequencies)))
    record_scan_measurement(entry, measurement.frequencies_hz, measurement.s11_raw)
    result = search.process(measurement)
    record_scan_result(entry, result)
    publish_resonance_result(result)
    latest_measurement = measurement
    latest_frequency_range_hz = None
    update_smith_chart()
    return result


async def finish_cancelled_calibration(request: asyncio.Future[CalibrationMeasurement]) -> None:
    calibration_capture.cancel_sweep(request)
    if sol_calibration is None or not document.getElementById("search_resonance").checked:
        request_sweep_stop()
    # Let the dialog restore its chart before another sweep starts.
    await asyncio.sleep(0)


async def run_sweep_cycle(vna: VnaDevice) -> ScanResult | None:
    global initial_vna_sweep_pending
    global latest_frequency_range_hz, latest_measurement, latest_resonance, resonance_search
    request = calibration_capture.begin_sweep()
    if request is not None and calibration_cancel_requested:
        await finish_cancelled_calibration(request)
        return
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
        search.set_initial_step_ratio(settings_ui.step_ratio_initial)
        search.set_points(settings_ui.good_pts)
        segments = search.next_segments()
    frequencies: list[int] = []
    values: list[complex] = []
    entry: dict[str, Any] | None = None
    for index, segment in enumerate(segments):
        if (
            not sweep_running
            or sol_calibration is not calibration
            or calibration_capture.begin_sweep() is not request
        ):
            return
        if search is not None and index == 0:
            entry = record_resonance_scan(search.state, segments, source="vna")
        if request is not None and prototype_dialog_busy:
            document.getElementById("prototype_dialog_progress").innerText = (
                f"Please wait, segment {index + 1} of {len(segments)}: "
                f"{segment.start_hz / 1e6:.6f} MHz"
            )
        try:
            part = await vna.sweep(
                start_hz=segment.start_hz,
                stop_hz=segment.start_hz
                + segment.step_hz * (segment.points - 1),
                points=segment.points,
            )
        except IncompleteSweepError:
            raise
        except Exception as e:
            raise SweepCommunicationError(f"{type(e).__name__}: {e}") from e
        initial_vna_sweep_pending = False
        if request is not None and calibration_cancel_requested:
            await finish_cancelled_calibration(request)
            return
        if entry is not None:
            record_scan_measurement(entry, part.frequency_hz, part.s11_raw)
        if (
            not sweep_running
            or sol_calibration is not calibration
            or calibration_capture.begin_sweep() is not request
        ):
            return
        frequencies.extend(part.frequency_hz)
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
    result: ScanResult | None = None
    if search is not None:
        result = search.process(measurement)
        assert entry is not None
        record_scan_result(entry, result)
        publish_resonance_result(result)
    else:
        latest_resonance = None
    latest_measurement = measurement
    latest_frequency_range_hz = frequency_range_hz
    calibration_capture.complete_sweep(request, measurement)
    update_smith_chart()
    set_serial_output(
        f"{'Resonance' if search is not None else 'Calibration'} sweep: "
        f"{measurement.frequencies_hz[0]}-{measurement.frequencies_hz[-1]} Hz "
        f"({len(measurement.frequencies_hz)} points, {len(segments)} segments)."
    )
    return result


def request_sweep_stop() -> None:
    global sweep_running
    sweep_running = False
    if sweep_stop_event is not None:
        sweep_stop_event.set()
    update_prototype_standard_controls()


async def wait_between_scans(delay: float, stop_event: asyncio.Event) -> None:
    if delay == 0:
        await asyncio.sleep(0)
        return
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=delay)
    except TimeoutError:
        pass


async def run_sweep(ready: asyncio.Future[bool] | None = None) -> None:
    global initial_vna_sweep_pending, latest_resonance
    global resonance_pause_requested
    global resonance_search, restart_after_stop
    global sweep_in_progress, sweep_running, sweep_stop_event, sweep_task
    if sweep_in_progress:
        if sweep_running:
            request_sweep_stop()
        if ready is not None:
            ready.set_result(False)
        return

    if (
        resonance_sweep_calibration_available()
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
    update_prototype_standard_controls()
    stop_event = asyncio.Event()
    sweep_stop_event = stop_event
    capture_error = "Sweep stopped before the calibration measurement completed."
    reconnect_attempts = 0
    reconnect_port = None
    reconnect_identity: DeviceInfo | None = None
    document.getElementById("sweep_error").innerText = ""
    try:
        source = demo_source
        if source is None:
            if not vna_connection_active() and not await open_port():
                return
            if not vna_sweep_supported:
                set_serial_output("Sweep unavailable: NanoVNA V2 protocol not confirmed.")
                return
            if vna_device is None:
                raise RuntimeError("VNA protocol driver is unavailable; reconnect.")
            await vna_device.initialize()
        if ready is not None:
            ready.set_result(True)

        while sweep_running:
            try:
                if source is not None:
                    scan_result = run_demo_sweep_cycle(source)
                else:
                    if vna_device is None:
                        raise RuntimeError(
                            "VNA protocol driver is unavailable; reconnect."
                        )
                    scan_result = await run_sweep_cycle(vna_device)
            except SweepCommunicationError as error:
                if (
                    not initial_vna_sweep_pending
                    or not isinstance(error.__cause__, TextShellResponseError)
                    or not sweep_running
                ):
                    initial_vna_sweep_pending = False
                    raise
                if reconnect_identity is None:
                    if vna_device is None or previously_used_port is None:
                        initial_vna_sweep_pending = False
                        raise
                    reconnect_identity = vna_device.info
                    reconnect_port = previously_used_port
                message = f"Initial VNA sweep failed: {error}."
                _record_vna_diagnostic_warning(message)
                print(message)
                reconnected = False
                while reconnect_attempts < INITIAL_SWEEP_RECONNECT_ATTEMPTS and sweep_running:
                    reconnect_attempts += 1
                    message = (
                        f"Reconnecting VNA ({reconnect_attempts}/"
                        f"{INITIAL_SWEEP_RECONNECT_ATTEMPTS})."
                    )
                    set_serial_output(message)
                    await wait_between_scans(INITIAL_SWEEP_RECONNECT_DELAY_S, stop_event)
                    if not sweep_running:
                        break
                    try:
                        reconnected = await reconnect_after_initial_sweep_error(
                            reconnect_port, reconnect_identity
                        )
                    except (TimeoutError, OSError, UnsupportedVnaProtocolError, JsException) as retry_error:
                        message = (
                            f"Automatic reconnection failed: "
                            f"{type(retry_error).__name__}: {retry_error}"
                        )
                        _record_vna_diagnostic_warning(message)
                        print(message)
                        if reconnect_attempts == INITIAL_SWEEP_RECONNECT_ATTEMPTS:
                            initial_vna_sweep_pending = False
                            raise RuntimeError(message) from retry_error
                    else:
                        break
                if not sweep_running:
                    break
                if not reconnected:
                    initial_vna_sweep_pending = False
                    raise
                resonance_search = None
                latest_resonance = None
                set_resonance_measurements(None)
                continue
            except Exception as e:
                message = f"Last sweep error: {type(e).__name__}: {e}"
                _record_vna_diagnostic_error("sweep", message)
                document.getElementById("sweep_error").innerText = message
                print(message)
                resonance_search = None
                latest_resonance = None
                set_resonance_measurements(None)
                await asyncio.sleep(1)
            else:
                if sweep_running:
                    pause = 0.0
                    if (
                        scan_result is not None
                        and scan_result.state_before == ScanState.PARK_SCAN
                        and scan_result.state_after == ScanState.PARK_SCAN
                    ):
                        pause = constants.PARK_SCAN_PAUSE_S
                    elif (
                        scan_result is not None
                        and scan_result.state_before == ScanState.GOOD_SCAN
                        and scan_result.state_after == ScanState.GOOD_SCAN
                    ):
                        pause = settings_ui.pause_between_good_scans / 1000
                    await wait_between_scans(pause, stop_event)
    except Exception as e:
        capture_error = f"VNA sweep failed: {type(e).__name__}: {e}"
        _record_vna_diagnostic_error("sweep", capture_error)
        set_serial_output(capture_error)
        if resonance_search is not None:
            document.getElementById(
                "resonance_status"
            ).innerText = f"Resonance search failed: {type(e).__name__}: {e}"
    finally:
        request_sweep_stop()
        sweep_stop_event = None
        sweep_in_progress = False
        sweep_task = None
        if ready is not None and not ready.done():
            ready.set_result(False)
        paused = (
            resonance_pause_requested
            and resonance_sweep_calibration_available()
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
        if restart_after_stop:
            restart_after_stop = False
            if (
                resonance_sweep_calibration_available()
                and document.getElementById("search_resonance").checked
                and sweep_source_available()
            ):
                schedule_automatic_sweep()


def _get_calibration_device_id() -> str | None:
    return device_id


def _get_calibration_text_dirty() -> bool:
    return calibration_text_dirty


def _set_calibration_text_dirty(value: bool) -> None:
    global calibration_text_dirty
    calibration_text_dirty = value


def _get_calibration_text_revision() -> int:
    return calibration_text_revision


def _get_pending_calibration_file() -> dict[str, CalibrationMeasurement] | None:
    return pending_calibration_file


def _set_pending_calibration_file(
    value: dict[str, CalibrationMeasurement] | None,
) -> None:
    global pending_calibration_file
    pending_calibration_file = value


calibration_storage_ui = VnaCalibrationStorageUi(
    document,
    window,
    calibration_measurements,
    get_device_id=_get_calibration_device_id,
    get_text_dirty=_get_calibration_text_dirty,
    set_text_dirty=_set_calibration_text_dirty,
    get_text_revision=_get_calibration_text_revision,
    get_pending_file=_get_pending_calibration_file,
    set_pending_file=_set_pending_calibration_file,
    update_standard_controls=update_prototype_standard_controls,
    update_sol_calibration=update_sol_calibration,
)
storage_revisions = calibration_storage_ui.revisions
storage_tasks = calibration_storage_ui.tasks
storage_errors = calibration_storage_ui.errors

apply_setting("diagram_width", str(DIAGRAM_WIDTH_PX))
apply_setting("target_resonance", str(TARGET_RESONANCE_MHZ))
apply_setting("step_ratio_initial", str(constants.STEP_RATIO_INITIAL))
apply_setting("good_pts", str(constants.GOOD_PTS))
apply_setting("pause_between_good_scans", str(constants.PAUSE_BETWEEN_GOOD_SCANS_MS))
document.getElementById("step_ratio_initial").min = str(constants.MIN_STEP_RATIO)
document.getElementById("step_ratio_initial").max = str(constants.MAX_STEP_RATIO)
document.getElementById("good_pts").min = str(constants.GOOD_PTS_MIN)
document.getElementById("good_pts").max = str(constants.GOOD_PTS_MAX)
document.getElementById("pause_between_good_scans").max = str(constants.MAX_PAUSE_BETWEEN_GOOD_SCANS_MS)
try:
    settings_restore_task = asyncio.get_running_loop().create_task(
        settings_ui.restore((
            "step_ratio_initial", "good_pts", "pause_between_good_scans", "fine_scan_filename",
        ))
    )
except RuntimeError:
    settings_restore_task = None
main.main()


def testxy():
    hexload = "00 00 00 40 00 00 00 00 00 92 07 9A 80 F3 BC 12 6D 62 FF FF 43 D9 00 00 00 00 00 00 00 00 00 00"
    payload = bytes.fromhex(hexload)
    sd = SweepData.factory(payload=payload)
    print(sd)


testxy()

update_prototype_standard_controls()
loading = document.getElementById("loading")
if loading is not None:
    loading.close()
