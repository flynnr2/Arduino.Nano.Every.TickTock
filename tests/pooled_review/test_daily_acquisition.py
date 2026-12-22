"""Synthetic, independently sealed PPS windows with a midnight boundary."""
import hashlib
import json

import pandas as pd
import pytest

from pendulum_analysis.review.daily_acquisition import build_acquisition_daily


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))


def fingerprint(path):
    return {"sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def fixture(run, *, wrong_sequence=False):
    panel = dict(id="part-0001", session="synthetic", counts={"CPS": 4}, segments=[1], coverage={})
    save(run / "selection-audit.json", dict(pps_panels=[panel], requested_start_utc="1970-01-01T00:00:00Z",
                                            requested_end_utc_exclusive="1970-01-03T04:00:00Z"))
    folder = run / "pps_analysis/part-0001"
    intervals = folder / "csv/intervals.csv.gz"
    intervals.parent.mkdir(parents=True)
    ids = dict(source_row=list(range(2, 6)), seq=list(range(10, 14)))
    pd.DataFrame(dict(**ids, frequency_valid=[True, True, False, True], frequency_offset_cycles=[2, 5, 99, 10],
                      reconstruction_consistent=[True, False, True, True],
                      latency16=[50, 100, 70, 150], gps_status=[2, 2, 1, 1])).to_csv(intervals, index=False)
    receipt = run / "parts/part-0001/window/PCPS_provenance.csv"
    receipt.parent.mkdir(parents=True)
    if wrong_sequence:
        ids["seq"][0] = 1
    pd.DataFrame(dict(**ids, selection_epoch=[86399, 86400, 172799, 172800],
                      source_session="synthetic", utc_basis="recorded")).to_csv(receipt, index=False)
    seal = folder / "report-reuse.json"
    save(seal, dict(request=dict(identity=panel, package="pps", inputs={receipt.name: fingerprint(receipt)}),
                    outputs={"csv/intervals.csv.gz": fingerprint(intervals)}))
    save(run / "analysis-reuse.json", dict(reports=[dict(panel=panel["id"], package="pps",
                                                          seal_sha256=fingerprint(seal)["sha256"])]))
    return receipt


def test_previous_complete_day_and_explicit_window(tmp_path):
    fixture(tmp_path)
    out = tmp_path / "out"
    result = build_acquisition_daily(tmp_path, out)
    assert result == json.loads((out / "acquisition-daily.json").read_text())
    assert 'href="acquisition-daily.json"' in (out / "report.html").read_text()
    panel, = result["panels"]
    assert result["captures"] == panel["captures"] == 2
    assert panel["eligible"] == 1 and panel["mean_offset_cycles"] == 5
    assert panel["gps_locked"] == panel["latency_observed"] == 1
    assert panel["max_latency_cycles"] == 70
    assert panel["receipt_basis"] == {"recorded": 2}
    assert build_acquisition_daily(tmp_path, out, start_epoch=0, end_epoch=86400)["captures"] == 1
    assert build_acquisition_daily(tmp_path, out, start_epoch=0, end_epoch=1)["panels"] == []
    assert build_acquisition_daily(tmp_path, out, start_epoch=-1, end_epoch=1)["start_utc"].startswith("1969")
    with pytest.raises(ValueError, match="window"):
        build_acquisition_daily(tmp_path, out, start_epoch=-5, end_epoch=-1)


def test_checks_row_identity_and_fingerprint(tmp_path):
    receipt = fixture(tmp_path, wrong_sequence=True)
    with pytest.raises(ValueError, match="identity"):
        build_acquisition_daily(tmp_path, tmp_path / "out")
    receipt.write_text("changed")
    with pytest.raises(ValueError, match="fingerprint"):
        build_acquisition_daily(tmp_path, tmp_path / "out")


def test_allan_uses_only_consecutive_eligible_intervals_in_day(tmp_path):
    receipt = fixture(tmp_path)
    witness = pd.read_csv(receipt)
    witness.loc[2, "selection_epoch"] = 86401
    witness.to_csv(receipt, index=False)
    folder = tmp_path / "pps_analysis/part-0001"
    intervals = folder / "csv/intervals.csv.gz"
    frame = pd.read_csv(intervals)
    frame.loc[2, ["frequency_valid", "frequency_offset_cycles"]] = True, 7
    frame.to_csv(intervals, index=False)
    seal_path = folder / "report-reuse.json"
    seal = json.loads(seal_path.read_text())
    seal["request"]["inputs"][receipt.name] = fingerprint(receipt)
    seal["request"]["settings"] = {"config": {"nominal_hz": 16_000_000}}
    seal["outputs"]["csv/intervals.csv.gz"] = fingerprint(intervals)
    save(seal_path, seal)
    reuse_path = tmp_path / "analysis-reuse.json"
    reuse = json.loads(reuse_path.read_text())
    reuse["reports"][0]["seal_sha256"] = fingerprint(seal_path)["sha256"]
    save(reuse_path, reuse)
    out = tmp_path / "out"
    build_acquisition_daily(tmp_path, out)
    allan, = pd.read_csv(out / "diagnostics/pps_allan_contributions.csv").to_dict("records")
    assert (allan["first_source_row"], allan["last_source_row"], allan["samples"]) == (3, 4, 2)
    assert (out / "diagnostics/plots/pps_allan.png").is_file()


def test_skips_nonoverlapping_sealed_panels(tmp_path):
    fixture(tmp_path)
    audit_path = tmp_path / "selection-audit.json"
    audit = json.loads(audit_path.read_text())
    panel = audit["pps_panels"][0]
    # An older audited panel's interval and receipt exports need not be opened.
    older = dict(panel, id="part-0002", session="older", coverage={"CPS": {
        "first_receipt_utc": "1970-01-01T00:00:00Z", "last_receipt_utc": "1970-01-01T01:00:00Z"}})
    audit["pps_panels"].append(older)
    save(audit_path, audit)
    seal = tmp_path / "pps_analysis/part-0002/report-reuse.json"
    save(seal, dict(request=dict(identity=older, package="pps")))
    reuse_path = tmp_path / "analysis-reuse.json"
    reuse = json.loads(reuse_path.read_text())
    reuse["reports"].append(dict(panel=older["id"], package="pps", seal_sha256=fingerprint(seal)["sha256"]))
    save(reuse_path, reuse)
    result = build_acquisition_daily(tmp_path, tmp_path / "out")
    assert result["start_utc"] == "1970-01-02T00:00:00+00:00"
    assert [row["panel"] for row in result["panels"]] == ["part-0001"]


def test_windowed_standard_diagnostics(tmp_path):
    import csv
    import re

    fixture(tmp_path)
    # Bind counter coordinates to the native output and audit seals.
    folder = tmp_path / "pps_analysis/part-0001"
    interval_path = folder / "csv/intervals.csv.gz"
    data = pd.read_csv(interval_path).assign(edge_tcb0=[10, 20, 30, 40], cap16=[50, 60, 70, 80])
    data.to_csv(interval_path, index=False)
    seal_path = folder / "report-reuse.json"
    seal = json.loads(seal_path.read_text())
    seal["outputs"]["csv/intervals.csv.gz"] = fingerprint(interval_path)
    save(seal_path, seal)
    reuse_path = tmp_path / "analysis-reuse.json"
    reuse = json.loads(reuse_path.read_text())
    reuse["reports"][0]["seal_sha256"] = fingerprint(seal_path)["sha256"]
    save(reuse_path, reuse)
    segment = tmp_path / "sources/synthetic/segment-000001"
    segment.mkdir(parents=True)
    with (segment / "STS.CSV").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("ts_ms", "epoch", "raw"))
        writer.writerow((0, 86399, "STS,PROGRESS_UPDATE,build_id,git=abc123,dirty=0,flags=0018"))
        writer.writerow((1, 86399, "STS,PROGRESS_UPDATE,cfg,nhz=16000000"))
        for i, (epoch, edge) in enumerate([(86399, "P"), (86400, "P"), (86401, "T"),
                                            (86402, "K"), (86403, "P"), (172800, "P")], 1):
            timer = 2 if edge == "P" else 1
            writer.writerow((100*i, epoch, f"STS,PROGRESS_UPDATE,LT,m={100*i},s={i},t={timer},e={edge},"
                             f"x={i*3000},l=40,c={i*3000},n={i*3000+40}"))
    with (segment / "PI.CSV").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("ts_ms", "epoch", "category", "key", "value", "msg"))
        for i, epoch in enumerate([86399, 86400, 172800]):
            writer.writerow((1000*i, epoch, "health", "snapshot", "", '{"transport":{"queued":1}}'))
    out = tmp_path / "out"
    build_acquisition_daily(tmp_path, out)
    html = (out / "report.html").read_text()
    evidence = json.loads((out / "diagnostics/evidence.json").read_text())
    assert evidence["coverage"]["trace_records"] == 4
    assert evidence["pi"]["snapshot_count"] == 1
    assert '<h1>Acquisition System Diagnostics</h1>' in html
    assert (out / "diagnostics/pps_oscillator_plot_counts.csv").is_file()
    assert 'data:image' not in html
    assert len(re.findall('role="tabpanel"', html)) == 3
    for panel in re.findall(r'<section class="panel".*?</section>', html, re.S):
        assert "<img " in panel
    for path in re.findall(r'(?:href|src)="([^"#]+)"', html):
        assert (out / path).is_file(), path


