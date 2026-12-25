import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from resources import vna_backend, vna_connection_ui
from resources.calibration_sweep import (
    CalibrationMeasurement,
    SweepSegment,
)
from resources.vna_text_shell import TextShellResponseError

from magloop_vna.vna import DeviceInfo, SweepResult
from magloop_vna.vna_scan_peter import ScanState
from ui_test_support import (
    install_binary_v2_test_device,
    patch_vna_test_backend,
    ui as ui,
)


def test_demo_and_vna_source_helpers(ui) -> None:
    module, _ = ui
    module.demo_source = None
    module.web_serial = None
    module.vna_sweep_supported = False
    module.sol_calibration = None

    assert not module.demo_mode_active()
    assert not module.vna_connection_active()
    assert not module.supported_vna_available()
    assert not module.sweep_source_available()
    assert not module.resonance_sweep_calibration_available()

    module.web_serial = object()
    assert module.vna_connection_active()
    assert not module.supported_vna_available()
    module.vna_sweep_supported = True
    assert module.supported_vna_available()
    assert module.sweep_source_available()

    module.demo_source = object()
    assert module.demo_mode_active()
    assert module.sweep_source_available()
    assert module.resonance_sweep_calibration_available()


def test_calibration_device_id_prefers_serial_and_uses_usb_model_fallback(ui) -> None:
    module, _ = ui
    identity = DeviceInfo(
        model="NanoVNA-H4",
        protocol="text-shell",
        firmware_version="1.2.50",
        serial_number=None,
        model_key="nanovna-h4",
    )

    assert module._calibration_device_id(identity, "0483:5740") == (
        "fallback:usb:0483:5740:protocol:text-shell:model:nanovna-h4"
    )
    assert module._calibration_device_id(identity, None) is None
    assert module._calibration_device_id(
        DeviceInfo(
            model="NanoVNA-H4",
            protocol="text-shell",
            firmware_version="1.2.50",
            serial_number="device-serial",
            model_key="nanovna-h4",
        ),
        "0483:5740",
    ) == "device-serial"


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

        async def cycle(_serial):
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
        assert not element("fine_scan_open").hidden
        assert element("fine_scan_open").disabled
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
        assert module.active_connection_number == 1
        assert not element("prototype_vna_show_label").hidden
        assert not element("fine_scan_open").hidden
        assert element("fine_scan_open").disabled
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
    restored_ids = []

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

    async def restore_settings(*_args):
        pass

    async def restore_calibration(identity):
        restored_ids.append(identity)

    async def no_wait(_delay):
        pass

    monkeypatch.setattr(module, "WebSerial", Serial)
    monkeypatch.setattr(module, "connect_vna", connect)
    monkeypatch.setattr(module, "restore_settings", restore_settings)
    monkeypatch.setattr(module, "restore_calibration", restore_calibration)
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
    expected_calibration_id = (
        "fallback:usb:0483:5740:protocol:text-shell:model:nanovna"
    )
    assert module.device_id == expected_calibration_id
    assert restored_ids == [expected_calibration_id]
    assert any(
        "succeeded on attempt 2 of 3" in warning
        for warning in module.vna_diagnostic_report["warnings"]
    )
    assert saved_settings[module.LAST_VNA_PORT_SETTING] == "0483:5740"


