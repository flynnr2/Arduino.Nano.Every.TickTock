"""Synthetic end-to-end checks: operator observations never rewrite metrology."""
import base64
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.pps import run_analysis
from pendulum_analysis.suite.__main__ import run
from pendulum_analysis.suite.common import Settings


# Deliberately synthetic receipt chronology, unrelated to the recorded experiment.
ORIGIN = datetime(2001, 2, 3, 12, tzinfo=timezone.utc)
U32 = 2**32
PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII='
)


def context(seconds=40, event='Synthetic rating adjustment'):
    return {'schema': 'pendulum-operator-context.v1', 'events': [{
        'receipt_utc': (ORIGIN + timedelta(seconds=seconds)).isoformat().replace('+00:00', 'Z'),
        'approximate': True, 'kind': 'adjustment', 'event': event,
    }]}


@pytest.fixture(autouse=True)
def inexpensive_images(monkeypatch):
    """Keep actual analysis/export/rendering, replacing only bitmap encoding."""
    from matplotlib.figure import Figure
    monkeypatch.setattr(Figure, 'savefig', lambda self, path, *a, **kw: Path(path).write_bytes(PNG))


def recording(root, number, pps_sequences, period_sequences, *, session='synthetic',
              contract=None, receipt_offset=0):
    directory = root / session / f'segment-{number:06d}'
    directory.mkdir(parents=True)
    (directory / 'manifest.json').write_text(json.dumps({
        'session': session, 'segment': number,
        'contract': contract or {'cfg': {'nhz': 16_000_000}},
        'closed_utc': (ORIGIN + timedelta(seconds=receipt_offset + 360)).isoformat(),
        'closed_reason': 'rotation',
    }))
    seq = np.asarray(pps_sequences, dtype=np.int64)
    edge = seq * 16_000_016 % U32
    pps = pd.DataFrame(dict(seq=seq, edge_tcb0=edge, cap16=(edge + 8) % 65536,
                            latency16=97, now32=(edge + 97) % U32,
                            gps_status=2, holdover_age_ms=0, drop_pps=0))
    seq = np.asarray(period_sequences, dtype=np.int64)
    swing = pd.DataFrame({'seq': seq})
    for i, offset in enumerate((0, 14_000_014, 16_000_016, 30_000_030, 32_000_032)):
        swing[f'edge{i}_tcb0'] = (seq * 32_000_032 + offset) % U32
    for field in ('drop_ir', 'drop_pps', 'drop_swing'):
        swing[field] = 0
    for name, frame, cadence in [('PCPS', pps, 1), ('PCSW', swing, 2)]:
        frame.to_csv(directory / f'{name}.CSV', index=False)
        pd.DataFrame(dict(
            source_row=np.arange(len(frame)) + 2, seq=frame.seq,
            selection_epoch=ORIGIN.timestamp() + receipt_offset + frame.seq * cadence,
            source_session=session, utc_basis='synthetic recorded receipt UTC',
        )).to_csv(directory / f'{name}_provenance.csv', index=False)
    return directory


def rotated_recording(root):
    # The physical seam is at second 40, inside the complete swing cycle 15..29.
    recording(root, 1, range(40), range(20))
    recording(root, 2, range(40, 360), range(20, 179))


def analyze(package, source, output, operator_context=None, *, combined=False):
    kwargs = dict(export_intervals=True, progress=lambda _: None,
                  collection_mode='combined' if combined else 'separate')
    if operator_context is not None:
        kwargs['operator_context'] = operator_context
    if package == 'suite':
        return run(source, output, Settings(), **kwargs)
    return run_analysis(source, output, **kwargs)


def read_summary(output):
    return json.loads((output / 'summary.json').read_text())


def assert_context(output, expected):
    summary = read_summary(output)
    assert summary['operator_context'] == expected
    assert summary['provenance']['operator_context']['source_sha256']
    for filename in ('report.html', 'report.md'):
        path = output / filename
        if path.exists():
            rendered = path.read_text()
            for item in expected['events']:
                assert item['event'] in rendered
                assert item['receipt_utc'] in rendered
            assert 'approximate' in rendered.lower()
    return summary


