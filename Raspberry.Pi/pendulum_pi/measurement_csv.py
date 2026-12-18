"""Measurement CSV projection of the independent Nano wire contract."""

from datetime import datetime, timezone

from .protocol import CPS_DIAGNOSTIC_FIELDS, CPS_FIELDS, CSW_FIELDS, PPS_UTC_FIELDS

SCHEMA = 'pendulum-measurement-csv.v1'
ENV_FIELDS = ['temperature_C', 'humidity_pct', 'pressure_hPa']
RECEIPT_FIELDS = ['receipt_utc', 'receipt_mono_ms']
WIRE_FIELDS = {'CSW': CSW_FIELDS, 'CPS': CPS_FIELDS}
CSV_NAMES = {
    'edge_tcb0': 'edge_tick',
    'gps_status': 'pps_state_before',
    **{f'edge{i}_tcb0': f'edge{i}_tick' for i in range(5)},
}
MEASURED_FIELDS = {
    'CPS': CPS_FIELDS,
    'CSW': [field for field in CSW_FIELDS if field != 'drop_pps'],
}


def header(tag, *, pps_utc=True):
    columns = RECEIPT_FIELDS + [CSV_NAMES.get(key, key) for key in MEASURED_FIELDS[tag]] + ENV_FIELDS
    return columns + PPS_UTC_FIELDS if tag == 'CPS' and pps_utc else columns


def format_receipt(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def recorded_wire_columns(tag, header_fields):
    """Find the fields common to the CSV and independently retained RAW bytes."""
    if 'receipt_utc' in header_fields:
        if list(header_fields) not in (header(tag), header(tag, pps_utc=False)):
            raise ValueError(f'Unexpected {tag} measurement CSV header')
        return {key: CSV_NAMES.get(key, key) for key in MEASURED_FIELDS[tag]}
    return {field: field for field in WIRE_FIELDS[tag]}


def recorded_wire_values(row, columns):
    """Read matching evidence, with absent PPS diagnostics distinct from zeros."""
    return tuple(None if key in CPS_DIAGNOSTIC_FIELDS and row[name] == '' else int(row[name])
                 for key, name in columns.items())
