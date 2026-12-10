"""Verify the versioned receiver CSV against synthetic wire measurements."""
from __future__ import annotations

import csv
import json
from itertools import islice
from pathlib import Path
import runpy
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Raspberry.Pi"))

from pendulum_pi.config import Settings
from pendulum_pi.protocol import CSW_FIELDS, CPS_FIELDS, EXPECTED_CFG, decode
from pendulum_pi.measurement_csv import recorded_wire_columns
from pendulum_pi.recording import DIAG_FIELDS, PCPS_FIELDS, PCSW_FIELDS, STS_FIELDS, Recorder

ARCHIVE = Path(__file__).parent / "fixtures" / "csv-reference"


def archived_rows(name, count=20):
    with (ARCHIVE / name).open(newline="") as stream:
        return list(islice(csv.DictReader(stream), count))


def test_versioned_header_fields():
    assert PCSW_FIELDS == ("receipt_utc,receipt_mono_ms,seq,edge0_tick,edge1_tick,edge2_tick,"
                           "edge3_tick,edge4_tick,drop_ir,drop_swing,temperature_C,humidity_pct,pressure_hPa").split(',')
    assert PCPS_FIELDS == ("receipt_utc,receipt_mono_ms,seq,edge_tick,pps_state_before,holdover_age_ms,"
                           "cap16,latency16,now32,drop_pps,temperature_C,humidity_pct,pressure_hPa,"
                           "pps_utc,pps_utc_source").split(',')


@pytest.mark.parametrize("filename,fields", [("PCSW.CSV", PCSW_FIELDS), ("PCPS.CSV", PCPS_FIELDS)])
def test_laptop_measurement_headers_match_pi(filename, fields):
    laptop = runpy.run_path(str(ROOT / "tools/nano_capture.py"))
    assert laptop["HEADERS"][filename] == list(fields)


def test_pps_projection_accepts_pre_utc_measurement_headers():
    legacy = PCPS_FIELDS[:-2]
    assert recorded_wire_columns("CPS", legacy) == recorded_wire_columns("CPS", PCPS_FIELDS)
    with pytest.raises(ValueError, match="Unexpected CPS measurement CSV header"):
        recorded_wire_columns("CPS", PCPS_FIELDS[:-1])


def test_status_and_host_diagnostics_keep_existing_shapes():
    assert list(STS_FIELDS) == ["ts_ms", "raw"]
    assert list(DIAG_FIELDS) == ["ts_ms", "epoch", "category", "key", "value", "msg"]


@pytest.fixture
def recorded_archive(tmp_path):
    settings = Settings(data_dir=tmp_path / "logs", runtime_dir=tmp_path / "runtime", min_free_mb=0)
    recorder = Recorder(settings)
    recorder.start("compatibility-test", {"cfg": dict(EXPECTED_CFG, nhz="16000000", fw="test")})
    rows_by_tag = {}
    try:
        for tag, filename, fields in [("CPS", "PCPS.CSV", CPS_FIELDS), ("CSW", "PCSW.CSV", CSW_FIELDS)]:
            rows_by_tag[tag] = archived_rows(filename)
            for index, source in enumerate(rows_by_tag[tag]):
                raw = (tag + "," + ",".join(source[name] for name in fields) + "\n").encode("ascii")
                record = decode(raw)
                environment = {key: float(source[key]) for key in ("temperature_C", "humidity_pct", "pressure_hPa")}
                mono = recorder.origin + index + .0001
                recorder.raw(raw, mono, 1790424000.125)
                recorder.capture(tag, record.values, environment, mono, 1790424000.125)
    finally:
        recorder.close()
    segments = list(settings.data_dir.glob("*/segment-*/PCSW.CSV"))
    assert len(segments) == 1
    return segments[0].parent, rows_by_tag


@pytest.mark.parametrize("tag,filename,fields", [("CSW", "PCSW.CSV", CSW_FIELDS), ("CPS", "PCPS.CSV", CPS_FIELDS)])
def test_archived_capture_fields_round_trip_without_retiming(recorded_archive, tag, filename, fields):
    directory, rows_by_tag = recorded_archive
    with (directory / filename).open(newline="") as stream:
        actual = list(csv.DictReader(stream))
    expected = rows_by_tag[tag]
    assert len(actual) == len(expected)
    columns = recorded_wire_columns(tag, actual[0])
    for index, (written, source) in enumerate(zip(actual, expected)):
        assert {key: written[name] for key, name in columns.items()} == {key: source[key] for key in columns}
        assert written["receipt_utc"] == "2026-09-26T12:00:00.125000Z"
        assert written["receipt_mono_ms"] == str(index * 1000)
        for key in ("temperature_C", "humidity_pct", "pressure_hPa"):
            if source[key].lower() == "nan":
                assert written[key] in {"", "nan"}
            else:
                assert float(written[key]) == pytest.approx(float(source[key]))
        if tag == "CSW":
            assert set(("adj_diag", "adj_comp_diag", "drop_pps")).isdisjoint(written)
        else:
            assert written["pps_utc"] == written["pps_utc_source"] == ""
    manifest = json.loads((directory / "manifest.json").read_text())
    assert manifest["measurement_schema"] == "pendulum-measurement-csv.v1"
    assert manifest["capture_timing"]["counter_bits"] == 32


def test_receiver_csvs_load_in_existing_analysis(recorded_archive):
    pytest.importorskip("numpy", reason="offline analysis compatibility needs the root analysis environment")
    pytest.importorskip("pandas")
    from pendulum_analysis.load import load_csv

    directory, rows_by_tag = recorded_archive
    loaded = load_csv(directory / "PCSW.CSV")
    assert loaded.validation["ok"]
    assert loaded.validation["original_columns"] == list(PCSW_FIELDS)
    assert len(loaded.data) == len(rows_by_tag["CSW"])
    assert any("aligned gps_status from sibling PCPS.CSV" in warning for warning in loaded.warnings)



def test_versioned_recording_matches_original_raw_receipts(recorded_archive):
    from pendulum_pi.response_sources import descriptors, read_source
    from pendulum_pi.rebuild import legacy_inputs

    directory, by_tag = recorded_archive
    root = directory.parents[1]
    identity = directory.relative_to(root).as_posix()
    info = json.loads((directory / "manifest.json").read_text())
    records, _ = read_source(identity, descriptors([root], identity, info, {}))
    rebuilt = [row for row, _ in legacy_inputs([root], identity, info)]
    assert len(records) == len(rebuilt) == sum(map(len, by_tag.values()))
    assert {r["raw_epoch"] for r in records} == {1790424000.125}
    assert {r["epoch"] for r in rebuilt} == {1790424000.125}
    assert tuple(records[0]["values"]) == tuple(int(by_tag["CPS"][0][key]) for key in CPS_FIELDS)