def assert_exports_equal(before, after):
    """Compare every existing numerical export, including compressed rolling data."""
    exports = sorted(path for path in before.rglob('*')
                     if path.is_file() and (path.name.endswith('.csv') or path.name.endswith('.csv.gz')))
    assert exports, 'The regression must exercise real numerical exports'
    for path in exports:
        target = after / path.relative_to(before)
        assert target.is_file(), path.relative_to(before)
        try:
            original = pd.read_csv(path)
        except pd.errors.EmptyDataError:
            assert target.read_bytes() == path.read_bytes()
        else:
            pd.testing.assert_frame_equal(original, pd.read_csv(target), check_exact=True,
                                          obj=str(path.relative_to(before)))


@pytest.mark.parametrize('package', ['suite', 'pps'])
def test_adjustment_inside_rotation_cycle_preserves_all_derived_exports(tmp_path, package):
    source = tmp_path / 'source'
    rotated_recording(source)
    untouched = {path: path.read_bytes() for path in source.rglob('*') if path.is_file()}
    before, after = tmp_path / 'before', tmp_path / 'after'
    plain = analyze(package, source, before)
    observations = context()
    context_file = tmp_path / 'operator-context.json'
    context_file.write_text(json.dumps(observations))
    annotated = analyze(package, source, after,
                        observations if package == 'suite' else context_file)
    assert plain['reports'] == annotated['reports']
    assert len(annotated['reports']) == 1
    assert annotated['reports'][0]['first_segment'] == 1
    assert annotated['reports'][0]['last_segment'] == 2
    assert_context(after, observations)
    child_before, child_after = before / 'part-0001', after / 'part-0001'
    baseline = read_summary(child_before)
    result = assert_context(child_after, observations)
    assert result['provenance']['source_files'] == baseline['provenance']['source_files']
    assert result['provenance']['recording_segments'] == baseline['provenance']['recording_segments']
    assert_exports_equal(child_before, child_after)
    if package == 'suite':
        assert result['clock'] == baseline['clock']
        assert result['swings'] == baseline['swings']
        frame = pd.read_csv(child_after / 'csv/clock_intervals.csv.gz')
        cycles = pd.read_csv(child_after / 'csv/swing_cycles.csv').set_index('cycle')
        assert cycles.loc[1, 'available']
        assert cycles.loc[1, 'first_sequence'] == 15
        assert cycles.loc[1, 'last_sequence'] == 29
        assert result['clock']['epochs'] == result['swings']['epochs'] == 1
        assert result['swings']['pps_calibrated_eligible'] == 178  # first midpoint boundary absent
        for cadence in ('dense', 'cycle'):
            rolling = pd.read_csv(child_after / f'plots/swing_e0_{cadence}_averages_and_ranges.csv.gz')
            assert rolling.range_available.any(), 'Exercise available trailing-window statistics'
        assert frame.loc[40, 'delta_cycles'] == 16_000_016
    else:
        frame = pd.read_csv(child_after / 'csv/intervals.csv.gz')
        assert result['segments'] == 1
        assert result['frequency_valid_intervals'] == 359
        assert frame.loc[40, 'interval_cycles'] == 16_000_016
    assert frame.loc[40, 'frequency_valid'], 'PPS interval spanning rotation remains valid'
    assert all(path.read_bytes() == original for path, original in untouched.items())


