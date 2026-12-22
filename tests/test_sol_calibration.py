import pytest
from resources.calibration_sweep import CalibrationMeasurement
from resources.sol_calibration import apply_sol, apply_sol_point, calculate_sol


def measurement(
    values: tuple[complex, ...], frequencies: tuple[int, ...] = (1, 3)
) -> CalibrationMeasurement:
    return CalibrationMeasurement(frequencies, values)


def model(gamma: complex, ed: complex, es: complex, er: complex) -> complex:
    return ed + er * gamma / (1 - es * gamma)


def test_complex_sol_recovers_standards_and_live_values() -> None:
    coefficients = (
        (0.03 + 0.02j, 0.1 - 0.04j, 0.8 + 0.1j),
        (-0.02 + 0.01j, -0.07 + 0.05j, 0.9 - 0.08j),
    )
    standards = [
        measurement(tuple(model(gamma, *c) for c in coefficients))
        for gamma in (-1, 1, 0)
    ]
    calibration = calculate_sol(*standards)
    expected = (0.25 + 0.15j, -0.3 + 0.2j)
    live = measurement(
        tuple(model(g, *c) for g, c in zip(expected, coefficients, strict=True))
    )

    assert calibration.ed == pytest.approx(tuple(c[0] for c in coefficients))
    assert calibration.es == pytest.approx(tuple(c[1] for c in coefficients))
    assert calibration.er == pytest.approx(tuple(c[2] for c in coefficients))
    for standard, gamma in zip(standards, (-1, 1, 0), strict=True):
        assert apply_sol(calibration, standard) == pytest.approx((gamma, gamma))
    assert apply_sol(calibration, live) == pytest.approx(expected)


def test_interpolates_complex_coefficients_not_raw_standard_values() -> None:
    endpoints = (
        (0.0 + 0.1j, 0.1 + 0.04j, 0.8 - 0.2j),
        (0.1 + 0.3j, 0.3 - 0.08j, 1.0 + 0.1j),
    )
    standards = [
        measurement(tuple(model(gamma, *c) for c in endpoints)) for gamma in (-1, 1, 0)
    ]
    calibration = calculate_sol(*standards)
    midpoint = tuple((a + b) / 2 for a, b in zip(*endpoints, strict=True))
    expected = (0.4 - 0.2j, -0.1 + 0.3j, 0.2 + 0.1j)
    raw = tuple(
        model(g, *c)
        for g, c in zip(expected, (endpoints[0], midpoint, endpoints[1]), strict=True)
    )

    assert apply_sol(calibration, measurement(raw, (1, 2, 3))) == pytest.approx(
        expected
    )
    assert apply_sol_point(calibration, 2, raw[1]) == pytest.approx(expected[1])


@pytest.mark.parametrize(
    "bad",
    [
        measurement((0j,), (1, 3)),
        measurement((0j, 0j), (1, 1)),
        measurement((0j, 0j), (3, 1)),
        measurement((0j, 0j), (0, 3)),
        measurement((0j, complex(float("nan"), 0))),
        measurement((0j, complex(1.7e308, 1.7e308))),
    ],
)
def test_rejects_invalid_measurement(bad: CalibrationMeasurement) -> None:
    valid = measurement((-1 + 0j, -1 + 0j))
    with pytest.raises(ValueError):
        calculate_sol(valid, valid, bad)


def test_rejects_mismatched_and_singular_standards() -> None:
    short = measurement((-1 + 0j, -1 + 0j))
    open_ = measurement((1 + 0j, 1 + 0j))
    load = measurement((0j, 0j))
    with pytest.raises(ValueError, match="same frequency grid"):
        calculate_sol(short, measurement((1 + 0j, 1 + 0j), (1, 4)), load)
    with pytest.raises(ValueError, match="OPEN/SHORT"):
        calculate_sol(short, short, load)
    with pytest.raises(ValueError, match="OPEN/SHORT"):
        calculate_sol(load, measurement((1e-13 + 0j, 1e-13 + 0j)), load)
    with pytest.raises(ValueError, match="coefficients"):
        calculate_sol(short, open_, open_)


def test_rejects_out_of_range_and_singular_correction() -> None:
    coefficients = (0j, 0.5 + 0j, 1 + 0j)
    standards = [measurement((model(g, *coefficients),) * 2) for g in (-1, 1, 0)]
    calibration = calculate_sol(*standards)

    with pytest.raises(ValueError, match="outside"):
        apply_sol(calibration, measurement((0j, 0j), (1, 4)))
    with pytest.raises(ValueError, match="outside"):
        apply_sol_point(calibration, 4, 0j)
    with pytest.raises(ValueError, match="Invalid"):
        apply_sol_point(calibration, 2, complex(float("nan"), 0))
    with pytest.raises(ValueError, match="Unstable S11 correction"):
        apply_sol(calibration, measurement((-2 + 0j, 0j)))
    with pytest.raises(ValueError, match="Unstable S11 correction"):
        apply_sol(calibration, measurement((-2 + 1e-14j, 0j)))