@pytest.mark.parametrize(
    "scenario", [
        "success", "recover_after_second", "repeated_errors", "reconnect_error",
        "transient_reopen", "changed_identity", "close_error", "late_error",
    ]
)
def test_first_invalid_text_shell_sweep_retries_with_a_limit(ui, monkeypatch, scenario) -> None:
    module, element = ui
    port = SimpleNamespace(
        getInfo=lambda: SimpleNamespace(usbVendorId=0x0483, usbProductId=0x5740)
    )
    transports = []
    devices = []
    calls = []
    delays = []

    class Serial:
        def __init__(self, selected_port):
            assert selected_port is port
            self.closed = False
            self.opened = False
            transports.append(self)

        async def open(self):
            if (
                scenario == "reconnect_error" and len(transports) >= 2
                or scenario == "transient_reopen" and len(transports) == 2
            ):
                raise OSError("reopen failed")
            self.opened = True

        async def close(self):
            self.closed = True
            if not self.opened:
                raise OSError("port was not opened")

    class Device:
        def __init__(self, serial):
            self.serial = serial
            self.info = DeviceInfo(
                model="NanoVNA-H4",
                protocol="text-shell",
                firmware_version="0.7.1",
                serial_number=(
                    "different" if scenario == "changed_identity" and devices else "original"
                ),
                model_key="nanovna-h4",
            )
            devices.append(self)

        async def initialize(self):
            pass

        async def close(self):
            if scenario == "close_error":
                raise OSError("close failed")
            await self.serial.close()

        async def sweep(self, *, start_hz, stop_hz, points):
            calls.append(self)
            if (
                (scenario != "late_error" and len(calls) == 1)
                or scenario == "repeated_errors"
                or (scenario == "recover_after_second" and len(calls) == 2)
                or (scenario == "late_error" and len(calls) == 2)
            ):
                raise TextShellResponseError("Invalid frequency response: 'help'")
            step = (stop_hz - start_hz) // (points - 1)
            return SweepResult(tuple(start_hz + i * step for i in range(points)), (0j,) * points)

    async def request_port():
        return port

    async def identify(serial):
        return Device(serial)

    async def restore(*_args):
        pass

    async def no_wait(delay, _stop_event):
        delays.append(delay)

    monkeypatch.setattr(module, "WebSerial", Serial)
    monkeypatch.setattr(module, "connect_vna", identify)
    monkeypatch.setattr(module, "restore_settings", restore)
    monkeypatch.setattr(module, "restore_calibration", restore)
    monkeypatch.setattr(module, "show_calibration", lambda: None)
    monkeypatch.setattr(module, "wait_between_scans", no_wait)
    monkeypatch.setattr(module, "calibration_grid", lambda: (SweepSegment(100_000, 100, 2),))
    monkeypatch.setattr(
        module, "update_smith_chart",
        lambda: module.request_sweep_stop()
        if scenario in ("success", "recover_after_second", "transient_reopen") else None,
    )
    module.window.navigator.serial = SimpleNamespace(requestPort=request_port)
    saved = CalibrationMeasurement((100_000, 100_000_000), (0j, 0j))

    async def run():
        assert await module.open_port()
        module.calibration_measurements["short"] = saved
        await module.run_sweep()

    asyncio.run(run())
    assert module.calibration_measurements["short"] is saved
    expected_transports = {
        "success": 2, "recover_after_second": 3, "repeated_errors": 4, "reconnect_error": 4,
        "transient_reopen": 3, "changed_identity": 2, "close_error": 1, "late_error": 1,
    }
    assert len(transports) == expected_transports[scenario]
    attempts = 1 if scenario == "close_error" else len(transports) - 1
    assert [delay for delay in delays if delay] == [0.3] * attempts
    if scenario in ("success", "recover_after_second", "transient_reopen"):
        assert transports[0].closed
        if scenario in ("transient_reopen", "recover_after_second"):
            assert transports[1].closed and not transports[2].closed
        else:
            assert not transports[1].closed
        if scenario != "transient_reopen":
            assert calls == devices
        assert module.latest_measurement.frequencies_hz == (100_000, 100_100)
        assert module.vna_device is devices[-1]
        assert any("Initial VNA sweep failed" in item for item in module.vna_diagnostic_report["warnings"])
    elif scenario == "late_error":
        assert not transports[0].closed
        assert "Invalid frequency response" in element("serial_output").innerText
    elif scenario == "close_error":
        assert module.web_serial is None
        assert "Could not close the VNA connection" in element("serial_output").innerText
    else:
        assert transports[0].closed
        if scenario == "repeated_errors":
            assert len(calls) == 4
            assert "Invalid frequency response" in element("serial_output").innerText
        else:
            assert transports[1].closed
            assert module.web_serial is None
            assert (
                "reopen failed" if scenario == "reconnect_error" else "identity changed"
            ) in element("serial_output").innerText


