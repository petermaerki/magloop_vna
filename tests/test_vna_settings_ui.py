import asyncio
from types import SimpleNamespace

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
