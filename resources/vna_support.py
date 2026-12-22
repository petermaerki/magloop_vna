"""VNA protocol support and hardware-test status."""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class VnaDeviceProfile:
    key: str
    name: str
    protocol_family: str
    protocol_implemented: bool
    hardware_tested: bool = False
    hardware_tested_str: str = ""
    minimum_frequency_hz: int | None = None
    maximum_frequency_hz: int | None = None
    maximum_points: int | None = None
    supported_points: tuple[int, ...] | None = None
    exact_model_identified: bool = False
    requires_usb_mode_exit_after_sweep: bool = False


VNA_DEVICE_PROFILES = (
    VnaDeviceProfile(
        key="saa2-v2",
        name="S-A-A-2 / NanoVNA V2 (3 GHz class)",
        protocol_family="binary-v2",
        protocol_implemented=True,
        hardware_tested=True,
        hardware_tested_str="20261202 Peters SAA2 ok",
        minimum_frequency_hz=50_000,
        maximum_frequency_hz=3_000_000_000,
        maximum_points=1023,
    ),
    VnaDeviceProfile(
        key="v2-plus4",
        name="NanoVNA V2 (4.4 GHz hardware class; Plus4-compatible)",
        protocol_family="binary-v2",
        protocol_implemented=True,
        hardware_tested=True,
        hardware_tested_str="20261203 Peters V2 Plus 4 ok",
        minimum_frequency_hz=50_000,
        maximum_frequency_hz=4_400_000_000,
        maximum_points=1023,
    ),
    VnaDeviceProfile(
        key="litevna64",
        name="LiteVNA64",
        protocol_family="binary-v2",
        protocol_implemented=True,
        hardware_tested=False,
        hardware_tested_str="",
        minimum_frequency_hz=50_000,
        maximum_frequency_hz=6_300_000_000,
        maximum_points=65_535,
        exact_model_identified=True,
        requires_usb_mode_exit_after_sweep=True,
    ),
    VnaDeviceProfile(
        key="nanovna",
        name="NanoVNA",
        protocol_family="text-shell",
        protocol_implemented=True,
        hardware_tested=False,
        hardware_tested_str="",
        minimum_frequency_hz=50_000,
        maximum_frequency_hz=300_000_000,
        maximum_points=101,
    ),
    VnaDeviceProfile(
        key="nanovna-h",
        name="NanoVNA-H",
        protocol_family="text-shell",
        protocol_implemented=True,
        hardware_tested=False,
        hardware_tested_str="",
        minimum_frequency_hz=50_000,
        maximum_frequency_hz=1_500_000_000,
        maximum_points=101,
        exact_model_identified=True,
    ),
    VnaDeviceProfile(
        key="nanovna-h4",
        name="NanoVNA-H4",
        protocol_family="text-shell",
        protocol_implemented=True,
        hardware_tested=True,
        hardware_tested_str=(
            "20261211 Peters NanoVNA-H4 FW 1.2.50 401-point 100-200 kHz sweep ok"
        ),
        minimum_frequency_hz=50_000,
        maximum_frequency_hz=1_500_000_000,
        maximum_points=401,
        exact_model_identified=True,
    ),
    VnaDeviceProfile(
        key="nanovna-f",
        name="NanoVNA-F",
        protocol_family="text-shell",
        protocol_implemented=True,
        hardware_tested=False,
        hardware_tested_str="",
        minimum_frequency_hz=10_000,
        maximum_frequency_hz=1_500_000_000,
        maximum_points=101,
        supported_points=(11, 51, 101),
        exact_model_identified=True,
    ),
    VnaDeviceProfile(
        key="nanovna-f-v2",
        name="NanoVNA-F V2",
        protocol_family="text-shell",
        protocol_implemented=True,
        hardware_tested=False,
        hardware_tested_str="",
        minimum_frequency_hz=50_000,
        maximum_frequency_hz=3_000_000_000,
        maximum_points=301,
        supported_points=(11, 51, 101, 201, 301),
        exact_model_identified=True,
    ),
    VnaDeviceProfile(
        key="nanovna-f-v3",
        name="NanoVNA-F V3",
        protocol_family="text-shell",
        protocol_implemented=True,
        hardware_tested=False,
        hardware_tested_str="",
        maximum_frequency_hz=6_300_000_000,
        maximum_points=801,
        supported_points=(11, 51, 101, 201, 301, 401, 501, 601, 701, 801),
        exact_model_identified=True,
    ),
)


@dataclass(frozen=True)
class VnaSupportStatus:
    model_key: str | None
    model_name: str
    protocol_family: str
    protocol_implemented: bool
    hardware_tested: bool
    hardware_tested_str: str
    exact_model_identified: bool

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def get_vna_support_status(
    protocol_family: str,
    model_key: str | None = None,
) -> VnaSupportStatus:
    profile = get_vna_device_profile(model_key, protocol_family)
    if profile is not None:
        return VnaSupportStatus(
            model_key=profile.key,
            model_name=profile.name,
            protocol_family=profile.protocol_family,
            protocol_implemented=profile.protocol_implemented,
            hardware_tested=profile.hardware_tested,
            hardware_tested_str=profile.hardware_tested_str,
            exact_model_identified=profile.exact_model_identified,
        )

    protocol_implemented = protocol_family == "binary-v2"
    return VnaSupportStatus(
        model_key=None,
        model_name=(f"{protocol_family} compatible device (exact model unknown)"),
        protocol_family=protocol_family,
        protocol_implemented=protocol_implemented,
        hardware_tested=False,
        hardware_tested_str="",
        exact_model_identified=False,
    )


def identify_binary_v2_model_key(
    hardware_revision: int | None,
    firmware_version: str,
) -> str | None:
    if hardware_revision is None or firmware_version.startswith("Bootloader "):
        return None
    if hardware_revision == 2 and firmware_version == "2.2":
        return "litevna64"
    if hardware_revision >= 4:
        return "v2-plus4"
    return "saa2-v2"


def binary_v2_discarded_points(model_key: str | None) -> int:
    return 0 if model_key == "v2-plus4" else 6


def get_vna_device_profile(
    model_key: str | None,
    protocol_family: str = "binary-v2",
) -> VnaDeviceProfile | None:
    return next(
        (
            profile
            for profile in VNA_DEVICE_PROFILES
            if profile.key == model_key and profile.protocol_family == protocol_family
        ),
        None,
    )
