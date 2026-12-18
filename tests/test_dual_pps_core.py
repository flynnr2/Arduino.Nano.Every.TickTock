import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
import struct

import numpy as np
import pytest

from pendulum_analysis.dual_pps.core import COUNTER_MODULUS, analyze_capture


HZ = 16_000_000
PPS_COLUMNS = ("receipt_mono_ms", "seq", "edge_tick", "pps_state_before", "holdover_age_ms",
               "cap16", "latency16", "now32", "drop_pps", "pps_utc")
SWING_COLUMNS = ("receipt_mono_ms", "seq", *(f"edge{i}_tick" for i in range(5)), "drop_ir", "drop_swing")
STATUS_COLUMNS = ("line_number", "status_code", "family", "payload", "raw")


def write_csv(path, columns, rows):
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)


def recording(path, *, actual=HZ-16, nominal=HZ, count=12, first_seq=100, first_tick=COUNTER_MODULUS+4,
              polarity="HIGH", missing_pps=(), missing_swing=(), unlock=(), drop_from=None, receipts=True):
    path.mkdir(parents=True, exist_ok=True)
    start_utc = datetime(2033, 1, 1, tzinfo=timezone.utc)
    direct = [first_tick + i * actual for i in range(count + 2)]
    pps = []
    for i, tick in enumerate(direct[:count]):
        if i in missing_pps:
            continue
        raw = tick % COUNTER_MODULUS
        pps.append((1000 * (i + 1) if receipts else "", (first_seq + i) % COUNTER_MODULUS, raw,
                    1 if i in unlock else 2, 0, raw % (1 << 16), 160,
                    (raw + 160) % COUNTER_MODULUS, 7 + int(drop_from is not None and i >= drop_from),
                    (start_utc + timedelta(seconds=i)).isoformat()))
    ir = [tick - 2 for tick in direct]
    high = actual // 10
    swings = []
    for i in range(0, count, 2):
        if i // 2 in missing_swing:
            continue
        if polarity == "HIGH":
            edges = (ir[i] - actual + high, ir[i], ir[i] + high, ir[i+1], ir[i+1] + high)
        else:
            edges = (ir[i], ir[i] + high, ir[i+1], ir[i+1] + high, ir[i+2])
        swings.append((1000 * (i + 2) if receipts else "", i // 2 + 80,
                       *(edge % COUNTER_MODULUS for edge in edges), 0, 0))
    write_csv(path / "PCPS.CSV", PPS_COLUMNS, pps)
    write_csv(path / "PCSW.CSV", SWING_COLUMNS, swings)
    (path / "manifest.json").write_text(json.dumps({
        "capture_timing": {"counter_bits": 32, "nominal_hz": nominal},
    }))
    return direct


def test_count_estimate_is_neither_counter_witness_nor_utc_anchor(tmp_path):
    recording(tmp_path)
    pcps = tmp_path / "PCPS.CSV"
    with pcps.open(newline="") as stream:
        data = list(csv.reader(stream))
    data[2][-1] = "2033-01-01T01:00:01Z"
    sources = ["nmea_rmc"] * (len(data) - 1)
    sources[1] = "pps_count"
    write_csv(pcps, (*data[0], "pps_utc_source"),
              [(*row, source) for row, source in zip(data[1:], sources)])
    original = pcps.read_bytes()
    result = analyze_capture(tmp_path, warmup_seconds=0, gates=(1,), taus=(1,))
    intervals = result["tables"]["pps_intervals"]
    assert intervals.exclusion.tolist()[:3] == ["utc_labels", "utc_labels", ""]
    assert intervals.width_reference_valid.tolist()[:2] == [True, True]
    assert result["tables"]["pairs"].pps_utc.iloc[1] == ""
    assert pcps.read_bytes() == original