def test_extra_prompt_recovers_through_real_text_shell_driver(ui, monkeypatch) -> None:
    module, _ = ui
    port = SimpleNamespace(
        getInfo=lambda: SimpleNamespace(usbVendorId=0x0483, usbProductId=0x5740)
    )
    transports = []
    identification = (
        b"\r\nch> info\r\nNanoVNA-H4\r\nch> "
        b"version\r\n0.7.1\r\nch> "
    )
    help_response = b"help\r\ninfo version scan\r\nch> "
    sweep_response = (
        b"scan 100000 100100 2 0b001\r\n100000\r\n100100\r\nch> "
        b"scan 100000 100100 2 0b110\r\n0.1 0.2 0 0\r\n0.3 0.4 0 0\r\nch> "
    )

    class Serial:
        def __init__(self, selected_port):
            assert selected_port is port
            self.closed = False
            self.writes = []
            extra_prompt = b"\r\nch> " if not transports else b""
            self.responses = bytearray(
                identification + extra_prompt + help_response + sweep_response
            )
            transports.append(self)

        async def open(self):
            pass

        async def close(self):
            self.closed = True

        async def write(self, data):
            self.writes.append(data)

        async def read_exactly(self, size, timeout=3.0):
            if len(self.responses) < size:
                raise TimeoutError("scripted response exhausted")
            data = bytes(self.responses[:size])
            del self.responses[:size]
            return data

    async def request_port():
        return port

    async def restore(*_args):
        pass

    monkeypatch.setattr(module, "WebSerial", Serial)
    monkeypatch.setattr(module, "restore_settings", restore)
    monkeypatch.setattr(module, "restore_calibration", restore)
    monkeypatch.setattr(module, "show_calibration", lambda: None)
    monkeypatch.setattr(module, "calibration_grid", lambda: (SweepSegment(100_000, 100, 2),))
    monkeypatch.setattr(module, "update_smith_chart", module.request_sweep_stop)
    module.window.navigator.serial = SimpleNamespace(requestPort=request_port)

    async def run():
        assert await module.open_port()
        await module.run_sweep()

    asyncio.run(run())
    assert len(transports) == 2
    assert transports[0].closed and not transports[1].closed
    assert transports[0].writes[-1] == b"scan 100000 100100 2 0b001\r"
    assert transports[1].writes[-1] == b"scan 100000 100100 2 0b110\r"
    assert module.latest_measurement.frequencies_hz == (100_000, 100_100)
    assert module.latest_measurement.s11_raw == (0.1 + 0.2j, 0.3 + 0.4j)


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


def test_connect_waits_for_previous_port_lookup(ui, monkeypatch) -> None:
    module, element = ui
    port = object()

    async def run():
        lookup_started = asyncio.Event()
        finish_lookup = asyncio.Event()

        async def find_port(_serial, *, report_errors):
            lookup_started.set()
            await finish_lookup.wait()
            return port

        monkeypatch.setattr(module, "_find_previously_used_port", find_port)
        module.window.navigator.serial = object()
        module.previous_port_lookup_ready = False
        module.update_prototype_standard_controls()
        assert element("prototype_vna").disabled
        task = asyncio.create_task(module._preload_previously_used_port())
        await lookup_started.wait()
        assert element("prototype_vna").disabled
        finish_lookup.set()
        await task
        assert module.previously_used_port is port
        assert not element("prototype_vna").disabled

    asyncio.run(run())


def test_connect_enabled_when_previous_port_lookup_times_out(ui, monkeypatch) -> None:
    module, element = ui

    async def find_port(_serial, *, report_errors):
        await asyncio.Future()

    monkeypatch.setattr(module, "_find_previously_used_port", find_port)
    monkeypatch.setattr(module, "PORT_LOOKUP_TIMEOUT_SECONDS", 0.001)
    module.window.navigator.serial = object()
    module.previous_port_lookup_ready = False
    asyncio.run(module._preload_previously_used_port())

    assert not element("prototype_vna").disabled
    assert any("timed out" in warning for warning in module.vna_diagnostic_report["warnings"])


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


