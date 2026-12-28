"""Synthetic recording fixtures for the standard acquisition report."""
from collections import Counter
import csv
import gzip
import io
import json

import pytest

from pendulum_analysis.diagnostic_evidence import load_evidence


def _status(payload):
    return f"STS,PROGRESS_UPDATE,{payload}"


def _build(flags="0018", git="abc123"):
    return _status(f"build_id,git={git},dirty=0,flags={flags}")


def _lt(m, index, edge, *, latency=63, cap=65530, x=42, now=None):
    timer = 2 if edge == "P" else 1
    count = (cap + latency) % 65536 if now is None else now
    return _status(f"LT,m={m},s={index},t={timer},e={edge},x={x},l={latency},c={cap},n={count}")


def _lts(m, drops=0, tick=(), tock=(), pps=()):
    fields = [f"LTS,m={m},d={drops}"]
    for prefix, values in zip(("t1t", "t1k", "t2p"), (tick, tock, pps)):
        values = (len(values), values[-1] if values else 0, min(values, default=0),
                  max(values, default=0), sum(value >= 160 for value in values))
        fields.extend(f"{prefix}_{field}={value}" for field, value in
                      zip(("n", "l", "min", "max", "sp"), values))
    return _status(",".join(fields))


def _csv_bytes(header, rows):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue().encode()


def _sts(path, rows):
    path.write_bytes(_csv_bytes(("ts_ms", "raw"), rows))


def _raw_rows(rows, *, base=1_700_000_000):
    return [dict(ts_ms=ts, epoch=base + ts / 1000, raw_hex=(wire + "\n").encode().hex(),
                 fragment=False) for ts, wire in rows]


def _jsonl(rows):
    return "".join(json.dumps(row) + "\n" for row in rows).encode()


def _recording(root, name, rows, manifest=None, *, sts_rows=None):
    directory = root / name
    directory.mkdir()
    (directory / "RAW.jsonl").write_bytes(_jsonl(_raw_rows(rows)))
    _sts(directory / "STS.CSV", rows if sts_rows is None else sts_rows)
    if manifest is not None:
        (directory / "manifest.json").write_text(json.dumps(manifest))
    return directory


def _pooled(root, *, policy="assume", start=1_700_000_001, end=1_700_000_020):
    return load_evidence(root, pool_traces=True, build_identity=policy, start_utc=start, end_utc=end)


def test_committed_sts_and_raw_are_one_window_with_counter_wrap(tmp_path):
    rows = [(100, _status("Begin setup() ...")), (102, _build()),
            (103, _status("cfg,nhz=16000000")),
            (200, _lt(4000, 2**32 - 1, "T")), (220, _lt(4100, 0, "K")),
            (280, _lt(4500, 7, "P")), (5000, _lts(5000, tick=(63,), tock=(63,), pps=(63,))),
            (5200, _lt(5100, 1, "T")), (5260, _lt(5200, 9, "P"))]
    sts = tmp_path / "STS.CSV"
    _sts(sts, rows)
    size = sts.stat().st_size
    _sts(sts, [*rows, (5300, _lt(5300, 2, "K"))])  # Appended after the supplied manifest snapshot.
    raw = tmp_path / "RAW.jsonl.gz"
    raw.write_bytes(gzip.compress(_jsonl(_raw_rows(rows))))
    (tmp_path / "manifest.json").write_text(json.dumps({
        "session": "example", "segment": 1, "committed_bytes": {"STS.CSV": size}
    }))

    evidence = load_evidence(tmp_path)
    assert evidence["coverage"]["selected_cohort"].endswith("STS.CSV#2")
    assert evidence["coverage"]["status"] == "available"
    assert evidence["coverage"]["coverage_monotonic_minutes"] == pytest.approx((5260 - 200) / 60000)
    assert evidence["coverage"]["receipt_utc_records"] == 5
    assert evidence["traces"]["receipt_epoch"].notna().all()
    assert evidence["traces"]["counter_consistent"].all()
    assert evidence["statistics"][0]["median_us"] == pytest.approx(63 / 16)
    assert evidence["continuity"][0]["wraps"] == 1
    assert evidence["continuity"][0]["inferred_missing"] == 0
    assert evidence["continuity"][1]["inferred_missing"] == 1
    assert evidence["summaries"]["fully_reconciled_summaries"] == 1
    assert evidence["summaries"]["unsummarized_tail_records"] == 2
    assert evidence["nano"]["raw_sts_pairs"][0]["ordered_timestamp_and_text_equal"]
    assert evidence["nano"]["raw_sts_pairs"][0]["lt_matches"] == 5
    source = next(row for row in evidence["sources"] if row["kind"] == "sts")
    assert source["bytes"] > size == source["selected_bytes"]
    assert source["sha256"] != source["selected_sha256"]
    assert source["session"] == "example" and source["segment"] == 1
    assert source["selected_trace_records"] == 5
    assert evidence["pi"]["status"] == "unavailable"
    json.dumps({key: value for key, value in evidence.items()
                if key not in ("traces", "all_traces")}, allow_nan=False)


