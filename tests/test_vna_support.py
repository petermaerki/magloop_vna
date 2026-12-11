import pytest
from resources.vna_support import (
    VNA_DEVICE_PROFILES,
    get_vna_support_status,
    identify_binary_v2_model_key,
)


def test_unknown_binary_v2_model_remains_usable_but_is_marked_untested() -> None:
    status = get_vna_support_status("binary-v2")

    assert status.protocol_implemented
    assert not status.hardware_tested
    assert status.hardware_tested_str == ""
    assert not status.exact_model_identified


def test_known_models_have_explicit_protocol_and_hardware_test_status() -> None:
    profiles = {profile.key: profile for profile in VNA_DEVICE_PROFILES}
    assert set(profiles) == {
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
    assert all(profile.protocol_implemented for profile in VNA_DEVICE_PROFILES)
    assert {
        profile.key for profile in VNA_DEVICE_PROFILES if profile.hardware_tested
    } == {"saa2-v2", "v2-plus4", "nanovna-h4"}
    assert {
        profile.key
        for profile in VNA_DEVICE_PROFILES
        if profile.hardware_tested_str
    } == {"saa2-v2", "v2-plus4", "nanovna-h4"}
    assert {
        profile.key
        for profile in VNA_DEVICE_PROFILES
        if profile.protocol_family == "binary-v2"
    } == {"saa2-v2", "v2-plus4", "litevna64"}
    assert {
        profile.key
        for profile in VNA_DEVICE_PROFILES
        if profile.protocol_family == "text-shell"
    } == {
        "nanovna",
        "nanovna-h",
        "nanovna-h4",
        "nanovna-f",
        "nanovna-f-v2",
        "nanovna-f-v3",
    }
    assert get_vna_support_status("binary-v2", "litevna64").exact_model_identified
    assert not get_vna_support_status("binary-v2", "v2-plus4").exact_model_identified
    tested_status = get_vna_support_status("binary-v2", "saa2-v2")
    assert tested_status.hardware_tested
    assert tested_status.hardware_tested_str == "20261202 Peters SAA2 ok"
    plus4_status = get_vna_support_status("binary-v2", "v2-plus4")
    assert plus4_status.hardware_tested
    assert plus4_status.hardware_tested_str == "20261203 Peters V2 Plus 4 ok"
    assert get_vna_support_status("text-shell", "nanovna-h4").protocol_implemented
    h4_status = get_vna_support_status("text-shell", "nanovna-h4")
    assert h4_status.hardware_tested
    assert h4_status.hardware_tested_str == (
        "20261211 Peters NanoVNA-H4 FW 1.2.50 401-point 100-200 kHz sweep ok"
    )
    assert get_vna_support_status("text-shell", "nanovna-f-v2").protocol_implemented
    assert not get_vna_support_status("text-shell", "nanovna-f-v2").hardware_tested
    assert not get_vna_support_status("text-shell").protocol_implemented
    assert get_vna_support_status("binary-v2", "unknown-model").protocol_implemented
    unknown_status = get_vna_support_status("binary-v2", "unknown-model")
    assert not unknown_status.hardware_tested
    assert unknown_status.hardware_tested_str == ""


@pytest.mark.parametrize(
    ("hardware_revision", "firmware", "model_key"),
    [
        (2, "2.2", "litevna64"),
        (4, "1.2", "v2-plus4"),
        (3, "1.2", "saa2-v2"),
        (2, "Bootloader 3", None),
        (None, "1.2", None),
    ],
)
def test_identifies_binary_v2_hardware_profiles(
    hardware_revision: int | None,
    firmware: str,
    model_key: str | None,
) -> None:
    assert identify_binary_v2_model_key(hardware_revision, firmware) == model_key


def test_binary_v2_profiles_expose_model_capabilities_and_test_status() -> None:
    profiles = {profile.key: profile for profile in VNA_DEVICE_PROFILES}

    assert profiles["saa2-v2"].maximum_frequency_hz == 3_000_000_000
    assert profiles["v2-plus4"].maximum_frequency_hz == 4_400_000_000
    assert profiles["litevna64"].maximum_frequency_hz == 6_300_000_000
    assert profiles["saa2-v2"].maximum_points == 1023
    assert profiles["saa2-v2"].hardware_tested
    assert profiles["litevna64"].maximum_points == 65_535
    assert profiles["litevna64"].requires_usb_mode_exit_after_sweep
    assert profiles["v2-plus4"].hardware_tested
    assert profiles["v2-plus4"].hardware_tested_str == "20261203 Peters V2 Plus 4 ok"
    assert not profiles["litevna64"].hardware_tested
    assert profiles["nanovna-h4"].hardware_tested