def test_vna_info_button_is_disabled_until_a_connection_attempt(ui) -> None:
    module, element = ui
    button = element("download_vna_info")

    module.update_prototype_standard_controls()
    assert not button.hidden
    assert button.disabled

    module._start_vna_diagnostics()
    assert not button.hidden
    assert not button.disabled


def test_vna_info_checkbox_stays_visible_and_disables_without_connection(ui) -> None:
    module, element = ui
    label = element("prototype_vna_show_label")
    toggle = element("prototype_vna_show")
    info = element("prototype_vna_info")

    module.update_prototype_standard_controls()
    assert not label.hidden
    assert toggle.disabled
    assert info.hidden

    module.web_serial = object()
    module.update_prototype_standard_controls()
    assert not label.hidden
    assert not toggle.disabled
    assert info.hidden

    toggle.checked = True
    module.update_prototype_standard_controls()
    assert not info.hidden


def test_s1p_buttons_stay_visible_and_disable_without_a_source(ui) -> None:
    module, element = ui
    button = element("fine_scan_open")
    zoom_button = element("zoom_scan_open")
    download_label = element("s1p_download_label")

    module.update_prototype_standard_controls()
    assert not button.hidden
    assert not zoom_button.hidden
    assert not download_label.hidden
    assert button.disabled
    assert zoom_button.disabled
    module.demo_source = object()
    module.update_prototype_standard_controls()
    assert not button.hidden
    assert not zoom_button.hidden
    assert button.disabled
    assert zoom_button.disabled
    assert not download_label.hidden
    module.demo_source = None
    module.web_serial = object()
    module.update_prototype_standard_controls()
    assert not button.hidden
    assert button.disabled
    module.vna_device = object()
    module.connection_in_progress = True
    module.update_prototype_standard_controls()
    assert not button.hidden
    assert button.disabled
    module.connection_in_progress = False
    module.update_prototype_standard_controls()
    assert not button.hidden
    assert not zoom_button.hidden
    assert button.disabled
    assert zoom_button.disabled
    assert not download_label.hidden
    module.web_serial = None
    module.update_prototype_standard_controls()
    assert not button.hidden
    assert not zoom_button.hidden
    assert button.disabled
    assert zoom_button.disabled
    assert not download_label.hidden


def test_connect_and_demo_labels_highlight_when_no_source_is_selected(ui) -> None:
    module, element = ui
    connect_label = element("connect_label")
    demo_label = element("demo_label")

    module.update_prototype_standard_controls()
    connect_label.classList.toggle.assert_called_with("bg-yellow-300", True)
    demo_label.classList.toggle.assert_called_with("bg-yellow-300", True)

    module.demo_source = object()
    module.update_prototype_standard_controls()
    connect_label.classList.toggle.assert_called_with("bg-yellow-300", False)
    demo_label.classList.toggle.assert_called_with("bg-yellow-300", False)

    module.demo_source = None
    module.connection_in_progress = True
    module.update_prototype_standard_controls()
    connect_label.classList.toggle.assert_called_with("bg-yellow-300", False)
    demo_label.classList.toggle.assert_called_with("bg-yellow-300", False)


def test_zoom_s1p_button_requires_a_valid_good_scan(ui) -> None:
    module, element = ui
    button = element("zoom_scan_open")
    fine_button = element("fine_scan_open")
    module.web_serial = object()
    module.vna_device = object()
    module.resonance_search = SimpleNamespace(state=ScanState.GOOD_SCAN)
    module.update_prototype_standard_controls()
    assert not button.hidden
    assert button.disabled
    assert fine_button.disabled

    result = SimpleNamespace(
        state_before=ScanState.GOOD_SCAN, state_after=ScanState.GOOD_SCAN,
        f_res=14_000_000, bint_est=20_000, circle_ok=True, tau_s=0, tau_limit_reached=False,
    )
    module.publish_resonance_result(result)
    assert not button.hidden
    assert button.disabled
    assert fine_button.disabled

    element("search_resonance").checked = True
    module.sweep_running = True
    module.update_prototype_standard_controls()
    assert not button.disabled
    assert not fine_button.disabled

    module.sweep_running = False
    module.update_prototype_standard_controls()
    assert button.disabled
    assert fine_button.disabled

    result.state_after = ScanState.INITIAL_SCAN
    module.resonance_search.state = ScanState.INITIAL_SCAN
    module.publish_resonance_result(result)
    assert not button.hidden
    assert button.disabled
    assert fine_button.disabled


