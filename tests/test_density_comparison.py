"""Verify that a declared clean period selects whole calibrated cycles."""
import json

import pandas as pd
import pytest

from pendulum_analysis.density_comparison import compare
from pendulum_analysis.suite.common import fingerprint


def test_clean_period_follows_recording_audit_or_explicit_station_reference(tmp_path):
    recording = tmp_path / 'recording'
    output = tmp_path / 'comparison'
    csv = recording / 'swing_analysis/csv'
    csv.mkdir(parents=True)
    (recording / 'swing_input').mkdir()
    receipt = pd.Timestamp('2001-02-03T12:00:00Z').timestamp()
    rows = list(range(45))
    pd.DataFrame(dict(
        source_row=rows, epoch=0, calibrated_valid=True,
        elapsed_cycles=[i * 32_000_000 for i in rows],
        temperature_C=20., humidity_pct=50., pressure_hPa=1000.,
    )).to_csv(csv / 'swing_intervals.csv.gz', index=False)
    pd.DataFrame(dict(
        cycle=range(3), available=True, epoch=0, series_run=1, period_error_us=0.,
        first_source_row=[0, 15, 30], last_source_row=[14, 29, 44],
    )).to_csv(csv / 'swing_cycles.csv', index=False)
    provenance = recording / 'swing_input/PCSW_provenance.csv'
    pd.DataFrame(dict(source_row=rows, host_receipt_epoch=[receipt + (i - 22) * 2 for i in rows])
                 ).to_csv(provenance, index=False)
    (recording / 'verification.json').write_text('{"source_files_unchanged": true}')
    (recording / 'swing_analysis/summary.json').write_text('{"settings": {}}')
    audit_path = recording / 'selection-audit.json'
    audit = dict(source_sha256={'swing_input/PCSW_provenance.csv': fingerprint(provenance)['sha256']})
    audit_path.write_text(json.dumps(audit))
    with pytest.raises(ValueError, match='clean-period declaration is required'):
        compare(recording, output)
    assert not output.exists()

    label = '2001-02-03T12:00:00Z'
    reference = tmp_path / 'station-reference.json'
    declaration = dict(schema='pendulum-station-reference.v1', occurred_at=label)
    reference.write_text(json.dumps(declaration))
    explicit = compare(recording, output, station_reference=reference)
    assert explicit['clean_boundary_utc'] == label
    assert explicit['selected_records'] == 23
    assert explicit['complete_cycles'] == 1
    assert pd.read_csv(output / 'cycles.csv').cycle.tolist() == [2]
    assert label in (output / 'report.html').read_text()

    audit['operator_context'] = dict(clean_period_start_utc=label)
    audit_path.write_text(json.dumps(audit))
    recorded = compare(recording, output)
    assert recorded['selected_records'] == explicit['selected_records']
    assert recorded['complete_cycles'] == explicit['complete_cycles']
    declaration['occurred_at'] = '2001-02-03T12:00:01Z'
    reference.write_text(json.dumps(declaration))
    with pytest.raises(ValueError, match='differs from the recording selection audit'):
        compare(recording, output, station_reference=reference)
