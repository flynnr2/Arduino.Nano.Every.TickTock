import json

import pandas as pd
import pytest

from pendulum_analysis.review.daily_swing import DAY, build_swing_daily
from pendulum_analysis.review.inputs import read_json, sha256
from .test_alignment import odd_anchor_pair


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return {"sha256": sha256(path)}


def native_run(run):
    panels, records = [], []
    settings = dict(profile="generic", nominal_hz=16_000_000, swing_period_s=2.)
    for pid, first in (("old", 2.), ("current", 8 * DAY + 2.)):
        panel = dict(session=pid, segments=[0], counts={"CSW": 2},
                     coverage={"CSW": dict(first_receipt_utc=first, last_receipt_utc=first + 2)})
        panels.append(dict(id=pid, **panel))
        root = run / "swing_analysis" / pid
        outputs, inputs = {}, {}
        if pid == "current":
            _, frame = odd_anchor_pair()
            frame = frame.assign(raw_valid=True, full_s=2., elapsed_cycles=[0, 32_000_000], phase15=[0, 1])
            path = root / "csv/swing_intervals.csv.gz"
            path.parent.mkdir(parents=True)
            frame.to_csv(path, index=False)
            outputs["csv/swing_intervals.csv.gz"] = {"sha256": sha256(path)}
            outputs["summary.json"] = write(root / "summary.json", dict(
                complete=True, settings=settings, panel_context=dict(session=pid)))
            path = run / "parts" / pid / "swing_input/PCSW_provenance.csv"
            path.parent.mkdir(parents=True)
            pd.DataFrame(dict(source_row=[2, 3], seq=[7, 8], selection_epoch=[first, first + 2],
                              utc_basis="recorded", source_session=pid, source_segment=0,
                              measurement_source_row=[2, 3])).to_csv(path, index=False)
            inputs[path.name] = {"sha256": sha256(path)}
        seal = write(root / "report-reuse.json", dict(outputs=outputs, request=dict(
            package="swing", identity=panel, settings=dict(config=settings), inputs=inputs)))
        records.append(dict(package="swing", panel=pid, seal_sha256=seal["sha256"]))
    write(run / "selection-audit.json", dict(requested_start_utc=0, requested_end_utc_exclusive=9*DAY+300,
                                              panels=panels, counts={"CSW": 4}))
    write(run / "analysis-reuse.json", dict(reports=records))
    write(run / "operating-regimes.json", dict(schema="pendulum-analysis-regimes.v1",
          regimes=[dict(id="original", start_utc="1970-01-01T00:00:00Z")]))
    write(run / "operator-context.json", dict(events=[]))


def test_compact_native_week_without_pooled_or_old_products(tmp_path):
    native_run(tmp_path)
    out = tmp_path / "daily"
    coverage = build_swing_daily(tmp_path, out)
    assert coverage["latest_day"] == "1970-01-09"
    assert coverage["recorded_rows"] == 2 and coverage["periods"] == 1
    history = read_json(out / "assets/daily-history.json")
    assert history["latest"] == history["days"][-1]
    assert history["latest"]["rate_s_day"] == 0.
    assert history["days"][0]["rate_s_day"] is None
    assert history["latest"]["by_regime"]["original"]["periods"] == 1
    assert "1970-01-09 GMT" in (out / "report.html").read_text()
    assert (out / "assets/daily-history.png").is_file()
    html = (out / "report.html").read_text()
    assert html.index('id="latest-day"') < html.index('id="assessment"')
    assert 'id="scope-picker" hidden' in html
    assert "Individual periods and swings" in html and "Data quality and source evidence" in html
    assert (out / "assets/charts/all/diagnostic_basis.json").is_file()
    observations = json.loads((out / "assets/observations.js").read_text().split("=", 1)[1].removesuffix(";\n"))
    assert [(p["id"], p["rows"]) for p in observations["parts"]] == [("current", 2)]
    assert not (out / "ranges").exists()
    again = build_swing_daily(tmp_path, out, previous=history)
    assert again["reused_days"] == 7
    receipt = tmp_path / "parts/current/swing_input/PCSW_provenance.csv"
    receipt.write_text(receipt.read_text() + "\n")
    with pytest.raises(ValueError, match="fingerprint"):
        build_swing_daily(tmp_path, out, previous=history)