def test_vna_info_download_includes_diagnostics_without_measurement_data(ui, monkeypatch) -> None:
    module, element = ui
    module.window.navigator = SimpleNamespace(
        userAgentData=SimpleNamespace(platform="Linux"), userAgent="Browser 123"
    )
    module.document.querySelector.return_value = SimpleNamespace(src="https://example.test/core.js")
    monkeypatch.setattr(module, "version", lambda _name: "9.8.7")
    monkeypatch.setattr(module.pyodide, "__version__", "0.28.1", raising=False)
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
    assert next(iter(report)) == "metadata"
    assert report["metadata"] == {
        "browser_platform": "Linux",
        "pyscript_source": "https://example.test/core.js",
        "python_version": module.sys.version.split()[0],
        "pyodide_version": "0.28.1",
        "numpy_version": module.np.__version__,
        "source": "https://github.com/petermaerki/magloop_vna",
        "commit": "unavailable (local development)",
    }
    assert report["application"]["version"] == "9.8.7"
    assert report["browser"]["user_agent"] == "Browser 123"
    assert module.vna_diagnostic_report["application"]["version"] != "9.8.7"
    assert filename == "magloop_vna HB9ISP VNA info binary_v2"
    assert report["title"] == "magloop_vna HB9ISP VNA info"
    assert report["application"]["build"] == module.BUILD_ID
    assert element("application_build").innerText == f"Build: {module.BUILD_ID}"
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


def test_scan_info_counts_scans_and_resets_on_initial_scan(ui) -> None:
    module, element = ui
    segments = (SweepSegment(500_000, 500_000, 2), SweepSegment(2_000_000, 1_000_000, 2))
    module.record_resonance_scan(ScanState.INITIAL_SCAN, segments, source="vna")
    assert element("scan_info").innerText == "000_initial_scan_4pts_2_seg_0.5MHz_3_MHz"
    zoom = (SweepSegment(1_500_000, 10_000, 21),)
    module.record_resonance_scan(ScanState.ZOOM_SCAN, zoom, source="vna")
    module.record_resonance_scan(ScanState.GOOD_SCAN, zoom, source="vna")
    module.record_resonance_scan(ScanState.ZOOM_SCAN, zoom, source="vna")
    assert element("scan_info").innerText == "003_zoom_scan_21pts_1_seg_1.5MHz_1.7_MHz"
    precise = (SweepSegment(1_450_370, 196_950, 2),)
    module.record_resonance_scan(ScanState.INITIAL_SCAN, precise, source="demo")
    assert element("scan_info").innerText == (
        "000_initial_scan_2pts_1_seg_1.45037MHz_1.64732_MHz"
    )
    assert [entry["number"] for entry in module.scan_history] == [3, 4, 5]


def test_scan_info_shows_delay_after_completed_scan(ui) -> None:
    module, element = ui
    segments = (SweepSegment(1_500_000, 10_000, 21),)
    entry = module.record_resonance_scan(ScanState.GOOD_SCAN, segments, source="demo")
    module.record_scan_result(entry, SimpleNamespace(
        gamma=(0j,), tau_initial_s=51.4e-9, tau_s=51.4e-9
    ))
    assert element("scan_info").innerText.endswith(
        "_MHz  tau_initial = 51.40 ns  tau_now = 51.40 ns"
    )

    entry = module.record_resonance_scan(ScanState.GOOD_SCAN, segments, source="demo")
    assert element("scan_info").innerText.endswith(
        "_MHz  tau_initial = 51.40 ns  tau_now = 51.40 ns"
    )
    module.record_scan_result(entry, SimpleNamespace(
        gamma=(0j,), tau_initial_s=51.4e-9, tau_s=52.6e-9
    ))
    assert element("scan_info").innerText.endswith(
        "_MHz  tau_initial = 51.40 ns  tau_now = 52.60 ns"
    )

    entry = module.record_resonance_scan(ScanState.INITIAL_SCAN, segments, source="demo")
    assert element("scan_info").innerText.endswith(
        "_MHz  tau_initial = 51.40 ns  tau_now = 52.60 ns"
    )
    module.record_scan_result(entry, SimpleNamespace(gamma=(0j,), tau_initial_s=None, tau_s=None))
    assert "tau_initial" not in element("scan_info").innerText
    assert "tau_now" not in element("scan_info").innerText


