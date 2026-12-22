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
