"""Synthetic, independently sealed PPS windows with a midnight boundary."""
import csv
import hashlib
import json
import re

import pandas as pd
import pytest

from pendulum_analysis.review.daily_acquisition import build_acquisition_daily


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))


def fingerprint(path):
    return {"sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def timing_images(html):
    panels = re.findall(r'<section\b[^>]*id="panel-([\w-]+)"[^>]*>(.*?)</section>', html, re.S)
    return {tab: re.findall(r'<img\s+[^>]*src="diagnostics/plots/([^"]+)"', panel)
            for tab, panel in panels}


def fixture(run, *, wrong_sequence=False, consecutive=False, counter_coordinates=False):
    panel = dict(id="part-0001", session="synthetic", counts={"CPS": 4}, segments=[1], coverage={})
    save(run / "selection-audit.json", dict(pps_panels=[panel], requested_start_utc="1970-01-01T00:00:00Z",
                                            requested_end_utc_exclusive="1970-01-03T04:00:00Z"))
    folder = run / "pps_analysis/part-0001"
    intervals = folder / "csv/intervals.csv.gz"
    intervals.parent.mkdir(parents=True)
    ids = dict(source_row=list(range(2, 6)), seq=list(range(10, 14)))
    frame = pd.DataFrame(dict(**ids, frequency_valid=[True, True, consecutive, True],
                              frequency_offset_cycles=[2, 5, 7 if consecutive else 99, 10],
                              reconstruction_consistent=[True, False, True, True],
                              latency16=[50, 100, 70, 150], gps_status=[2, 2, 1, 1]))
    if counter_coordinates:
        frame = frame.assign(edge_tcb0=[10, 20, 30, 40], cap16=[50, 60, 70, 80])
    frame.to_csv(intervals, index=False)
    receipt = run / "parts/part-0001/window/PCPS_provenance.csv"
    receipt.parent.mkdir(parents=True)
    if wrong_sequence:
        ids["seq"][0] = 1
    pd.DataFrame(dict(**ids, selection_epoch=[86399, 86400, 86401 if consecutive else 172799, 172800],
                      source_session="synthetic", utc_basis="recorded")).to_csv(receipt, index=False)
    seal = folder / "report-reuse.json"
    request = dict(identity=panel, package="pps", inputs={receipt.name: fingerprint(receipt)})
    if consecutive:
        request["settings"] = {"config": {"nominal_hz": 16_000_000}}
    save(seal, dict(request=request, outputs={"csv/intervals.csv.gz": fingerprint(intervals)}))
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
    fixture(tmp_path, consecutive=True)
    out = tmp_path / "out"
    build_acquisition_daily(tmp_path, out)
    allan, = pd.read_csv(out / "diagnostics/pps_allan_contributions.csv").to_dict("records")
    assert (allan["first_source_row"], allan["last_source_row"], allan["samples"]) == (3, 4, 2)
    assert (out / "diagnostics/plots/pps_allan.png").is_file()


def test_wrap_charts_fall_back_to_sealed_pps_coordinates(tmp_path):
    fixture(tmp_path, counter_coordinates=True)
    out = tmp_path / "out"
    build_acquisition_daily(tmp_path, out)
    images = timing_images((out / "report.html").read_text())
    assert set(images["tcb0-wraps"]) == {"pps_oscillator_latency.png", "pps_oscillator_wrap_phase.png"}
    assert "pps_local_phase.png" in images["pps"]
    assert images["ir-pps"] == images["ir-oscillator"] == []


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
    fixture(tmp_path, consecutive=True, counter_coordinates=True)
    nominal_hz = 16_000_000
    sources = tmp_path / "sources/synthetic"
    for number, start in enumerate((86400, 90000), 1):
        segment = sources / f"segment-{number:06d}"
        segment.mkdir(parents=True)
        with (segment / "STS.CSV").open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("ts_ms", "epoch", "raw"))
            writer.writerow((0, start - 1, "STS,PROGRESS_UPDATE,build_id,git=abc123,dirty=0,flags=0018"))
            writer.writerow((1, start - 1, f"STS,PROGRESS_UPDATE,cfg,nhz={nominal_hz}"))
            # PPS captures are one second apart. IR captures bracket the middle PPS
            # and both IR sides have close, away-from-wrap matches in this run.
            captures = [(0, "P", 1, 40), (3000, "T", 1, 40),
                        (nominal_hz - 400, "K", 2, 100), (nominal_hz, "P", 2, 40),
                        (nominal_hz + 700, "T", 3, 170),
                        (2 * nominal_hz - 400, "K", 4, 40), (2 * nominal_hz, "P", 3, 40)]
            if number == 1:
                captures = [(-nominal_hz, "P", 0, 40), *captures, (86400 * nominal_hz, "P", 4, 40)]
            for index, (offset, edge, sequence, latency) in enumerate(captures, 1):
                timer = 2 if edge == "P" else 1
                receipt_epoch = start + offset / nominal_hz
                uptime_ms = round((receipt_epoch - start + 2) * 1000)
                counter = (65_530 + offset) % (2 ** 32)
                local = index * 3000
                writer.writerow((uptime_ms, receipt_epoch, f"STS,PROGRESS_UPDATE,LT,m={uptime_ms},"
                                 f"s={sequence},t={timer},e={edge},x={counter},l={latency},"
                                 f"c={local},n={local + latency}"))
    segment = sources / "segment-000001"
    with (segment / "PI.CSV").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("ts_ms", "epoch", "category", "key", "value", "msg"))
        for i, epoch in enumerate([86399, 86400, 172800]):
            writer.writerow((1000*i, epoch, "health", "snapshot", "", '{"transport":{"queued":1}}'))
    out = tmp_path / "out"
    build_acquisition_daily(tmp_path, out)
    html = (out / "report.html").read_text()
    evidence = json.loads((out / "diagnostics/evidence.json").read_text())
    coverage = evidence["coverage"]
    assert coverage["trace_records"] == 14
    assert coverage["channels"] == {"IR tick": 4, "IR tock": 4, "PPS trace": 6}
    assert len(coverage["contributing_cohorts"]) == 2
    assert coverage["build_identity_policy"] == "assume"
    assert evidence["pi"]["snapshot_count"] == 1
    assert '<h1>Acquisition System Diagnostics</h1>' in html
    assert 'data:image' not in html
    tab_order = ["tcb0-wraps", "ir-pps", "pps", "ir-oscillator"]
    tabs = re.findall(r'role="tab" id="tab-([\w-]+)"[^>]*aria-selected="([^"]+)"', html)
    assert tabs == list(zip(tab_order, ["true", "false", "false", "false"], strict=True))
    panel_tags = re.findall(r'<section\b[^>]*role="tabpanel"[^>]*>', html)
    assert [" hidden" in tag for tag in panel_tags] == [False, True, True, True]
    assert html.index('id="diagnostic-overview"') < html.index('role="tablist"')
    assert html.index('id="trace-builds"') < html.index('role="tablist"')
    assert "abc123" in html[html.index('id="trace-builds"'):html.index('role="tablist"')]
    images = timing_images(html)
    assert list(images) == tab_order
    assert set(images["tcb0-wraps"]) == {"capture_latency.png", "capture_wrap_phase.png"}
    assert set(images["ir-pps"]) == {"capture_edge_separation.png", "ir_pps_phase.png",
                                    "ir_pps_phase_density.png", "ir_pps_close_arrivals.png"}
    assert set(images["pps"]) == {"pps_frequency.png", "pps_frequency_distribution.png",
                                 "pps_allan.png", "pps_local_phase.png"}
    assert images["ir-oscillator"] == ["ir_local_phase.png"]
    ir_panel_start = html.index('id="panel-ir-oscillator"')
    ir_panel_end = html.index("</section>", ir_panel_start)
    assert 'id="ir-trace-continuity"' in html[ir_panel_start:ir_panel_end]
    for name in {image for names in images.values() for image in names}:
        assert html.count(f'src="diagnostics/plots/{name}"') == 1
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