@pytest.mark.parametrize('boundary', ['reset', 'missing_segment', 'changed_contract'])
def test_annotations_preserve_genuine_capture_boundaries(tmp_path, boundary):
    source = tmp_path / 'source'
    recording(source, 1, range(40), range(20))
    second = 3 if boundary == 'missing_segment' else 2
    contract = {'cfg': {'nhz': 16_000_000}, 'synthetic_filter': 'changed'} if boundary == 'changed_contract' else None
    recording(source, second, range(40) if boundary == 'reset' else range(40, 80),
              range(20) if boundary == 'reset' else range(20, 39), contract=contract,
              receipt_offset=40 if boundary == 'reset' else 0)
    before, after = tmp_path / 'before', tmp_path / 'after'
    plain = analyze('pps', source, before)
    annotated = analyze('pps', source, after, context())
    assert plain['reports'] == annotated['reports']
    assert len(annotated['reports']) == (1 if boundary == 'reset' else 2)
    assert_exports_equal(before, after)
    first = read_summary(after / 'part-0001')
    if boundary == 'reset':
        assert first['segments'] == 2
        frame = pd.read_csv(after / 'part-0001/csv/intervals.csv.gz')
        assert frame.loc[40, 'segment'] == 1
        assert pd.isna(frame.loc[40, 'interval_cycles'])
        assert not frame.loc[40, 'frequency_valid']
    else:
        assert first['segments'] == 1
        for part in annotated['reports']:
            folder = after / part['path']
            assert_context(folder, context())
            frame = pd.read_csv(folder / 'csv/intervals.csv.gz')
            assert pd.isna(frame.loc[0, 'interval_cycles'])
            assert not frame.loc[0, 'frequency_valid']


@pytest.mark.parametrize('package', ['suite', 'pps'])
def test_operator_context_cli_reaches_collection_and_child_reports(tmp_path, package):
    from pendulum_analysis.pps.historical_main import main as pps_main
    from pendulum_analysis.suite.__main__ import main as suite_main
    source = tmp_path / 'source'
    recording(source, 1, range(120), range(59))
    observation = context()
    path = tmp_path / 'context.json'
    path.write_text(json.dumps(observation))
    out = tmp_path / 'out'
    main = suite_main if package == 'suite' else pps_main
    assert main([str(source), '--out', str(out), '--operator-context', str(path), '--detail-reports']) == 0
    assert_context(out, observation)
    assert_context(out / 'part-0001', observation)


@pytest.mark.parametrize('package', ['suite', 'pps'])
def test_combiner_inherits_deduplicates_context_without_reanalyzing(tmp_path, monkeypatch, package):
    from pendulum_analysis import combined
    from pendulum_analysis.pps import core as pps_core
    from pendulum_analysis.suite import clock, swings
    children = []
    first, later = context(), context(1040, 'Synthetic case adjustment')
    merged = {'schema': first['schema'], 'events': first['events'] + later['events']}
    for name, offset in [('a', 0), ('b', 1000)]:
        source = recording(tmp_path / 'source', 1, range(360), range(179),
                           session=name, receipt_offset=offset)
        child = tmp_path / f'child-{name}'
        analyze(package, source, child)
        children.append((source, child))
    before, after = tmp_path / 'before', tmp_path / 'after'
    baseline = combined.write_combined_report([child for _, child in children], before)
    for (source, child), observation in zip(children, (first, merged)):
        analyze(package, source, child, observation)
    preserved = {path: path.read_bytes() for _, child in children
                 for path in child.rglob('*') if path.is_file()}

    def no_analysis(*args, **kwargs):
        pytest.fail('Combining existing reports must never rerun interval/cycle analysis')

    monkeypatch.setattr(pps_core, 'analyze_frame', no_analysis)
    monkeypatch.setattr(clock, 'analyze_clock', no_analysis)
    monkeypatch.setattr(swings, 'analyze_swings', no_analysis)
    result = combined.write_combined_report([child for _, child in children], after)
    assert_context(after, merged)
    assert result['pooled_statistics'] == baseline['pooled_statistics']
    assert result['epochs'] == baseline['epochs']
    assert result['gaps'] == baseline['gaps']
    assert_exports_equal(before, after)
    assert len(result['epochs']) == 2
    assert not result['gaps'][0]['filled']
    if package == 'suite':
        timeline = pd.read_csv(after / 'csv/timeline.csv.gz')
        existing_cycles = sum(int(pd.read_csv(child / 'csv/swing_cycles.csv').available.sum())
                              for _, child in children)
        assert len(timeline) == existing_cycles
    else:
        assert result['pooled_statistics']['n'] == 2 * 359
    assert all(path.read_bytes() == original for path, original in preserved.items())