def test_latest_homogeneous_laptop_cohort_excludes_spike_and_unknown(tmp_path):
    lines = [
        _lt(100, 2, "T"), _status("Begin setup() ..."), _build(),
        _lt(200, 1, "T"), _lt(300, 2, "K"), _lt(400, 1, "P"),
        _status("Begin setup() ..."), _build("0018", "new"),
        _lt(500, 1, "T", latency=70), _lt(600, 2, "K", latency=75), _lt(700, 1, "P", latency=80),
        _lt(701, 3, "T", latency=65536), _lt(702, 4, "K", x=-1),
        _lt(703, 2**32, "P"), _lt(704, 3, "T") + ",l=63",
        _lt(705, 2, "P", now=0),
        _build("0008", "spikes"), _lt(750, 3, "T", latency=220),
        _lt(850, 5, "K", latency=230), _lt(990, 4, "P", latency=200),
        _lt(10, 1, "P", latency=250),
    ]
    sts = tmp_path / "STS.CSV"
    laptop = [(number, *wire.split(",", 3)[1:]) for number, wire in enumerate(lines, 1)]
    # A structured laptop export can be used even if its redundant raw field was omitted.
    sts.write_bytes(_csv_bytes(("line_number", "status_code", "family", "payload"), laptop))

    evidence = load_evidence(sts)
    assert evidence["coverage"]["timestamp_basis"] == "source_order"
    assert evidence["coverage"]["first_receipt_utc"] is None
    assert evidence["coverage"]["coverage_monotonic_minutes"] is None
    assert list(evidence["traces"]["l"]) == [70, 75, 80, 63]
    assert evidence["nano"]["inconsistent_counter_records"] == 1
    assert evidence["nano"]["invalid_field_records"] == 4
    assert len(evidence["nano"]["reset_markers"]) == 3
    assert Counter(evidence["all_traces"]["mode"]) == {
        "every_event": 7, "spike_only": 3, "unknown": 2,
    }
    assert evidence["summaries"]["status"] == "unavailable"
    assert evidence["summaries"]["trace_drop_min"] is None


def test_exact_half_open_receipt_utc_and_raw_fallback(tmp_path):
    sts = tmp_path / "STS.CSV"
    raw = tmp_path / "RAW.jsonl"
    rows = [(0, _build()), (1000, _lt(1000, 1, "T")), (2000, _lt(2000, 2, "K")),
            (3000, _lt(3000, 1, "P")), (4000, _lt(4000, 3, "T"))]
    _sts(sts, rows)
    raw.write_bytes(_jsonl([*_raw_rows(rows[:-1]), {"fragment": True}]))
    start, end = "2023-11-14T22:13:21Z", "2023-11-14T22:13:23+00:00"

    paired = load_evidence([sts, raw], start_utc=start, end_utc=end)
    assert paired["coverage"]["excluded_unknown_utc"] == 1
    assert paired["coverage"]["status"] == "partial"
    assert paired["traces"]["e"].tolist() == ["T", "K"]
    assert paired["nano"]["raw_fragments"] == 1
    assert not paired["nano"]["raw_sts_pairs"][0]["ordered_timestamp_and_text_equal"]

    sts_only = load_evidence(sts, start_utc=start, end_utc=end)
    assert sts_only["coverage"]["excluded_unknown_utc"] == 4
    assert sts_only["traces"].empty
    assert load_evidence(sts)["coverage"]["timestamp_basis"] == "receiver_monotonic"

    raw_only = load_evidence(raw, start_utc=start, end_utc=end)
    assert raw_only["traces"]["e"].tolist() == ["T", "K"]
    assert raw_only["traces"]["source"].eq(str(raw)).all()
    with pytest.raises(ValueError, match="timezone-aware"):
        load_evidence(sts, start_utc="2023-11-14T22:13:21")
    with pytest.raises(ValueError, match="later"):
        load_evidence(sts, start_utc=end, end_utc=start)


