import asyncio
import importlib.util
import json
import sys
from html.parser import HTMLParser
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
import resources
from matplotlib.figure import Figure
from resources import smith_chart, vna_backend, vna_connection_ui
from resources.calibration_store import decode_measurement, decode_text
from resources.calibration_sweep import (
    CalibrationMeasurement,
    IncompleteSweepError,
    SweepSegment,
)

from magloop_vna.vna import DeviceInfo, SweepResult
from magloop_vna.vna_scan_peter import ScanState


@pytest.fixture
def ui(monkeypatch: pytest.MonkeyPatch):
    elements = {}

    def element(name):
        if name not in elements:
            elements[name] = SimpleNamespace(
                innerText="",
                innerHTML="",
                hidden=False,
                readOnly=False,
                checked=False,
                disabled=False,
                defaultValue="default text",
                value="default text",
                classList=MagicMock(),
                style=SimpleNamespace(width=""),
                close=MagicMock(),
                getBoundingClientRect=MagicMock(
                    return_value=SimpleNamespace(width=0, height=0)
                ),
            )
        return elements[name]

    js = ModuleType("js")
    js.document = SimpleNamespace(getElementById=element)
    js.window = SimpleNamespace(navigator=SimpleNamespace())
    pyscript = ModuleType("pyscript")
    pyscript.when = lambda *args: lambda function: function
    lazyload = ModuleType("resources.lazyload")
    lazyload.load = lambda *args: None
    monkeypatch.setitem(sys.modules, "js", js)
    monkeypatch.setitem(sys.modules, "pyscript", pyscript)
    monkeypatch.setitem(sys.modules, "resources.lazyload", lazyload)
    monkeypatch.setattr(resources, "lazyload", lazyload, raising=False)
    spec = importlib.util.spec_from_file_location(
        "test_index", Path(__file__).parents[1] / "resources" / "index.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    element("search_resonance").checked = True
    module.smith_chart_svg = MagicMock(return_value="<svg/>")
    return module, element


def install_binary_v2_test_device(module) -> None:
    module.vna_device = vna_backend.BinaryV2Device(
        module.web_serial,
        DeviceInfo(
            model="test binary-V2 device",
            protocol="binary-v2",
            firmware_version="1.2",
            serial_number="test-vna",
        ),
    )


def patch_vna_test_backend(monkeypatch, init, segment) -> None:
    async def sweep_segment(serial, request, *, timeout_s):
        return await segment(serial, request)

    monkeypatch.setattr(vna_backend, "run_init_sequence", init)
    monkeypatch.setattr(vna_backend, "run_calibration_segment", sweep_segment)


@pytest.mark.parametrize(
    ("name", "impedance"), [("open", "∞Ω"), ("short", "0Ω"), ("load", "50Ω")]
)
@pytest.mark.parametrize("already_saved", [True, False])
def test_live_checkbox_opens_dialog_and_cancel_keeps_actual_state(
    ui, name, impedance, already_saved
) -> None:
    module, element = ui
    dialog = element("prototype_dialog")
    dialog.showModal = MagicMock()
    module.web_serial = object()
    module.vna_sweep_supported = True
    if already_saved:
        module.calibration_measurements[name] = CalibrationMeasurement((1, 3), (0j, 0j))
    module.update_prototype_standard_controls()
    label = element(f"{name}_show_label")
    target = element(f"prototype_{name}")
    target.id = f"prototype_{name}"
    target.checked = not already_saved
    module.change_prototype_checkbox(SimpleNamespace(target=target))
    dialog.showModal.assert_called_once()
    assert (
        element("prototype_dialog_title").innerText
        == f"{name.upper()} {impedance} calibration"
    )
    assert element("prototype_dialog_setup_standard").innerText == name.upper()
    assert element("prototype_dialog_schematic").src == f"./static/{name}-reference.png"
    assert (
        element("prototype_dialog_schematic").alt
        == f"{name.upper()} calibration reference"
    )
    assert dialog.returnValue == "cancel"
    assert target.checked == already_saved
    assert label.hidden == (not already_saved)
    module.close_prototype_dialog(None)
    assert target.checked == already_saved
    assert label.hidden == (not already_saved)
    assert module.prototype_pending_id is None
    assert not module.sweep_running
    module.smith_chart_svg.assert_not_called()


def test_bar_help_tracks_visible_bars_and_hides_when_missing(ui) -> None:
    module, element = ui
    element("smith_chart").getBoundingClientRect.return_value = SimpleNamespace(
        left=10, top=20, width=800, height=400
    )
    for bar, right, top in (
        ("resonance-resistance-bar", 410, 320),
        ("resonance-tuning-bar", 810, 320),
    ):
        element(bar).getBoundingClientRect.return_value = SimpleNamespace(
            right=right, top=top
        )
    module.update_bar_help_positions()
    assert element("resistance_bar_help").style.left == "50.0%"
    assert element("tuning_bar_help").style.left == "100.0%"
    assert element("resistance_bar_help").style.top == "75.0%"
    assert not element("resistance_bar_help").hidden
    assert not element("tuning_bar_help").hidden
    module.document.getElementById = lambda name: (
        False if name.startswith("resonance-") else element(name)
    )
    module.update_bar_help_positions()
    assert element("resistance_bar_help").hidden
    assert element("tuning_bar_help").hidden


def test_demo_uses_recorded_data_without_changing_real_calibration(
    ui, monkeypatch
) -> None:
    module, element = ui
    root = Path(__file__).parents[1]
    monkeypatch.setattr(module, "DEMO_DIR", root / "demo")
    monkeypatch.setattr(module, "schedule_automatic_sweep", MagicMock())
    noise = MagicMock(side_effect=lambda low, high: high)
    monkeypatch.setattr(module.random, "uniform", noise)
    real = CalibrationMeasurement((100_000, 100_000_000), (0j, 0j))
    module.calibration_measurements["short"] = real
    module.sol_calibration = object()
    element("calibration_text").value = "real calibration"
    element("short_show").checked = True
    target = element("prototype_demo")
    target.checked = True
    asyncio.run(module.change_demo(SimpleNamespace(target=target)))

    assert module.demo_source is not None
    assert module.calibration_measurements == {"short": real}
    assert element("prototype_vna").disabled
    assert not element("calibration_controls").disabled
    assert element("calibration_file_load").disabled
    assert element("calibration_text").readOnly
    assert all(
        element(f"prototype_{name}").checked for name in ("short", "open", "load")
    )
    assert all(
        not element(f"{name}_show_label").hidden for name in ("short", "open", "load")
    )
    element("short_show").checked = True
    module.update_smith_chart()
    assert module.smith_chart_svg.call_args.args[1] == {
        "short": module.demo_measurements["short"]
    }

    module.prototype_pending_id = "prototype_short"
    asyncio.run(module.confirm_prototype_dialog(None))
    element("prototype_dialog").close.assert_called_once_with("ok")
    assert module.calibration_measurements == {"short": real}

    module.apply_sol = MagicMock(
        side_effect=AssertionError("demo must not be corrected")
    )
    import resources.resonance_search as adapter

    monkeypatch.setattr(
        adapter,
        "apply_sol",
        MagicMock(side_effect=AssertionError("demo must not be corrected")),
    )
    for _ in range(3):
        module.run_demo_sweep_cycle(module.demo_source)
    noise.assert_not_called()
    assert module.resonance_search.state == ScanState.GOOD_SCAN
    module.run_demo_sweep_cycle(module.demo_source)
    noise.assert_called_once()
    measurement = module.latest_measurement
    frequencies = np.asarray(measurement.frequencies_hz, dtype=float)
    shift = 0.2 * (frequencies[1] - frequencies[0])
    assert measurement.s11_raw == pytest.approx(
        module.demo_source.measure(frequencies + shift)
    )
    assert measurement.s11_raw != pytest.approx(module.demo_source.measure(frequencies))
    assert frequencies[0] >= module.demo_source.f_min_hz
    assert frequencies[-1] <= module.demo_source.f_max_hz
    module.apply_sol.assert_not_called()
    adapter.apply_sol.assert_not_called()

    target.checked = False
    asyncio.run(module.change_demo(SimpleNamespace(target=target)))
    assert module.demo_source is None
    assert module.latest_measurement is None
    assert module.latest_resonance is None
    assert module.calibration_measurements == {"short": real}
    assert element("calibration_text").value == "real calibration"
    assert element("short_show").checked
    assert not element("prototype_vna").disabled


def test_demo_reports_missing_files_without_replacing_calibration(
    ui, monkeypatch, tmp_path
) -> None:
    module, element = ui
    monkeypatch.setattr(module, "DEMO_DIR", tmp_path)
    element("prototype_demo").checked = True
    asyncio.run(module.change_demo(SimpleNamespace(target=element("prototype_demo"))))
    assert module.demo_source is None
    assert not element("prototype_demo").checked
    assert "Demo mode failed:" in element("serial_output").innerText


def test_demo_sweep_stops_and_clears_on_switch_off(ui, monkeypatch) -> None:
    module, element = ui
    monkeypatch.setattr(module, "DEMO_DIR", Path(__file__).parents[1] / "demo")

    async def run():
        target = element("prototype_demo")
        target.checked = True
        await module.change_demo(SimpleNamespace(target=target))
        for _ in range(100):
            if module.latest_measurement is not None:
                break
            await asyncio.sleep(0.01)
        assert module.latest_measurement is not None
        assert module.sweep_running
        target.checked = False
        await module.change_demo(SimpleNamespace(target=target))
        assert not module.sweep_running
        assert not module.sweep_in_progress
        assert module.latest_measurement is None
        await asyncio.sleep(0)
        assert module.latest_measurement is None

    asyncio.run(run())


def test_demo_cannot_start_during_serial_port_selection(ui) -> None:
    module, element = ui

    async def run():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def request_port():
            entered.set()
            await release.wait()
            raise RuntimeError("cancelled")

        module.window.navigator.serial = SimpleNamespace(requestPort=request_port)
        task = asyncio.create_task(module.open_port())
        await entered.wait()
        assert element("prototype_demo").disabled
        element("prototype_demo").checked = True
        await module.change_demo(SimpleNamespace(target=element("prototype_demo")))
        assert module.demo_source is None
        assert not element("prototype_demo").checked
        release.set()
        assert not await task
        assert not element("prototype_demo").disabled

    asyncio.run(run())


@pytest.mark.parametrize("noise", [-0.2, 0.2])
def test_demo_noise_stays_inside_recording(ui, monkeypatch, noise) -> None:
    module, _ = ui
    source = SimpleNamespace(
        f_min_hz=100.0, f_max_hz=200.0, measure=MagicMock(return_value=np.zeros(11))
    )
    search = SimpleNamespace(
        state=ScanState.GOOD_SCAN,
        next_segments=lambda: (SweepSegment(100, 10, 11),),
        process=MagicMock(),
    )
    module.resonance_search = search
    monkeypatch.setattr(module.random, "uniform", lambda low, high: noise)
    monkeypatch.setattr(module, "publish_resonance_result", MagicMock())
    monkeypatch.setattr(module, "update_smith_chart", MagicMock())
    module.run_demo_sweep_cycle(source)
    sampled = source.measure.call_args.args[0]
    assert sampled[0] >= source.f_min_hz
    assert sampled[-1] <= source.f_max_hz


def test_bar_help_links_to_description_sections() -> None:
    class Elements(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.elements = []

        def handle_starttag(self, tag, attrs) -> None:
            self.elements.append((tag, dict(attrs)))

    root = Path(__file__).parents[1]
    fragment, description = Elements(), Elements()
    fragment.feed((root / "resources/page_vna.html").read_text())
    description.feed((root / "description.html").read_text())
    sections = {
        attrs.get("id") for tag, attrs in description.elements if tag == "section"
    }
    for link_id, section in (
        ("resistance_bar_help", "resistance"),
        ("tuning_bar_help", "frequency"),
    ):
        link = next(
            attrs
            for tag, attrs in fragment.elements
            if tag == "a" and attrs.get("id") == link_id
        )
        assert link["href"] == f"./description.html#{section}"
        assert link["target"] == "magloop_vna_description"
        assert not {"noopener", "noreferrer"} & set(link.get("rel", "").split())
        assert section in sections
    images = [attrs["src"] for tag, attrs in description.elements if tag == "img"]
    assert len(images) == 4
    assert all((root / image).is_file() for image in images)


@pytest.mark.parametrize(
    "connected,supported", [(False, False), (True, False), (True, True)]
)
def test_standard_controls_require_supported_connection(
    ui, connected, supported
) -> None:
    module, element = ui
    module.web_serial = object() if connected else None
    module.vna_sweep_supported = supported
    module.update_prototype_standard_controls()
    assert element("prototype_vna").checked == connected
    assert element("prototype_demo").disabled == connected
    assert element("calibration_controls").disabled == (not (connected and supported))
    assert all(
        element(f"prototype_{name}").disabled == (not (connected and supported))
        for name in ("short", "open", "load")
    )


def test_vna_info_toggles_actual_device_information(ui) -> None:
    module, element = ui
    element("serial_device_info").innerText = "NanoVNA. FW: 1.2.3. SN: 12345."
    target = element("prototype_vna_show")
    for checked in (True, False):
        target.checked = checked
        module.change_prototype_vna_show(SimpleNamespace(target=target))
        assert element("prototype_vna_info").hidden == (not checked)
        assert "FW: 1.2.3. SN: 12345." in element("serial_device_info").innerText
    assert module.web_serial is None
    assert not module.sweep_running
    module.smith_chart_svg.assert_not_called()


@pytest.mark.parametrize("name", ["short", "open", "load"])
@pytest.mark.parametrize("outcome", ["success", "failure", "exception"])
def test_dialog_waits_for_action_and_only_closes_on_success(
    ui, monkeypatch, name, outcome
) -> None:
    module, element = ui
    dialog = element("prototype_dialog")
    module.prototype_pending_id = f"prototype_{name}"
    calls = []

    async def run():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def action(*args, **kwargs):
            calls.append((args, kwargs))
            entered.set()
            await release.wait()
            if outcome == "exception":
                raise OSError("device lost")
            if outcome == "failure":
                module.set_serial_output("Measurement failed")
                return False
            module.calibration_measurements[name] = CalibrationMeasurement(
                (1, 3), (0j, 0j)
            )
            return True

        monkeypatch.setattr(module, "calibration_save", action)
        task = asyncio.create_task(module.confirm_prototype_dialog(None))
        await entered.wait()
        assert module.prototype_dialog_busy
        assert not element("prototype_dialog_wait").hidden
        assert element("prototype_dialog_ok").disabled
        assert element("prototype_dialog_cancel").disabled
        dialog.close.assert_not_called()
        cancel_event = SimpleNamespace(preventDefault=MagicMock())
        module.cancel_prototype_dialog(cancel_event)
        cancel_event.preventDefault.assert_called_once()
        await module.confirm_prototype_dialog(None)
        dialog.close.assert_not_called()
        release.set()
        await task

    asyncio.run(run())
    assert calls == [((name,), {"remeasure": True})]
    if outcome == "success":
        dialog.close.assert_called_once_with("ok")
        assert element(f"prototype_{name}").checked
    else:
        dialog.close.assert_not_called()
        assert (
            "device lost" if outcome == "exception" else "Measurement failed"
        ) in element("prototype_dialog_error").innerText
    assert not module.prototype_dialog_busy
    assert element("prototype_dialog_wait").hidden
    assert not element("prototype_dialog_ok").disabled
    assert not element("prototype_dialog_cancel").disabled
    cancel_event = SimpleNamespace(preventDefault=MagicMock())
    module.cancel_prototype_dialog(cancel_event)
    cancel_event.preventDefault.assert_not_called()


@pytest.mark.parametrize("init_fails", [False, True])
@pytest.mark.parametrize("usb_id", [(0x0483, 0x5740), (0x1234, 0x5678)])
def test_direct_connection_waits_for_device_identity_and_sweep_initialization(
    ui, monkeypatch, init_fails, usb_id
) -> None:
    module, element = ui
    port = SimpleNamespace(
        getInfo=lambda: SimpleNamespace(
            usbVendorId=usb_id[0],
            usbProductId=usb_id[1],
        )
    )
    element("prototype_dialog").showModal = MagicMock()

    async def run():
        identifying = asyncio.Event()
        identity_ready = asyncio.Event()
        initializing = asyncio.Event()
        init_ready = asyncio.Event()
        stop = asyncio.Event()
        requests = []

        class Serial:
            def __init__(self, _port):
                pass

            async def open(self):
                pass

        async def request_port():
            requests.append(port)
            return port

        async def connect(_serial):
            identifying.set()
            await identity_ready.wait()

            class Device:
                info = DeviceInfo(
                    model="binary-v2 compatible test device",
                    protocol="binary-v2",
                    firmware_version="1.2.3",
                    serial_number="test-vna",
                    variant=2,
                    protocol_version=1,
                )

                async def initialize(self):
                    initializing.set()
                    await init_ready.wait()
                    if init_fails:
                        raise TimeoutError("VNA init timed out")
                    return ""

                async def sweep(self, *, start_hz, stop_hz, points, timeout_s=None):
                    frequencies = tuple(
                        start_hz + i * (stop_hz - start_hz) // (points - 1)
                        for i in range(points)
                    )
                    return SweepResult(frequencies, (0j,) * points)

                async def close(self):
                    pass

            return Device()

        async def cycle(_serial, _result):
            await stop.wait()
            module.sweep_running = False

        async def restore(*args):
            pass

        monkeypatch.setattr(module, "WebSerial", Serial)
        monkeypatch.setattr(module, "connect_vna", connect)
        monkeypatch.setattr(module, "restore_settings", restore)
        monkeypatch.setattr(module, "restore_calibration", restore)
        monkeypatch.setattr(module, "run_sweep_cycle", cycle)
        module.window.navigator.serial = SimpleNamespace(requestPort=request_port)
        element("prototype_vna").checked = True
        task = asyncio.create_task(module.change_vna_connection(None))
        await identifying.wait()
        await module.change_vna_connection(None)
        assert requests == [port]
        element("prototype_dialog").close.assert_not_called()
        assert element("prototype_vna").disabled
        assert element("prototype_short").disabled
        identity_ready.set()
        await initializing.wait()
        element("prototype_dialog").close.assert_not_called()
        init_ready.set()
        await task
        element("prototype_dialog").showModal.assert_not_called()
        element("prototype_dialog").close.assert_not_called()
        assert not element("prototype_vna").disabled
        assert element("prototype_vna").checked
        assert module.vna_sweep_supported
        assert not element("prototype_vna_show_label").hidden
        assert not element("prototype_short").disabled
        assert "FW: 1.2.3. SN: test-vna." in element("serial_device_info").innerText
        assert module.vna_diagnostic_report["support_status"]["protocol_implemented"]
        assert any(
            "Untested VNA model" in warning
            for warning in module.vna_diagnostic_report["warnings"]
        )
        assert not element("download_vna_info").disabled
        if init_fails:
            assert "VNA init timed out" in element("serial_output").innerText
            assert not module.sweep_in_progress
        else:
            assert module.sweep_running
            stop.set()
            await module.sweep_task

    asyncio.run(run())


@pytest.mark.parametrize("failure_stage", ["port_open", "identification"])
def test_open_port_retries_transient_connection_failure(
    ui, monkeypatch, failure_stage
) -> None:
    module, element = ui
    port = SimpleNamespace(
        getInfo=lambda: SimpleNamespace(usbVendorId=0x0483, usbProductId=0x5740)
    )
    requests = []
    serial_instances = []
    connect_calls = []
    saved_settings = {}

    class Store:
        async def loadSetting(self, _name):
            return ""

        async def saveSetting(self, name, value):
            saved_settings[name] = value

    class Serial:
        def __init__(self, _port):
            self.closed = False
            serial_instances.append(self)

        async def open(self):
            if failure_stage == "port_open" and len(serial_instances) == 1:
                raise OSError("temporary open failure")

        async def close(self):
            self.closed = True

    class Device:
        info = DeviceInfo(
            model="NanoVNA",
            protocol="text-shell",
            firmware_version="0.7.1",
            serial_number=None,
            model_key="nanovna",
        )

        async def close(self):
            pass

    async def request_port():
        requests.append(port)
        return port

    async def connect(serial):
        connect_calls.append(serial)
        if failure_stage == "identification" and len(connect_calls) == 1:
            raise TimeoutError("temporary probe timeout")
        return Device()

    async def restore(*_args):
        pass

    async def no_wait(_delay):
        pass

    monkeypatch.setattr(module, "WebSerial", Serial)
    monkeypatch.setattr(module, "connect_vna", connect)
    monkeypatch.setattr(module, "restore_settings", restore)
    monkeypatch.setattr(module, "restore_calibration", restore)
    monkeypatch.setattr(module, "show_calibration", lambda: None)
    monkeypatch.setattr(module.asyncio, "sleep", no_wait)
    module.window.calibrationStore = Store()
    module.window.navigator.serial = SimpleNamespace(requestPort=request_port)

    assert asyncio.run(module.open_port())

    assert requests == [port]
    assert len(serial_instances) == 2
    assert serial_instances[0].closed
    assert not serial_instances[1].closed
    assert len(connect_calls) == (1 if failure_stage == "port_open" else 2)
    assert module.web_serial is serial_instances[1]
    assert module.vna_device.info.model_key == "nanovna"
    assert any(
        "succeeded on attempt 2 of 3" in warning
        for warning in module.vna_diagnostic_report["warnings"]
    )
    assert saved_settings[module.LAST_VNA_PORT_SETTING] == "0483:5740"


@pytest.mark.parametrize(
    ("authorized_port_count", "port_connected", "expected_method"),
    [
        (0, True, "user_selected"),
        (1, True, "previously_authorized"),
        (2, True, "user_selected"),
        (1, False, "user_selected"),
    ],
)
def test_open_port_reuses_only_one_matching_authorized_port(
    ui, monkeypatch, authorized_port_count, port_connected, expected_method
) -> None:
    module, _element = ui
    preferred_port = SimpleNamespace(
        connected=port_connected,
        getInfo=lambda: SimpleNamespace(usbVendorId=0x04B4, usbProductId=0x0008)
    )
    picker_port = SimpleNamespace(
        getInfo=lambda: SimpleNamespace(usbVendorId=0x04B4, usbProductId=0x0008)
    )
    authorized_ports = [preferred_port] * authorized_port_count
    requests = []
    serial_instances = []

    class Store:
        async def loadSetting(self, name):
            assert name == module.LAST_VNA_PORT_SETTING
            return "04b4:0008"

        async def saveSetting(self, _name, _value):
            pass

    class Serial:
        def __init__(self, port):
            self.port = port
            serial_instances.append(self)

        async def open(self):
            pass

        async def close(self):
            pass

    class Device:
        info = DeviceInfo(
            model="NanoVNA-V2",
            protocol="text-shell",
            firmware_version="1.2",
            serial_number="test-vna",
            model_key="nanovna",
        )

        async def close(self):
            pass

    async def get_ports():
        return authorized_ports

    async def request_port():
        requests.append(True)
        return picker_port

    async def connect(_serial):
        return Device()

    async def restore(*_args):
        pass

    monkeypatch.setattr(module, "WebSerial", Serial)
    monkeypatch.setattr(module, "connect_vna", connect)
    monkeypatch.setattr(module, "restore_settings", restore)
    monkeypatch.setattr(module, "restore_calibration", restore)
    monkeypatch.setattr(module, "show_calibration", lambda: None)
    module.window.calibrationStore = Store()
    module.window.navigator.serial = SimpleNamespace(
        getPorts=get_ports, requestPort=request_port
    )

    asyncio.run(module._preload_previously_used_port())
    assert asyncio.run(module.open_port())

    expected_port = preferred_port if expected_method == "previously_authorized" else picker_port
    assert serial_instances[0].port is expected_port
    assert bool(requests) == (expected_method == "user_selected")
    assert (
        module.vna_diagnostic_report["connection"]["port_selection_method"]
        == expected_method
    )


def test_open_port_times_out_when_selected_port_never_opens(
    ui, monkeypatch
) -> None:
    module, _element = ui
    opened_ports = []
    closed_ports = []

    class Serial:
        def __init__(self, _port):
            pass

        async def open(self):
            opened_ports.append(True)
            await asyncio.Future()

        async def close(self):
            closed_ports.append(True)

    async def request_port():
        return SimpleNamespace(
            getInfo=lambda: SimpleNamespace(usbVendorId=0x04B4, usbProductId=0x0008)
        )

    monkeypatch.setattr(module, "WebSerial", Serial)
    monkeypatch.setattr(vna_connection_ui, "CONNECT_PORT_OPEN_TIMEOUT_S", 0.001)
    module.window.navigator.serial = SimpleNamespace(requestPort=request_port)

    assert not asyncio.run(
        asyncio.wait_for(module.open_port(), timeout=2)
    )
    assert len(opened_ports) == module.MAX_CONNECT_ATTEMPTS
    assert len(closed_ports) == module.MAX_CONNECT_ATTEMPTS


def test_open_port_stops_after_three_transient_failures(ui, monkeypatch) -> None:
    module, _element = ui
    port = SimpleNamespace(
        getInfo=lambda: SimpleNamespace(usbVendorId=0x0483, usbProductId=0x5740)
    )
    requests = []
    serial_instances = []
    connect_calls = []

    class Serial:
        def __init__(self, _port):
            self.closed = False
            serial_instances.append(self)

        async def open(self):
            pass

        async def close(self):
            self.closed = True

    async def request_port():
        requests.append(port)
        return port

    async def connect(_serial):
        connect_calls.append(None)
        raise TimeoutError("temporary probe timeout")

    async def restore(*_args):
        pass

    async def no_wait(_delay):
        pass

    monkeypatch.setattr(module, "WebSerial", Serial)
    monkeypatch.setattr(module, "connect_vna", connect)
    monkeypatch.setattr(module, "restore_settings", restore)
    monkeypatch.setattr(module.asyncio, "sleep", no_wait)
    module.window.navigator.serial = SimpleNamespace(requestPort=request_port)

    assert not asyncio.run(module.open_port())

    assert requests == [port]
    assert len(serial_instances) == 3
    assert all(serial.closed for serial in serial_instances)
    assert len(connect_calls) == 3
    assert (
        "failed after 3 attempts"
        in module.vna_diagnostic_report["errors"][-1]["message"]
    )


def test_open_port_does_not_retry_an_unsupported_device(ui, monkeypatch) -> None:
    module, _element = ui
    port = SimpleNamespace(
        getInfo=lambda: SimpleNamespace(usbVendorId=0x0483, usbProductId=0x5740)
    )
    serial_instances = []

    class Serial:
        def __init__(self, _port):
            self.closed = False
            serial_instances.append(self)

        async def open(self):
            pass

        async def close(self):
            self.closed = True

    async def request_port():
        return port

    async def connect(_serial):
        raise vna_backend.UnsupportedVnaProtocolError("unknown device")

    async def restore(*_args):
        pass

    monkeypatch.setattr(module, "WebSerial", Serial)
    monkeypatch.setattr(module, "connect_vna", connect)
    monkeypatch.setattr(module, "restore_settings", restore)
    module.window.navigator.serial = SimpleNamespace(requestPort=request_port)

    assert not asyncio.run(module.open_port())

    assert len(serial_instances) == 1
    assert serial_instances[0].closed
    assert "not supported" in module.vna_diagnostic_report["errors"][-1]["message"]


def test_direct_connection_reports_unexpected_errors_and_unlocks_controls(
    ui, monkeypatch
) -> None:
    module, element = ui
    element("prototype_dialog").showModal = MagicMock()

    async def fail():
        raise OSError("Device disconnected")

    monkeypatch.setattr(module, "select_serial", fail)
    element("prototype_vna").checked = True
    asyncio.run(module.change_vna_connection(None))
    assert (
        "VNA connection failed: OSError: Device disconnected"
        in element("serial_output").innerText
    )
    assert not element("prototype_vna").disabled
    assert not element("prototype_vna").checked
    assert not module.prototype_dialog_busy
    assert not element("download_vna_info").disabled
    assert module.vna_diagnostic_report["errors"][-1]["message"] == (
        "VNA connection failed: OSError: Device disconnected"
    )
    element("prototype_dialog").showModal.assert_not_called()


def test_vna_info_button_is_hidden_until_a_connection_attempt(ui) -> None:
    module, element = ui
    button = element("download_vna_info")

    module.update_prototype_standard_controls()
    assert button.hidden

    module._start_vna_diagnostics()
    assert not button.hidden
    assert not button.disabled


def test_vna_info_download_includes_diagnostics_without_measurement_data(ui) -> None:
    module, element = ui
    module._start_vna_diagnostics()
    module.vna_diagnostic_report["device_identity"] = {
        "protocol_family": "binary-v2",
        "variant": 2,
        "protocol_version": 1,
        "firmware": "1.2",
        "serial_number": "1234-5678",
        "model_key": None,
    }
    module.vna_diagnostic_report["support_status"] = {
        "model_key": None,
        "model_name": "binary-v2 compatible device (exact model unknown)",
        "protocol_family": "binary-v2",
        "protocol_implemented": True,
        "hardware_tested": False,
        "exact_model_identified": False,
    }
    module._record_vna_diagnostic_error("identification", "example failure")
    module.window.calibrationFiles = SimpleNamespace(save=MagicMock())

    module.download_vna_info(None)

    module.window.calibrationFiles.save.assert_called_once()
    data, filename = module.window.calibrationFiles.save.call_args.args
    report = json.loads(data)
    assert filename == "magloop_vna HB9ISP VNA info binary_v2"
    assert report["title"] == "magloop_vna HB9ISP VNA info"
    assert report["device_identity"]["serial_number"] == "1234-5678"
    assert report["errors"][0]["message"] == "example failure"
    assert report["support_status"]["hardware_tested"] is False
    assert {profile["key"] for profile in report["known_device_profiles"]} >= {
        "saa2-v2",
        "v2-plus4",
        "litevna64",
        "nanovna",
        "nanovna-h",
        "nanovna-h4",
        "nanovna-f",
        "nanovna-f-v2",
        "nanovna-f-v3",
    }
    assert "sweeps" not in report
    assert "calibration" not in report
    assert "download started" in element("vna_info_status").innerText


def test_unchecking_connect_finishes_sweep_and_closes_without_port_picker(
    ui, monkeypatch
) -> None:
    module, element = ui
    order = []

    async def run():
        reading = asyncio.Event()
        release = asyncio.Event()

        class Serial:
            async def close(self):
                assert not module.sweep_in_progress
                order.append("close")

        async def init(_serial):
            return []

        async def segment(_serial, config):
            reading.set()
            await release.wait()
            order.append("segment")
            return CalibrationMeasurement(
                tuple(
                    config.start_hz + i * config.step_hz for i in range(config.points)
                ),
                (0j,) * config.points,
            )

        picker = MagicMock(side_effect=AssertionError("port picker must not open"))
        module.window.navigator.serial = SimpleNamespace(requestPort=picker)
        patch_vna_test_backend(monkeypatch, init, segment)
        module.web_serial = Serial()
        install_binary_v2_test_device(module)
        module.vna_sweep_supported = True
        module.calibration_measurements["short"] = CalibrationMeasurement(
            (1, 3), (0j, 0j)
        )
        module.update_prototype_standard_controls()
        running = asyncio.create_task(module.run_sweep())
        await reading.wait()
        module.restart_after_stop = True
        element("prototype_vna").checked = False
        disconnect = asyncio.create_task(module.change_vna_connection(None))
        await asyncio.sleep(0)
        assert element("prototype_vna").disabled
        assert not module.sweep_running
        assert not module.vna_sweep_supported
        assert not disconnect.done()
        release.set()
        await disconnect
        await running
        await asyncio.sleep(0)
        picker.assert_not_called()
        assert order == ["segment", "close"]
        assert module.web_serial is None
        assert not module.sweep_in_progress
        assert not module.restart_after_stop
        assert not element("prototype_vna").checked
        assert not element("prototype_demo").disabled
        assert element("smith_chart").hidden
        assert element("serial_output").innerText == "VNA disconnected."

    asyncio.run(run())


@pytest.mark.parametrize("with_device", [False, True])
def test_disconnect_failure_releases_connection_and_reports_error(ui, with_device) -> None:
    module, element = ui

    class Serial:
        async def close(self):
            raise OSError("close failed")

    serial = Serial()
    module.web_serial = serial
    if with_device:
        install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    module.device_id = "lost-device"
    element("prototype_vna").checked = False
    asyncio.run(module.change_vna_connection(None))
    assert module.web_serial is None
    assert module.vna_device is None
    assert module.device_id is None
    assert not module.vna_sweep_supported
    assert not element("prototype_vna").checked
    assert not element("prototype_vna").disabled
    assert not element("prototype_demo").disabled
    assert not module.prototype_dialog_busy
    assert (
        "VNA disconnection failed: OSError: close failed"
        in element("serial_output").innerText
    )


def test_cancelled_port_picker_keeps_existing_connection_and_measurements(ui) -> None:
    module, element = ui
    existing = SimpleNamespace(close=MagicMock())
    module.web_serial = existing
    module.vna_sweep_supported = True
    module.sweep_running = True
    previous = CalibrationMeasurement((1, 3), (-1 + 0j,) * 2)
    module.calibration_measurements["short"] = previous

    async def request_port():
        raise RuntimeError("Selection cancelled")

    module.window.navigator.serial = SimpleNamespace(requestPort=request_port)
    element("prototype_dialog").showModal = MagicMock()
    asyncio.run(module.open_port())
    assert module.web_serial is existing
    assert module.sweep_running
    assert module.calibration_measurements["short"] is previous
    existing.close.assert_not_called()
    element("prototype_dialog").close.assert_not_called()
    element("prototype_dialog").showModal.assert_not_called()
    assert "Selection cancelled" in element("serial_output").innerText
    assert not element("prototype_vna").disabled


def test_reconnecting_waits_for_the_current_segment_before_closing_the_port(
    ui, monkeypatch
) -> None:
    module, _ = ui
    order = []

    async def run():
        reading = asyncio.Event()
        release = asyncio.Event()

        class OldSerial:
            async def close(self):
                assert not module.sweep_in_progress
                order.append("close")

        class NewSerial:
            def __init__(self, _port):
                pass

            async def open(self):
                order.append("open")

        async def init(_serial):
            return []

        async def connect(serial):
            return vna_backend.BinaryV2Device(
                serial,
                DeviceInfo(
                    model="test binary-V2 device",
                    protocol="binary-v2",
                    firmware_version="1.2",
                    serial_number=None,
                    variant=2,
                    protocol_version=1,
                ),
            )

        async def segment(_serial, config):
            reading.set()
            await release.wait()
            order.append("segment finished")
            return CalibrationMeasurement(
                tuple(
                    config.start_hz + i * config.step_hz for i in range(config.points)
                ),
                (0j,) * config.points,
            )

        async def request_port():
            assert module.sweep_running
            order.append("choose")
            release.set()
            return SimpleNamespace(getInfo=lambda: SimpleNamespace())

        async def restore(*args):
            pass

        monkeypatch.setattr(module, "WebSerial", NewSerial)
        monkeypatch.setattr(module, "connect_vna", connect)
        patch_vna_test_backend(monkeypatch, init, segment)
        monkeypatch.setattr(module, "restore_settings", restore)
        monkeypatch.setattr(module, "restore_calibration", restore)
        module.web_serial = OldSerial()
        install_binary_v2_test_device(module)
        module.vna_sweep_supported = True
        module.window.navigator.serial = SimpleNamespace(requestPort=request_port)
        running = asyncio.create_task(module.run_sweep())
        await reading.wait()
        assert await module.open_port()
        await running

    asyncio.run(run())
    assert order == ["choose", "segment finished", "close", "open"]


@pytest.mark.parametrize("fail", [False, True])
def test_dialog_remeasures_full_grid_with_active_sol_and_preserves_old_data_on_failure(
    ui, monkeypatch, fail
) -> None:
    module, element = ui
    segments = module.calibration_grid()
    frequencies = tuple(
        s.start_hz + i * s.step_hz for s in segments for i in range(s.points)
    )
    previous = CalibrationMeasurement(frequencies, (-1 + 0j,) * len(frequencies))
    module.calibration_measurements.update(
        short=previous,
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * len(frequencies)),
        load=CalibrationMeasurement(frequencies, (0j,) * len(frequencies)),
    )
    element("search_resonance").checked = False
    module.update_sol_calibration()
    assert module.sol_calibration is not None
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    module.prototype_pending_id = "prototype_short"
    observed = []

    async def init(_serial):
        return []

    async def segment(_serial, config):
        assert module.calibration_measurements["short"] is previous
        assert not element("prototype_dialog_wait").hidden
        element("prototype_dialog").close.assert_not_called()
        observed.append(config)
        if fail:
            raise OSError("Serial read failed")
        return CalibrationMeasurement(
            tuple(config.start_hz + i * config.step_hz for i in range(config.points)),
            (-0.9 + 0j,) * config.points,
        )

    patch_vna_test_backend(monkeypatch, init, segment)

    async def run():
        await module.confirm_prototype_dialog(None)
        if module.sweep_task is not None:
            await module.sweep_task

    asyncio.run(run())
    if fail:
        assert module.calibration_measurements["short"] is previous
        element("prototype_dialog").close.assert_not_called()
        assert "Serial read failed" in element("prototype_dialog_error").innerText
    else:
        assert tuple(observed) == segments
        assert module.calibration_measurements["short"] == CalibrationMeasurement(
            frequencies, (-0.9 + 0j,) * len(frequencies)
        )
        element("prototype_dialog").close.assert_called_once_with("ok")
    assert element("prototype_short").checked
    assert not element("short_show_label").hidden


def test_activation_text_edit_delete_and_remeasure_keep_overlays_raw(ui) -> None:
    module, element = ui
    short = CalibrationMeasurement((1, 3), (-0.8 + 0j, -0.8 + 0j))
    open_ = CalibrationMeasurement((1, 3), (0.8 + 0j, 0.8 + 0j))
    load = CalibrationMeasurement((1, 3), (0j, 0j))
    module.latest_measurement = CalibrationMeasurement((1, 3), (0.4 + 0j, 0.4 + 0j))
    module.calibration_measurements.update(short=short, open=open_, load=load)
    element("short_show").checked = True
    module.update_sol_calibration()
    assert module.sol_calibration is not None
    assert not element("calibration_text").readOnly
    assert not element("search_resonance").disabled
    assert "active" in element("calibration_status").innerText
    live, overlays = module.smith_chart_svg.call_args.args
    assert live == pytest.approx((0.5 + 0j, 0.5 + 0j))
    assert overlays == {"short": short}
    assert module.smith_chart_svg.call_args.kwargs["frequencies_hz"] == (1, 3)

    calibration = module.sol_calibration
    element("calibration_text").value = "updated description"
    module.change_calibration_text(None)
    assert module.sol_calibration is calibration
    assert not element("calibration_text").readOnly
    assert not element("search_resonance").disabled

    asyncio.run(module.calibration_save("short"))
    assert module.sol_calibration is None
    assert element("search_resonance").disabled
    assert element("search_resonance").checked
    assert module.smith_chart_svg.call_args.args[0] == (0.4 + 0j, 0.4 + 0j)
    replacement = CalibrationMeasurement((1, 3), (-1 + 0j, -1 + 0j))

    class Capture:
        def request(self):
            future = asyncio.get_running_loop().create_future()
            future.set_result(replacement)
            return future

    module.sweep_running = True
    module.calibration_capture = Capture()
    asyncio.run(module.calibration_save("short"))
    assert module.sol_calibration is not None
    assert not element("search_resonance").disabled
    assert element("search_resonance").checked
    assert module.calibration_measurements["short"] == replacement
    assert not element("calibration_text").readOnly
    assert "active" in element("calibration_status").innerText
    assert module.smith_chart_svg.call_args.args[0] != (0.4 + 0j, 0.4 + 0j)

    module.set_serial_button(None)
    assert module.sol_calibration is None
    assert not module.calibration_measurements
    assert element("search_resonance").disabled


def test_show_toggle_rescales_swr_frequency_axis(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, element = ui
    figures = []

    def make_figure(**kwargs):
        figure = Figure(**kwargs)
        figures.append(figure)
        return figure

    monkeypatch.setattr(smith_chart, "Figure", make_figure)
    module.smith_chart_svg = smith_chart.smith_chart_svg
    module.latest_measurement = CalibrationMeasurement(
        (13_800_000, 14_200_000), (0j, 0j)
    )
    module.calibration_measurements["short"] = CalibrationMeasurement(
        (100_000, 100_000_000), (1 + 0j, 1 + 0j)
    )
    module.show_calibration_measurement(None)
    assert figures[-1].axes[1].get_xlim() == pytest.approx((13.8, 14.2))
    element("short_show").checked = True
    module.show_calibration_measurement(None)
    assert figures[-1].axes[1].get_xlim() == pytest.approx((0.1, 100))
    element("short_show").checked = False
    module.show_calibration_measurement(None)
    assert figures[-1].axes[1].get_xlim() == pytest.approx((13.8, 14.2))


@pytest.mark.parametrize("name", ["short", "open", "load"])
def test_deleted_standard_disables_tracking_and_preserves_unchecked_state(
    ui, name
) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    measurements = {
        "short": CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        "open": CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        "load": CalibrationMeasurement(frequencies, (0j,) * 2),
    }
    module.calibration_measurements.update(measurements)
    element("search_resonance").checked = False
    module.update_sol_calibration()
    assert not element("search_resonance").disabled

    async def run():
        await module.calibration_save(name)
        assert element("search_resonance").disabled
        assert not element("search_resonance").checked
        module.calibration_measurements[name] = measurements[name]
        module.update_sol_calibration()
        assert not element("search_resonance").disabled
        assert not element("search_resonance").checked
        assert "paused" in element("resonance_status").innerText

    asyncio.run(run())


def test_calibration_and_correction_failures_are_visible(ui) -> None:
    module, element = ui
    zero = CalibrationMeasurement((1, 3), (0j, 0j))
    module.latest_measurement = zero
    module.calibration_measurements.update(short=zero, open=zero, load=zero)
    module.update_sol_calibration()
    assert module.sol_calibration is None
    assert element("search_resonance").disabled
    assert "calibration failed" in element("calibration_status").innerText
    assert module.smith_chart_svg.call_args.args[0] == zero.s11_raw

    module.calibration_measurements.update(
        short=CalibrationMeasurement((1, 3), (-1 + 0j, -1 + 0j)),
        open=CalibrationMeasurement((1, 3), (1 + 0j, 1 + 0j)),
    )
    module.latest_measurement = CalibrationMeasurement((1, 4), (0j, 0j))
    module.update_sol_calibration()
    assert module.sol_calibration is not None
    assert not element("search_resonance").disabled
    assert "outside the calibration range" in element("calibration_status").innerText
    assert module.smith_chart_svg.call_args.args[0] is None
    module.latest_measurement = zero
    module.update_smith_chart()
    assert "active" in element("calibration_status").innerText


@pytest.mark.parametrize("clicked_at", [1, 5, 10])
@pytest.mark.parametrize("timing", ["during_segment", "between_segments"])
def test_capture_restarts_with_a_complete_new_segmented_sweep(
    ui, monkeypatch: pytest.MonkeyPatch, clicked_at: int, timing: str
) -> None:
    module, element = ui
    order = []
    displayed = []
    displayed_ranges = []
    saved_during_partial = []
    saved_task = None
    update_chart = module.update_smith_chart

    async def init(_serial):
        return []

    async def segment(_serial, config):
        nonlocal saved_task
        order.append(config)
        if timing == "during_segment" and len(order) == clicked_at:
            saved_task = asyncio.create_task(module.calibration_save("short"))
            await asyncio.sleep(0)
        value = -0.8 if len(order) <= clicked_at else -0.7
        return CalibrationMeasurement(
            tuple(config.start_hz + i * config.step_hz for i in range(33)),
            (complex(value),) * 33,
        )

    def chart():
        nonlocal saved_task
        update_chart()
        if module.latest_measurement is not None:
            displayed.append(len(module.latest_measurement.frequencies_hz))
            displayed_ranges.append(
                module.smith_chart_svg.call_args.kwargs["frequency_range_hz"]
            )
        if (
            timing == "between_segments"
            and len(order) == clicked_at
            and saved_task is None
        ):
            saved_task = asyncio.create_task(module.calibration_save("short"))
        if saved_task is not None and len(order) < clicked_at + 10:
            saved_during_partial.append("short" in module.calibration_measurements)
        if len(order) == clicked_at + 10:
            module.sweep_running = False

    patch_vna_test_backend(monkeypatch, init, segment)
    monkeypatch.setattr(module, "update_smith_chart", chart)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True

    async def run():
        await module.run_sweep()
        await saved_task

    asyncio.run(run())
    assert len(order) == clicked_at + 10
    assert order[:clicked_at] == order[clicked_at : clicked_at * 2]
    assert tuple(order[clicked_at:]) == module.calibration_grid()
    original_updates = clicked_at - (timing == "during_segment")
    expected_displayed = list(range(33, 33 * (original_updates + 1), 33)) + list(
        range(33, 331, 33)
    )
    assert displayed[: len(expected_displayed)] == expected_displayed
    assert displayed_ranges[: len(expected_displayed)] == (
        [(100_000, 100_000_000)] * len(expected_displayed)
    )
    assert saved_during_partial and not any(saved_during_partial)
    measurement = module.calibration_measurements["short"]
    assert measurement == module.latest_measurement
    assert len(measurement.frequencies_hz) == 330
    assert measurement.frequencies_hz[0] == 100_000
    assert measurement.frequencies_hz[-1] == 100_000_000
    assert measurement.s11_raw == (-0.7 + 0j,) * 330
    assert element("prototype_short").checked
    assert not element("short_show_label").hidden


def test_sweep_restarts_without_fixed_delay_and_yields_to_other_tasks(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, _ = ui
    sweeps = 0
    yielded = []

    async def run():
        first_sweep = asyncio.Event()
        other_task_ran = asyncio.Event()

        async def init(_serial):
            return []

        async def segment(_serial, config):
            return CalibrationMeasurement(
                (config.start_hz, config.start_hz + config.step_hz), (0j, 0j)
            )

        async def other_task():
            await first_sweep.wait()
            other_task_ran.set()

        def chart():
            nonlocal sweeps
            sweeps += 1
            if sweeps == 1:
                first_sweep.set()
            else:
                yielded.append(other_task_ran.is_set())
                module.sweep_running = False

        patch_vna_test_backend(monkeypatch, init, segment)
        monkeypatch.setattr(
            module, "calibration_grid", lambda: (SweepSegment(1, 1, 2),)
        )
        monkeypatch.setattr(module, "update_smith_chart", chart)
        module.web_serial = object()
        install_binary_v2_test_device(module)
        module.vna_sweep_supported = True
        worker = asyncio.create_task(other_task())
        await asyncio.wait_for(module.run_sweep(), timeout=1)
        await worker

    asyncio.run(run())
    assert sweeps == 2
    assert yielded == [True]


def test_stopping_mid_sweep_does_not_save_partial_calibration(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, element = ui
    saved_task = None
    count = 0

    async def init(_serial):
        return []

    async def segment(_serial, config):
        nonlocal saved_task, count
        count += 1
        if count == 1:
            saved_task = asyncio.create_task(module.calibration_save("short"))
            await asyncio.sleep(0)
        if count == 3:
            module.sweep_running = False
        return CalibrationMeasurement(
            tuple(config.start_hz + i * config.step_hz for i in range(33)),
            (-0.8 + 0j,) * 33,
        )

    patch_vna_test_backend(monkeypatch, init, segment)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True

    async def run():
        await module.run_sweep()
        await saved_task

    asyncio.run(run())
    assert count == 3
    assert "short" not in module.calibration_measurements
    assert len(module.latest_measurement.frequencies_hz) == 33
    assert module.latest_frequency_range_hz == (100_000, 100_000_000)
    module.update_smith_chart()
    assert module.smith_chart_svg.call_args.kwargs["frequency_range_hz"] == (
        100_000,
        100_000_000,
    )
    assert "measurement failed" in element("serial_output").innerText


def test_incomplete_sweep_is_reported_and_retried_without_saving_partial(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, element = ui
    order = []
    saved_task = None

    async def init(_serial):
        return []

    async def segment(_serial, config):
        nonlocal saved_task
        order.append(config.start_hz)
        if len(order) == 1:
            saved_task = asyncio.create_task(module.calibration_save("short"))
            await asyncio.sleep(0)
        if len(order) == 3:
            raise IncompleteSweepError("missing frequency index 1")
        value = -0.5 if len(order) >= 4 else -0.8
        return CalibrationMeasurement(
            (config.start_hz, config.start_hz + config.step_hz), (complex(value),) * 2
        )

    def chart():
        if len(order) == 5 and len(module.latest_measurement.frequencies_hz) == 4:
            module.sweep_running = False

    patch_vna_test_backend(monkeypatch, init, segment)
    monkeypatch.setattr(
        module,
        "calibration_grid",
        lambda: (SweepSegment(1, 1, 2), SweepSegment(3, 1, 2)),
    )
    monkeypatch.setattr(module, "update_smith_chart", chart)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True

    async def run():
        await asyncio.wait_for(module.run_sweep(), timeout=3)
        await saved_task

    asyncio.run(run())
    assert order == [1, 1, 3, 1, 3]
    assert module.calibration_measurements["short"].s11_raw == (-0.5 + 0j,) * 4
    assert "missing frequency index 1" in element("sweep_error").innerText
    assert "Calibration sweep:" in element("serial_output").innerText


def test_serial_timeout_stops_sweep_without_retrying_unsynchronized_data(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, element = ui
    calls = 0

    async def init(_serial):
        return []

    async def segment(_serial, _config):
        nonlocal calls
        calls += 1
        raise TimeoutError("serial timeout")

    patch_vna_test_backend(monkeypatch, init, segment)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    asyncio.run(module.run_sweep())

    assert calls == 1
    assert not module.sweep_running
    assert "serial timeout" in element("serial_output").innerText


@pytest.mark.parametrize(
    ("state", "frequency_hz", "bandwidth_hz", "found", "bandwidth", "status"),
    [
        (ScanState.INITIAL_SCAN, 14_123_456.7, 12_345.6, "-", "-", "14.123457 MHz"),
        (ScanState.ZOOM_SCAN, 14_123_456.7, 12_345.6, "-", "-", "14.123457 MHz"),
        (
            ScanState.GOOD_SCAN,
            14_123_456.7,
            12_345.6,
            "14.123457",
            "12.346",
            "14.123457 MHz",
        ),
        (ScanState.GOOD_SCAN, 14_123_456.7, None, "14.123457", "-", "14.123457 MHz"),
        (ScanState.GOOD_SCAN, None, 12_345.6, "-", "-", "No resonance detected"),
    ],
)
def test_search_starts_on_saved_calibration_and_discards_stale_cycle(
    ui,
    monkeypatch: pytest.MonkeyPatch,
    state,
    frequency_hz,
    bandwidth_hz,
    found,
    bandwidth,
    status,
) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    search = MagicMock()
    search.state.value = "initial_scan"
    search.next_segments.return_value = (SweepSegment(1_500_000, 1_000_000, 2),)
    search.process.return_value = SimpleNamespace(
        state_after=state,
        f_res=frequency_hz,
        bint_est=bandwidth_hz,
        circle_ok=True,
        tau_s=0.0,
    )
    calls = []
    statuses = []

    async def init(_serial):
        return []

    async def segment(_serial, config):
        calls.append(config)
        if len(calls) == 1:
            module.update_sol_calibration()
            module.set_resonance_measurements(7_100_000, 10_000)
        return CalibrationMeasurement(
            tuple(config.start_hz + i * config.step_hz for i in range(config.points)),
            (0.25 + 0j,) * config.points,
        )

    def chart():
        statuses.append(element("resonance_status").innerText)
        if search.process.called:
            module.sweep_running = False

    patch_vna_test_backend(monkeypatch, init, segment)
    monkeypatch.setattr(module, "ResonanceSearch", lambda calibration: search)
    monkeypatch.setattr(module, "update_smith_chart", chart)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    module.latest_frequency_range_hz = (100_000, 100_000_000)

    asyncio.run(module.run_sweep())

    assert len(calls) == 2
    search.process.assert_called_once()
    assert len(module.latest_measurement.frequencies_hz) == 2
    assert module.latest_frequency_range_hz is None
    assert any(state.value in text and status in text for text in statuses)
    assert element("resonance_found").innerText == found
    assert element("bint_measured").innerText == bandwidth
    assert element("resonance_status").innerText == "Resonance search stopped."
    module.reset_calibrations()
    assert element("resonance_found").innerText == "-"
    assert element("bint_measured").innerText == "-"


def test_search_continues_when_text_is_edited_mid_scan(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    module.update_sol_calibration()
    module.set_resonance_measurements(14_123_456, 12_345)
    search = MagicMock()
    search.state.value = "initial_scan"
    search.next_segments.return_value = (SweepSegment(1_500_000, 1_000_000, 2),)
    search.process.return_value = SimpleNamespace(
        state_after=ScanState.GOOD_SCAN,
        f_res=14_123_456,
        bint_est=12_345,
        circle_ok=False,
        tau_s=None,
    )
    calls = []

    async def init(_serial):
        return []

    async def segment(_serial, config):
        calls.append(config)
        if len(calls) == 1:
            element("calibration_text").value = "edited while measuring"
            module.change_calibration_text(None)
        return CalibrationMeasurement(
            tuple(config.start_hz + i * config.step_hz for i in range(config.points)),
            (0.25 + 0j,) * config.points,
        )

    def chart():
        if search.process.called:
            module.sweep_running = False

    patch_vna_test_backend(monkeypatch, init, segment)
    monkeypatch.setattr(module, "ResonanceSearch", lambda calibration: search)
    monkeypatch.setattr(module, "update_smith_chart", chart)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    asyncio.run(module.run_sweep())

    search.process.assert_called_once()
    assert len(calls) == 1
    assert len(module.latest_measurement.frequencies_hz) == 2
    assert element("resonance_status").innerText == "Resonance search stopped."
    assert element("resonance_found").innerText == "14.123456"
    assert element("bint_measured").innerText == "12.345"


@pytest.mark.parametrize(
    ("state", "circle_ok", "has_model"),
    [
        (ScanState.ZOOM_SCAN, True, False),
        (ScanState.GOOD_SCAN, False, False),
        (ScanState.GOOD_SCAN, True, True),
    ],
)
def test_search_passes_only_good_circle_to_chart(
    ui, monkeypatch: pytest.MonkeyPatch, state, circle_ok, has_model
) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    module.update_sol_calibration()
    result = SimpleNamespace(
        state_after=state,
        f_res=2_000_000.0,
        bint_est=10_000.0,
        circle_ok=circle_ok,
        tau_s=0.0,
    )
    search = MagicMock()
    search.state.value = "zoom_scan"
    search.next_segments.return_value = (SweepSegment(1_500_000, 1_000_000, 2),)
    search.process.return_value = result

    async def init(_serial):
        return []

    async def segment(_serial, config):
        return CalibrationMeasurement(
            (config.start_hz, config.start_hz + config.step_hz), (0.25 + 0j,) * 2
        )

    update_chart = module.update_smith_chart

    def chart():
        update_chart()
        if search.process.called:
            module.sweep_running = False

    patch_vna_test_backend(monkeypatch, init, segment)
    monkeypatch.setattr(module, "ResonanceSearch", lambda calibration: search)
    monkeypatch.setattr(module, "update_smith_chart", chart)
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    asyncio.run(module.run_sweep())

    assert module.smith_chart_svg.call_args.kwargs["resonance"] is (
        result if has_model else None
    )
    if has_model:
        element("short_show").checked = True
        module.show_calibration_measurement(None)
        assert module.smith_chart_svg.call_args.kwargs["resonance"] is result
        assert module.smith_chart_svg.call_args.args[1] == {
            "short": module.calibration_measurements["short"]
        }
    module.reset_calibrations()
    assert module.latest_resonance is None


def test_invalid_resonance_model_reports_error_and_shows_measurements(ui) -> None:
    module, element = ui
    module.latest_measurement = CalibrationMeasurement((1, 2), (0.1j, 0.2j))
    module.latest_resonance = object()

    def render(*args, **kwargs):
        if kwargs.get("resonance") is not None:
            raise ValueError("invalid fit")
        return "<svg/>"

    module.smith_chart_svg.side_effect = render
    module.update_smith_chart()
    assert "invalid fit" in element("resonance_status").innerText
    assert element("smith_chart_plot").innerHTML == "<svg/>"
    assert module.smith_chart_svg.call_args.kwargs["frequencies_hz"] == (1, 2)
    module.smith_chart_svg.side_effect = None
    element("search_resonance").checked = False
    module.update_smith_chart()
    assert element("resonance_status").innerText == "Resonance search paused."


def test_complete_calibration_starts_sweep_if_stopped(
    ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, _ = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    started = []

    async def run_sweep():
        started.append(True)

    monkeypatch.setattr(module, "run_sweep", run_sweep)
    module.web_serial = object()
    module.vna_sweep_supported = True

    async def run():
        module.update_sol_calibration()
        await asyncio.sleep(0)

    asyncio.run(run())
    assert started == [True]


def test_diagram_width_updates_and_rejects_invalid_values(ui) -> None:
    module, element = ui

    async def run():
        class Store:
            async def saveSetting(self, name, value):
                pass

        module.window.calibrationStore = Store()
        element("diagram_width").value = "750"
        module.change_diagram_width(None)
        assert element("smith_chart").style.width == "750px"
        element("diagram_width").value = "0"
        module.change_diagram_width(None)
        assert element("smith_chart").style.width == "750px"
        assert "positive whole number" in element("diagram_width_status").innerText
        element("diagram_width").value = "500"
        module.change_diagram_width(None)
        assert element("diagram_width_status").innerText == ""
        assert element("smith_chart").style.width == "500px"
        await module.setting_tasks["diagram_width"]

    asyncio.run(run())


def test_settings_defaults_save_and_restore_without_device(ui) -> None:
    module, element = ui
    records = {}

    class Store:
        async def saveSetting(self, name, value):
            records[name] = value

        async def loadSetting(self, name):
            return records.get(name, "")

    async def run():
        module.window.calibrationStore = Store()
        assert element("diagram_width").value == str(module.DIAGRAM_WIDTH_PX)
        assert element("smith_chart").style.width == f"{module.DIAGRAM_WIDTH_PX}px"
        assert element("target_resonance").value == str(module.TARGET_RESONANCE_MHZ)
        await module.restore_settings()
        element("diagram_width").value = "750"
        module.change_diagram_width(None)
        element("target_resonance").value = "28.5"
        module.change_target_resonance(None)
        await asyncio.gather(*module.setting_tasks.values())
        assert records == {"diagram_width": "750", "target_resonance": "28.5"}

        module.setting_edits.clear()
        module.apply_setting("diagram_width", str(module.DIAGRAM_WIDTH_PX))
        module.apply_setting("target_resonance", str(module.TARGET_RESONANCE_MHZ))
        await module.restore_settings()
        assert element("diagram_width").value == "750"
        assert element("smith_chart").style.width == "750px"
        assert element("target_resonance").value == "28.5"
        assert module.target_resonance_mhz == 28.5

        for value in ("", "0", "-1", "nan", "inf"):
            element("target_resonance").value = value
            module.change_target_resonance(None)
            assert (
                "positive finite number" in element("target_resonance_status").innerText
            )
        assert records["target_resonance"] == "28.5"

    asyncio.run(run())


def test_target_frequency_updates_good_scan_tuning_bar(ui) -> None:
    module, element = ui
    records = {}

    class Store:
        async def saveSetting(self, name, value):
            records[name] = value

    async def run():
        module.window.calibrationStore = Store()
        module.latest_resonance = object()
        element("target_resonance").value = "7.12"
        module.change_target_resonance(None)
        assert (
            module.smith_chart_svg.call_args.kwargs["target_frequency_hz"] == 7_120_000
        )
        await module.setting_tasks["target_resonance"]
        assert records["target_resonance"] == "7.12"
        calls = module.smith_chart_svg.call_count
        for invalid in ("", "0", "nan", "1e308"):
            element("target_resonance").value = invalid
            module.change_target_resonance(None)
            assert element("target_resonance_status").innerText
        assert module.target_resonance_mhz == 7.12
        assert module.smith_chart_svg.call_count == calls
        assert records["target_resonance"] == "7.12"

    asyncio.run(run())


def test_target_frequency_input_is_not_rewritten_while_editing(ui, monkeypatch) -> None:
    module, element = ui
    writes = []

    class Input:
        current = "14"

        @property
        def value(self):
            return self.current

        @value.setter
        def value(self, value):
            writes.append(value)
            self.current = value

    field = Input()
    monkeypatch.setattr(
        module.document,
        "getElementById",
        lambda name: field if name == "target_resonance" else element(name),
    )
    records = {}

    async def save_setting(name, value):
        records[name] = value

    module.window.calibrationStore = SimpleNamespace(saveSetting=save_setting)

    async def run():
        module.change_target_resonance(None)
        assert module.target_resonance_mhz == 14
        assert writes == []
        field.current = "14.1"
        module.change_target_resonance(None)
        assert module.target_resonance_mhz == 14.1
        assert writes == []
        await module.setting_tasks["target_resonance"]
        assert records["target_resonance"] == "14.1"

    asyncio.run(run())


def test_settings_concurrent_reads_writes_and_failures(ui) -> None:
    module, element = ui

    async def run():
        read_started = asyncio.Event()
        release_read = asyncio.Event()
        write_started = asyncio.Event()
        release_write = asyncio.Event()
        records = {"diagram_width": "650", "target_resonance": "bad"}

        class Store:
            async def loadSetting(self, name):
                if name == "diagram_width":
                    read_started.set()
                    await release_read.wait()
                return records[name]

            async def saveSetting(self, name, value):
                if value == "700":
                    write_started.set()
                    await release_write.wait()
                if value == "800":
                    raise OSError("database unavailable")
                records[name] = value

        module.window.calibrationStore = Store()
        restoring = asyncio.create_task(module.restore_settings())
        await read_started.wait()
        element("diagram_width").value = "700"
        module.change_diagram_width(None)
        await write_started.wait()
        element("diagram_width").value = "750"
        module.change_diagram_width(None)
        release_read.set()
        await restoring
        assert element("diagram_width").value == "750"
        assert element("smith_chart").style.width == "750px"
        assert element("target_resonance").value == str(module.TARGET_RESONANCE_MHZ)
        assert (
            "target_resonance could not be loaded"
            in element("settings_storage_status").innerText
        )
        release_write.set()
        await module.setting_tasks["diagram_width"]
        assert records["diagram_width"] == "750"

        element("diagram_width").value = "800"
        module.change_diagram_width(None)
        await module.setting_tasks["diagram_width"]
        assert "database unavailable" in element("settings_storage_status").innerText
        assert (
            "target_resonance could not be loaded"
            in element("settings_storage_status").innerText
        )
        element("diagram_width").value = "900"
        module.change_diagram_width(None)
        await module.setting_tasks["diagram_width"]
        assert records["diagram_width"] == "900"
        assert (
            "database unavailable" not in element("settings_storage_status").innerText
        )
        assert (
            "target_resonance could not be loaded"
            in element("settings_storage_status").innerText
        )

    asyncio.run(run())


def test_settings_load_errors_and_invalid_edit_during_restore(ui) -> None:
    module, element = ui

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        class Store:
            async def loadSetting(self, name):
                if name == "diagram_width":
                    raise OSError("read failed")
                started.set()
                await release.wait()
                return "28.1"

        module.window.calibrationStore = Store()
        restoring = asyncio.create_task(module.restore_settings())
        await started.wait()
        element("target_resonance").value = ""
        module.change_target_resonance(None)
        release.set()
        await restoring
        assert element("target_resonance").value == ""
        assert element("smith_chart").style.width == f"{module.DIAGRAM_WIDTH_PX}px"
        assert "read failed" in element("settings_storage_status").innerText
        assert "positive finite number" in element("target_resonance_status").innerText

    asyncio.run(run())


@pytest.mark.parametrize("resume_before_stop", [False, True])
def test_checkbox_restarts_initial_search(ui, monkeypatch, resume_before_stop) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    module.update_sol_calibration()
    old_search = MagicMock()
    old_search.state = ScanState.GOOD_SCAN
    old_search.next_segments.return_value = (SweepSegment(6_900_000, 100_000, 2),)
    new_search = MagicMock()
    new_search.state = ScanState.INITIAL_SCAN
    new_search.next_segments.return_value = (SweepSegment(1_500_000, 1_000_000, 2),)
    new_search.process.return_value = SimpleNamespace(
        state_after=SimpleNamespace(value="zoom_scan"), f_res=2_000_000.0, bint_est=None
    )
    factory = MagicMock(side_effect=[old_search, new_search])
    monkeypatch.setattr(module, "ResonanceSearch", factory)
    module.web_serial = object()
    module.vna_sweep_supported = True

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()
        completed = asyncio.Event()

        async def init(_serial):
            return []

        async def segment(_serial, config):
            if not started.is_set():
                started.set()
                await release.wait()
            return CalibrationMeasurement(
                tuple(
                    config.start_hz + i * config.step_hz for i in range(config.points)
                ),
                (0.25 + 0j,) * config.points,
            )

        def chart():
            if new_search.process.called:
                module.sweep_running = False
                completed.set()

        patch_vna_test_backend(monkeypatch, init, segment)
        monkeypatch.setattr(module, "update_smith_chart", chart)
        install_binary_v2_test_device(module)
        first = asyncio.create_task(module.run_sweep())
        await asyncio.wait_for(started.wait(), 2)
        module.latest_resonance = object()
        module.set_resonance_measurements(7_100_000, 12_345)
        element("search_resonance").checked = False
        module.change_resonance_search(None)
        assert not module.sweep_running
        assert "paused" in element("resonance_status").innerText
        if resume_before_stop:
            element("search_resonance").checked = True
            module.change_resonance_search(None)
            assert module.latest_resonance is None
            assert element("resonance_found").innerText == "-"
            assert element("bint_measured").innerText == "-"
        release.set()
        await first
        if not resume_before_stop:
            assert module.resonance_search is old_search
            old_search.process.assert_not_called()
            element("search_resonance").checked = True
            module.change_resonance_search(None)
            assert module.latest_resonance is None
            assert element("resonance_found").innerText == "-"
            assert element("bint_measured").innerText == "-"
        await asyncio.wait_for(completed.wait(), 2)
        assert factory.call_count == 2
        old_search.next_segments.assert_called_once()
        old_search.process.assert_not_called()
        new_search.next_segments.assert_called_once()
        new_search.process.assert_called_once()

    asyncio.run(run())


def test_unchecked_search_does_not_start_after_calibration(ui) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    element("search_resonance").checked = False
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.update_sol_calibration()
    asyncio.run(module.run_sweep())
    assert module.sol_calibration is not None
    assert not module.sweep_running
    assert "paused" in element("resonance_status").innerText


def test_storage_restores_green_controls_and_deletes_on_standard_removal(ui) -> None:
    module, element = ui
    records = {}

    class Store:
        async def save(self, identity, part, data):
            records[identity, part] = data

        async def load(self, identity, part):
            return records.get((identity, part), "")

        async def remove(self, identity, part):
            records.pop((identity, part), None)

    module.window.calibrationStore = Store()
    module.device_id = "device-A"
    frequencies = (100_000, 100_000_000)
    measurements = {
        "short": CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        "open": CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        "load": CalibrationMeasurement(frequencies, (0j,) * 2),
    }

    async def run():
        class Capture:
            def __init__(self, value):
                self.value = value

            def request(self):
                future = asyncio.get_running_loop().create_future()
                future.set_result(self.value)
                return future

        module.sweep_running = True
        for name, measurement in measurements.items():
            module.calibration_capture = Capture(measurement)
            await module.calibration_save(name)
            await module.storage_tasks["device-A"]
            assert ("device-A", name) in records
        element("calibration_text").value = "feedpoint"
        module.change_calibration_text(None)
        await module.storage_tasks["device-A"]
        assert ("device-A", "text") in records
        assert (
            "saved in this browser" in element("calibration_storage_status").innerText
        )
        module.reset_calibrations()
        await module.restore_calibration("device-B")
        assert not module.calibration_measurements
        await module.restore_calibration("device-A")
        assert module.calibration_measurements == measurements
        assert element("calibration_text").value == "feedpoint"
        assert not element("calibration_text").readOnly
        assert module.sol_calibration is not None
        for name in measurements:
            assert element(f"prototype_{name}").checked
            assert not element(f"{name}_show_label").hidden
        await module.calibration_save("open")
        await module.storage_tasks["device-A"]
        assert ("device-A", "open") not in records
        assert all(("device-A", part) in records for part in ("short", "load", "text"))
        assert module.sol_calibration is None
        module.reset_calibrations()
        await module.restore_calibration("device-A")
        assert module.calibration_measurements == {
            name: measurements[name] for name in ("short", "load")
        }
        assert element("calibration_text").value == "feedpoint"
        assert not element("calibration_text").readOnly
        assert module.sol_calibration is None
        module.calibration_capture = Capture(measurements["open"])
        await module.calibration_save("open")
        await module.storage_tasks["device-A"]
        assert module.sol_calibration is not None
        assert ("device-A", "open") in records

    asyncio.run(run())


def test_storage_serializes_save_then_delete_and_surfaces_failures(ui) -> None:
    module, element = ui
    records = {}

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        class Store:
            async def save(self, identity, part, data):
                started.set()
                await release.wait()
                records[identity, part] = data

            async def remove(self, identity, part):
                records.pop((identity, part), None)

            async def load(self, identity, part):
                raise OSError("database unavailable")

        module.window.calibrationStore = Store()
        module.device_id = "device-A"
        frequencies = (100_000, 100_000_000)
        module.calibration_measurements.update(
            short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
            open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
            load=CalibrationMeasurement(frequencies, (0j,) * 2),
        )
        element("calibration_text").value = "feedpoint"
        module.queue_calibration_storage("short", "old")
        await started.wait()
        module.queue_calibration_storage("load", "other")
        await module.calibration_save("short")
        release.set()
        await module.storage_tasks["device-A"]
        assert ("device-A", "short") not in records
        assert records["device-A", "load"] == "other"
        assert "deleted" in element("calibration_storage_status").innerText
        await module.restore_calibration("device-A")
        assert "database unavailable" in element("calibration_storage_status").innerText
        assert module.sol_calibration is None

    asyncio.run(run())


def test_text_edited_without_device_is_kept_for_later_persistence(ui) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-1 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    module.update_sol_calibration()
    element("calibration_text").value = "edited before connection"
    module.change_calibration_text(None)
    assert module.sol_calibration is not None
    assert module.calibration_text_dirty
    assert not module.storage_tasks
    module.reset_calibrations()
    assert element("calibration_text").value == "edited before connection"


@pytest.mark.parametrize("timing", ["before_connection", "during_restore"])
@pytest.mark.parametrize("description", ["new description", ""])
def test_text_edits_are_saved_without_being_overwritten_by_restore(
    ui, timing, description
) -> None:
    module, element = ui
    records = {"text": module.encode_text("previous description")}

    async def run():
        loading_text = asyncio.Event()
        release = asyncio.Event()

        class Store:
            async def load(self, identity, part):
                data = records.get(part, "")
                if part == "text" and timing == "during_restore":
                    loading_text.set()
                    await release.wait()
                return data

            async def save(self, identity, part, data):
                records[part] = data

        module.window.calibrationStore = Store()
        if timing == "before_connection":
            element("calibration_text").value = description
            module.change_calibration_text(None)
            module.reset_calibrations()
            module.device_id = "device-A"
            await module.restore_calibration("device-A")
        else:
            module.device_id = "device-A"
            restore = asyncio.create_task(module.restore_calibration("device-A"))
            await loading_text.wait()
            element("calibration_text").value = description
            module.change_calibration_text(None)
            release.set()
            await restore
        await module.storage_tasks["device-A"]

    asyncio.run(run())
    assert element("calibration_text").value == description
    assert not element("calibration_text").readOnly
    assert decode_text(records["text"]) == description
    assert not module.calibration_text_dirty


@pytest.fixture
def file_measurements() -> dict[str, CalibrationMeasurement]:
    frequencies = (100_000, 100_000_000)
    return {
        "short": CalibrationMeasurement(frequencies, (-0.8 + 0.1j,) * 2),
        "open": CalibrationMeasurement(frequencies, (0.9 - 0.1j,) * 2),
        "load": CalibrationMeasurement(frequencies, (0.02 + 0.01j,) * 2),
    }


@pytest.mark.parametrize("has_identity", [False, True])
def test_calibration_file_load_save_and_device_persistence(
    ui, file_measurements, has_identity
) -> None:
    module, element = ui
    data = module.encode_calibration_file(
        file_measurements,
        "file description",
        vna_identity={"model": "Source VNA", "serial_number": "source-device"},
    )
    records = {}
    download = MagicMock()
    module.window.calibrationFiles = SimpleNamespace(save=download)

    class Store:
        async def save(self, identity, part, value):
            records[identity, part] = value

        async def load(self, identity, part):
            raise AssertionError(
                "Imported calibration must not be overwritten by old records"
            )

    class File:
        name = "calibration.json"

        async def text(self):
            return data

    module.window.calibrationStore = Store()
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sweep_running = True
    if has_identity:
        module.device_id = "device-A"
        module.vna_device = SimpleNamespace(
            info=DeviceInfo(
                model="S-A-A-2",
                protocol="binary-v2",
                firmware_version="1.2",
                serial_number="device-A",
                model_key="saa2-v2",
                hardware_revision="2.0.2",
            )
        )
    file_input = element("calibration_file_input")
    file_input.files = SimpleNamespace(length=1, item=lambda index: File())

    async def run():
        await module.load_calibration_file(None)
        assert module.calibration_measurements == file_measurements
        assert element("calibration_file_status").innerText == ""
        assert element("calibration_text").value == "file description"
        assert not element("calibration_text").readOnly
        assert module.sol_calibration is not None
        assert all(element(f"prototype_{name}").checked for name in file_measurements)
        assert all(
            not element(f"{name}_show_label").hidden for name in file_measurements
        )
        assert not element("calibration_file_save").disabled
        assert file_input.value == ""
        if not has_identity:
            assert not records
            assert module.pending_calibration_file == file_measurements
            module.reset_calibrations()
            assert module.calibration_measurements == file_measurements
            module.device_id = "device-A"
            await module.restore_calibration("device-A")
        await module.storage_tasks["device-A"]

    asyncio.run(run())
    assert module.pending_calibration_file is None
    for name in file_measurements:
        assert decode_measurement(records["device-A", name]) == file_measurements[name]
    assert decode_text(records["device-A", "text"]) == "file description"
    module.save_calibration_file(None)
    exported_measurements, exported_text = module.decode_calibration_file(
        download.call_args.args[0]
    )
    exported_file = json.loads(download.call_args.args[0])
    assert exported_measurements == file_measurements
    assert exported_text == "file description"
    assert exported_file["vna_identity"]["serial_number"] == "device-A"
    if has_identity:
        assert exported_file["vna_identity"]["model_key"] == "saa2-v2"
    assert download.call_args.args[1] == "file description"


@pytest.mark.parametrize(
    "failure", ["invalid_json", "invalid_sol", "read_error", "text_edit"]
)
def test_failed_file_import_preserves_current_calibration(
    ui, file_measurements, failure
) -> None:
    module, element = ui
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.sweep_running = True
    module.calibration_measurements.update(file_measurements)
    module.update_sol_calibration()
    calibration = module.sol_calibration
    element("calibration_text").value = "original description"
    data = module.encode_calibration_file(
        file_measurements,
        "imported description",
        vna_identity={"model": "Source VNA", "serial_number": "source-device"},
    )

    class File:
        name = "invalid.json"

        async def text(self):
            if failure == "read_error":
                raise OSError("File read failed")
            if failure == "invalid_json":
                return "{invalid"
            if failure == "text_edit":
                element("calibration_text").value = "edited while reading"
                module.change_calibration_text(None)
                return data
            record = json.loads(data)
            record["standards"]["open"] = record["standards"]["short"]
            return json.dumps(record)

    file_input = element("calibration_file_input")
    file_input.files = SimpleNamespace(length=1, item=lambda index: File())
    asyncio.run(module.load_calibration_file(None))
    assert module.calibration_measurements == file_measurements
    assert module.sol_calibration is calibration
    assert element("calibration_text").value == (
        "edited while reading" if failure == "text_edit" else "original description"
    )
    assert not module.storage_tasks
    assert (
        "Calibration file load failed" in element("calibration_file_status").innerText
    )
    assert file_input.value == ""
    assert not module.prototype_dialog_busy
    assert not element("prototype_vna").disabled
    assert not element("calibration_file_load").disabled


def test_file_selected_after_disconnect_is_not_loaded(ui) -> None:
    module, element = ui
    file_input = element("calibration_file_input")
    file_input.files = SimpleNamespace(length=1, item=MagicMock())
    asyncio.run(module.load_calibration_file(None))
    file_input.files.item.assert_not_called()
    assert not module.calibration_measurements
    assert file_input.value == ""
    assert "Connect a supported VNA" in element("calibration_file_status").innerText


def test_clear_calibration_waits_for_pending_writes_and_deletes_only_current_vna(
    ui, file_measurements
) -> None:
    module, element = ui
    records = {
        **{
            ("device-A", name): module.encode_measurement(value)
            for name, value in file_measurements.items()
        },
        ("device-A", "text"): module.encode_text("feedpoint"),
        ("device-B", "short"): "other device",
        ("settings", "target_resonance"): "14.1",
    }

    async def run():
        saving = asyncio.Event()
        release = asyncio.Event()

        class Store:
            async def save(self, identity, part, value):
                saving.set()
                await release.wait()
                records[identity, part] = value

            async def remove(self, identity, part):
                records.pop((identity, part), None)

            async def load(self, identity, part):
                return records.get((identity, part), "")

        module.window.calibrationStore = Store()
        module.web_serial = object()
        module.vna_sweep_supported = True
        module.device_id = "device-A"
        module.sweep_running = True
        module.calibration_measurements.update(file_measurements)
        module.pending_calibration_file = file_measurements.copy()
        element("calibration_text").value = "feedpoint"
        element("short_show").checked = True
        module.update_sol_calibration()
        assert module.sol_calibration is not None
        module.queue_calibration_storage("short", "pending write")
        await saving.wait()
        clearing = asyncio.create_task(module.clear_calibration(None))
        await asyncio.sleep(0)
        assert element("calibration_clear").disabled
        assert element("calibration_text").readOnly
        assert not module.calibration_measurements
        assert module.sol_calibration is None
        assert not element("short_show").checked
        assert not clearing.done()
        release.set()
        await clearing
        assert records == {
            ("device-B", "short"): "other device",
            ("settings", "target_resonance"): "14.1",
        }
        assert element("calibration_text").value == ""
        assert module.pending_calibration_file is None
        assert not element("calibration_clear").disabled
        assert not element("calibration_text").readOnly
        assert (
            "Calibration cleared from this browser."
            in element("calibration_storage_status").innerText
        )
        module.reset_calibrations()
        await module.restore_calibration("device-A")
        assert not module.calibration_measurements

    asyncio.run(run())


def test_clear_calibration_reports_failure_and_can_retry(ui, file_measurements) -> None:
    module, element = ui
    records = {("device-A", name): "saved" for name in (*module.STANDARDS, "text")}

    class Store:
        fail = True

        async def remove(self, identity, part):
            if self.fail and part == "short":
                raise OSError("storage unavailable")
            records.pop((identity, part), None)

    async def run():
        store = Store()
        module.window.calibrationStore = store
        module.web_serial = object()
        module.vna_sweep_supported = True
        module.device_id = "device-A"
        module.calibration_measurements.update(file_measurements)
        await module.clear_calibration(None)
        assert not module.calibration_measurements
        assert records == {("device-A", "short"): "saved"}
        assert (
            "could not be fully cleared"
            in element("calibration_storage_status").innerText
        )
        assert "storage unavailable" in element("calibration_storage_status").innerText
        assert not element("calibration_clear").disabled
        store.fail = False
        await module.clear_calibration(None)
        assert not records
        assert (
            "Calibration cleared from this browser."
            in element("calibration_storage_status").innerText
        )

    asyncio.run(run())


def test_clear_calibration_without_device_id_and_in_demo(ui, file_measurements) -> None:
    module, element = ui
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.calibration_measurements.update(file_measurements)
    asyncio.run(module.clear_calibration(None))
    assert not module.calibration_measurements
    assert "VNA ID is unavailable" in element("calibration_storage_status").innerText
    module.demo_source = object()
    module.demo_measurements.update(file_measurements)
    module.update_prototype_standard_controls()
    assert element("calibration_clear").disabled
    asyncio.run(module.clear_calibration(None))
    assert module.demo_measurements == file_measurements


def test_missing_storage_record_is_reported(ui) -> None:
    module, element = ui

    class Store:
        async def load(self, identity, part):
            return ""

    module.window.calibrationStore = Store()
    asyncio.run(module.restore_calibration("device-A"))
    assert (
        element("calibration_storage_status").innerText
        == "No saved calibration for this VNA."
    )
    assert not module.calibration_measurements
    assert module.sol_calibration is None


def test_storage_failure_is_not_hidden_by_success_on_another_part(ui) -> None:
    module, element = ui

    class Store:
        async def save(self, identity, part, data):
            if part == "short":
                raise OSError("disk full")

    module.window.calibrationStore = Store()
    module.device_id = "device-A"

    async def run():
        module.queue_calibration_storage("short", "data")
        module.queue_calibration_storage("open", "data")
        await module.storage_tasks["device-A"]

    asyncio.run(run())
    assert "SHORT storage failed" in element("calibration_storage_status").innerText
    assert "disk full" in element("calibration_storage_status").innerText


def test_corrupt_part_does_not_prevent_restoring_other_parts(ui) -> None:
    module, element = ui
    measurement = CalibrationMeasurement((1, 3), (-1 + 0j,) * 2)
    records = {
        "short": module.encode_measurement(measurement),
        "open": "invalid",
        "text": module.encode_text("feedpoint"),
    }

    class Store:
        async def load(self, identity, part):
            return records.get(part, "")

    module.window.calibrationStore = Store()
    asyncio.run(module.restore_calibration("device-A"))
    assert module.calibration_measurements == {"short": measurement}
    assert element("calibration_text").value == "feedpoint"
    assert not element("calibration_text").readOnly
    assert "OPEN:" in element("calibration_storage_status").innerText
    assert module.sol_calibration is None
