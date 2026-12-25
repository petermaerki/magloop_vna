import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from resources.calibration_store import decode_measurement, decode_text
from resources.calibration_sweep import (
    CalibrationMeasurement,
)

from magloop_vna.vna import DeviceInfo
from ui_test_support import (
    ui as ui,
)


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
    ui, file_measurements, has_identity, monkeypatch
) -> None:
    module, element = ui
    element("serial_device_info").innerText = "USB 1234:5678. Model: VNA."
    module.window.navigator = SimpleNamespace(
        userAgentData=SimpleNamespace(platform="Linux"), userAgent="Browser 123"
    )
    module.document.querySelector.return_value = SimpleNamespace(src="https://example.test/core.js")
    monkeypatch.setattr(module, "version", lambda _name: "9.8.7")
    monkeypatch.setattr(module.pyodide, "__version__", "0.28.1", raising=False)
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
    assert next(iter(exported_file)) == "metadata"
    assert exported_file["metadata"] == {
        "vna_info": "USB 1234:5678. Model: VNA.",
        "browser_platform": "Linux",
        "browser_user_agent": "Browser 123",
        "package_version": "9.8.7",
        "page_build": module.BUILD_ID,
        "pyscript_source": "https://example.test/core.js",
        "python_version": module.sys.version.split()[0],
        "pyodide_version": "0.28.1",
        "numpy_version": module.np.__version__,
        "source": module.SOURCE_URL,
        "commit": module.GIT_COMMIT,
    }
    assert exported_measurements == file_measurements
    assert exported_text == "file description"
    assert exported_file["vna_identity"]["serial_number"] == (
        "device-A" if has_identity else None
    )
    assert exported_file["vna_identity"]["calibration_id"] == "device-A"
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
