"""Adjacent optical pairs on existing valid complete cycles.

No new calibration, impulse detection, gap filling, physical mode identification
or sensor-position inference is performed here. Tick-minus-tock is the sign of
every directional difference, including durations and reversed-order pairs.
"""
import json
import math

import numpy as np
import pandas as pd

KEY = ["epoch", "pair_run"]
BASE_METRICS = ("pair_speed_mm_s", "speed_difference_mm_s", "pair_speed_pct", "speed_difference_pct")
RESIDUAL_METRICS = ("pair_speed_residual_pct", "speed_difference_residual_pct")
PROFILE_COLUMNS = [*KEY, "phase", "metric", "count", "mean", "median", "std", "min", "max", "p05", "p95"]


def profiles(pairs, metrics, extra=()):
    keys = [*KEY, *extra, "phase"]
    pieces = []
    for metric in metrics:
        group = pairs.groupby(keys)[metric]
        result = group.agg(["count", "mean", "median", "std", "min", "max"])
        result["p05"], result["p95"] = group.quantile(.05), group.quantile(.95)
        result["metric"] = metric
        pieces.append(result.reset_index())
    return pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame(columns=PROFILE_COLUMNS)


def _tail_reference(pairs, bounds):
    """A separate transparent line in each complete cycle; no phase centring."""
    for column in RESIDUAL_METRICS:
        pairs[column] = np.nan
    if pairs.empty:
        return
    # Input contains exactly phases 0..14 in order within every complete cycle.
    design = np.column_stack([np.ones(15), np.arange(15)])
    tail = np.arange(bounds[0], bounds[1] + 1)
    for source, dest in zip(BASE_METRICS[2:], RESIDUAL_METRICS):
        matrix = pairs[source].to_numpy().reshape(-1, 15)
        coefficients = matrix[:, tail] @ np.linalg.pinv(design[tail]).T
        pairs[dest] = (matrix - coefficients @ design.T).ravel()