def test_requested_empty_day_and_bounds(tmp_path):
    native_run(tmp_path)
    out = tmp_path / "selected"
    empty = build_swing_daily(tmp_path, out, start_epoch=DAY, end_epoch=2*DAY)
    assert empty["computed_days"] == 1 and empty["periods"] == 0 and not empty["panels"]
    assert read_json(out / "assets/daily-history.json")["latest"]["rate_s_day"] is None
    with pytest.raises(ValueError, match="complete GMT days"):
        build_swing_daily(tmp_path, out, start_epoch=1, end_epoch=DAY)


def test_first_week_keeps_pre_audit_calendar_days(tmp_path):
    native_run(tmp_path)
    audit_path = tmp_path / "selection-audit.json"
    audit = read_json(audit_path)
    audit["requested_start_utc"] = 2 * DAY + 1800
    write(audit_path, audit)
    build_swing_daily(tmp_path, tmp_path / "week")
    history = read_json(tmp_path / "week/assets/daily-history.json")
    assert len(history["days"]) == 7
    assert history["days"][0]["start_utc"] == 2 * DAY
    assert history["panels"][0]["recorded_rows_by_day"] == {"1970-01-09": 2}


def test_window_clocks_from_sealed_native_receiver(tmp_path):
    native_run(tmp_path)
    pid = "current"
    panel = dict(id=pid, session=pid, segments=[0], counts={"CPS": 3}, coverage={"CPS": dict(
        first_receipt_utc="1970-01-02T23:59:59Z", last_receipt_utc="1970-01-03T00:00:01Z")})
    audit = read_json(tmp_path / "selection-audit.json")
    write(tmp_path / "selection-audit.json", dict(audit, pps_panels=[panel]))
    folder = tmp_path / "pps_analysis" / pid
    source = folder / "csv/intervals.csv.gz"
    source.parent.mkdir(parents=True)
    ids = dict(source_row=[2, 3, 4], seq=[1, 2, 3])
    pd.DataFrame(dict(**ids, segment=0, elapsed_cycles=[0, 16_000_000, 32_000_000],
                      frequency_valid=True, frequency_offset_cycles=[100, 2, 4])).to_csv(source, index=False)
    receipt = tmp_path / "parts" / pid / "window/PCPS_provenance.csv"
    receipt.parent.mkdir()
    pd.DataFrame(dict(**ids, selection_epoch=[2 * DAY - 1, 2 * DAY, 2 * DAY + 1], utc_basis="recorded",
                      source_session=pid)).to_csv(receipt, index=False)
    seal = write(folder / "report-reuse.json", dict(request=dict(
        package="pps", identity=panel, settings=dict(config=dict(nominal_hz=16_000_000)),
        inputs={receipt.name: {"sha256": sha256(receipt)}}),
        outputs={"csv/intervals.csv.gz": {"sha256": sha256(source)}}))
    reports = read_json(tmp_path / "analysis-reuse.json")["reports"]
    reports.append(dict(package="pps", panel=pid, seal_sha256=seal["sha256"]))
    write(tmp_path / "analysis-reuse.json", dict(reports=reports))
    out = tmp_path / "week"
    build_swing_daily(tmp_path, out)
    clocks = read_json(out / "assets/clock-sources.json")
    assert [(row["captures"], row["mean_offset_cycles"]) for row in clocks] == [(2, 3.)]
    model = read_json(out / "assets/charts/all/selected_clock_environment_models.json")
    assert model["source"] == "selected native intervals"