def impulse_recording(root, anchor, n=1800):
    """Integer timer captures with a clear, stable adjacent impulse signature."""
    seq = np.arange(n, dtype=np.int64)
    half_id = np.column_stack([2 * seq, 2 * seq + 1])
    rng = np.random.default_rng(746)
    halves = (16_000_000 + 32_000 * (half_id % 2)
              + rng.integers(-16, 17, size=half_id.shape)
              + (((half_id - anchor) % 30) < 2) * 16_000)
    starts = 5 * 16_000_000 + np.r_[0, np.cumsum(halves[:-1].sum(axis=1))]
    end = starts[-1] + halves[-1].sum()
    directory = recording(root, 1, range(int(np.ceil(end / 16_000_000)) + 5), seq)
    swing = pd.DataFrame({'seq': seq})
    for i, offset in enumerate((0, halves[:, 0] - 320_000, halves[:, 0],
                                halves.sum(axis=1) - 480_000, halves.sum(axis=1))):
        swing[f'edge{i}_tcb0'] = (starts + offset) % U32
    for field in ('drop_ir', 'drop_pps', 'drop_swing'):
        swing[field] = 0
    swing.to_csv(directory / 'PCSW.CSV', index=False)
    pd.DataFrame(dict(source_row=seq + 2, seq=seq,
                      selection_epoch=ORIGIN.timestamp() + starts / 16_000_000,
                      source_session='synthetic', utc_basis='synthetic recorded receipt UTC',
                      )).to_csv(directory / 'PCSW_provenance.csv', index=False)
    return directory


@pytest.mark.parametrize('anchor', [16, 7], ids=['even-anchor', 'odd-anchor'])
def test_annotations_preserve_successful_alignment_and_calibrated_half_ownership(tmp_path, anchor):
    source = impulse_recording(tmp_path / 'source', anchor)
    before, after = tmp_path / 'before', tmp_path / 'after'
    cfg = Settings(impulse_alignment=True)
    baseline = run(source, before, cfg, export_intervals=True, progress=lambda _: None)
    result = run(source, after, cfg, export_intervals=True, progress=lambda _: None,
                 operator_context=context(1000))
    assert_context(after, context(1000))
    assert result['clock'] == baseline['clock']
    assert result['swings'] == baseline['swings']
    alignment = result['swings']['impulse_alignment']
    assert alignment['status'] == 'aligned', alignment
    assert [epoch['anchor_phase30'] for epoch in alignment['epochs']] == [anchor]
    anchors = pd.read_csv(after / 'csv/swing_impulse_anchors.csv')
    assert anchors.status.tolist() == ['aligned']
    assert anchors.anchor_phase30.tolist() == [anchor]
    assert anchors.matching_windows.ge(3).all()
    assert_exports_equal(before, after)
    frame = pd.read_csv(after / 'csv/swing_intervals.csv.gz')
    good = frame.calibrated_valid
    assert good.sum() >= 1799
    for side in ('tick', 'tock'):
        shift = int(anchor % 2 == 1 and side == 'tick')
        np.testing.assert_array_equal(frame.loc[good, side + '_source_sequence'],
                                      frame.loc[good, 'seq'] + shift)
        np.testing.assert_array_equal(frame.loc[good, side + '_source_row'],
                                      frame.loc[good, 'source_row'] + shift)
        identity = 2 * frame.loc[good, side + '_source_sequence'] + int(side == 'tock')
        np.testing.assert_array_equal(frame.loc[good, side + '_phase30'], (identity - anchor) % 30)
    np.testing.assert_allclose(frame.loc[good, 'full_pps_s'],
                               frame.loc[good, 'tick_half_pps_s'] + frame.loc[good, 'tock_half_pps_s'])
    if anchor % 2:
        assert not frame.calibrated_valid.iloc[-1]
        assert frame.loc[good, 'tick_phase30'].mod(2).eq(1).all()
        assert frame.loc[good, 'tock_phase30'].mod(2).eq(0).all()
    cycles = pd.read_csv(after / 'csv/swing_cycles.csv')
    assert cycles.available.sum() >= 100
    for cadence in ('dense', 'cycle'):
        rolling = pd.read_csv(after / f'plots/swing_e0_{cadence}_averages_and_ranges.csv.gz')
        assert rolling.range_available.sum() >= 100
