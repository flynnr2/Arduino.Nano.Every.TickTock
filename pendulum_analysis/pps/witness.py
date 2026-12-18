"""Classify the optional canonical PPS capture reconstruction witness."""

import numpy as np
import pandas as pd


WITNESS_FIELDS = ("cap16", "latency16", "now32")


def capture_witness_status(frame):
    """Treat an entirely omitted witness as unavailable, and reject malformed values."""
    raw = frame.reindex(columns=WITNESS_FIELDS)
    missing = (raw.isna() | raw.eq("")).all(axis=1)
    cap, latency, now = (pd.to_numeric(raw[name], errors="coerce").astype(float)
                         for name in WITNESS_FIELDS)
    edge = pd.to_numeric(frame.get("edge_tcb0", pd.Series(np.nan, index=frame.index)),
                         errors="coerce").astype(float)
    valid = (cap.between(0, 65535) & cap.mod(1).eq(0) &
             latency.between(0, 65535) & latency.mod(1).eq(0) &
             now.between(0, 2**32 - 1) & now.mod(1).eq(0))
    consistent = (now - edge).mod(2**32).eq(latency)
    codes = np.select([missing, ~valid, consistent], [0, 1, 2], default=3)
    status = pd.Categorical.from_codes(codes, ["unavailable", "invalid_fields", "consistent", "inconsistent"])
    return pd.Series(status, index=frame.index, name="capture_witness_status")