def test_inventory_limits_segments_and_verifies_snapshots(tmp_path):
    from pendulum_analysis.review.daily_acquisition_views import _evidence

    fixture(tmp_path)
    paths = []
    records = []
    for day in (1, 2):
        folder = tmp_path / "pi-snapshot-sources" / str(day)
        manifest = folder / "manifest.json"
        save(manifest, {"min_record_utc": f"1970-01-0{day}T01:00:00Z",
                        "max_record_utc": f"1970-01-0{day}T02:00:00Z"})
        pi = folder / "PI.CSV"
        pi.write_text("ts_ms,epoch,category,key,value,msg\n")
        record = dict(path=str(pi.relative_to(tmp_path)), manifest_path=str(manifest.relative_to(tmp_path)),
                      sha256=fingerprint(pi)["sha256"], manifest_sha256=fingerprint(manifest)["sha256"])
        paths.extend([record["path"], record["manifest_path"]])
        records.append(record)
    save(tmp_path / "trace-cohort-inventory.json", {"diagnostic_sources": paths})
    save(tmp_path / "pi-snapshot-inventory.json", {"files": records})
    bounds = dict(start_utc="1970-01-02T00:00:00Z", end_utc_exclusive="1970-01-03T00:00:00Z")
    (tmp_path / records[0]["path"]).write_text("unused older data")
    evidence = _evidence(tmp_path, bounds)
    assert len(evidence["sources"]) == 2
    (tmp_path / records[1]["path"]).write_text("changed in-window source")
    with pytest.raises(ValueError, match="fingerprint"):
        _evidence(tmp_path, bounds)
