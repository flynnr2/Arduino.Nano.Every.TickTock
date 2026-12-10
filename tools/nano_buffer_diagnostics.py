"""Decode Nano Every buffer diagnostics from a captured wire line."""

import re
import struct


_STATUS_PREFIX = "STS,PROGRESS_UPDATE,"
_UART_COUNTERS = ("sw", "hw", "fe", "pe")
_UART_PEAKS = {"rx_peak": 63, "tx_peak": 63}
_BUFFER_PEAKS = {
    "ir": 31,
    "pps": 7,
    "period": 7,
    "trace": 15,
    "pps_event": 3,
    "ref_event": 3,
    "cmd": 63,
    "format": 384,
    "ubx_rx": 384,
    "ubx_tx": 64,
    "pmtk_rx": 127,
}
_UART_BLOCK = struct.Struct("<4H2B")
_BUFFER_BLOCK = struct.Struct("<7B2H2B")


def _unpack_hex(token, layout, label):
    if len(token) != 2 * layout.size or not re.fullmatch(r"[0-9a-fA-F]+", token):
        raise ValueError(f"Invalid {label} hexadecimal block in BUF v1")
    return layout.unpack(bytes.fromhex(token))


def _peaks(values, capacities, label):
    peaks = dict(zip(capacities, values))
    for key, capacity in capacities.items():
        if peaks[key] > capacity:
            raise ValueError(f"{label} {key} peak exceeds capacity {capacity}")
    return peaks


def _uart(token, label):
    values = _unpack_hex(token, _UART_BLOCK, label)
    counters = dict(zip(_UART_COUNTERS, values))
    return {**counters, **_peaks(values[len(_UART_COUNTERS):], _UART_PEAKS, label),
            "saturated": {key: value == 65535 for key, value in counters.items()}}


def decode_buffer_diagnostics(record: str | bytes) -> dict:
    """Decode one BUF v1 payload or STS record, with optional LF or CRLF.

    UART error counters and buffer occupancy peaks are lifetime values since
    boot. A saturated error counter is a lower bound and holds at 65535.
    Raise ValueError for an invalid or unsupported record.
    """
    if isinstance(record, bytes):
        record = record.decode("ascii")
    record = record.removesuffix("\r\n") if record.endswith("\r\n") else record.removesuffix("\n")
    fields = record.removeprefix(_STATUS_PREFIX).split(",")
    if len(fields) != 6 or fields[0] != "BUF":
        raise ValueError("Invalid BUF record")
    _, version, uptime, uart1, uart3, buffers = fields
    if version != "1":
        raise ValueError("Unsupported BUF version")
    if not re.fullmatch(r"[0-9]{1,10}", uptime) or int(uptime) > 0xFFFFFFFF:
        raise ValueError("BUF uptime must be an unsigned 32-bit millisecond value")
    return {
        "ms": int(uptime),
        "uart1": _uart(uart1, "USART1"),
        "uart3": _uart(uart3, "USART3"),
        "peaks": _peaks(_unpack_hex(buffers, _BUFFER_BLOCK, "buffer"), _BUFFER_PEAKS, "Buffer"),
    }
