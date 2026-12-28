"""Optical passage speed and harmonic semi-amplitude estimates.

Geometry describes the blocked optical travel and its radius from the pivot.
The estimates use a near-centre harmonic approximation.
"""
from collections import deque
import math
from statistics import median

MODEL = 'optical_motion_3.79mm_1242mm_v1'
CONFIGURED_MODEL = 'optical_motion_station_geometry_v2'
UNAVAILABLE_MODEL = 'optical_motion_geometry_unavailable'
PATH_MM = 3.79
RADIUS_MM = 1242.0
WINDOW = 300
CYCLE_PERIODS = 15
FIELDS = ('tick_velocity_mm_s', 'tock_velocity_mm_s',
          'tick_amplitude_deg', 'tock_amplitude_deg')


def _quantile(ordered, fraction, reference=0):
    """Linear quantiles, matching the maintained analysis charts."""
    if len(ordered) < 2:
        return None
    index = (len(ordered) - 1) * fraction
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower) - reference


class MotionEstimator:
    def __init__(self, optical_path_mm=None, pivot_to_beam_mm=None):
        self.dimensions = optical_path_mm, pivot_to_beam_mm
        self.reset()

    def reset(self):
        self.samples = deque(maxlen=WINDOW)
        self.sequence = None
        self.extended = None
        self.revision = 0

    def configure(self, dimensions):
        if dimensions != self.dimensions:
            self.dimensions = dimensions
            self.samples.clear()
            self.revision += 1

    def geometry(self):
        if self.dimensions is None:
            return UNAVAILABLE_MODEL, None, None
        if self.dimensions == (None, None):
            return MODEL, PATH_MM, RADIUS_MM
        return CONFIGURED_MODEL, *self.dimensions

    def observe(self, seq, intervals_us):
        step = ((seq - self.sequence) & 0xffffffff) if self.sequence is not None else None
        if step == 0:
            return
        if step is not None and step != 1:
            self.reset()
        self.extended = self.extended + 1 if self.extended is not None else seq
        self.sequence = seq
        model, path_mm, radius_mm = self.geometry()
        if path_mm is None:
            return
        parts = [value / 1e6 for value in intervals_us]
        period = math.fsum(parts)
        # Preserve the old seconds-pendulum bounds for the legacy geometry.
        # Explicit geometry uses the measured period to bound each half cycle.
        legacy = model == MODEL
        half_min, half_max = (.75, 1.25) if legacy else (.375 * period, .625 * period)
        # A rejected passage is a gap, not an invitation to carry old estimates.
        if (not all(math.isfinite(v) and v > 0 for v in parts)
                or legacy and not 1.5 <= period <= 2.5
                or any(not half_min <= sum(parts[i:i+2]) <= half_max
                       or parts[i+1] / sum(parts[i:i+2]) > .20 for i in (0, 2))):
            self.samples.clear()
            self.revision += 1
            return
        speeds = [path_mm / parts[i] for i in (1, 3)]
        amplitudes = [math.degrees(v * period / (2 * math.pi * radius_mm)) if radius_mm is not None else None
                      for v in speeds]
        # Midpoint half = exit half - (end block - start block)/2.
        # A tick needs the preceding tock passage; never impute that boundary.
        # The saved speed also supplies that block for older five-field rows.
        previous_block_us = (path_mm / self.samples[-1][2] * 1e6
                             if self.samples else None)
        tick_half_us = (math.fsum(intervals_us[:2]) -
                        (intervals_us[1] - previous_block_us) / 2
                        if previous_block_us is not None else None)
        tock_half_us = math.fsum(intervals_us[2:]) - (intervals_us[3] - intervals_us[1]) / 2
        self.samples.append([self.extended, *speeds, *amplitudes, tick_half_us, tock_half_us])
        # A pre-upgrade checkpoint can restore the former 315-element deque.
        while len(self.samples) > WINDOW:
            self.samples.popleft()

    def snapshot(self, available, stale=False):
        model, path_mm, radius_mm = self.geometry()
        usable = bool(available and not stale and self.samples)
        rows = list(self.samples)[-WINDOW:]
        latest = dict(zip(FIELDS, rows[-1][1:5])) if usable else dict.fromkeys(FIELDS)
        means = dict.fromkeys(FIELDS)
        if usable:
            for name, values in zip(FIELDS, zip(*(row[1:5] for row in rows))):
                measured = [value for value in values if value is not None]
                if measured:
                    means[name] = math.fsum(measured) / len(measured)
        # Every consecutive 15 periods covers all sequence positions, regardless
        # of the first sequence modulo 15. Include partial ends of the selected
        # rolling window instead of silently using older complete cycles.
        complete_cycles = len(rows) // CYCLE_PERIODS
        timing = [[row[5+side] for row in rows
                   if len(row) >= 7 and row[5+side] is not None] for side in (0, 1)]
        references = [median(values) if usable and values else None for values in timing]
        profile = []
        for phase in range(30):
            side, period_phase = phase % 2, phase // 2
            selected = [row for row in rows if row[0] % CYCLE_PERIODS == period_phase] if usable else []
            speeds = sorted(row[1+side] for row in selected)
            amplitudes = sorted(row[3+side] for row in selected if row[3+side] is not None)
            halves = sorted(row[5+side] for row in selected
                            if len(row) >= 7 and row[5+side] is not None)
            reference = references[side]
            half = median(halves) if halves else None
            profile.append(dict(phase=phase, side='tick' if side == 0 else 'tock',
                                count=len(selected),
                                velocity_mm_s=median(speeds) if speeds else None,
                                velocity_p05_mm_s=_quantile(speeds, .05),
                                velocity_p25_mm_s=_quantile(speeds, .25),
                                velocity_p75_mm_s=_quantile(speeds, .75),
                                velocity_p95_mm_s=_quantile(speeds, .95),
                                amplitude_deg=median(amplitudes) if amplitudes else None,
                                amplitude_p05_deg=_quantile(amplitudes, .05),
                                amplitude_p25_deg=_quantile(amplitudes, .25),
                                amplitude_p75_deg=_quantile(amplitudes, .75),
                                amplitude_p95_deg=_quantile(amplitudes, .95),
                                half_period_count=len(halves),
                                half_period_us=half,
                                half_period_deviation_us=half - reference if halves else None,
                                half_period_p05_us=_quantile(halves, .05, reference),
                                half_period_p25_us=_quantile(halves, .25, reference),
                                half_period_p75_us=_quantile(halves, .75, reference),
                                half_period_p95_us=_quantile(halves, .95, reference)))
        # Compare like-direction passages two phases apart. An optical candidate
        # does not independently locate the impulse or identify contact angles.
        candidate = None
        if usable and complete_cycles >= 3:
            gains = [point['velocity_mm_s'] / profile[(i-2) % 30]['velocity_mm_s'] - 1
                     for i, point in enumerate(profile)]
            peak = max(gains)
            if peak > 0:
                candidate = gains.index(peak)
        return dict(model=model, revision=self.revision, available=usable, stale=stale,
                    effective_path_mm=path_mm, pivot_to_beam_mm=radius_mm,
                    latest=latest, mean=means, count=len(rows), window_periods=WINDOW,
                    learning=len(rows) < WINDOW, cycle=dict(periods=CYCLE_PERIODS, half_phases=30,
                    complete_cycles=complete_cycles, sample_count=len(rows), window_periods=WINDOW,
                    ready=usable and len(rows) >= CYCLE_PERIODS, learning=len(rows) < WINDOW,
                    timing_reference='optical_midpoint',
                    direction_medians_us=dict(zip(('tick', 'tock'), references)),
                    timing_counts={side: len(values) if usable else 0
                                   for side, values in zip(('tick', 'tock'), timing)},
                    candidate_phase=candidate, points=profile))
