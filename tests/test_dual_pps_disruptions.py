import csv
import json

from pendulum_analysis.dual_pps.core import COUNTER_MODULUS, analyze_capture
from pendulum_analysis.dual_pps.disruptions import analyze_disruptions

from test_dual_pps_core import recording, write_csv


PREFIX = "STS,PROGRESS_UPDATE,"
BOOT = PREFIX + "Begin setup() ..."


def ref(*, seq=0, ms=5000, fail="0000", lost=0, rx=None, v=1, bad=0, invalid=0):
    raw = (f"{PREFIX}ref,src=gnss,cfg=4,err=0,bad={bad},v={v},seq={seq},"
           f"ref_fail={fail},lost={lost},ms={ms},rmc_invalid={invalid}")
    return raw if rx is None else f"{raw},rx={rx}"


def transition(*, seq, ms, prev="0040", fail="0000", lost=0, rx="00", bad=0, invalid=0):
    return (f"{PREFIX}REF_EVT,v=1,seq={seq},ms={ms},prev={prev},fail={fail},lost={lost},"
            f"src=0,cfg=4,err=0,bad={bad},nav_age=5,step=2,step_known=1,rmc=65,parse=7,"
            f"rmc_invalid={invalid},rx={rx}")


def pps_diag(seq=0, ms=5000, fail="00", reference="0000"):
    return (f"{PREFIX}PPS_DIAG,v=1,seq={seq},ms={ms},fail={fail},lost=0,state=2,ref={reference},"
            "isr_age=5,proc_age=4,dt=0,cls=255,streak=10,hg=0")


def pps_transition(seq, ms, fail="40", prev="00", reference="0040"):
    return (f"{PREFIX}PPS_EVT,v=1,seq={seq},ms={ms},fail={fail},lost=0,from=2,to=3,"
            f"ref={reference},isr_age=5,proc_age=4,dt=0,cls=255,streak=10,hg=0,prev={prev}")


def wire(path, *, insert=None, tail=(), exclude=(), status=True):
    pps = list(csv.DictReader((path / "PCPS.CSV").open()))
    rows = []
    for row in pps:
        seq = int(row["seq"])
        rows.extend((insert or {}).get(seq, ()))
        if seq not in exclude:
            fields = ("seq", "edge_tick", "pps_state_before", "holdover_age_ms", "cap16",
                      "latency16", "now32", "drop_pps")
            rows.append("CPS," + ",".join(row[name] for name in fields))
    rows.extend(tail)
    (path / "wire_raw.log").write_text("\n".join(rows) + "\n")
    if status:
        encoded = []
        for line, raw in enumerate(rows, 1):
            if raw.startswith(PREFIX):
                _, code, family, *parts = raw.split(",")
                encoded.append((line, code, family, ",".join(parts), raw, "2033-01-01T00:00:23Z"))
        write_csv(path / "STS.CSV",
                  ("line_number", "status_code", "family", "payload", "raw", "receipt_utc"), encoded)


def analyze(path, **kwargs):
    core = analyze_capture(path, warmup_seconds=0, gates=(1,), taus=(1,))
    return analyze_disruptions(core, **kwargs)


def test_masks_coverage_and_periodic_rx_observations(tmp_path):
    recording(tmp_path)
    records = [
        ref(rx="00"), ref(rx="27"), ref(ms=10000, rx="27"), ref(ms=15000, rx="88"),
        ref(ms=16000), ref(ms=17000, rx="x0"), ref(ms=18000, rx="40", v=2),
        PREFIX + "ref,src=gnss,stable=1",
        pps_diag(fail="85", reference="8040"), pps_diag(fail="G0"),
        pps_transition(1, 5001, fail="01", prev="40", reference="0024"),
    ]
    wire(tmp_path, tail=records)
    result = analyze(tmp_path)
    summary = result["summary"]["full"]
    evidence = result["tables"]["evidence"]
    assert evidence.raw.to_list() == records
    assert evidence.rx_status.to_list()[:8] == [
        "zero", "observed", "observed", "unknown_bits", "unavailable", "malformed",
        "unavailable", "unavailable",
    ]
    assert evidence.iloc[1].rx_reasons.split("; ") == [
        "Accepted RMC timestamp advanced by more than a second", "Rejected NMEA frame",
        "Rejected RMC fields, status, or time", "Incomplete NMEA frame replaced or timed out",
    ]
    assert evidence.iloc[3].rx_unknown_bits == "80"
    assert evidence.iloc[8].failure_unknown_bits == "80"
    assert evidence.iloc[8].reference_unknown_bits == "8000"
    assert evidence.iloc[10].previous_hex == "40"
    assert evidence.iloc[0].time_basis == "host_receipt_utc"
    assert evidence.iloc[0].receipt_utc == "2033-01-01T00:00:23+00:00"
    assert summary["diagnostics"]["decode_status_counts"] == {
        "decoded": 8, "unsupported_version": 1, "legacy": 1, "malformed": 1,
    }
    assert summary["diagnostics"]["rx_coverage"] == "partial"
    assert summary["findings"]["rx_union_hex"] == "AF"
    assert summary["findings"]["unique_transitions"] == {"pps": 1}
    masks = result["tables"]["masks"]
    assert masks.query("mask == 'rx' & hex == '27'").iloc[0].records == 2
    assert "rx_event_count" not in summary["findings"]
    json.dumps(result["summary"], allow_nan=False)


