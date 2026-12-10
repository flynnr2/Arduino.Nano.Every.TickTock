"""Project recorded exit intervals onto optical passage midpoints.

The sensor is HIGH while blocked. Each source row starts at a falling exit,
contains two rising-entry/falling-exit pairs, and ends at the next exit.
No edge, source identity, phase anchor or open/blocked duration is rewritten.
"""
import numpy as np
import pandas as pd

REFERENCES = ("midpoint", "exit")
PERIODS = ("tick_half", "tock_half", "full")
METHOD = ("Optical midpoint = temporal mean of the recorded entry and exit of each blocked passage. "
          "Half interval = exit interval - (ending blocked duration - starting blocked duration)/2. "
          "Full intervals sum the two midpoint halves. This estimates optical-centre passage, not a fitted BDC time. "
          "Missing or discontinuous boundary passages are excluded, never imputed; frozen phase anchors are retained.")


def select_timing_reference(frame, source, reference="midpoint", nominal_hz=16_000_000.):
    """Return both timing conventions, with canonical fields set to ``reference``.

    ``frame`` may contain frozen odd-anchor pairs tock(n)+tick(n+1). ``source``
    contains the original acquisition rows, keyed by source_row. Old exports
    without reference columns are exit timings. Reprojection is idempotent.
    """
    if reference not in REFERENCES:
        raise ValueError("timing_reference must be midpoint or exit")
    if not np.isfinite(nominal_hz) or nominal_hz <= 0:
        raise ValueError("nominal_hz must be finite and positive")
    if source.source_row.duplicated().any():
        raise ValueError("Timing source_row must uniquely identify an acquisition row")
    if ("timing_reference" in frame and frame.timing_reference.eq("midpoint").any()
            and "exit_full_pps_s" not in frame):
        raise ValueError("Midpoint input is missing its preserved exit timings")
    f = frame.copy()
    source = source.set_index("source_row", drop=False)

    def saved(name):
        return f["exit_" + name] if "exit_" + name in f else f[name]

    def source_values(name):
        return source["exit_" + name] if "exit_" + name in source else source[name]

    # Preserve selected-frame exit intervals before any derived values change.
    for name in (*[p + suffix for suffix in ("_s", "_pps_s") for p in PERIODS],
                 "raw_valid", "calibrated_valid", "elapsed_cycles"):
        f["exit_" + name] = saved(name).to_numpy()

    sequence = "sequence_extended" if "sequence_extended" in source else "seq"
    adjacent = (source.epoch.eq(source.epoch.shift())
                & source[sequence].sub(source[sequence].shift()).eq(1)
                & source.source_row.sub(source.source_row.shift()).eq(1)
                & source.edge0_tcb0.eq(source.edge4_tcb0.shift()))
    # A block before the first row, a reset or a gap has no observed provenance.
    # PPS boundary support also belongs to the same unambiguous counter run.
    boundary_ok = {}
    for validity in ("raw_valid", "calibrated_valid"):
        ok = source_values(validity).fillna(False).astype(bool)
        boundary_ok[validity] = adjacent & ok & ok.shift(fill_value=False)
        if validity == "calibrated_valid" and "calibration_counter_segment" in source:
            boundary_ok[validity] &= source.calibration_counter_segment.eq(source.calibration_counter_segment.shift())

    def lookup(values, owners, boolean=False):
        a = values.reindex(owners.to_numpy()).to_numpy()
        return pd.Series(a, index=f.index).fillna(False).astype(bool) if boolean else pd.Series(a, index=f.index)

    for side in ("tick", "tock"):
        owners = f.get(side + "_source_row", f.source_row)
        for suffix in ("_s", "_pps_s"):
            end = lookup(source[side + "_blocked" + suffix], owners)
            if side == "tick":
                start = lookup(source["tock_blocked" + suffix].shift(), owners)
            else:
                start = lookup(source["tick_blocked" + suffix], owners)
            validity = "raw_valid" if suffix == "_s" else "calibrated_valid"
            support = lookup(boundary_ok[validity] if side == "tick" else source_values(validity), owners, True)
            support &= np.isfinite(start) & np.isfinite(end) & start.gt(0) & end.gt(0)
            f["midpoint_" + side + "_start_blocked" + suffix] = start.where(support)
            f["midpoint_" + side + "_half" + suffix] = (
                f["exit_" + side + "_half" + suffix] - (end - start) / 2).where(support)
    for suffix in ("_s", "_pps_s"):
        f["midpoint_full" + suffix] = f["midpoint_tick_half" + suffix] + f["midpoint_tock_half" + suffix]
        validity = "raw_valid" if suffix == "_s" else "calibrated_valid"
        f["midpoint_" + validity] = (f["exit_" + validity].astype(bool)
            & np.isfinite(f["midpoint_full" + suffix]) & f["midpoint_full" + suffix].gt(0))
    # The first chronological half is identified by the frozen phase parity,
    # not by tick/tock names (an odd anchor starts with tock).
    tick_first = f.get("tick_phase30", 2 * f.phase15).mod(2).eq(0)
    start_block = f.midpoint_tick_start_blocked_s.where(tick_first, f.midpoint_tock_start_blocked_s)
    # Invalid rows retain a finite plotting coordinate; no timing is imputed.
    f["midpoint_elapsed_cycles"] = f.exit_elapsed_cycles - start_block.fillna(0) * nominal_hz / 2
    for name in (*[p + suffix for suffix in ("_s", "_pps_s") for p in PERIODS],
                 "raw_valid", "calibrated_valid", "elapsed_cycles"):
        f[name] = f[reference + "_" + name]
    f["timing_reference"] = reference
    return f
