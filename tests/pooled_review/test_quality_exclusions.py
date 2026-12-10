"""Excluded pairs retain their actual acquisition and calibration reasons."""
import pandas as pd

from pendulum_analysis.review.quality import EXCLUSION_COLUMNS, _exclusions_section, exclusion_evidence


def test_exclusion_reasons_distinguish_source_support_partner_and_boundary(tmp_path):
    directory = tmp_path / 'csv'
    directory.mkdir()
    source = pd.DataFrame(dict(
        source_row=[1, 2, 3, 4, 5], raw_valid=[True, True, True, False, True],
        calibrated_valid=[False, True, False, False, True],
        calibration_alignment_reason=['outside_calibration_support', 'calibrated',
                                      'outside_calibration_support', 'calibrated', 'calibrated']))
    source.to_csv(directory / 'swing_source_intervals.csv.gz', index=False)
    pd.DataFrame(dict(source_row=[4], reasons=['invalid_edge_order'])).to_csv(
        directory / 'swing_events.csv', index=False)
    frame = source.copy()
    frame['calibrated_valid'] = False
    frame['sequence_extended'] = frame.source_row + 100
    frame['epoch'] = 0
    frame['receipt_utc'] = frame.source_row * 2. + 1000.
    frame['tick_source_row'] = [1., 3., 3., 4., float('nan')]
    frame['tock_source_row'] = frame.source_row
    frame.loc[4, 'raw_valid'] = False  # Re-pairing changed this field.
    part = dict(id='part-0001', session='synthetic', frame=frame, folder=tmp_path)
    evidence = exclusion_evidence(part)
    assert evidence.source_row.tolist() == [1, 2, 3, 4, 5]
    assert evidence.reason.tolist() == [
        'outside_calibration_support', 'partner_without_calibration',
        'outside_calibration_support', 'source_timing_invalid', 'unpaired_boundary_half']
    assert evidence.iloc[3].source_event_reasons == 'invalid_edge_order'
    assert evidence.iloc[4].source_raw_valid and not evidence.iloc[4].analysis_raw_valid
    html = _exclusions_section('all', [{'id': 'part-0001'}],
                               {'part-0001': evidence}, {'part-0001': part}, tmp_path)
    assert html.count('id="exclusion-reasons"') == 1
    assert '5 recorded periods' in html
    exported = pd.read_csv(tmp_path / 'assets/quality/excluded-swings/all.csv.gz')
    assert exported.reason.tolist() == evidence.reason.tolist()
    assert exported.source_row.tolist() == evidence.source_row.tolist()
    assert exported.sequence.tolist() == [101, 102, 103, 104, 105]


def test_empty_exclusions_and_unanchored_calibrated_swings_are_explicit(tmp_path):
    part = dict(id='part-0006', alignment=dict(unanchored=270),
                summary=dict(swings=dict(impulse_alignment=dict(
                    epochs=[dict(status='fallback', reason='insufficient stability coverage')]))))
    html = _exclusions_section('part-0006', [{'id': 'part-0006'}],
                               {'part-0006': pd.DataFrame(columns=EXCLUSION_COLUMNS)},
                               {'part-0006': part}, tmp_path)
    assert 'No period records' in html
    assert '270 additional calibrated periods' in html
    assert 'insufficient stability coverage' in html
    assert 'ordinary timing and the raw time history' in html