def test_wrap_pairing_width_and_qualified_gates(tmp_path):
    path = tmp_path / "snapshot"
    recording(path)
    with (path / "PCPS.CSV").open("ab") as stream:
        stream.write(b"partial")
    observed = (path / "PCPS.CSV").read_bytes()
    result = analyze_capture(tmp_path, warmup_seconds=3, gates=(1, 4), taus=(1, 2))
    summary, pairs, tables = result["summary"], result["pairs"], result["tables"]
    assert pairs.delta_ticks.to_list() == [-2] * 12
    assert summary["coverage"]["ir_alignment_shift_ticks"] == -COUNTER_MODULUS
    assert summary["coverage"]["unmatched_pps_internal"] == 0
    assert summary["path_difference_ns"]["mean"] == -125.0
    inputs = summary["inputs"]["PCPS.CSV"]
    assert inputs["sha256"] == hashlib.sha256(observed).hexdigest()
    assert inputs["complete_bytes"] == len(observed) - 7
    assert inputs["trailing_partial_rows"] == 1
    assert inputs["trailing_partial_bytes"] == 7
    assert summary["clock"]["frequency_hz"] == HZ - 16
    assert summary["clock"]["qualified_seconds"] == 8
    assert summary["clock"]["allan"][0]["overlapping_pairs"] == 7
    assert summary["clock"]["allan"][0]["overlapping_allan_deviation_hz"] == 0
    assert summary["clock"]["allan"][0]["adequate_support"] is False
    four = tables["gnss_gates"].query("gate_seconds == 4")
    assert four.start_seq.to_list() == [103, 107]
    assert four.direct_counts.to_list() == [4 * (HZ - 16)] * 2
    assert four.ir_minus_direct_hz.to_list() == [0.0, 0.0]
    assert summary["pulse_widths"]["high_ticks"]["n"] == 12
    assert summary["pulse_widths"]["high_calibrated_ns"]["n"] == 11
    assert summary["pulse_widths"]["duty_percent"]["mean"] == pytest.approx(10, abs=1e-5)
    json.dumps(summary, allow_nan=False)


def test_compact_direct_pps_retains_clock_and_measured_spike_trace(tmp_path):
    direct = recording(tmp_path)
    pcps = tmp_path / 'PCPS.CSV'
    with pcps.open(newline='') as stream:
        header, *rows = csv.reader(stream)
    for row in rows:
        row[5:8] = ['', '', '']
    write_csv(pcps, header, rows)
    tick = direct[0] % COUNTER_MODULUS
    trace = f'STS,PROGRESS_UPDATE,LT,m=1000,s=100,t=2,e=P,x={tick},l=160,c={tick},n={tick+160}'
    write_csv(tmp_path / 'STS.CSV', STATUS_COLUMNS, [(1, 'PROGRESS_UPDATE', 'LT', '', trace)])

    result = analyze_capture(tmp_path, warmup_seconds=0, gates=(1,), taus=(1,))
    assert result['summary']['clock']['qualified_seconds'] == len(rows) - 1
    assert result['summary']['clock']['frequency_hz'] == HZ - 16
    latency = result['summary']['health']['latency']
    assert latency['pps_service_us']['n'] == 0
    assert latency['pps_trace_service_us']['n'] == 1
    assert latency['pps_trace_service_us']['maximum'] == 10
    rows[3][7] = '0'
    write_csv(pcps, header, rows)
    with pytest.raises(ValueError, match='partial capture witness'):
        analyze_capture(tmp_path, warmup_seconds=0)


def test_even_polarity_deduplicates_shared_edge(tmp_path):
    recording(tmp_path, count=10, polarity="LOW")
    write_csv(tmp_path / "STS.CSV", STATUS_COLUMNS, [(1, "PROGRESS_UPDATE", "ref", "blocked=LOW", "")])
    with pytest.raises(ValueError, match="optical polarity"):
        analyze_capture(tmp_path, warmup_seconds=0)
    result = analyze_capture(tmp_path, warmup_seconds=0, rising_indices=(0, 2, 4))
    pairs = result["pairs"]
    assert pairs.ir_tick.is_unique
    assert pairs.ir_edge_index.to_list() == [0, 2, 4, 2, 4, 2, 4, 2, 4, 2]
    assert result["summary"]["coverage"]["unmatched_ir_endpoint"] == 1
    assert result["summary"]["coverage"]["unmatched_ir_internal"] == 0
    assert pairs.high_ticks.notna().all()
    assert pairs.next_ir_tick.notna().all()


def test_unmatched_edges_and_frequency_gaps_stay_explicit(tmp_path):
    recording(tmp_path, count=20, missing_pps=(4,), missing_swing=(4,), unlock=(12,), drop_from=15)
    result = analyze_capture(tmp_path, warmup_seconds=0, gates=(1, 3), taus=(1, 2))
    summary, tables = result["summary"], result["tables"]
    assert summary["coverage"]["unmatched_pps_internal"] == 2
    assert summary["coverage"]["unmatched_ir_internal"] == 1
    expected = {"sequence_gap": 1, "unlock_or_holdover": 2, "drop_change": 1}
    assert summary["health"]["excluded_interval_reasons"] == expected
    one = tables["gnss_gates"].query("gate_seconds == 1")
    assert not {104, 105, 112, 113, 115}.intersection(one.end_seq)
    assert one.loc[one.end_seq.isin((108, 109, 110)), "ir_counts"].isna().all()
    for gate in tables["gnss_gates"].query("gate_seconds == 3").itertuples():
        assert all(seq in one.end_seq.to_list() for seq in range(gate.start_seq + 1, gate.end_seq + 1))
    assert summary["clock"]["allan"][0]["overlapping_pairs"] == sum(
        max(0, len(frame) - 1) for _, frame in one.groupby("run")
    )