def _split_intervals(pairs, cfg):
    rows = []
    pairs["split_bin"] = pd.Series(index=pairs.index, dtype="int64")
    for (epoch, run), group in pairs.groupby(KEY, sort=True):
        start = float(group.cycle_time_s.min())
        requested = cfg.motion_split_hours * 3600
        span = float(group.cycle_time_s.max()) - start
        # Bound optional density work and report size without dropping observations.
        multiplier = max(1, int(math.floor(span / requested / 96)) + 1)
        width = requested * multiplier
        bins = np.floor((group.cycle_time_s - start) / width).astype(np.int64)
        pairs.loc[group.index, "split_bin"] = bins
        for number, data in group.groupby(bins):
            rows.append(dict(epoch=int(epoch), pair_run=int(run), split_bin=int(number),
                start_s=start+number*width, end_s=start+(number+1)*width,
                first_cycle_s=float(data.cycle_time_s.min()), last_cycle_s=float(data.cycle_time_s.max()),
                cycles=len(data)//15, requested_seconds=requested, bin_seconds=width))
    pairs["split_bin"] = pairs.split_bin.astype(np.int64)
    return pd.DataFrame(rows, columns=[*KEY, "split_bin", "start_s", "end_s", "first_cycle_s",
        "last_cycle_s", "cycles", "requested_seconds", "bin_seconds"])


def distributions(pairs, metrics):
    """Tukey boxes and common-absolute-bandwidth densities, separated by run.

    Grids and bandwidths belong to a single run, phase and metric. The same h is
    used for its whole-run and all interval densities; smaller subgroup SDs do
    not silently narrow the kernel. Constant/sparse samples have no KDE.
    """
    from scipy.stats import gaussian_kde
    rows = []
    for (epoch, run, phase), group in pairs.groupby([*KEY, "phase"], sort=True):
        for metric in metrics:
            pool = group[metric].dropna().to_numpy(float)
            if not len(pool):
                continue
            sd = float(np.std(pool, ddof=1)) if len(pool) > 1 and np.ptp(pool) > 0 else 0.
            h = .22 * sd
            grid = np.linspace(float(pool.min())-3*h, float(pool.max())+3*h, 128) if h > 0 else np.array([])
            for bin_id, subset in [(-1, group), *list(group.groupby("split_bin", sort=True))]:
                values = subset[metric].dropna().to_numpy(float)
                if not len(values):
                    continue
                q1, median, q3 = np.quantile(values, [.25, .5, .75])
                iqr = q3 - q1
                inside = values[(values >= q1-1.5*iqr) & (values <= q3+1.5*iqr)]
                low, high = float(inside.min()), float(inside.max())
                density, status = [], "insufficient or constant observations for density"
                sub_sd = float(np.std(values, ddof=1)) if len(values) > 1 else 0.
                if len(values) >= 5 and h > 0 and sub_sd > 0 and np.ptp(values) > 0:
                    density = gaussian_kde(values, bw_method=h/sub_sd)(grid).tolist()
                    status = "available"
                rows.append(dict(epoch=int(epoch), pair_run=int(run), phase=int(phase), metric=metric,
                    split_bin=int(bin_id), count=len(values), mean=float(values.mean()), median=float(median),
                    q1=float(q1), q3=float(q3), whisker_low=low, whisker_high=high,
                    outliers=int(np.sum((values < low) | (values > high))),
                    minimum=float(values.min()), maximum=float(values.max()), bandwidth=h,
                    density_status=status, density_grid=json.dumps(grid.tolist()), density=json.dumps(density)))
    return pd.DataFrame(rows, columns=[*KEY, "phase", "metric", "split_bin", "count", "mean", "median",
        "q1", "q3", "whisker_low", "whisker_high", "outliers", "minimum", "maximum", "bandwidth",
        "density_status", "density_grid", "density"])


def _shifted(pairs):
    """Second passage p + first passage p+1, staying inside one complete cycle."""
    next_row = pairs.shift(-1)
    adjacent = (pairs.epoch.eq(next_row.epoch) & pairs.pair_run.eq(next_row.pair_run)
                & pairs.cycle.eq(next_row.cycle) & next_row.phase.sub(pairs.phase).eq(1)
                & next_row.source_row.sub(pairs.source_row).eq(1))
    shifted = pairs.loc[adjacent].copy()
    tick_first = shifted.first_side.eq("tick")
    nxt = next_row.loc[adjacent]
    tick = np.where(tick_first, nxt.tick_velocity_mm_s, shifted.tick_velocity_mm_s)
    tock = np.where(tick_first, shifted.tock_velocity_mm_s, nxt.tock_velocity_mm_s)
    shifted["following_source_row"] = nxt.source_row.to_numpy()
    shifted["following_sequence"] = nxt.sequence_extended.to_numpy()
    for side in ("tick", "tock"):
        use_next = tick_first if side == "tick" else ~tick_first
        for suffix in ("source_row", "source_sequence"):
            column = side+"_"+suffix
            if column in shifted:
                shifted[column] = np.where(use_next, nxt[column], shifted[column])
    shifted["half_phase_midpoint"] += 1
    shifted["pair_speed_mm_s"], shifted["speed_difference_mm_s"] = (tick+tock)/2, tick-tock
    shifted["pair_speed_pct"] = 100*(shifted.pair_speed_mm_s/shifted.cycle_speed_mm_s-1)
    shifted["speed_difference_pct"] = 100*shifted.speed_difference_mm_s/shifted.cycle_speed_mm_s
    columns = [*KEY, "cycle", "phase", "half_phase_midpoint", "source_row", "sequence_extended",
               "following_source_row", "following_sequence"]
    columns += [c for c in shifted if c.endswith(("_source_row", "_source_sequence")) and c not in columns]
    return shifted[[*columns, *BASE_METRICS]].copy()


def _decay_check(pairs, bounds):
    """Interpolate the bracketing first-direction widths to the second passage.

    The user chooses the approximately smooth phase range. Nothing here claims
    those phases are free or quiet. Pair 14 is unavailable: its next passage
    would be in a different cycle and possibly the next impulse.
    """
    next_row = pairs.shift(-1)
    valid = (pairs.phase.between(*bounds) & pairs.epoch.eq(next_row.epoch)
        & pairs.pair_run.eq(next_row.pair_run) & pairs.cycle.eq(next_row.cycle)
        & next_row.phase.sub(pairs.phase).eq(1) & next_row.source_row.sub(pairs.source_row).eq(1))
    p, n = pairs.loc[valid], next_row.loc[valid]
    first_tick = p.first_side.eq("tick")
    first_time = np.where(first_tick, p.tick_time_s, p.tock_time_s)
    second_time = np.where(first_tick, p.tock_time_s, p.tick_time_s)
    next_time = np.where(first_tick, n.tick_time_s, n.tock_time_s)
    first_block = np.where(first_tick, p.tick_blocked_ms, p.tock_blocked_ms)/1000
    second_block = np.where(first_tick, p.tock_blocked_ms, p.tick_blocked_ms)/1000
    next_block = np.where(first_tick, n.tick_blocked_ms, n.tock_blocked_ms)/1000
    weight = (second_time-first_time)/(next_time-first_time)
    bracketed = np.isfinite(weight) & (weight >= 0) & (weight <= 1) & (next_time > first_time)
    interpolated = first_block+weight*(next_block-first_block)
    result = p[[*KEY, "cycle", "phase", "cycle_time_s", "time_bin", "first_side", "source_row",
                "sequence_extended", "blocked_difference_s", "blocked_mean_s"]].copy()
    for col in [c for c in p if c.endswith(("_source_row", "_source_sequence")) and c not in result]:
        result[col] = p[col]
    result["following_source_row"] = n.source_row.to_numpy()
    result["following_sequence"] = n.sequence_extended.to_numpy()
    result["interpolation_weight"] = weight
    result["corrected_difference_s"] = np.where(first_tick, interpolated-second_block, second_block-interpolated)
    result["corrected_mean_s"] = (interpolated+second_block)/2
    result = result.loc[bracketed].copy()
    result["corrected_fraction"] = result.corrected_difference_s/result.corrected_mean_s
    return result


def pair_analysis(observations, cycles, cfg, bin_seconds):
    complete = cycles.loc[cycles.available, ["epoch", "cycle", "time_s", "series_run"]].rename(
        columns={"time_s": "cycle_time_s", "series_run": "pair_run"})
    p = observations.merge(complete, on=["epoch", "cycle"], how="inner", validate="many_to_one")
    p = p.sort_values(["epoch", "cycle", "phase15"]).reset_index(drop=True)
    p["phase"] = p.phase15.astype(np.int64)
    p["half_phase_midpoint"] = 2*p.phase+.5
    p["first_side"] = np.where(p.tick_phase30.mod(2).eq(0), "tick", "tock")
    p["time_s"] = (p.tick_time_s+p.tock_time_s)/2
    p["pair_speed_mm_s"] = (p.tick_velocity_mm_s+p.tock_velocity_mm_s)/2
    p["speed_difference_mm_s"] = p.tick_velocity_mm_s-p.tock_velocity_mm_s
    p["cycle_speed_mm_s"] = p.groupby(["epoch", "cycle"]).pair_speed_mm_s.transform("mean")
    p["pair_speed_pct"] = 100*(p.pair_speed_mm_s/p.cycle_speed_mm_s-1)
    p["speed_difference_pct"] = 100*p.speed_difference_mm_s/p.cycle_speed_mm_s
    p["blocked_mean_s"] = (p.tick_blocked_ms+p.tock_blocked_ms)/2000
    p["blocked_difference_s"] = (p.tick_blocked_ms-p.tock_blocked_ms)/1000
    p["blocked_difference_fraction"] = p.blocked_difference_s/p.blocked_mean_s
    p["time_bin"] = np.floor(p.cycle_time_s/bin_seconds).astype(np.int64)
    metrics = list(BASE_METRICS)
    if cfg.motion_tail_pairs is not None:
        _tail_reference(p, cfg.motion_tail_pairs)
        metrics.extend(RESIDUAL_METRICS)
    splits = _split_intervals(p, cfg)
    phase = profiles(p, metrics)
    evolution = profiles(p, metrics, extra=("time_bin",))
    evolution["bin_seconds"] = bin_seconds
    evolution["bin_start_s"] = evolution.time_bin*bin_seconds
    evolution["bin_end_s"] = (evolution.time_bin+1)*bin_seconds
    cycle = p.groupby([*KEY, "cycle"]).agg(time_s=("cycle_time_s", "first"),
        pairs=("phase", "size"), blocked_mean_s=("blocked_mean_s", "mean"),
        blocked_difference_s=("blocked_difference_s", "mean"),
        pair_speed_mm_s=("pair_speed_mm_s", "mean"), speed_difference_mm_s=("speed_difference_mm_s", "mean")).reset_index()
    cycle["blocked_difference_fraction"] = cycle.blocked_difference_s/cycle.blocked_mean_s
    cycle["time_bin"] = np.floor(cycle.time_s/bin_seconds).astype(np.int64)
    timeline = cycle.groupby([*KEY, "time_bin"]).agg(time_s=("time_s", "mean"), cycles=("cycle", "size"),
        first_cycle_s=("time_s", "min"), last_cycle_s=("time_s", "max"),
        blocked_mean_s=("blocked_mean_s", "mean"), blocked_difference_s=("blocked_difference_s", "mean"),
        blocked_difference_fraction=("blocked_difference_fraction", "mean")).reset_index()
    timeline["bin_seconds"] = bin_seconds
    runs = p.groupby(KEY).agg(cycles=("cycle", "nunique"), pairs=("phase", "size"),
        start_s=("start_s", "min"), end_s=("time_s", "max"),
        first_source_row=("source_row", "min"), last_source_row=("source_row", "max"),
        impulse_aligned=("impulse_aligned", "all")).reset_index()
    export_columns = [*KEY, "cycle", "phase", "half_phase_midpoint", "first_side", "source_row",
        "sequence_extended", "tick_phase30", "tock_phase30", "time_s", "cycle_time_s", "time_bin", "split_bin",
        "cycle_speed_mm_s", *metrics, "blocked_mean_s", "blocked_difference_s", "blocked_difference_fraction"]
    export_columns += [c for c in p if c.endswith(("_source_row", "_source_sequence")) and c not in export_columns]
    tables = dict(swing_motion_pairs=p[export_columns], swing_motion_pair_runs=runs,
        swing_motion_pair_phase=phase, swing_motion_pair_evolution=evolution,
        swing_motion_pair_cycles=cycle, swing_motion_pair_timeline=timeline, swing_motion_pair_splits=splits)
    if cfg.motion_distributions:
        tables["swing_motion_pair_distributions"] = distributions(p, metrics)
    if cfg.motion_pairing_checks:
        shifted = _shifted(p)
        tables["swing_motion_pair_shifted"] = shifted
        tables["swing_motion_pair_shifted_phase"] = profiles(shifted, BASE_METRICS)
    if cfg.motion_decay_pairs is not None:
        decay = _decay_check(p, cfg.motion_decay_pairs)
        tables["swing_motion_pair_decay"] = decay
        dc = decay.groupby([*KEY, "cycle"]).agg(time_s=("cycle_time_s", "first"),
            pairs=("phase", "size"), blocked_difference_s=("blocked_difference_s", "mean"),
            blocked_mean_s=("blocked_mean_s", "mean"), corrected_difference_s=("corrected_difference_s", "mean"),
            corrected_mean_s=("corrected_mean_s", "mean")).reset_index()
        dc["complete"] = dc.pairs.eq(cfg.motion_decay_pairs[1]-cfg.motion_decay_pairs[0]+1)
        dc["blocked_difference_fraction"] = (dc.blocked_difference_s/dc.blocked_mean_s).where(dc.complete)
        dc["corrected_fraction"] = (dc.corrected_difference_s/dc.corrected_mean_s).where(dc.complete)
        tables["swing_motion_pair_decay_cycles"] = dc
    metadata = dict(complete_cycles=len(cycle), complete_pairs=len(p), continuous_sections=len(runs),
        sign="All differences are source tick minus source tock, regardless of chronological order; physical direction unassigned.",
        population="Existing eligible complete 15-period cycles only. Summaries, splits, densities and comparisons are separated by epoch and uninterrupted complete-cycle section (pair_run). No cross-boundary pairing.",
        normalization="Shared arithmetic mean of all 30 speeds in each cycle. Pair average: 100*(A/base-1); difference: 100*D/base. No separate side normalization or per-phase centring.",
        blocked_difference="Per-cycle means of calibrated durations: tick minus tock; fractional difference is ratio of cycle mean difference to cycle mean blocked duration. Time-bin fractions average the cycle fractions.",
        tail_reference=list(cfg.motion_tail_pairs) if cfg.motion_tail_pairs is not None else None,
        tail_method="If requested: per-cycle straight line over the stated inclusive pair range, extrapolated over the cycle. Descriptive reference only; unadjusted values retained.",
        distribution_splits="Fixed elapsed-time windows within each continuous section, assigned by whole-cycle midpoint, not calendar UTC days. Width and exposure exported; requested split width is widened to at most 96 intervals per section.",
        distribution_smoothing="If requested: Gaussian bandwidth 0.22 times whole-section sample SD per metric and phase, fixed in absolute units across its splits; minimum five nonconstant values for density. No automatic mode counting.",
        decay_pairs=list(cfg.motion_decay_pairs) if cfg.motion_decay_pairs is not None else None,
        decay_method="If requested: linearly interpolate the first-direction blocked duration to the second passage time between bracketing first-direction passages, inside the same cycle. User-selected smooth-phase assumption; no universal quiet phases.",
        interpretation="Adjacent passages are separated in time: components mix direction with within-period evolution. No settling, ringing frequency, physical mode or sensor displacement is identified.")
    return tables, metadata
