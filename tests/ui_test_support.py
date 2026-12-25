import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest
import resources
from resources import vna_backend

from magloop_vna.vna import DeviceInfo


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
                style=SimpleNamespace(width="", setProperty=MagicMock()),
                close=MagicMock(),
                appendChild=MagicMock(),
                getBoundingClientRect=MagicMock(
                    return_value=SimpleNamespace(width=0, height=0)
                ),
            )
        return elements[name]

    js = ModuleType("js")
    js.document = SimpleNamespace(
        getElementById=element, activeElement=None, querySelector=MagicMock(return_value=None)
    )
    js.window = SimpleNamespace(
        navigator=SimpleNamespace(),
        clearPyScriptErrors=MagicMock(),
        updateLiveSvgChart=lambda target, data: setattr(target, "innerHTML", data),
    )
    pyscript = ModuleType("pyscript")
    pyscript.when = lambda *args: lambda function: function
    pyodide = ModuleType("pyodide")
    pyodide_ffi = ModuleType("pyodide.ffi")
    pyodide_ffi.JsException = type("JsException", (Exception,), {})
    lazyload = ModuleType("resources.lazyload")
    lazyload.load = lambda *args: None
    monkeypatch.setitem(sys.modules, "js", js)
    monkeypatch.setitem(sys.modules, "pyscript", pyscript)
    monkeypatch.setitem(sys.modules, "pyodide", pyodide)
    monkeypatch.setitem(sys.modules, "pyodide.ffi", pyodide_ffi)
    monkeypatch.setitem(sys.modules, "resources.lazyload", lazyload)
    monkeypatch.setattr(resources, "lazyload", lazyload, raising=False)
    spec = importlib.util.spec_from_file_location(
        "test_index", Path(__file__).parents[1] / "resources" / "index.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    element("search_resonance").checked = True
    module.smith_chart_data = MagicMock(return_value="<svg/>")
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
    async def sweep_segment(serial, request, *, timeout_s, model_key=None):
        return await segment(serial, request)

    monkeypatch.setattr(vna_backend, "run_init_sequence", init)
    monkeypatch.setattr(vna_backend, "run_calibration_segment", sweep_segment)
