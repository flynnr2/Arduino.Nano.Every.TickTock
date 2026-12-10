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
