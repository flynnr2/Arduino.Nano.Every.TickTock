"""Shared offline TCB0 timescale, independent of parser-local epoch labels.

PPS cadence and counter continuity are separate. Calibration never bridges a
bad PPS interval. Alignment uses whole hardware timestamp ranges; indistinguishable
wrap translations or reset epochs are rejected instead of guessed.
"""
from dataclasses import dataclass, asdict
import numpy as np
import pandas as pd

from .witness import capture_witness_status

U32 = 2**32
# PpsValidator::kHardTicks(), measured in capture ticks, not a percentage.
PPS_HARD_TICKS = 20_000


@dataclass(frozen=True)
class TimescaleConfig:
    nominal_hz: float = 16_000_000.
    window_seconds: float = 61.
    min_points: int = 5

    def __post_init__(self):
        if not np.isfinite(self.nominal_hz) or not 0 < self.nominal_hz < U32/2:
            raise ValueError("nominal_hz must be finite, positive and below 2^31")
        if not np.isfinite(self.window_seconds) or self.window_seconds < 5:
            raise ValueError("window_seconds must be finite and at least 5")
        width = 2*int((self.window_seconds-1)//2)+1
        if isinstance(self.min_points, bool) or not isinstance(self.min_points, int) or not 3 <= self.min_points <= width:
            raise ValueError("min_points must be an integer from 3 to the centered window's sample count")


def _number(frame, column):
    return pd.to_numeric(frame.get(column, pd.Series(np.nan, index=frame.index)), errors="coerce").to_numpy(float)


def _uint(a, modulus=U32):
    return np.isfinite(a) & (a >= 0) & (a < modulus) & (a == np.floor(a))


def _unwrap(seq, raw, hz, period=1.):
    """Use sequence only to resolve long gaps, never to identify another stream."""
    seq, raw = np.asarray(seq, float), np.asarray(raw, float)
    n = len(raw)
    if not n:
        return np.array([]), np.array([], int), np.array([]), np.array([])
    valid = _uint(seq) & _uint(raw)
    step = np.r_[np.nan, np.diff(seq)] % U32
    delta = np.r_[np.nan, np.diff(raw)] % U32
    pair = valid & np.r_[False, valid[:-1]]
    expected = step*hz*period
    gaps = pair & (step > 1) & (step < U32/2)
    delta[gaps] += np.maximum(0, np.rint((expected[gaps]-delta[gaps])/U32))*U32
    boundary = ~pair | (step == 0) | (step >= U32/2)
    boundary |= gaps & (delta >= U32/2) & (abs(delta-expected) > hz*period*.1)
    boundary |= pair & (step == 1) & ((delta == 0) | (delta >= U32/2))
    boundary[0] = True
    delta[boundary] = np.nan
    segment = np.cumsum(boundary)-1
    cumulative = np.cumsum(np.nan_to_num(delta))
    starts = np.flatnonzero(boundary)
    ticks = cumulative-cumulative[starts][segment]+raw[starts][segment]
    ticks[~valid] = np.nan
    return ticks, segment, delta, step


def _phase_fit(ticks, config):
    """Quadratic phase fit on regularly spaced, validated one-second pulses."""
    n = len(ticks)
    frequency = np.full(n, np.nan)
    residual = np.full(n, np.nan)
    half = int((config.window_seconds-1)//2)
    # Subtract nominal phase before fitting to avoid large absolute counters.
    phase = ticks-ticks[0]-np.arange(n)*config.nominal_hz
    width = 2*half+1
    if n >= width:
        x = np.arange(-half, half+1, dtype=float)
        design = np.column_stack([np.ones(width), x, x*x])
        weights = np.linalg.pinv(design)
        frequency[half:n-half] = config.nominal_hz + np.correlate(phase, weights[1], mode="valid")
        residual[half:n-half] = phase[half:n-half]-np.correlate(phase, weights[0], mode="valid")
    for i in list(range(min(half, n))) + list(range(max(half, n-half), n)):
        lo, hi = max(0, i-half), min(n, i+half+1)
        if hi-lo < config.min_points:
            continue
        x = np.arange(lo, hi)-i
        coef = np.linalg.lstsq(np.column_stack([np.ones(len(x)), x, x*x]), phase[lo:hi], rcond=None)[0]
        frequency[i] = config.nominal_hz+coef[1]
        residual[i] = phase[i]-coef[0]
    return frequency, residual


def _calibration_gate(delta, contiguous, nominal_hz):
    """Replay the learned PPS interval gate on contiguous locked raw captures.

    CPS carries state *before* the pulse, never the decision on this interval.
    At late attach the firmware reference is unknown. Estimate it from the
    first few adjacent seconds in this run, falling back to the nominal clock
    when there is too little evidence. Never use a different lock epoch.
    """
    accepted = np.zeros(len(delta), dtype=bool)
    starts = np.flatnonzero(contiguous & ~np.r_[False, contiguous[:-1]])
    ends = np.flatnonzero(contiguous & ~np.r_[contiguous[1:], False]) + 1
    for start, end in zip(starts, ends):
        initial = delta[start:min(start + 5, end)]
        initial = initial[np.abs(initial - nominal_hz) <= nominal_hz * .05]
        ref = int(np.median(initial)) if len(initial) >= 3 else round(nominal_hz)
        # An early extra does not move the Nano's candidate edge. Even if
        # the following edge is genuine, a fit must never span the extra.
        pending = 0
        for i in range(start, end):
            interval = pending + int(delta[i])
            error = interval - ref
            if error < -PPS_HARD_TICKS:
                pending = interval
                continue
            if error <= PPS_HARD_TICKS:
                accepted[i] = pending == 0
                ref += error >> 6
            pending = 0
    return accepted


def build_timescale(raw_pcps, config=None, *, fit_frequency=True):
    config = config or TimescaleConfig()
    d = raw_pcps.reset_index(drop=True)
    if d.empty:
        raise ValueError("PCPS contains no data records")
    seq, edge = _number(d, "seq"), _number(d, "edge_tcb0")
    ticks, segment, delta, step = _unwrap(seq, edge, config.nominal_hz)
    valid = _uint(seq) & _uint(edge)
    witness = capture_witness_status(d)
    valid &= _uint(_number(d, "drop_pps")) & witness.isin(["unavailable", "consistent"]).to_numpy()
    locked = _number(d, "gps_status") == 2
    drop = _number(d, "drop_pps")
    normal = np.isfinite(delta) & (abs(delta-config.nominal_hz) <= config.nominal_hz*.05) & (step == 1)
    usable = valid & locked
    contiguous = (usable & np.r_[False, usable[:-1]] & np.isfinite(delta) &
                  (step == 1) & (np.r_[np.nan, np.diff(drop)] == 0))
    eligible = normal & _calibration_gate(delta, contiguous, config.nominal_hz)
    f = pd.DataFrame(dict(ticks=ticks, counter_segment=segment, interval_cycles=delta,
                          seq_step=step, cadence_valid=normal, row_valid=valid, locked=locked,
                          calibration_interval_valid=eligible,
                          capture_witness_status=witness))
    # UTC association is independent of the clock-frequency fit and lock state.
    # Only explicitly labelled, adjacent physical PPS captures are anchors.
    labels = d.get("pps_utc", pd.Series("", index=d.index)).astype("string").fillna("")
    source = d.get("pps_utc_source", pd.Series("", index=d.index)).astype("string").fillna("")
    # Match the recorder's 2000--2099 wire range before converting to ns.
    # Some pandas versions normalise seconds 60/61 and parse remote years at
    # lower resolution instead of rejecting them; neither is an anchor here.
    canonical = labels.str.fullmatch(
        r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]Z")
    utc = pd.to_datetime(labels.where(canonical), format="%Y-%m-%dT%H:%M:%SZ", utc=True, errors="coerce").astype("datetime64[ns, UTC]")
    labelled = utc.notna().to_numpy() & source.eq("nmea_rmc").to_numpy() & valid
    f["pps_utc"] = utc.where(labelled)
    f["pps_utc_source"] = source.where(labelled, "")
    f["utc_label_valid"] = labelled
    f["utc_interval_valid"] = (normal & labelled & np.r_[False, labelled[:-1]] &
        (utc.diff().dt.total_seconds().to_numpy() == 1) &
        source.eq(source.shift()).to_numpy() &
        (np.r_[np.nan, np.diff(drop)] == 0) &
        (segment == np.r_[-1, segment[:-1]]))
    f["frequency_hz"] = np.nan
    f["phase_residual_cycles"] = np.nan
    runs = []
    if not fit_frequency:
        return PpsTimescale(f, runs, config)
    starts = np.flatnonzero(eligible & ~np.r_[False, eligible[:-1]])
    ends = np.flatnonzero(eligible & ~np.r_[eligible[1:], False])+1
    for start, end in zip(starts, ends):
        ids = np.arange(start-1, end)
        freq, residual = _phase_fit(ticks[ids], config)
        f.loc[ids, "frequency_hz"] = freq
        f.loc[ids, "phase_residual_cycles"] = residual
        good = np.isfinite(freq) & (freq > 0)
        if good.sum() >= 2:
            ids, freq = ids[good], freq[good]
            x = ticks[ids]
            # Piecewise-linear inverse-frequency integration: no PPS interval
            # is forced to one second; individual pulse jitter remains visible.
            rate = 1/freq
            time = np.r_[0., np.cumsum(np.diff(x)*(rate[:-1]+rate[1:])/2)]
            runs.append((int(segment[start]), x, rate, time))
    return PpsTimescale(f, runs, config)


class PpsTimescale:
    def __init__(self, observations, runs, config):
        self.observations, self.runs, self.config = observations, runs, config
        self.metadata = {**asdict(config), "estimator": "canonical_metrology",
                         "method": "centered local quadratic PPS phase regression",
                         "calibration_gate": "reconstructed PPS candidate and integer 1/64 reference update",
                         "calibration_gate_ticks": PPS_HARD_TICKS,
                         "boundary_policy": "truncate windows; require min_points; no gap bridging",
                         "alignment": "unique counter epoch and maximum complete-period hardware-range overlap; multi-epoch overlaps and tied wrap translations rejected",
                         "calibration_runs": len(runs),
                         "utc_method": "linear interpolation between consecutive UTC-labelled PPS captures; no extrapolation or gap bridging",
                         "utc_labelled_captures": int(observations.utc_label_valid.sum()),
                         "utc_valid_intervals": int(observations.utc_interval_valid.sum())}

    @staticmethod
    def _interval_fractions(ticks, anchors, interval_field):
        knots = anchors.ticks.to_numpy(float)
        ix = np.clip(np.searchsorted(knots, ticks, side="right") - 1, 0, len(knots)-2)
        interval_ok = anchors[interval_field].to_numpy(bool)
        # An exact anchor may use its preceding good interval when the next
        # interval is unsupported (e.g. the first missing receiver sentence).
        preceding = np.maximum(ix-1, 0)
        use_previous = ((ticks == knots[ix]) & ~interval_ok[ix+1] & (ix > 0) & interval_ok[ix])
        ix = np.where(use_previous, preceding, ix)
        good = interval_ok[ix+1] & (ticks >= knots[ix]) & (ticks <= knots[ix+1])
        fraction = (ticks[good]-knots[ix[good]])/(knots[ix[good]+1]-knots[ix[good]])
        return ix[good], good, fraction

    def _edge_utc(self, ticks, segment):
        """Map already aligned ticks; missing/invalid labels stay unavailable."""
        anchors = self.observations.loc[self.observations.counter_segment.eq(segment)]
        result = np.full(ticks.shape, np.iinfo(np.int64).min, dtype=np.int64)
        if len(anchors) < 2:
            return result
        left, good, fraction = self._interval_fractions(ticks, anchors, "utc_interval_valid")
        utc_ns = anchors.pps_utc.array.asi8
        # Add the small offset in integer nanoseconds; avoid adding a fractional
        # second to a day-sized Unix timestamp in floating point.
        result[good] = utc_ns[left] + np.rint(fraction*1_000_000_000).astype(np.int64)
        return result

    def _edge_pps_elapsed(self, ticks, segment):
        """Interpolate in physical PPS seconds without requiring a UTC label."""
        anchors = self.observations.loc[self.observations.counter_segment.eq(segment)]
        result = np.full(ticks.shape, np.nan)
        if len(anchors) >= 2:
            left, good, fraction = self._interval_fractions(ticks, anchors, "calibration_interval_valid")
            steps = anchors.seq_step.to_numpy(float)
            elapsed = np.cumsum(np.r_[0., steps[1:]])
            result[good] = elapsed[left] + fraction
        return result

    def calibrate_ticks(self, raw_edges, seq=None, period_hint_s=2., *, include_pps_elapsed=False):
        """Return relative calibrated seconds and independently anchored edge UTC.

        Missing UTC labels never change frequency or period calibration.
        """
        edges = np.asarray(raw_edges, float)
        if edges.ndim != 2 or edges.shape[1] < 2:
            raise ValueError("raw_edges must have shape (records, at least two edges)")
        n, k = edges.shape
        seq = np.arange(n, dtype=float) if seq is None else np.asarray(seq, float)
        completion, local, _, _ = _unwrap(seq, edges[:, -1], self.config.nominal_hz, period_hint_s)
        offsets = (edges[:, -1, None]-edges) % U32
        unwrapped = completion[:, None]-offsets
        valid = _uint(edges).all(axis=1) & (np.diff(unwrapped, axis=1) > 0).all(axis=1) & (offsets[:, 0] < U32/2)
        out = pd.DataFrame({f"edge{j}_s": np.full(n, np.nan) for j in range(k)})
        if include_pps_elapsed:
            for j in range(k):
                out[f"edge{j}_pps_elapsed_s"] = np.nan
        out["calibration_valid"] = False
        out["frequency_hz"] = np.nan
        out["counter_segment"] = -1
        out["alignment_reason"] = "no_overlap"
        for j in range(k):
            out[f"edge{j}_utc"] = pd.Series(pd.NaT, index=out.index, dtype="datetime64[ns, UTC]")
        out["utc_valid"] = False
        out["utc_basis"] = ""
        out["utc_reason"] = "no_overlap"
        # Alignment uses counter segments, including invalid calibration gaps.
        domains = [(int(seg), g.ticks.min(), g.ticks.max()) for seg, g in self.observations.groupby("counter_segment") if g.ticks.notna().any()]
        for loc in np.unique(local):
            ids = np.flatnonzero((local == loc) & valid)
            if not len(ids):
                continue
            # Completion unwrapping ensures increasing finishes, but malformed
            # long records may put their first edge behind an earlier record.
            # Such chronology cannot support binary-search range alignment.
            starts_in_order = unwrapped[ids, 0]
            monotonic = np.r_[True, starts_in_order[1:] >= np.maximum.accumulate(starts_in_order[:-1])]
            valid[ids[~monotonic]] = False
            ids = ids[monotonic]
            lo, hi = unwrapped[ids, 0].min(), unwrapped[ids, -1].max()
            candidates = []
            starts, finishes = unwrapped[ids, 0], unwrapped[ids, -1]
            for seg, a, b in domains:
                first, last = int(np.ceil((a-hi)/U32)), int(np.floor((b-lo)/U32))
                for shift in range(first, last+1):
                    # Endpoints are monotonic within a continuity segment.
                    left = np.searchsorted(starts, a-shift*U32, side="left")
                    right = np.searchsorted(finishes, b-shift*U32, side="right")
                    count = max(0, right-left)
                    if count:
                        candidates.append((count, seg, shift))
            if not candidates:
                continue
            best = max(c[0] for c in candidates)
            winners = [c for c in candidates if c[0] == best]
            # Different reset epochs can reuse the same hardware counter range.
            # A few more covered periods in one epoch is not evidence of shared
            # identity: it can select an old locked clock for a new unlocked boot.
            # Resolve epochs by separate session inputs, never by overlap length.
            if len({candidate[1] for candidate in candidates}) != 1 or len(winners) != 1:
                out.loc[ids, "alignment_reason"] = "ambiguous_hardware_overlap"
                out.loc[ids, "utc_reason"] = "ambiguous_hardware_overlap"
                continue
            _, seg, shift = winners[0]
            x = unwrapped[ids]+shift*U32
            out.loc[ids, "counter_segment"] = seg
            out.loc[ids, "alignment_reason"] = "outside_calibration_support"
            utc_ns = self._edge_utc(x, seg)
            if include_pps_elapsed:
                elapsed = self._edge_pps_elapsed(x, seg)
                for j in range(k):
                    out.loc[ids, f"edge{j}_pps_elapsed_s"] = elapsed[:, j]
            utc_valid = utc_ns != np.iinfo(np.int64).min
            for j in range(k):
                out.loc[ids, f"edge{j}_utc"] = pd.to_datetime(utc_ns[:, j], utc=True)
            out.loc[ids, "utc_valid"] = utc_valid.all(axis=1)
            out.loc[ids, "utc_basis"] = np.where(utc_valid.any(axis=1), "pps_utc:nmea_rmc", "")
            has_labels = self.observations.loc[self.observations.counter_segment.eq(seg), "utc_label_valid"].any()
            out.loc[ids, "utc_reason"] = np.where(utc_valid.all(axis=1), "anchored", "no_valid_utc_bracket" if has_labels else "no_utc_labels")
            for run_seg, knots, rate, time in self.runs:
                if run_seg != seg:
                    continue
                covered = (x[:, 0] >= knots[0]) & (x[:, -1] <= knots[-1])
                take, query = ids[covered], x[covered]
                if not len(take):
                    continue
                ix = np.clip(np.searchsorted(knots, query, side="right")-1, 0, len(knots)-2)
                dx = query-knots[ix]
                slope = (rate[ix+1]-rate[ix])/(knots[ix+1]-knots[ix])
                partial = rate[ix]*dx+.5*slope*dx*dx
                # Integrate relative to each period record's first knot, avoiding
                # subtraction of day-sized elapsed seconds for short periods.
                base = ix[:, :1]
                integral = np.zeros_like(query)
                for offset in range(int(np.max(ix-base))):
                    j = np.minimum(base+offset, len(knots)-2)
                    interval = (knots[j+1]-knots[j])*(rate[j]+rate[j+1])/2
                    integral += np.where(ix > base+offset, interval, 0.)
                times = integral+partial-partial[:, :1]
                out.loc[take, [f"edge{j}_s" for j in range(k)]] = times
                out.loc[take, "calibration_valid"] = True
                out.loc[take, "frequency_hz"] = (query[:, -1]-query[:, 0])/(times[:, -1]-times[:, 0])
                out.loc[take, "alignment_reason"] = "calibrated"
        out.loc[~valid, "alignment_reason"] = "invalid_swing_timestamp"
        out.loc[~valid, "utc_reason"] = "invalid_swing_timestamp"
        out["period_s"] = out[f"edge{k-1}_s"]-out.edge0_s
        return out

    def calibrate_swings(self, raw_pcsw):
        out = self.calibrate_ticks(raw_pcsw[[f"edge{i}_tcb0" for i in range(5)]].to_numpy(), seq=raw_pcsw.seq)
        return out.rename(columns={**{f"edge{i}_s": f"calibrated_edge{i}_s" for i in range(5)}, "period_s": "calibrated_period_s"})
