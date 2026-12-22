import asyncio
import json
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest
from matplotlib.backends.backend_agg import FigureCanvasAgg
from resources import smith_chart
from resources.calibration_sweep import (
    CalibrationMeasurement,
    SweepSegment,
)

from magloop_vna.utils import SweepConfig
from magloop_vna.vna_scan_peter import ScanResult, ScanState
from ui_test_support import (
    install_binary_v2_test_device,
    patch_vna_test_backend,
    ui as ui,
)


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
    module.smith_chart_data.assert_not_called()


@pytest.mark.parametrize(
    ("delta", "expected"), [(-2, -1), (-1, -1), (-0.5, -0.5), (0, 0),
                            (0.5, 0.5), (1, 1), (2, 1)]
)
def test_good_scan_beep_follows_intrinsic_bandwidth(ui, delta, expected) -> None:
    module, element = ui
    beep = MagicMock()
    module.window.resonanceBeep = beep
    module.target_resonance_mhz = 10
    element("resonance_beep").checked = True
    result = SimpleNamespace(
        state_before=ScanState.GOOD_SCAN, state_after=ScanState.GOOD_SCAN,
        f_res=10_000_000 + delta * 20_000, bint_est=20_000,
        circle_ok=True, tau_s=0, tau_limit_reached=False,
    )

    module.publish_resonance_result(result)

    beep.play.assert_called_once_with(expected)


def test_beep_only_plays_for_enabled_successful_good_scans(ui) -> None:
    module, element = ui
    beep = MagicMock()
    module.window.resonanceBeep = beep
    result = SimpleNamespace(
        state_before=ScanState.GOOD_SCAN, state_after=ScanState.GOOD_SCAN,
        f_res=10_000_000, bint_est=20_000, circle_ok=True, tau_s=0, tau_limit_reached=False,
    )
    module.publish_resonance_result(result)
    element("resonance_beep").checked = True
    result.state_before = ScanState.ZOOM_SCAN
    module.publish_resonance_result(result)
    result.state_before = ScanState.GOOD_SCAN
    result.state_after = ScanState.INITIAL_SCAN
    module.publish_resonance_result(result)
    beep.play.assert_not_called()


def test_search_restart_warning_persists_until_good(ui) -> None:
    module, element = ui
    result = SimpleNamespace(
        state_before=ScanState.ZOOM_SCAN, state_after=ScanState.INITIAL_SCAN,
        f_res=None, bint_est=None, circle_ok=False, tau_s=None, tau_limit_reached=False,
    )
    module.publish_resonance_result(result)
    assert "restarting" in element("resonance_status").innerText

    result.state_before, result.state_after = ScanState.INITIAL_SCAN, ScanState.ZOOM_SCAN
    module.publish_resonance_result(result)
    assert "restarting" in element("resonance_status").innerText

    result.state_before = ScanState.ZOOM_SCAN
    result.tau_limit_reached = True
    module.publish_resonance_result(result)
    assert "restarting" in element("resonance_status").innerText
    assert "±20% limit" in element("resonance_status").innerText

    result.state_before, result.state_after = ScanState.ZOOM_SCAN, ScanState.GOOD_SCAN
    result.tau_limit_reached = False
    result.f_res, result.bint_est, result.circle_ok, result.tau_s = 7_100_000, 20_000, True, 0
    module.publish_resonance_result(result)
    assert element("resonance_status").innerText == ""


def test_delay_limit_warning_is_visible_and_clears(ui) -> None:
    module, element = ui
    result = SimpleNamespace(
        state_before=ScanState.GOOD_SCAN, state_after=ScanState.GOOD_SCAN,
        f_res=7_100_000, bint_est=20_000, circle_ok=True,
        tau_s=50e-9, tau_limit_reached=True,
    )
    module.publish_resonance_result(result)
    assert "±20% limit" in element("resonance_status").innerText

    result.tau_s = 0.0
    module.publish_resonance_result(result)
    assert "zero" in element("resonance_status").innerText

    result.tau_limit_reached = False
    module.publish_resonance_result(result)
    assert element("resonance_status").innerText == ""


