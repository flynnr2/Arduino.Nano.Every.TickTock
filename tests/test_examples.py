"""Exercise the public capture examples through their production entry points."""

import csv
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from pendulum_analysis.cli import main
from pendulum_analysis.operator_context import load_operator_context, load_station_reference
from tools.nano_capture import PCPS_FIELDS, PCSW_FIELDS


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
RECORDING = EXAMPLES / "synthetic"
OPERATOR_CONTEXT = EXAMPLES / "operator-context.json"
DIAGNOSTICS = ("cap16", "latency16", "now32")


def read_rows(path, expected_fields):
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == expected_fields
        rows = list(reader)
    assert rows
    assert all(None not in row and None not in row.values() for row in rows)
    return rows


@pytest.mark.parametrize(
    ("path", "diagnostics", "labelled_rows"),
    [
        (RECORDING / "PCPS.CSV", True, []),
        (EXAMPLES / "csv-formats/pcps-production-gnss.csv", True, [0, 2]),
        (EXAMPLES / "csv-formats/pcps-compact-gnss.csv", False, [0, 2]),
        (EXAMPLES / "csv-formats/pcps-compact-pps-only.csv", False, []),
    ],
)
def test_example_pps_csv_formats(path, diagnostics, labelled_rows):
    rows = read_rows(path, PCPS_FIELDS)
    assert all(bool(row[field]) == diagnostics for row in rows for field in DIAGNOSTICS)
    assert [index for index, row in enumerate(rows) if row["pps_utc"]] == labelled_rows
    for row in rows:
        if row["pps_utc"]:
            assert row["pps_utc_source"] == "nmea_rmc"
            label = datetime.fromisoformat(row["pps_utc"].replace("Z", "+00:00"))
            assert label.utcoffset() == timedelta(0)
            assert label.microsecond == 0
        else:
            assert row["pps_utc_source"] == ""


def test_example_station_reference():
    reference = load_station_reference(EXAMPLES / "station-reference.json")
    assert reference["source"] == "operator-declared"
    assert reference["notes"]


def test_example_report_cli(tmp_path):
    swings = read_rows(RECORDING / "PCSW.CSV", PCSW_FIELDS)
    context = load_operator_context(OPERATOR_CONTEXT)
    event, = context["events"]
    first_receipt = swings[0]["receipt_utc"].split(".")[0] + "Z"
    last_receipt = swings[-1]["receipt_utc"].split(".")[0] + "Z"
    assert first_receipt < event["receipt_utc"] < last_receipt

    out = tmp_path / "report"
    assert main([str(RECORDING), "--out", str(out),
                 "--operator-context", str(OPERATOR_CONTEXT)]) == 0
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary["complete"] is True
    assert summary["operator_context"] == context
    report = (out / "report.html").read_text(encoding="utf-8")
    assert "Operator recording context" in report
    assert event["event"] in report
