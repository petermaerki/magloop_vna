import asyncio
from types import SimpleNamespace

from resources import constants

from ui_test_support import (
    ui as ui,
)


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


def test_filename_description_persists_and_late_restore_does_not_overwrite_edit(ui) -> None:
    module, element = ui
    records = {"fine_scan_filename": "old antenna"}

    class Store:
        async def saveSetting(self, name, value):
            records[name] = value

        async def loadSetting(self, name):
            started.set()
            await finish.wait()
            return records[name]

    async def run():
        nonlocal started, finish
        started = asyncio.Event()
        finish = asyncio.Event()
        module.window.calibrationStore = Store()
        restore = asyncio.create_task(module.settings_ui.restore(("fine_scan_filename",)))
        await started.wait()
        element("fine_scan_filename").value = "new antenna"
        module.change_fine_scan_filename(None)
        finish.set()
        await restore
        await module.setting_tasks["fine_scan_filename"]
        assert records["fine_scan_filename"] == "new antenna"
        assert element("fine_scan_filename").value == "new antenna"

        module.setting_edits.clear()
        element("fine_scan_filename").value = ""
        await module.settings_ui.restore(("fine_scan_filename",))
        assert element("fine_scan_filename").value == "new antenna"

    started = finish = None
    asyncio.run(run())


def test_filename_description_storage_failure_is_visible(ui) -> None:
    module, element = ui

    class Store:
        async def saveSetting(self, name, value):
            raise RuntimeError("database unavailable")

    async def run():
        module.window.calibrationStore = Store()
        element("fine_scan_filename").value = "antenna"
        module.change_fine_scan_filename(None)
        await module.setting_tasks["fine_scan_filename"]
        assert "database unavailable" in element("fine_scan_filename_storage_status").innerText

    asyncio.run(run())


def test_scan_options_validate_save_and_restore(ui) -> None:
    module, element = ui
    records = {}

    class Store:
        async def saveSetting(self, name, value):
            records[name] = value

        async def loadSetting(self, name):
            return records.get(name, "")

    async def run():
        module.window.calibrationStore = Store()
        assert element("step_ratio_initial").value == str(constants.STEP_RATIO_INITIAL)
        assert element("good_pts").value == str(constants.GOOD_PTS)
        assert element("pause_between_good_scans").value == "100"
        records["pause_between_scans"] = "300"
        await module.settings_ui.restore(("pause_between_good_scans",))
        assert element("pause_between_good_scans").value == "300"
        assert module.settings_ui.pause_between_good_scans == 300
        for name, handler, values, invalid in (
            ("step_ratio_initial", module.change_step_ratio_initial,
             ("1.0001", "1.1"), ("", "1.00009", "1.10001", "nan", "inf")),
            ("good_pts", module.change_good_pts,
             ("4", "101"), ("", "3", "102", "4.5", "nan", "inf")),
            ("pause_between_good_scans", module.change_pause_between_good_scans,
             ("0", "1250"), ("", "-1", "1.5", "nan", "inf", "2147483648")),
        ):
            storage_name = "pause_between_scans" if name == "pause_between_good_scans" else name
            for value in values:
                element(name).value = value
                handler(None)
                assert element(f"{name}_status").innerText == ""
            await module.setting_tasks[name]
            assert records[storage_name] == values[-1]
            for value in invalid:
                element(name).value = value
                handler(None)
                assert element(f"{name}_status").innerText
                assert records[storage_name] == values[-1]
        assert module.settings_ui.step_ratio_initial == 1.1
        assert module.settings_ui.good_pts == 101
        assert module.settings_ui.pause_between_good_scans == 1250

        module.reset_scan_options(None)
        await asyncio.gather(*module.setting_tasks.values())
        assert records["step_ratio_initial"] == str(constants.STEP_RATIO_INITIAL)
        assert records["good_pts"] == str(constants.GOOD_PTS)
        assert records["pause_between_scans"] == "100"
        assert element("pause_between_good_scans").value == "100"
        assert module.settings_ui.pause_between_good_scans == 100
        assert element("step_ratio_initial_status").innerText == ""
        assert element("good_pts_status").innerText == ""
        element("step_ratio_initial").value = "1.1"
        module.change_step_ratio_initial(None)
        element("good_pts").value = "101"
        module.change_good_pts(None)
        element("pause_between_good_scans").value = "1250"
        module.change_pause_between_good_scans(None)
        await asyncio.gather(*module.setting_tasks.values())
        module.setting_edits.clear()
        module.apply_setting("step_ratio_initial", str(constants.STEP_RATIO_INITIAL))
        module.apply_setting("good_pts", str(constants.GOOD_PTS))
        module.apply_setting("pause_between_good_scans", "100")
        await module.restore_settings()
        assert element("step_ratio_initial").value == "1.1"
        assert element("good_pts").value == "101"
        assert module.settings_ui.step_ratio_initial == 1.1
        assert module.settings_ui.good_pts == 101
        assert element("pause_between_good_scans").value == "1250"
        assert module.settings_ui.pause_between_good_scans == 1250

    asyncio.run(run())


def test_scan_option_edit_during_restore_is_not_overwritten(ui) -> None:
    module, element = ui

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        class Store:
            async def loadSetting(self, name):
                started.set()
                await release.wait()
                return "1.08"

            async def saveSetting(self, name, value):
                pass

        module.window.calibrationStore = Store()
        restoring = asyncio.create_task(module.settings_ui.restore(("step_ratio_initial",)))
        await started.wait()
        element("step_ratio_initial").value = "1.05"
        module.change_step_ratio_initial(None)
        release.set()
        await restoring
        await module.setting_tasks["step_ratio_initial"]
        assert module.settings_ui.step_ratio_initial == 1.05
        assert element("step_ratio_initial").value == "1.05"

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
            module.smith_chart_data.call_args.kwargs["target_frequency_hz"] == 7_120_000
        )
        await module.setting_tasks["target_resonance"]
        assert records["target_resonance"] == "7.12"
        calls = module.smith_chart_data.call_count
        for invalid in ("", "0", "nan", "1e308"):
            element("target_resonance").value = invalid
            module.change_target_resonance(None)
            assert element("target_resonance_status").innerText
        assert module.target_resonance_mhz == 7.12
        assert module.smith_chart_data.call_count == calls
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