def test_pyscript_errors_clear_only_after_successful_good_scan(ui) -> None:
    module, _ = ui
    result = SimpleNamespace(
        state_before=ScanState.ZOOM_SCAN, state_after=ScanState.GOOD_SCAN,
        f_res=7_100_000, bint_est=20_000, circle_ok=True, tau_s=0, tau_limit_reached=False,
    )
    module.publish_resonance_result(result)
    module.window.clearPyScriptErrors.assert_not_called()

    result.state_before = ScanState.GOOD_SCAN
    result.circle_ok = False
    module.publish_resonance_result(result)
    module.window.clearPyScriptErrors.assert_not_called()

    result.circle_ok = True
    result.f_res = float("nan")
    module.publish_resonance_result(result)
    module.window.clearPyScriptErrors.assert_not_called()

    result.f_res = 7_100_000
    module.publish_resonance_result(result)
    module.window.clearPyScriptErrors.assert_called_once_with()


@pytest.mark.parametrize(("frequency", "bandwidth"), [
    (None, 20_000), (float("nan"), 20_000), (10_000_000, None),
    (10_000_000, 0), (10_000_000, float("inf")),
])
def test_good_scan_beep_reports_missing_frequency_or_bandwidth(
    ui, frequency, bandwidth
) -> None:
    module, element = ui
    beep = MagicMock()
    module.window.resonanceBeep = beep
    element("resonance_beep").checked = True
    result = SimpleNamespace(
        state_before=ScanState.GOOD_SCAN, state_after=ScanState.GOOD_SCAN,
        f_res=frequency, bint_est=bandwidth, circle_ok=True, tau_s=0, tau_limit_reached=False,
    )

    module.publish_resonance_result(result)

    beep.play.assert_not_called()
    assert "Beep unavailable" in element("resonance_beep_status").innerText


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
    assert module.smith_chart_data.call_args.args[1] == {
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
    for _ in range(20):
        module.run_demo_sweep_cycle(module.demo_source)
        if module.resonance_search.state == ScanState.GOOD_SCAN:
            break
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
        set_initial_step_ratio=MagicMock(),
        set_points=MagicMock(),
        next_segments=lambda: (SweepSegment(100, 10, 11),),
        process=MagicMock(return_value=SimpleNamespace(
            gamma=np.zeros(11), tau_s=None, tau_initial_s=None,
        )),
    )
    module.resonance_search = search
    module.settings_ui.step_ratio_initial = 1.05
    module.settings_ui.good_pts = 30
    monkeypatch.setattr(module.random, "uniform", lambda low, high: noise)
    monkeypatch.setattr(module, "publish_resonance_result", MagicMock())
    monkeypatch.setattr(module, "update_smith_chart", MagicMock())
    module.run_demo_sweep_cycle(source)
    search.set_initial_step_ratio.assert_called_once_with(1.05)
    search.set_points.assert_called_once_with(30)
    sampled = source.measure.call_args.args[0]
    assert sampled[0] >= source.f_min_hz
    assert sampled[-1] <= source.f_max_hz
    assert list(module.scan_history) == [{
        "number": 1,
        "scan": "good_scan",
        "source": "demo",
        "device_id": None,
        "connection_number": None,
        "start_hz": 100,
        "stop_hz": 200,
        "points": 11,
        "segments": 1,
        "frequencies_hz": list(range(100, 201, 10)),
        "s11_raw": [[0.0, 0.0]] * 11,
        "s11_processed": [[0.0, 0.0]] * 11,
    }]


def test_bar_help_positions_follow_axes_and_hide_without_bars(ui) -> None:
    module, element = ui
    element("smith_chart").getBoundingClientRect.return_value = SimpleNamespace(
        left=10, top=20, width=800, height=400
    )
    for name, right in (("coupling", 410), ("tuning", 810)):
        element(f"resonance-{name}-help-anchor").getBoundingClientRect.return_value = (
            SimpleNamespace(right=right, top=320, width=300, height=40)
        )

    module.update_bar_help_positions()
    assert element("coupling_bar_help").style.left == "50.0%"
    assert element("tuning_bar_help").style.left == "100.0%"
    assert element("coupling_bar_help").style.top == "75.0%"
    assert not element("coupling_bar_help").hidden
    assert not element("tuning_bar_help").hidden

    module.document.getElementById = lambda name: (
        None if name.endswith("-help-anchor") else element(name)
    )
    module.update_bar_help_positions()
    assert element("coupling_bar_help").hidden
    assert element("tuning_bar_help").hidden