def test_summaries_distinguish_partial_matching_missing_and_mismatch(tmp_path):
    sts = tmp_path / "STS.CSV"
    _sts(sts, [
        (100, _build()), (200, _lt(4900, 1, "T")),
        (300, _lts(5000, tick=(63,))),  # Start preceded the supplied status stream.
        (400, _lt(9000, 2, "K")), (500, _lts(10000)),  # Definite mismatch.
        (600, _lt(15000, 1, "P")), (700, _lts(20000, 1, pps=(63,))),
        (800, _lt(21000, 3, "T")),
    ])
    evidence = load_evidence(sts)
    summaries = evidence["summaries"]
    assert summaries["status"] == "available"
    assert summaries["partial_start_summaries"] == 1
    assert summaries["mismatched_summaries"] == 1
    assert summaries["partial_windows"] == 2
    assert summaries["fully_reconciled_summaries"] == 0
    assert summaries["unsummarized_tail_records"] == 1
    assert summaries["trace_drop_increase"] == 1
    assert summaries["windows"][2]["reasons"] == ["unexpected_summary_interval", "reported_trace_drops"]


def test_pi_cumulative_counters_and_host_probes_preserve_epochs(tmp_path):
    root = tmp_path / "supplied"
    root.mkdir()
    copied = root / "copy"
    copied.mkdir()
    outside = tmp_path / "unselected"
    outside.mkdir()
    (root / "linked").symlink_to(outside, target_is_directory=True)
    _sts(outside / "STS.CSV", [(0, _build()), (1, _lt(1000, 1, "T"))])

    def snapshot(ms, wall, session, boot_id, drops):
        payload = dict(transport=dict(dropped_events=drops, queued=0),
                       logging=dict(session=session, segment=1), counters={"restarts": 1 if drops > 2 else 0},
                       boot_id=boot_id)
        return ms, wall, "health", "snapshot", "", json.dumps(payload)

    snapshots = [snapshot(100, 1700000000, "abc", "one", 20),
                 snapshot(30100, 1700000200, "abc", "one", 23),
                 snapshot(60100, 1700000230, "abc", "one", 1),
                 snapshot(100, 1700000240, "def", "one", 2),
                 snapshot(100, 1700000270, "abc", "two", 4)]
    head = ("ts_ms", "epoch", "category", "key", "value", "msg")
    (root / "PI.CSV").write_bytes(_csv_bytes(head, snapshots))
    (copied / "PI.CSV.gz").write_bytes(gzip.compress(_csv_bytes(head, snapshots[:2])))
    probes = [
        dict(event="health", epoch=1700000000, monotonic=10, boot_id="one", record_id="first", load=[1, 2, 3]),
        dict(event="health", epoch=1700000100, monotonic=20, boot_id="one", record_id="second"),
        dict(event="condition_probe", epoch=1700000100, monotonic=21, boot_id="one",
             result={"throttled": {"value": 0}, "temperature": {"value": 43}}),
    ]
    (root / "host-health.jsonl.gz").write_bytes(gzip.compress(_jsonl(probes)))
    evidence = load_evidence(root)
    assert evidence["all_traces"].empty
    assert evidence["pi"]["status"] == "available"
    assert evidence["pi"]["snapshot_count"] == 5
    epochs = evidence["pi"]["counter_epochs"]
    assert len(epochs) == 4
    first, reset = [epoch for epoch in epochs if epoch["session"] == "abc" and epoch["boot_id"] == "one"]
    assert first["counters"]["dropped_events"] == {"first": 20, "last": 23, "samples": 2, "increase": 3}
    assert reset["reset_or_rollback_counters"] == ["dropped_events", "restarts"]
    assert reset["counters"]["dropped_events"]["increase"] is None
    assert evidence["pi"]["host_event_counts"] == {"health": 2, "condition_probe": 1}
    assert evidence["pi"]["host_records"][2]["throttled"]["value"] == 0
    assert {step["basis"] for step in evidence["pi"]["clock_steps"]} == {"pi_snapshot", "host_health"}


