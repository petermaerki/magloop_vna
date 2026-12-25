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

import math

from resources.calibration_sweep import IncompleteSweepError, SweepSegment

F_START_HZ = 1_300_000
F_STOP_HZ = 60_000_000
N_SEGMENTS = 200
POINTS_PER_SEGMENT = 101
ZOOM_COARSE_SEGMENTS = 3
ZOOM_POINTS = 101
ZOOM_BINT_MULTIPLIERS = (2, 12)


def _inverse_frequency_grid(n_segments: int) -> tuple[SweepSegment, ...]:
    n_total = n_segments * POINTS_PER_SEGMENT
    u0, u1 = 1 / F_START_HZ, 1 / F_STOP_HZ
    du = (u0 - u1) / (n_total - 1)

    def f_hz(index: int) -> float:
        return 1 / (u0 - index * du)

    segments = []
    for index in range(n_segments):
        first = round(f_hz(index * POINTS_PER_SEGMENT))
        last = round(f_hz((index + 1) * POINTS_PER_SEGMENT - 1))
        step = round((last - first) / (POINTS_PER_SEGMENT - 1))
        if index == n_segments - 1:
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


def overview_grid() -> tuple[SweepSegment, ...]:
    return _inverse_frequency_grid(N_SEGMENTS)


def _coarse_run_segments(
    run: list[int],
    step_hz: int,
    supported_points: tuple[int, ...],
) -> list[SweepSegment]:
    if not run:
        return []
    if not supported_points:
        return [SweepSegment(run[0], step_hz, len(run))] if len(run) >= 2 else []

    best: list[tuple[int, ...] | None] = [()] + [None] * len(run)
    for total in range(1, len(best)):
        for points in supported_points:
            if 2 <= points <= total:
                previous = best[total - points]
                if previous is None:
                    continue
                candidate = (*previous, points)
                existing = best[total]
                if existing is None or len(candidate) < len(existing):
                    best[total] = candidate
    used = max(index for index, chunks in enumerate(best) if chunks is not None)
    segments = []
    offset = 0
    chunks = best[used]
    if chunks is not None:
        for points in chunks:
            segments.append(SweepSegment(run[offset], step_hz, points))
            offset += points
    return segments


def outer_zoom_indexes(inner: SweepSegment, outer: SweepSegment) -> tuple[int, ...]:
    inner_stop = inner.start_hz + inner.step_hz * (inner.points - 1)
    return tuple(
        index for index in range(outer.points)
        if (
            outer.start_hz + outer.step_hz * index < inner.start_hz - inner.step_hz
            or outer.start_hz + outer.step_hz * index > inner_stop + inner.step_hz
        )
    )


def zoom_grid(
    f_res_hz: float,
    bint_hz: float,
    supported_points: tuple[int, ...] | None = None,
) -> tuple[tuple[SweepSegment, ...], tuple[SweepSegment, SweepSegment]]:
    if (
        not math.isfinite(f_res_hz)
        or not math.isfinite(bint_hz)
        or f_res_hz <= 0
        or bint_hz <= 0
    ):
        raise ValueError("Zoom scan requires a finite resonance frequency and positive Bint.")

    zoom_points = ZOOM_POINTS
    if supported_points is not None and zoom_points not in supported_points:
        zoom_points = max((points for points in supported_points if 2 <= points < ZOOM_POINTS), default=0)
    if zoom_points < 2:
        raise ValueError("The VNA does not support enough points for a zoom scan.")

    zoom_segments = []
    for multiplier in ZOOM_BINT_MULTIPLIERS:
        start = max(F_START_HZ, round(f_res_hz - multiplier * bint_hz))
        stop = min(F_STOP_HZ, round(f_res_hz + multiplier * bint_hz))
        step = (stop - start) // (zoom_points - 1)
        if step <= 0:
            raise ValueError("The estimated resonance bandwidth is too small for a zoom scan.")
        zoom_segments.append(SweepSegment(start, step, zoom_points))
    inner, outer = zoom_segments
    outer_indexes = outer_zoom_indexes(inner, outer)
    if not outer_indexes:
        raise ValueError("The outer zoom scan has no distinct points within the scan range.")
    coarse_keep_below = min(inner.start_hz, outer.start_hz) - outer.step_hz
    coarse_keep_above = max(
        segment.start_hz + segment.step_hz * (segment.points - 1)
        for segment in zoom_segments
    ) + outer.step_hz
    allowed_coarse_points = (
        tuple(sorted(set(supported_points)))
        if supported_points is not None
        else ()
    )
    segments: list[SweepSegment] = []

    for coarse_segment in _inverse_frequency_grid(ZOOM_COARSE_SEGMENTS):
        run: list[int] = []
        for point in range(coarse_segment.points):
            frequency = coarse_segment.start_hz + coarse_segment.step_hz * point
            if frequency < coarse_keep_below or frequency > coarse_keep_above:
                run.append(frequency)
            else:
                segments.extend(
                    _coarse_run_segments(run, coarse_segment.step_hz, allowed_coarse_points)
                )
                run.clear()
        segments.extend(
            _coarse_run_segments(run, coarse_segment.step_hz, allowed_coarse_points)
        )

    frequencies = [
        segment.start_hz + segment.step_hz * point
        for segment in segments
        for point in range(segment.points)
    ]
    frequencies.extend(inner.start_hz + inner.step_hz * point for point in range(inner.points))
    frequencies.extend(outer.start_hz + outer.step_hz * point for point in outer_indexes)
    frequencies.sort()
    if (
        any(
            segment.start_hz <= 0 or segment.step_hz <= 0 or segment.points < 2
            for segment in (*segments, *zoom_segments)
        )
        or any(b <= a for a, b in zip(frequencies, frequencies[1:], strict=False))
    ):
        raise IncompleteSweepError("The zoom grid cannot be represented without duplicate frequencies")
    return tuple(segments), (inner, outer)