def test_bandwidth_help_tracks_labels_and_hides_when_missing(ui) -> None:
    module, element = ui
    element("smith_chart").getBoundingClientRect.return_value = SimpleNamespace(
        left=10, top=20, width=800, height=400
    )
    for anchor, right, top in (
        ("resonance-loaded-bandwidth", 210, 220),
        ("resonance-bandwidth", 710, 240),
    ):
        element(anchor).getBoundingClientRect.return_value = SimpleNamespace(
            left=right - 100, right=right, top=top, width=100, height=40
        )

    module.update_bar_help_positions()
    assert element("loaded_bandwidth_help").style.left == "12.5%"
    assert element("loaded_bandwidth_help").style.transform == "translate(0, -100%)"
    assert element("loaded_bandwidth_help").style.top == "50.0%"
    assert element("intrinsic_bandwidth_help").style.left == "87.5%"
    assert element("intrinsic_bandwidth_help").style.top == "55.0%"
    assert not element("loaded_bandwidth_help").hidden
    assert not element("intrinsic_bandwidth_help").hidden

    module.document.getElementById = lambda name: (
        None if name in ("resonance-loaded-bandwidth", "resonance-bandwidth")
        else element(name)
    )
    module.update_bar_help_positions()
    assert element("loaded_bandwidth_help").hidden
    assert element("intrinsic_bandwidth_help").hidden


def test_park_help_focus_restored_only_if_link_remains(ui) -> None:
    module, element = ui
    module.document.activeElement = SimpleNamespace(id="park_scan_help")
    help_link = element("park_scan_help")
    help_link.focus = MagicMock()

    module.update_smith_chart()
    help_link.focus.assert_called_once_with()

    module.document.getElementById = lambda name: (
        None if name == "park_scan_help" else element(name)
    )
    module.update_smith_chart()
    help_link.focus.assert_called_once_with()


def test_bar_help_links_to_description_sections(monkeypatch) -> None:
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

    figure = smith_chart.Figure(figsize=(10.2, 5.6))
    monkeypatch.setattr(smith_chart, "Figure", lambda **kwargs: figure)
    monkeypatch.setattr(
        smith_chart, "_compute_fres_bloaded", lambda *_: (7_100_000.0, 100_000.0)
    )
    grid = np.linspace(7_000_000, 7_200_000, 11)
    gamma_res = 0.25 + 0.35j
    gamma = gamma_res + 0.1 * (np.exp(1j * np.linspace(-1, 1, 11)) - 1)
    result = ScanResult(
        ScanState.GOOD_SCAN, ScanState.GOOD_SCAN,
        SweepConfig(1, len(grid), [grid[0]], [grid[-1]], 1.0),
        grid, gamma, 7_100_000, 0.0, 100_000, True,
    )
    svg = smith_chart.smith_chart_svg(resonance=result)
    canvas = FigureCanvasAgg(figure)
    canvas.draw()
    for name, section in (
        ("coupling", "resistance"),
        ("tuning", "frequency"),
    ):
        bar = next(
            axis for axis in figure.axes if axis.get_gid() == f"resonance-{name}-bar"
        )
        anchor = next(
            patch for patch in bar.patches
            if patch.get_gid() == f"resonance-{name}-help-anchor"
        )
        renderer = canvas.get_renderer()
        bar_bounds = bar.get_window_extent(renderer)
        assert anchor.get_window_extent(renderer).bounds == pytest.approx(bar_bounds.bounds)
        assert f'id="resonance-{name}-help-anchor"' in svg
        links = [
            attrs for tag, attrs in fragment.elements
            if tag == "a" and attrs.get("id") == f"{name}_bar_help"
        ]
        assert len(links) == 1
        assert links[0]["href"] == f"./description.html#{section}"
        assert links[0]["target"] == "magloop_vna_description"
        assert section in sections
    for name in ("loaded_bandwidth", "intrinsic_bandwidth"):
        links = [
            attrs for tag, attrs in fragment.elements
            if tag == "a" and attrs.get("id") == f"{name}_help"
        ]
        assert len(links) == 1
        assert links[0]["href"] == f"./description.html#{name}"
        assert links[0]["target"] == "magloop_vna_description"
        assert name in sections
    images = [attrs["src"] for tag, attrs in description.elements if tag == "img"]
    assert {
        "./static/pocketknife.png",
        *(f"./static/coupling_{kind}.svg" for kind in ("gamma", "downwards", "squeeze", "turn")),
    } <= set(images)
    assert all((root / image).is_file() for image in images)