def test_pooled_receipt_window_and_gap_coverage_keep_original_cohorts(tmp_path):
    _recording(tmp_path, "a", [(0, _build()), (999, _lt(999, 1, "T")),
               (1000, _lt(1000, 2, "K")), (2000, _lt(2000, 1, "P")),
               (3000, _lt(3000, 3, "T"))], {"session": "earlier", "segment": 1})
    _recording(tmp_path, "b", [(10000, _build(git="another-build")), (10000, _lt(10000, 1, "T")),
               (11000, _lt(11000, 1, "P")), (12000, _lt(12000, 2, "K")),
               (20000, _lt(20000, 2, "P"))], {"session": "later", "segment": 1})
    evidence = _pooled(tmp_path, policy="verified")

    coverage = evidence["coverage"]
    assert coverage["pooled"]
    assert coverage["status"] == "available"
    assert coverage["trace_records"] == 6
    assert coverage["channels"] == {"IR tick": 2, "IR tock": 2, "PPS trace": 2}
    assert coverage["distinct_recorded_identities"] == 2
    assert coverage["assumed_trace_records"] == 0
    assert coverage["observed_receipt_minutes"] == pytest.approx(4 / 60)
    assert [gap["duration_seconds"] for gap in coverage["receipt_gaps"]] == [7, 8]
    assert evidence["traces"]["cohort"].unique().tolist() == coverage["contributing_cohorts"]
    assert evidence["traces"]["session"].tolist() == ["earlier"] * 3 + ["later"] * 3
    assert [row["inferred_missing"] for row in evidence["continuity"]] == [0, 0, 0, 0]
    assert [row["records"] for row in evidence["statistics"]] == [2, 2, 2]
    json.dumps({key: value for key, value in evidence.items()
                if key not in ("traces", "all_traces")}, allow_nan=False)
    with pytest.raises(ValueError, match="same-build assertion conflicts"):
        _pooled(tmp_path, policy="assert")


@pytest.mark.parametrize("seam,expected", [
    ("rotation", "rotation_and_trace_sequence"),
    ("journal_resume", "journal_cursor"),
    ("journal_generation_change", None),
    ("ambiguous_shutdown", None),
])
def test_verified_carry_across_recording_seams(tmp_path, seam, expected):
    manifest = {"session": "same", "contract": {"cfg": {"nhz": "16000000"}}}
    left = dict(manifest, segment=1, closed_reason="rotation" if seam == "rotation" else "shutdown")
    right = dict(manifest, segment=2)
    if seam.startswith("journal"):
        cursor = dict(identity="journal", boot="boot", origin=1, generation=2,
                      counters={key: 0 for key in ("restarts", "receiver_queue_drops", "swing_missing", "pps_missing")})
        left["nano_cursor"] = dict(cursor, id=500, previous_seq={"CPS": 40, "CSW": 20})
        right["nano_cursor"] = dict(cursor, id=1000, previous_seq={"CPS": 50, "CSW": 25})
        if seam == "journal_generation_change":
            right["nano_cursor"]["generation"] += 1
    _recording(tmp_path, "a", [(0, _build()), (1000, _lt(1000, 10, "T")),
               (1500, _lt(1500, 25, "P"))], left)
    _recording(tmp_path, "b", [(2000, _lt(2000, 11, "K")),
               (2500, _lt(2500, 26, "P"))], right)

    evidence = _pooled(tmp_path, start=1_700_000_002, policy="verified")
    segment, = evidence["coverage"]["segments"]
    if expected:
        assert segment["selected_trace_records"] == 2
        assert segment["identity_basis"] == "verified_recording_boundary"
        assert segment["identity_evidence"]["proof"] == expected
        assert evidence["traces"]["nominal_hz"].tolist() == [16_000_000, 16_000_000]
    else:
        assert not segment["selected_trace_records"]
        assert segment["identity"] is None


def test_manifest_and_matched_raw_build_evidence_preserve_known_exclusions(tmp_path):
    build = _build().split(",", 2)[2]
    rows = [(3000, _lt(3000, 1, "P")), (4000, _lt(4000, 2, "P"))]
    _recording(tmp_path, "a", rows,
               {"session": "manifest", "capture_timing": {"firmware_build": build, "nominal_hz": 16000000}})
    _recording(tmp_path, "b", [(2000, _build()), *rows], sts_rows=rows)
    _recording(tmp_path, "c", [(2000, _build("0008", "spike")),
               (3000, _lt(3000, 1, "P", latency=210))])
    _recording(tmp_path, "d", [(2000, _build("0000", "disabled")), *rows])
    _recording(tmp_path, "e", rows)

    evidence = _pooled(tmp_path)
    assert evidence["coverage"]["trace_records"] == 4
    assert evidence["coverage"]["distinct_recorded_identities"] == 3
    assert evidence["coverage"]["assumed_trace_records"] == 0
    assert evidence["coverage"]["excluded_trace_records"] == 5
    assert evidence["traces"]["identity_basis"].tolist() == ["recording_manifest"] * 2 + ["raw_build_id"] * 2
    assert Counter(evidence["all_traces"]["mode"]) == {
        "every_event": 4, "spike_only": 1, "disabled": 2, "unknown": 2,
    }


