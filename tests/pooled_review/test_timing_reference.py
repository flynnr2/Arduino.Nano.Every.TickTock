"""Selected timing must reach rates, detached exports and frozen source owners."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from pendulum_analysis.review.inputs import label_exports, timing_parts
from .test_alignment import odd_anchor_pair
from pendulum_analysis.review.trends import local_trends


def test_selection_projection_keeps_frozen_odd_owners_and_both_references():
    frame, source = odd_anchor_pair()
    source['phase15'] = np.arange(len(source)) % 15
    for data in (frame, source):
        data['raw_valid'] = data.calibrated_valid
        data['full_s'] = data.tick_half_s + data.tock_half_s
        data['elapsed_cycles'] = np.arange(len(data)) * 32_000_000
    part = dict(id='synthetic', frame=frame, source_frame=source, settings=dict(nominal_hz=16_000_000))
    mid, = timing_parts([part])
    exit_part, = timing_parts([mid], 'exit')
    for key in ('source_row', 'tick_source_row', 'tock_source_row', 'tick_phase30', 'tock_phase30', 'phase15'):
        pd.testing.assert_series_equal(mid['frame'][key], frame[key])
    np.testing.assert_allclose(exit_part['frame'].full_pps_s, frame.full_pps_s, equal_nan=True)
    assert mid['settings']['timing_reference'] == 'midpoint'
    assert exit_part['settings']['timing_reference'] == 'exit'
    assert not mid['frame'].source_calibrated_valid.iloc[0]
    pd.testing.assert_frame_equal(source, part['source_frame'])


def test_headline_cycles_recompute_selected_periods_without_reading_archived_cycles():
    n = 30
    period = np.full(n, 2.00001)
    frame = pd.DataFrame(dict(source_row=np.arange(n)+2, sequence_extended=np.arange(n),
                              phase15=np.arange(n)%15, epoch=0, receipt_utc=1000+np.arange(n)*2,
                              calibrated_valid=True, full_pps_s=period))
    part = dict(id='part-0001', frame=frame, folder=Path('/no-saved-cycles'),
                settings=dict(timing_reference='midpoint'))
    cycles = local_trends(part, SimpleNamespace(cycle_events=15), [])
    assert len(cycles) == 2
    np.testing.assert_allclose(cycles.period, period[0], rtol=0, atol=1e-12)
    np.testing.assert_allclose(cycles.duration, 15*period[0], rtol=0, atol=1e-12)
    assert cycles.n.tolist() == [15,15]


def test_detached_exports_identify_reference_but_preserved_source_bytes_do_not_change(tmp_path):
    generated = tmp_path/'assets/charts/all/values.csv'
    evidence = tmp_path/'assets/quality/original/csv/swing_intervals.csv'
    for path in (generated, evidence):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('value\n1.234\n')
    original = evidence.read_bytes()
    label_exports(tmp_path, 'midpoint')
    assert pd.read_csv(generated).timing_reference.tolist() == ['midpoint']
    assert evidence.read_bytes() == original


def test_headline_rate_runs_split_on_sequence_gap_between_complete_cycles():
    n = 30
    sequence = np.r_[np.arange(15), np.arange(30,45)]
    frame = pd.DataFrame(dict(source_row=np.arange(n)+2, sequence_extended=sequence,
                              phase15=np.arange(n)%15, epoch=0, receipt_utc=1000+sequence*2,
                              calibrated_valid=True, full_pps_s=2.))
    part = dict(id='part-0001', frame=frame, settings={})
    cycles = local_trends(part, SimpleNamespace(cycle_events=15), [])
    assert len(cycles) == 2 and cycles.series_run.nunique() == 2