def test_event_queue_rollover_retries_and_periodic_watermarks(tmp_path):
    recording(tmp_path)
    prewrap = COUNTER_MODULUS - 1
    first = transition(seq=prewrap, ms=prewrap, rx="04", bad=prewrap, invalid=prewrap)
    retry = first.replace("lost=0", "lost=1")
    records = [
        ref(seq=prewrap - 1, ms=prewrap - 1, rx="00", bad=prewrap, invalid=prewrap),
        first, ref(seq=1, ms=3, rx="01", bad=0, invalid=0, lost=1), retry,
        transition(seq=1, ms=2, rx="01", bad=0, invalid=0, lost=1),
        ref(seq=1, ms=4, rx="00", bad=0, invalid=0, lost=1),
        ref(seq=3, ms=5, rx="00", bad=0, invalid=0, lost=2),
        pps_diag(seq=8, ms=5000), pps_diag(seq=9, ms=10000), pps_diag(seq=9, ms=15000),
    ]
    wire(tmp_path, tail=records, status=False)
    result = analyze(tmp_path)
    summary = result["summary"]["full"]
    findings = summary["findings"]
    assert findings["unique_transitions"] == {"reference": 2}
    assert summary["diagnostics"]["duplicate_transitions"] == 1
    assert findings["missing_transition_sequences"] == 1
    assert findings["unresolved_produced_sequences"] == 3
    assert findings["queue_loss_increase"] == 2
    assert findings["bad_frames_increase"] == 1
    assert findings["invalid_rmc_count_increase"] == 1
    evidence = result["tables"]["evidence"]
    assert bool(evidence.iloc[3].duplicate)
    assert evidence.iloc[4].missing_transition_sequences == 1
    assert evidence.iloc[4].bad_frames_increase == 1
    assert evidence.iloc[0].time_basis == "adjacent_pps_labels_at_wire_receipt"


def test_boot_witness_startup_scope_and_exact_cutoff_position(tmp_path):
    recording(tmp_path, unlock=(0, 1))
    startup = ref(ms=50, fail="0040", rx="20")
    before_first_new_pulse = ref(ms=5003, fail="0010", rx="04", bad=1)
    wire(tmp_path, insert={100: [BOOT, startup], 104: [before_first_new_pulse]},
         tail=[ref(ms=10000, fail="0000", rx="00", bad=1)])
    result = analyze(tmp_path, after_seq=103)
    summary = result["summary"]
    assert summary["boot_wire_line"] == 1
    assert summary["first_qualified_pps_seq"] == 102
    assert summary["cutoff_wire_line"] < summary["first_new_wire_line"]
    evidence = result["tables"]["evidence"]
    assert evidence.phase.to_list() == ["startup", "post_startup", "post_startup"]
    assert evidence.scope.to_list() == ["baseline", "new", "new"]
    assert evidence.iloc[1].preceding_pps_seq == 103
    assert evidence.iloc[1].following_pps_seq == 104
    assert summary["new"]["findings"]["rx_union_hex"] == "04"
    assert summary["full"]["findings"]["rx_union_hex_by_phase"] == {
        "startup": "20", "post_startup": "04",
    }
    assert summary["new"]["status"] == "post_startup_findings"
    physical = result["tables"]["physical"]
    assert physical.query("kind == 'lock_or_holdover_transition'").iloc[0].phase == "startup"


def test_backward_records_do_not_inflate_missing_events_or_losses(tmp_path):
    recording(tmp_path)
    wire(tmp_path, tail=[
        transition(seq=100, ms=1000, lost=3),
        transition(seq=4, ms=1001, lost=0),
        transition(seq=101, ms=1002, lost=3),
        ref(seq=101, ms=1003, lost=3, rx="00"),
        pps_diag(seq=100, ms=1000), pps_diag(seq=4, ms=1001), pps_diag(seq=101, ms=1002),
    ])
    result = analyze(tmp_path)
    findings = result['summary']['full']['findings']
    assert findings['missing_transition_sequences'] == 0
    assert findings['unresolved_produced_sequences'] == 1
    assert findings['queue_loss_increase'] == 0
    evidence = result['tables']['evidence']
    assert 'backward transition' in evidence.iloc[1].issue
    assert 'loss counter went backwards' in evidence.iloc[1].issue
    assert 'Periodic event sequence went backwards' in evidence.iloc[5].issue