@pytest.mark.parametrize("policy,expected_basis", [
    ("assume", "assumed_same_build"), ("assert", "user_asserted_same_build"), ("verified", "unknown"),
])
def test_single_build_can_be_assumed_for_ordinary_traces_with_unobserved_identity(tmp_path, policy, expected_basis):
    _recording(tmp_path, "a", [(1000, _build()), (2000, _lt(2000, 1, "T"))])
    _recording(tmp_path, "b", [(3000, _lt(3000, 10, "K"))])
    _recording(tmp_path, "c", [(4000, _lt(4000, 20, "P", latency=220))])

    evidence = _pooled(tmp_path, policy=policy)
    assert evidence["all_traces"]["identity_basis"].tolist() == ["sts_build_id", expected_basis, "unknown"]
    assert evidence["coverage"]["assumed_trace_records"] == (policy != "verified")


def test_unidentified_build_needs_positive_every_event_mode_evidence(tmp_path):
    _recording(tmp_path, "a", [
        (1000, _lt(1000, 1, "T")), (5000, _lts(5000, tick=(63,))),
        (6000, _lt(6000, 2, "K")), (7000, _lt(7000, 1, "P", latency=225)),
        (10000, _lts(10000, tock=(63,), pps=(225,))),
    ])
    _recording(tmp_path, "b", [
        (1000, _lt(1000, 1, "P", latency=225)), (5000, _lts(5000, pps=(63, 225))),
        (6000, _lt(6000, 3, "P", latency=225)), (10000, _lts(10000, pps=(63, 225))),
    ])
    _recording(tmp_path, "c", [(3000, _lt(3000, 10, "K"))])

    evidence = _pooled(tmp_path)
    assert evidence["traces"]["identity_basis"].tolist() == ["observed_every_event_mode"] * 3
    assert evidence["coverage"]["builds"] == []
    assert evidence["coverage"]["segments"][1]["mode_evidence"] == "spike_count_matches"
    assert evidence["coverage"]["segments"][2]["selected_trace_records"] == 0
    assert evidence["summaries"]["fully_reconciled_summaries"] == 1
    assert {row["cohort"] for row in evidence["summaries"]["windows"]} == set(evidence["traces"]["cohort"])


def test_closing_manifest_identity_does_not_backfill_across_a_detected_reset(tmp_path):
    build = _build().split(",", 2)[2]
    _recording(tmp_path, "segment", [(0, _build("0008", "spike")), (1000, _lt(5000, 25, "P", latency=220)),
               (2000, _status("Begin setup() ...")), (3000, _lt(1000, 1, "P"))],
               {"capture_timing": {"firmware_build": build}})

    evidence = _pooled(tmp_path, policy="verified")
    assert evidence["traces"].empty
    assert evidence["all_traces"]["mode"].tolist() == ["spike_only", "unknown"]


def test_different_raw_and_sts_builds_at_matching_capture_anchor_are_retained_as_conflict(tmp_path):
    captures = [(2000, _lt(2000, 1, "T")), (3000, _lt(3000, 2, "K"))]
    _recording(tmp_path, "paired", [(1000, _build("0008", "raw-spike-build")), *captures],
               sts_rows=[(1000, _build()), *captures])

    evidence = _pooled(tmp_path)
    assert evidence["traces"].empty
    segment, = evidence["coverage"]["segments"]
    assert segment["identity_basis"] == "conflicting_build_markers"
    assert evidence["coverage"]["distinct_recorded_identities"] == 2
    conflicts = segment["conflicting_builds"]
    assert {row["identity"]["mode"] for row in conflicts} == {"every_event", "spike_only"}
    assert conflicts[0]["evidence"]["source"].endswith("/STS.CSV")
    assert conflicts[1]["evidence"]["source"].endswith("/RAW.jsonl")
    with pytest.raises(ValueError, match="same-build assertion conflicts"):
        _pooled(tmp_path, policy="assert")