def test_scan_info_does_not_carry_delay_to_another_source(ui) -> None:
    module, element = ui
    segments = (SweepSegment(1_500_000, 10_000, 21),)
    entry = module.record_resonance_scan(ScanState.GOOD_SCAN, segments, source="demo")
    module.record_scan_result(entry, SimpleNamespace(
        gamma=(0j,), tau_initial_s=51e-9, tau_s=51e-9
    ))
    module.record_resonance_scan(ScanState.INITIAL_SCAN, segments, source="vna")
    assert "tau_initial" not in element("scan_info").innerText


def test_scan_info_does_not_carry_delay_to_reconnected_vna(ui) -> None:
    module, element = ui
    segments = (SweepSegment(1_500_000, 10_000, 21),)
    module.active_connection_number = 1
    entry = module.record_resonance_scan(ScanState.GOOD_SCAN, segments, source="vna")
    module.record_scan_result(entry, SimpleNamespace(
        gamma=(0j,), tau_initial_s=51e-9, tau_s=51e-9
    ))
    module.record_resonance_scan(ScanState.GOOD_SCAN, segments, source="vna")
    assert element("scan_info").innerText.endswith(
        "_MHz  tau_initial = 51.00 ns  tau_now = 51.00 ns"
    )
    module.active_connection_number = 2
    module.record_resonance_scan(ScanState.INITIAL_SCAN, segments, source="vna")
    assert "tau_initial" not in element("scan_info").innerText


def test_vna_info_download_keeps_last_3_resonance_scans(ui) -> None:
    module, _ = ui
    module._start_vna_diagnostics()
    module.active_connection_number = 1
    segments = (SweepSegment(500_000, 500_000, 2), SweepSegment(2_000_000, 1_000_000, 2))
    for _ in range(module.MAX_SCAN_HISTORY + 1):
        module.record_resonance_scan(ScanState.INITIAL_SCAN, segments, source="vna")
    module.record_resonance_scan(
        ScanState.ZOOM_SCAN, (SweepSegment(30_000_000, 3_000_000, 11),), source="vna"
    )
    module.window.calibrationFiles = SimpleNamespace(save=MagicMock())

    module.download_vna_info(None)

    report = json.loads(module.window.calibrationFiles.save.call_args.args[0])
    history = report["scan_history"]
    assert len(history) == module.MAX_SCAN_HISTORY
    assert history[0] == {
        "number": module.MAX_SCAN_HISTORY,
        "scan": "initial_scan",
        "source": "vna",
        "device_id": None,
        "connection_number": 1,
        "start_hz": 500_000,
        "stop_hz": 3_000_000,
        "points": 4,
        "segments": 2,
        "frequencies_hz": [],
        "s11_raw": [],
        "s11_processed": None,
    }
    assert history[-1] == {
        "number": module.MAX_SCAN_HISTORY + 2,
        "scan": "zoom_scan",
        "source": "vna",
        "device_id": None,
        "connection_number": 1,
        "start_hz": 30_000_000,
        "stop_hz": 60_000_000,
        "points": 11,
        "segments": 1,
        "frequencies_hz": [],
        "s11_raw": [],
        "s11_processed": None,
    }


def test_resonance_scan_history_records_started_hardware_scan_on_failure(ui) -> None:
    module, _ = ui
    module.sol_calibration = object()
    module.sweep_running = True
    module.resonance_search = SimpleNamespace(
        state=ScanState.ZOOM_SCAN,
        set_initial_step_ratio=MagicMock(),
        set_points=MagicMock(),
        next_segments=lambda: (SweepSegment(30_000_000, 3_000_000, 11),),
    )

    async def fail(**_kwargs):
        raise OSError("disconnected")

    with pytest.raises(module.SweepCommunicationError, match="disconnected"):
        asyncio.run(module.run_sweep_cycle(SimpleNamespace(sweep=fail)))

    assert list(module.scan_history) == [{
        "number": 1,
        "scan": "zoom_scan",
        "source": "vna",
        "device_id": None,
        "connection_number": None,
        "start_hz": 30_000_000,
        "stop_hz": 60_000_000,
        "points": 11,
        "segments": 1,
        "frequencies_hz": [],
        "s11_raw": [],
        "s11_processed": None,
    }]