def test_cutoff_requires_wire_cps_match_and_preserves_other_status(tmp_path):
    recording(tmp_path, unlock=(0, 1))
    early = ref(ms=500, fail="0040", rx="02")
    later = ref(ms=5003, rx="00")
    wire(tmp_path, insert={100: [early]}, tail=[later], exclude=(103,))
    result = analyze(tmp_path, after_seq=103)
    evidence = result["tables"]["evidence"]
    assert evidence.phase.to_list() == ["before_first_qualified", "post_startup"]
    assert evidence.scope.to_list() == ["unknown", "unknown"]
    assert result["summary"]["new"]["diagnostics"]["unknown_placement_records"] == 2
    assert result["summary"]["cutoff_wire_line"] is None
    assert result["summary"]["new"]["status"] == "coverage_limited"

    (tmp_path / "wire_raw.log").unlink()
    result = analyze(tmp_path, after_seq=103)
    evidence = result["tables"]["evidence"]
    assert evidence.source.to_list() == ["STS.CSV", "STS.CSV"]
    assert evidence.phase.to_list() == ["unknown", "unknown"]
    assert evidence.wire_line.isna().all()
    assert evidence.preceding_pps_utc.isna().all()


def test_physical_gaps_labels_lock_and_drops_remain_independent(tmp_path):
    recording(tmp_path, count=20, missing_pps=(4,), missing_swing=(4,),
              unlock=(0, 1, 12), drop_from=15)
    path = tmp_path / "PCPS.CSV"
    with path.open() as stream:
        rows = list(csv.reader(stream))
    for row in rows[1:]:
        if row[1] in {"100", "101", "107"}:
            row[-1] = ""
        if row[1] == "113":
            row[-1] = "2033-01-01T00:00:10Z"
    write_csv(path, rows[0], rows[1:])
    result = analyze(tmp_path, after_seq=105)
    summary = result["summary"]
    full, new = summary["full"], summary["new"]
    counts = full["physical"]["counts"]
    assert counts["pcps_sequence_gap"] == counts["pcsw_sequence_gap"] == 1
    assert counts["pcps_unmatched_internal"] == 2
    assert counts["pcsw_unmatched_internal"] == counts["pcsw_row_discontinuity"] == 1
    assert counts["pcps_missing_or_invalid_utc_label"] == 1
    assert counts["pcps_utc_label_slip"] == 2
    assert counts["pcps_drop_pps_change"] == new["physical"]["counts"]["pcps_drop_pps_change"] == 1
    assert counts["pcps_lock_or_holdover_transition"] == 3
    assert new["physical"]["counts"]["pcps_sequence_gap"] == 0
    assert full["diagnostics"]["rx_coverage"] == "unavailable"
    assert full["diagnostics"]["decoded_family_counts"] == {"reference": 0, "pps": 0}
    assert any("No decoded" in warning for warning in summary["warnings"])


def test_unavailable_label_stream_and_bounded_wire_prefix(tmp_path):
    recording(tmp_path)
    path = tmp_path / "PCPS.CSV"
    with path.open() as stream:
        rows = list(csv.reader(stream))
    for row in rows[1:]:
        row[-1] = ""
    write_csv(path, rows[0], rows[1:])
    wire(tmp_path, tail=[ref(rx=None), pps_diag()])
    core = analyze_capture(tmp_path, warmup_seconds=0, gates=(1,), taus=(1,))
    with (tmp_path / "wire_raw.log").open("a") as stream:
        stream.write(ref(ms=9000, rx="02") + "\n")
    result = analyze_disruptions(core)
    full = result["summary"]["full"]
    assert full["physical"]["counts"]["pcps_missing_or_invalid_utc_label"] == 0
    assert full["physical"]["utc_label_coverage"] == "unavailable"
    assert full["diagnostics"]["records"] == 2
    assert full["diagnostics"]["rx_coverage"] == "unavailable"
    assert full["findings"]["rx_union_hex"] is None
    assert full["status"] == "coverage_limited"


def test_large_unmatched_tail_is_not_dismissed_as_routine_endpoint(tmp_path):
    recording(tmp_path, count=20)
    path = tmp_path / 'PCSW.CSV'
    rows = list(csv.reader(path.read_text().splitlines()))
    write_csv(path, rows[0], rows[1:-3])
    wire(tmp_path, tail=[ref(rx='00'), pps_diag()])
    result = analyze(tmp_path)
    full = result['summary']['full']
    assert full['physical']['counts']['pcps_unmatched_endpoint'] == 6
    assert full['physical']['endpoint_coverage_limited']
    assert full['status'] == 'coverage_limited'
    assert any('unequal file coverage or a stopped input' in s for s in result['summary']['warnings'])
