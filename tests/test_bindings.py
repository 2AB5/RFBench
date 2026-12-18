"""Bindings must only reference functions the vendor DLLs actually export.

The export lists in tests/data were read from the vendor binaries:
bb_api.dll 5.0.9, vsg_api.dll 1.0.8 (Windows x64) and libsm_api.so 2.3.7
(identical to the sm_api.dll 2.3.2 export list).
"""

from pathlib import Path

import pytest

from rfbench.sdk import _lib, bb_api, sm_api, vsg_api
from rfbench.sdk._lib import SdkError, SdkNotFoundError, VendorLibrary

DATA = Path(__file__).parent / "data"


def exports(name: str) -> set[str]:
    return set((DATA / f"{name}_exports.txt").read_text().split())


@pytest.mark.parametrize("module,name", [(bb_api, "bb_api"), (sm_api, "sm_api"), (vsg_api, "vsg_api")])
def test_every_prototype_is_exported(module, name):
    missing = set(module.PROTOTYPES) - exports(name)
    assert not missing, f"{name}: bound but not exported: {sorted(missing)}"


@pytest.mark.parametrize("module", [bb_api, sm_api, vsg_api])
def test_prototypes_are_well_formed(module):
    for fname, (restype, argtypes) in module.PROTOTYPES.items():
        assert isinstance(argtypes, list), fname
        assert restype is None or restype in (_lib.c_int, _lib.c_char_p), fname


def test_status_tables_have_no_and_known_codes():
    assert bb_api.STATUS_NAMES[0] == "bbNoError"
    assert sm_api.STATUS_NAMES[0] == "smNoError"
    assert vsg_api.STATUS_NAMES[0] == "vsgNoError"
    assert sm_api.DEVICE_NAMES[sm_api.smDeviceTypeSM435B] == "SM435B"
    assert bb_api.DEVICE_NAMES[bb_api.BB_DEVICE_BB60D] == "BB60D"


def test_missing_dll_raises_helpful_error(monkeypatch, tmp_path):
    monkeypatch.setenv(_lib.SDK_DIR_ENV, str(tmp_path))
    lib = VendorLibrary("Test", "definitely_not_a_real_api", {}, "x")
    with pytest.raises(SdkNotFoundError) as info:
        lib.load()
    assert "RFBENCH_SDK_DIR" in str(info.value)


def test_search_dirs_respects_env(monkeypatch, tmp_path):
    monkeypatch.setenv(_lib.SDK_DIR_ENV, str(tmp_path))
    assert _lib.search_dirs()[0] == tmp_path


class _FakeFn:
    def __init__(self, result):
        self.result = result

    def __call__(self, *args):
        return self.result


def _fake_library(results: dict) -> VendorLibrary:
    lib = VendorLibrary("Fake", "fake", {}, "err", transient_codes=frozenset({-15}),
                        status_names={-15: "usbTimeout", -4: "badParam", 2: "overload"})
    lib._lib = object()  # mark as loaded
    lib._funcs = {name: _FakeFn(r) for name, r in results.items()}
    lib._funcs["err"] = _FakeFn(b"decoded message")
    return lib


def test_call_raises_on_error_and_marks_transient():
    lib = _fake_library({"ok": 0, "bad": -4, "usb": -15, "warn": 2})
    assert lib.call("ok") == 0
    with pytest.raises(SdkError) as e:
        lib.call("bad")
    assert e.value.code == -4 and not e.value.transient and "decoded message" in str(e.value)
    with pytest.raises(SdkError) as e:
        lib.call("usb")
    assert e.value.transient


def test_warnings_are_returned_and_reported():
    lib = _fake_library({"warn": 2})
    seen = []
    lib.warning_hook = seen.append
    assert lib.call("warn") == 2
    assert seen and seen[0].code == 2


def test_unknown_function_is_an_sdk_error():
    lib = _fake_library({})
    with pytest.raises(SdkError):
        lib.call("nope")