def test_cutoff_keeps_clock_endpoint_across_sequence_wrap(tmp_path):
    recording(tmp_path, count=14, first_seq=COUNTER_MODULUS-4)
    result = analyze_capture(tmp_path, after_seq=COUNTER_MODULUS-2, warmup_seconds=0, gates=(1,), taus=(1,))
    summary, tables = result["summary"], result["tables"]
    assert len(result["pairs"]) == 14
    assert len(tables["pairs"]) == 11
    assert summary["coverage"]["first_seq"] == COUNTER_MODULUS - 1
    assert summary["clock"]["qualified_seconds"] == 11
    assert tables["gnss_gates"].start_seq.iloc[0] == COUNTER_MODULUS - 2
    assert tables["gnss_gates"].end_seq.iloc[1] == 0
    assert tables["gnss_gates"].ir_counts.notna().all()


def test_whole_counter_wrap_alias_requires_a_receipt_witness(tmp_path):
    recording(tmp_path, nominal=1 << 24, actual=1 << 24, count=262, first_tick=200_000_000, receipts=False)
    with pytest.raises(ValueError, match="Multiple whole-wrap alignments"):
        analyze_capture(tmp_path, warmup_seconds=0)
    recording(tmp_path, nominal=1 << 24, actual=1 << 24, count=262, first_tick=200_000_000)
    assert analyze_capture(tmp_path, warmup_seconds=0)["summary"]["coverage"]["paired_rises"] == 262


def test_trace_matching_uses_receipt_witness_and_aggregates_status(tmp_path):
    direct = recording(tmp_path)
    raw = (direct[1] - 2) % COUNTER_MODULUS
    trace = f"m=2001,s=1,t=1,e=K,x={raw},l=180,c=17,n=197"
    stale = trace.replace("m=2001", "m=602001").replace("s=1", "s=2")
    rollup = "m=5000,d=2," + ",".join(
        f"{prefix}_n=5,{prefix}_l=80,{prefix}_min=70,{prefix}_max=180,{prefix}_sp=1"
        for prefix in ("t1t", "t1k", "t2p")
    )
    uart = struct.pack("<4H2B", 1, 2, 3, 4, 5, 6).hex()
    peaks = struct.pack("<7B2H2B", 1, 2, 3, 4, 1, 2, 0, 100, 0, 0, 0).hex()
    payloads = [("build_id", "git=abc123,dirty=0,flags=0008"),
                ("LT", trace), ("LT", stale), ("LTS", rollup), ("BUF", f"1,6000,{uart},{uart},{peaks}")]
    write_csv(tmp_path / "STS.CSV", STATUS_COLUMNS,
              [(i, "PROGRESS_UPDATE", family, payload, "") for i, (family, payload) in enumerate(payloads, 1)])
    result = analyze_capture(tmp_path, warmup_seconds=0)
    health, latency = result["summary"]["health"], result["tables"]["latency"]
    assert latency.loc[latency.ir_trace_matched, "pps_seq"].to_list() == [101]
    assert health["latency"]["trace_mode"] == "spike_only"
    assert health["latency"]["ir_rising_trace_service_us"]["mean"] == 11.25
    assert health["latency"]["both_services_above_default_threshold"] == 1
    assert health["latency"]["interval_summaries"]["t1k"]["events"] == 5
    assert health["buffers"]["peaks"]["format"] == 100
    assert health["buffers"]["uart1"]["hw"] == 2
    assert np.isfinite(latency.loc[latency.ir_trace_matched, "delta_ticks"]).all()


def test_backward_sequence_rejected(tmp_path):
    recording(tmp_path)
    path = tmp_path / "PCPS.CSV"
    rows = list(csv.reader(path.read_text().splitlines()))
    rows[5][1] = "1"
    write_csv(path, rows[0], rows[1:])
    with pytest.raises(ValueError, match="backward sequence"):
        analyze_capture(tmp_path)
