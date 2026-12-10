"""Translate recorded capture columns at the boundary to the timing algorithms."""

import json
from pathlib import Path

import pandas as pd

SCHEMA = 'pendulum-measurement-csv.v1'
CAPTURE_NAMES = {
    'edge_tick': 'edge_tcb0',
    'pps_state_before': 'gps_status',
    **{f'edge{i}_tick': f'edge{i}_tcb0' for i in range(5)},
}
UTC_EPOCH = pd.Timestamp('1970-01-01T00:00:00Z')


def capture_columns(names):
    columns = [CAPTURE_NAMES.get(name, name) for name in names]
    if len(set(columns)) != len(columns):
        raise ValueError('Duplicate or conflicting capture columns')
    return columns


def normalize_capture_frame(frame):
    """Keep tick values unchanged and expose receipt UTC as Unix seconds."""
    names = capture_columns(frame.columns)
    result = frame if names == list(frame.columns) else frame.set_axis(names, axis='columns')
    if 'receipt_utc' in result and not pd.api.types.is_numeric_dtype(result['receipt_utc']):
        utc = pd.to_datetime(result['receipt_utc'], utc=True, errors='coerce')
        result = result.assign(receipt_utc=(utc - UTC_EPOCH).dt.total_seconds())
    return result


def read_measurement_manifest(path):
    manifest = Path(path).with_name('manifest.json')
    if not manifest.is_file():
        return None
    info = json.loads(manifest.read_text(encoding='utf-8'))
    return info if info.get('measurement_schema') == SCHEMA else None


def nominal_from_manifest(path, default):
    info = read_measurement_manifest(path)
    if info is None:
        return default
    timing = info['capture_timing']
    if timing['counter_bits'] != 32:
        raise ValueError('This analyzer requires a 32-bit capture counter')
    hz = timing.get('nominal_hz')
    return float(hz) if hz is not None else default
