"""Synthetic fixtures only: complete-data receipt-clock phase history."""
import json

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review.phase_history import MONDAY_ORIGIN, WEEK_SECONDS, build_phase_history


def part(errors, **columns):
    n = len(errors)
    f = pd.DataFrame(dict(source_row=np.arange(n)+1, sequence_extended=np.arange(n)+20,
                          epoch=0, receipt_utc=np.arange(n)*2.+100,
                          calibrated_valid=True, impulse_aligned=True, phase15=0,
                          full_pps_s=2.+np.asarray(errors)/1e6))
    for name, value in columns.items():
        f[name] = value
    return dict(id='p1', session='receiver1', settings=dict(profile='synchronome', swing_period_s=2.), frame=f)


def points(data, index=0):
    return pd.DataFrame(data['parts'][index]['points'], columns=data['columns'])


def test_full_rows_extrema_and_even_median_have_real_drilldown_references():
    data = build_phase_history([part([10, 30, -5, 11])], (0, 1000))
    row = points(data).iloc[0]
    assert row['count'] == row.reference_count == 4
    assert row.values_us == pytest.approx([-5, 10, 11, 30])
    assert row.median_us == pytest.approx(10.5)
    assert row.median_observed_us == pytest.approx(10)
    assert (row.median_source_row, row.median_seq, row.median_utc) == (1, 20, 100)
    assert row.min_us == pytest.approx(-5)
    assert (row.min_source_row, row.min_utc) == (3, 104)
    assert row.max_us == pytest.approx(30)
    assert (row.max_source_row, row.max_utc) == (2, 102)
    json.dumps(data, allow_nan=False)


def test_weekly_buckets_use_monday_and_original_source_rows():
    monday = MONDAY_ORIGIN + WEEK_SECONDS * 100
    p = part([30, 10, 11, -5], receipt_utc=np.arange(-4, 4, 2) + monday)
    result = build_phase_history([p], (0, monday + 10))
    weekly = pd.DataFrame(result['parts'][0]['weekly_points'], columns=result['weekly']['columns'])
    assert weekly.bin_utc.tolist() == [monday-WEEK_SECONDS, monday]
    assert weekly['count'].sum() == points(result)['count'].sum() == 4
    assert weekly.median_us.tolist() == pytest.approx([20, 3])
    assert weekly.median_source_row.tolist() == [2, 4]
    assert weekly.max_source_row.tolist() == [1, 3]
    assert weekly.q25_us.tolist() == pytest.approx([15, -1])
    assert 'values_us' not in weekly


def test_invalid_rows_split_same_bucket_and_reference_requires_both_halves():
    p = part([0, 10, 20, 30], calibrated_valid=[True, False, True, True],
             tick_source_row=[2, 2, 4, 4], tock_source_row=[1, 2, 3, 4])
    data = build_phase_history([p], (100, 106))
    rows = points(data)
    assert rows['count'].tolist() == [1, 2]
    assert rows.run.nunique() == 2
    assert rows.reference_count.tolist() == [1, 0]
    assert data['parts'][0]['excluded_rows'] == 1
    assert sum(r['rows'] for r in data['parts'][0]['runs']) == 3


@pytest.mark.parametrize('column,values', [
    ('epoch', [0, 0, 1, 1]),
    ('source_row', [1, 2, 4, 5]),
    ('sequence_extended', [10, 11, 13, 14]),
    ('receipt_utc', [100, 102, 101, 103]),
    ('receipt_utc', [100, 102, 200, 202]),
    ('calibration_counter_segment', [0, 0, 1, 1]),
    ('source_segment', ['a', 'a', 'b', 'b']),
    ('boundary', [False, False, True, False]),
    ('optical_clearance_suspect', [False, False, True, False]),
])
def test_continuity_boundaries_are_never_averaged_together(column, values):
    rows = points(build_phase_history([part([0]*4, **{column: values})], (0, 1000)))
    assert rows['count'].tolist() == [2, 2]
    assert rows.run.nunique() == 2


def test_missing_phase_unaligned_and_nonfinite_inputs_never_become_observed_points():
    p = part([0, 0, 0, 0, 0, np.nan, 0, 0],
             phase15=[0, 15, 1.5, 2, 3, 4, 5, 6],
             impulse_aligned=[True, True, True, False, True, True, True, True],
             receipt_utc=[100, 102, 104, 106, np.nan, 110, 112, 114],
             epoch=[0, 0, 0, 0, 0, 0, np.nan, 0])
    data = build_phase_history([p], (0, 1000))
    assert points(data).phase.tolist() == [0, 6]
    assert data['parts'][0]['eligible_rows'] == 2
    assert data['parts'][0]['excluded_rows'] == 6
    json.dumps(data, allow_nan=False)


def test_receivers_epochs_phases_and_real_clock_bins_remain_separate():
    a = part([1, 2, 3, 4], phase15=[0, 1, 0, 1], receipt_utc=[299., 301., 303., 305.])
    b = part([100])
    b['id'], b['session'] = 'p2', 'receiver2'
    data = build_phase_history([a, b], (0, 1000))
    arows = points(data)
    assert arows.bin_utc.tolist() == [0., 300., 300.]
    assert arows['count'].sum() == 4
    assert points(data, 1).median_us.iloc[0] == pytest.approx(100)


def test_interior_dip_cannot_be_lost_to_overview_sampling():
    n = 12000
    errors = np.zeros(n)
    errors[3000:8400] = -40  # Three hours, every row retained in summary counts.
    p = part(errors, phase15=np.arange(n) % 15)
    data = build_phase_history([p], (0, 1000))
    rows = points(data)
    assert rows['count'].sum() == n
    assert rows.median_us.min() == pytest.approx(-40)
    assert (rows.loc[rows.median_us < -39, 'bin_utc'].max()
            - rows.loc[rows.median_us < -39, 'bin_utc'].min()) >= 10000
    assert len(rows) < n // 5


def test_empty_and_invalid_configuration():
    assert build_phase_history([], (0, 1))['parts'] == []
    assert build_phase_history([part([])], (0, 1))['parts'][0]['points'] == []
    for kwargs in ({'bin_seconds': 0}, {'max_gap_seconds': float('nan')}):
        with pytest.raises(ValueError):
            build_phase_history([], (0, 1), **kwargs)
    with pytest.raises(ValueError):
        build_phase_history([], (1, 1))
    with pytest.raises(ValueError):
        build_phase_history([part([0]), part([0])], (0, 1))