def test_vna_info_identifies_scans_across_connections_and_demo(ui) -> None:
    module, _ = ui
    segments = (SweepSegment(100, 10, 2),)
    module._start_vna_diagnostics()
    module.active_connection_number = 1
    module.device_id = "first-vna"
    module.record_resonance_scan(ScanState.INITIAL_SCAN, segments, source="vna")
    module.record_resonance_scan(ScanState.ZOOM_SCAN, segments, source="demo")
    module._start_vna_diagnostics()
    module.record_resonance_scan(ScanState.INITIAL_SCAN, segments, source="vna")
    module.active_connection_number = 2
    module.device_id = "second-vna"
    module.record_resonance_scan(ScanState.INITIAL_SCAN, segments, source="vna")
    module.window.calibrationFiles = SimpleNamespace(save=MagicMock())

    module.download_vna_info(None)
    report = json.loads(module.window.calibrationFiles.save.call_args.args[0])

    assert report["connection"]["number"] == 2
    assert [
        (scan["source"], scan["device_id"], scan["connection_number"])
        for scan in report["scan_history"]
    ] == [
        ("demo", None, None),
        ("vna", "first-vna", 1),
        ("vna", "second-vna", 2),
    ]


def test_vna_info_includes_real_raw_and_calibrated_scan_values(ui) -> None:
    module, _ = ui
    module._start_vna_diagnostics()
    module.active_connection_number = 1
    module.device_id = "test-vna"
    module.sol_calibration = module.SolCalibration(
        (1_500_000, 60_000_000), (0j, 0j), (0j, 0j), (2 + 0j, 2 + 0j)
    )
    module.sweep_running = True

    async def sweep(*, start_hz, stop_hz, points):
        step = (stop_hz - start_hz) // (points - 1)
        return SweepResult(
            frequency_hz=tuple(start_hz + i * step for i in range(points)),
            s11_raw=(0.4 + 0.2j,) * points,
        )

    asyncio.run(module.run_sweep_cycle(SimpleNamespace(sweep=sweep)))
    module.window.calibrationFiles = SimpleNamespace(save=MagicMock())
    module.download_vna_info(None)

    report = json.loads(module.window.calibrationFiles.save.call_args.args[0])
    entry = report["scan_history"][0]
    assert entry["scan"] == "initial_scan"
    assert (entry["source"], entry["device_id"], entry["connection_number"]) == (
        "vna", "test-vna", 1
    )
    assert len(entry["frequencies_hz"]) == entry["points"] == 111
    assert entry["frequencies_hz"][0] == entry["start_hz"]
    assert entry["frequencies_hz"][-1] == entry["stop_hz"]
    assert entry["s11_raw"] == [[0.4, 0.2]] * 111
    assert entry["s11_processed"] == [[0.2, 0.1]] * 111


def test_vna_park_scan_uses_fixed_range_and_returns_to_initial(ui) -> None:
    module, element = ui
    module.sol_calibration = module.SolCalibration(
        (100_000, 100_000_000), (0j, 0j), (0j, 0j), (1 + 0j, 1 + 0j)
    )
    module.sweep_running = True
    scans = []

    async def sweep(*, start_hz, stop_hz, points):
        scans.append((start_hz, stop_hz, points))
        frequencies = tuple(
            start_hz + i * (stop_hz - start_hz) // (points - 1)
            for i in range(points)
        )
        values = (0j,) * points if start_hz != 100_000 else (0.2 + 0j,) * points
        return SweepResult(frequencies, values)

    device = SimpleNamespace(sweep=sweep)
    asyncio.run(module.run_sweep_cycle(device))
    assert module.resonance_search.state == ScanState.PARK_SCAN
    assert module.smith_chart_data.call_args.kwargs["park_scan"]
    asyncio.run(module.run_sweep_cycle(device))
    assert scans[-1] == (100_000, 110_000, 11)
    assert module.resonance_search.state == ScanState.INITIAL_SCAN
    assert not module.smith_chart_data.call_args.kwargs["park_scan"]
    assert element("scan_info").innerText == "001_park_scan_11pts_1_seg_0.1MHz_0.11_MHz"
    assert [entry["scan"] for entry in module.scan_history] == ["initial_scan", "park_scan"]


