# ## Optimales Scanraster
#
# Scan von 1.3 MHz bis 60 MHz mit 200 Segmenten zu je 101 Punkten, Punkte äquidistant in 1/f
# (Bint ∝ f²), pro Segment linearer Sweep.
#
# ```python
# F_START_HZ = 1.3e6
# F_STOP_HZ = 60e6
# N_SEGMENTS = 200
# POINTS_PER_SEGMENT = 101
#
# n_total = N_SEGMENTS * POINTS_PER_SEGMENT
# u0, u1 = 1 / F_START_HZ, 1 / F_STOP_HZ
# du = (u0 - u1) / (n_total - 1)
#
#
# def f_hz(i):
#     return 1 / (u0 - i * du)
#
#
# segments = [
#     (f_hz(k * POINTS_PER_SEGMENT), f_hz((k + 1) * POINTS_PER_SEGMENT - 1))  # (start_Hz, stop_Hz)
#     for k in range(N_SEGMENTS)
# ]
# ```
#
# Damit können typische HF-Loop-Antennen gescannt werden, und es gibt typischerweise
# mindestens 6 Messpunkte innerhalb der Bandbreite Bint.

from resources.calibration_sweep import IncompleteSweepError, SweepSegment

F_START_HZ = 1_300_000
F_STOP_HZ = 60_000_000
N_SEGMENTS = 200
POINTS_PER_SEGMENT = 101


def overview_grid() -> tuple[SweepSegment, ...]:
    n_total = N_SEGMENTS * POINTS_PER_SEGMENT
    u0, u1 = 1 / F_START_HZ, 1 / F_STOP_HZ
    du = (u0 - u1) / (n_total - 1)

    def f_hz(index: int) -> float:
        return 1 / (u0 - index * du)

    segments = []
    for index in range(N_SEGMENTS):
        first = round(f_hz(index * POINTS_PER_SEGMENT))
        last = round(f_hz((index + 1) * POINTS_PER_SEGMENT - 1))
        step = round((last - first) / (POINTS_PER_SEGMENT - 1))
        if index == N_SEGMENTS - 1:
            first = F_STOP_HZ - step * (POINTS_PER_SEGMENT - 1)
        segments.append(SweepSegment(first, step, POINTS_PER_SEGMENT))

    frequencies = tuple(
        segment.start_hz + segment.step_hz * point
        for segment in segments
        for point in range(segment.points)
    )
    if (
        frequencies[0] != F_START_HZ
        or frequencies[-1] != F_STOP_HZ
        or any(segment.start_hz <= 0 or segment.step_hz <= 0 for segment in segments)
        or any(b <= a for a, b in zip(frequencies, frequencies[1:], strict=False))
    ):
        raise IncompleteSweepError("The overview grid cannot be represented without duplicate frequencies")
    return tuple(segments)