def test_sweep_controls_have_no_debug_button_or_output() -> None:
    class Elements(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.ids = set()

        def handle_starttag(self, tag, attrs) -> None:
            self.ids.add(dict(attrs).get("id"))

    fragment = Elements()
    fragment.feed((Path(__file__).parents[1] / "resources/page_vna.html").read_text())
    assert "test_vna_init" not in fragment.ids
    assert "output" not in fragment.ids
    assert {"search_resonance", "sweep_error", "resonance_status"} <= fragment.ids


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
    module.smith_chart_data.assert_not_called()


@pytest.mark.parametrize("name", ["short", "open", "load"])
@pytest.mark.parametrize("outcome", ["success", "failure", "exception"])
def test_dialog_waits_for_action_and_only_closes_on_success(
    ui, monkeypatch, name, outcome
) -> None:
    module, element = ui
    dialog = element("prototype_dialog")
    module.prototype_pending_id = f"prototype_{name}"
    element("smith_chart").style.width = "750px"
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
        assert element("prototype_dialog_setup").hidden
        element("prototype_dialog_chart").appendChild.assert_called_once_with(
            element("smith_chart")
        )
        assert element("smith_chart").style.width == "100%"
        dialog.classList.add.assert_called_once_with("calibration-measuring")
        module.smith_chart_data.assert_called_once_with()
        assert element("prototype_dialog_ok").disabled
        assert not element("prototype_dialog_cancel").disabled
        dialog.close.assert_not_called()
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
    assert not element("prototype_dialog_setup").hidden
    element("smith_chart_home").appendChild.assert_called_once_with(
        element("smith_chart")
    )
    assert element("smith_chart").style.width == "750px"
    dialog.classList.remove.assert_called_once_with("calibration-measuring")
    assert not element("prototype_dialog_ok").disabled
    assert not element("prototype_dialog_cancel").disabled
    cancel_event = SimpleNamespace(preventDefault=MagicMock())
    module.cancel_prototype_dialog(cancel_event)
    cancel_event.preventDefault.assert_not_called()


@pytest.mark.parametrize("method", ["button", "escape"])
@pytest.mark.parametrize("search_enabled", [False, True])
@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("cancel_at", [1, 3])
def test_cancel_calibration_waits_for_current_segment_and_preserves_standard(
    ui, monkeypatch, method, search_enabled, existing, cancel_at
) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    previous = CalibrationMeasurement(frequencies, (-1 + 0j,) * 2)
    if existing:
        module.calibration_measurements.update(
            short=previous,
            open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
            load=CalibrationMeasurement(frequencies, (0j,) * 2),
        )
    element("search_resonance").checked = search_enabled
    module.update_sol_calibration()
    previous_live = CalibrationMeasurement((7_000_000, 7_100_000), (0.2j, 0.3j))
    module.latest_measurement = previous_live
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    module.prototype_pending_id = "prototype_short"
    queue_storage = MagicMock()
    monkeypatch.setattr(module, "queue_calibration_storage", queue_storage)

    async def init(_serial):
        return []

    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def segment(_serial, config):
            calls.append(config)
            if len(calls) == cancel_at:
                entered.set()
                await release.wait()
            return CalibrationMeasurement(
                tuple(config.start_hz + i * config.step_hz for i in range(config.points)),
                (-0.9 + 0j,) * config.points,
            )

        patch_vna_test_backend(monkeypatch, init, segment)
        task = asyncio.create_task(module.confirm_prototype_dialog(None))
        await entered.wait()
        event = SimpleNamespace(preventDefault=MagicMock())
        if method == "button":
            module.request_calibration_cancel(event)
        else:
            module.cancel_prototype_dialog(event)
        event.preventDefault.assert_called_once()
        assert not task.done()
        assert "Cancelling" in element("prototype_dialog_progress").innerText
        release.set()
        await task
        module.sweep_running = False
        if module.sweep_task is not None:
            await module.sweep_task
        assert tuple(calls[:cancel_at]) == module.calibration_grid()[:cancel_at]
        assert len(calls) == cancel_at or calls[cancel_at] != module.calibration_grid()[cancel_at]
        if not search_enabled or not existing:
            assert len(calls) == cancel_at
            assert module.latest_measurement is previous_live

    asyncio.run(run())
    assert module.calibration_measurements.get("short") is (previous if existing else None)
    queue_storage.assert_not_called()
    element("prototype_dialog").close.assert_called_once_with("cancel")
    assert element("prototype_short").checked == existing
    assert not module.prototype_dialog_busy


def test_cancel_calibration_before_request_does_not_start_capture(ui) -> None:
    module, element = ui
    module.web_serial = object()
    module.vna_sweep_supported = True
    module.prototype_pending_id = "prototype_short"

    async def run():
        release = asyncio.Event()
        module.sweep_task = asyncio.create_task(release.wait())
        task = asyncio.create_task(module.confirm_prototype_dialog(None))
        await asyncio.sleep(0)
        event = SimpleNamespace(preventDefault=MagicMock())
        module.request_calibration_cancel(event)
        event.preventDefault.assert_called_once()
        release.set()
        await task
        assert module.calibration_capture.begin_sweep() is None

    asyncio.run(run())
    assert "short" not in module.calibration_measurements
    element("prototype_dialog").close.assert_called_once_with("cancel")


def test_cancel_calibration_while_previous_sweep_is_running(ui, monkeypatch) -> None:
    module, element = ui
    frequencies = (100_000, 100_000_000)
    previous = CalibrationMeasurement(frequencies, (-1 + 0j,) * 2)
    module.calibration_measurements.update(
        short=previous,
        open=CalibrationMeasurement(frequencies, (1 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    module.update_sol_calibration()
    module.web_serial = object()
    install_binary_v2_test_device(module)
    module.vna_sweep_supported = True
    module.prototype_pending_id = "prototype_short"

    async def init(_serial):
        return []

    async def run():
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def segment(_serial, config):
            calls.append(config)
            entered.set()
            await release.wait()
            return CalibrationMeasurement(
                tuple(config.start_hz + i * config.step_hz for i in range(config.points)),
                (0.9 + 0j,) * config.points,
            )

        patch_vna_test_backend(monkeypatch, init, segment)
        sweep = asyncio.create_task(module.run_sweep())
        await entered.wait()
        dialog = asyncio.create_task(module.confirm_prototype_dialog(None))
        await asyncio.sleep(0)
        assert module.calibration_capture.begin_sweep() is not None
        module.request_calibration_cancel(SimpleNamespace(preventDefault=MagicMock()))
        release.set()
        await dialog
        module.sweep_running = False
        await sweep
        assert all(segment.start_hz >= 1_500_000 for segment in calls)
        assert module.calibration_capture.begin_sweep() is None

    asyncio.run(run())
    assert module.calibration_measurements["short"] is previous
    element("prototype_dialog").close.assert_called_once_with("cancel")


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
        assert element("prototype_dialog_progress").innerText == (
            f"Please wait, segment {len(observed)} of {len(segments)}: "
            f"{config.start_hz / 1e6:.6f} MHz"
        )
        if len(observed) > 1:
            assert len(module.latest_measurement.frequencies_hz) == sum(
                item.points for item in observed[:-1]
            )
            assert module.smith_chart_data.call_args.args[0] == (
                module.latest_measurement.s11_raw
            )
            assert module.smith_chart_data.call_args.kwargs["resonance"] is None
            assert module.smith_chart_data.call_args.kwargs["frequencies_hz"] == (
                module.latest_measurement.frequencies_hz
            )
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


def test_calibration_preview_uses_raw_values_and_restores_correction(ui) -> None:
    module, element = ui
    frequencies = (1, 3)
    module.calibration_measurements.update(
        short=CalibrationMeasurement(frequencies, (-0.8 + 0j,) * 2),
        open=CalibrationMeasurement(frequencies, (0.8 + 0j,) * 2),
        load=CalibrationMeasurement(frequencies, (0j,) * 2),
    )
    module.latest_measurement = CalibrationMeasurement(frequencies, (0.4 + 0j,) * 2)
    module.update_sol_calibration()
    assert module.smith_chart_data.call_args.args[0] == pytest.approx((0.5 + 0j,) * 2)

    module.prototype_pending_id = "prototype_short"
    module.prototype_dialog_busy = True
    module.latest_resonance = object()
    module.update_smith_chart()
    assert module.smith_chart_data.call_args.args[0] == (0.4 + 0j,) * 2
    assert module.smith_chart_data.call_args.kwargs["resonance"] is None
    assert "raw S11" in element("calibration_status").innerText

    module.prototype_dialog_busy = False
    module.latest_resonance = None
    module.update_smith_chart()
    assert module.smith_chart_data.call_args.args[0] == pytest.approx((0.5 + 0j,) * 2)
    assert "live S11 corrected" in element("calibration_status").innerText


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
    live, overlays = module.smith_chart_data.call_args.args
    assert live == pytest.approx((0.5 + 0j, 0.5 + 0j))
    assert overlays == {"short": short}
    assert module.smith_chart_data.call_args.kwargs["frequencies_hz"] == (1, 3)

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
    assert module.smith_chart_data.call_args.args[0] == (0.4 + 0j, 0.4 + 0j)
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
    assert module.smith_chart_data.call_args.args[0] != (0.4 + 0j, 0.4 + 0j)

    module.set_serial_button(None)
    assert module.sol_calibration is None
    assert not module.calibration_measurements
    assert element("search_resonance").disabled


def test_show_toggle_selects_calibration_data(ui) -> None:
    module, element = ui
    module.smith_chart_data = smith_chart.smith_chart_data
    module.latest_measurement = CalibrationMeasurement(
        (13_800_000, 14_200_000), (0j, 0j)
    )
    module.calibration_measurements["short"] = CalibrationMeasurement(
        (100_000, 100_000_000), (1 + 0j, 1 + 0j)
    )
    module.show_calibration_measurement(None)
    assert json.loads(element("smith_chart_plot").innerHTML)["calibrations"] == []
    element("short_show").checked = True
    module.show_calibration_measurement(None)
    calibration = json.loads(element("smith_chart_plot").innerHTML)["calibrations"]
    assert [point[0] for point in calibration[0]["points"]] == [100_000, 100_000_000]
    element("short_show").checked = False
    module.show_calibration_measurement(None)
    assert json.loads(element("smith_chart_plot").innerHTML)["calibrations"] == []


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
    assert module.smith_chart_data.call_args.args[0] == zero.s11_raw

    module.calibration_measurements.update(
        short=CalibrationMeasurement((1, 3), (-1 + 0j, -1 + 0j)),
        open=CalibrationMeasurement((1, 3), (1 + 0j, 1 + 0j)),
    )
    module.latest_measurement = CalibrationMeasurement((1, 4), (0j, 0j))
    module.update_sol_calibration()
    assert module.sol_calibration is not None
    assert not element("search_resonance").disabled
    assert "outside the calibration range" in element("calibration_status").innerText
    assert module.smith_chart_data.call_args.args[0] is None
    module.latest_measurement = zero
    module.update_smith_chart()
    assert "active" in element("calibration_status").innerText