@pytest.mark.parametrize(
    ("state_after", "expected_pause"),
    [(ScanState.PARK_SCAN, 1.0), (ScanState.INITIAL_SCAN, 0)],
)
def test_sweep_loop_pauses_only_after_successful_park_scan(
    ui, monkeypatch, state_after, expected_pause
) -> None:
    module, element = ui
    module.demo_source = object()
    module.resonance_search = SimpleNamespace(state=ScanState.PARK_SCAN)
    element("search_resonance").checked = True
    result = SimpleNamespace(
        state_before=ScanState.PARK_SCAN,
        state_after=state_after,
    )
    cycles = 0
    pauses = []

    def run_demo_cycle(_source):
        nonlocal cycles
        cycles += 1
        if cycles == 2:
            module.sweep_running = False
        return result

    async def sleep(delay, _stop_event):
        pauses.append(delay)

    monkeypatch.setattr(module, "run_demo_sweep_cycle", run_demo_cycle)
    monkeypatch.setattr(module, "wait_between_scans", sleep)

    asyncio.run(module.run_sweep())

    assert pauses == [expected_pause]


def test_vna_info_retains_completed_segments_when_scan_fails(ui) -> None:
    module, _ = ui
    module._start_vna_diagnostics()
    module.sol_calibration = object()
    module.sweep_running = True
    module.resonance_search = SimpleNamespace(
        state=ScanState.INITIAL_SCAN,
        set_initial_step_ratio=MagicMock(),
        set_points=MagicMock(),
        next_segments=lambda: (SweepSegment(100, 10, 2), SweepSegment(200, 10, 2)),
    )
    calls = 0

    async def sweep(**_kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("disconnected")
        return SweepResult((100, 110), (0.25 + 0.5j, -0.5 - 0.25j))

    with pytest.raises(module.SweepCommunicationError, match="disconnected"):
        asyncio.run(module.run_sweep_cycle(SimpleNamespace(sweep=sweep)))
    module.window.calibrationFiles = SimpleNamespace(save=MagicMock())
    module.download_vna_info(None)
    entry = json.loads(module.window.calibrationFiles.save.call_args.args[0])["scan_history"][0]

    assert entry["points"] == 4
    assert entry["frequencies_hz"] == [100, 110]
    assert entry["s11_raw"] == [[0.25, 0.5], [-0.5, -0.25]]
    assert entry["s11_processed"] is None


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
        module.active_connection_number = 1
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
        assert module.active_connection_number is None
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
    module._start_vna_diagnostics()
    module.active_connection_number = 1
    module.device_id = "existing-vna"
    existing = SimpleNamespace(close=MagicMock())
    module.web_serial = existing
    module.vna_sweep_supported = True
    module.sweep_running = True
    previous = CalibrationMeasurement((1, 3), (-1 + 0j,) * 2)
    module.calibration_measurements["short"] = previous

    async def request_port():
        module.record_resonance_scan(
            ScanState.INITIAL_SCAN, (SweepSegment(100, 10, 2),), source="vna"
        )
        raise RuntimeError("Selection cancelled")

    module.window.navigator.serial = SimpleNamespace(requestPort=request_port)
    element("prototype_dialog").showModal = MagicMock()
    asyncio.run(module.open_port())
    assert module.web_serial is existing
    assert module.sweep_running
    assert module.vna_diagnostic_report["connection"]["number"] == 2
    assert module.scan_history[-1]["connection_number"] == 1
    assert module.scan_history[-1]["device_id"] == "existing-vna"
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
