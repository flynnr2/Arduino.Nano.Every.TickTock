"""Synthetic selection checks for reference isolation and retained row identity."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review import selection, selection_environment
from pendulum_analysis.review.time_windows import TimeWindow
from .test_observations import part


def context(tmp_path, monkeypatch):
    first, later = part(510, 'part-0001'), part(510, 'part-0007')
    later['frame']['receipt_utc'] += 3000
    later['frame']['tick_half_pps_s'] += 5e-6
    later['frame']['tock_half_pps_s'] += 5e-6
    later['frame']['full_pps_s'] += 1e-5
    for item in (first, later):
        item['alignment'] = None
    run = tmp_path / 'run'
    run.mkdir()
    (run / 'operator-context.json').write_text(json.dumps(dict(events=[dict(receipt_utc='1970-01-01T00:31:40Z', event='Case opened')])) )
    (run / 'operating-regimes.json').write_text(json.dumps(dict(regimes=[dict(id='rating',start_utc='1970-01-01T00:16:40Z',end_utc=None)])))
    audit = dict(requested_end_utc_exclusive='1970-01-01T03:00:00Z',
                 operator_context=dict(clean_period_start_utc='1970-01-01T00:16:40Z'))
    base = dict(labels={'part-0001':'Recording 1', 'part-0007':'Recording 7'},
                sessionColours={'part-0001':'#123456','part-0007':'#654321'},
                observations=dict(parts=[dict(id=p['id'],rows=len(p['frame']),chunks=[]) for p in (first,later)]),
                scopes={p['id']:dict(pps=f'<a href="assets/{p["id"]}.csv">Source</a>',
                                    quality=f'<p>{p["id"]} evidence</p>',exceptions=[]) for p in (first,later)})
    # These tests isolate selection policy; optical projection has separate fixtures.
    monkeypatch.setattr(selection, 'timing_parts', lambda parts, reference: parts)
    monkeypatch.setattr(selection, 'local_trends', lambda p,*args: pd.DataFrame(dict(part=[p['id']])))
    monkeypatch.setattr(selection, 'trend_section', lambda series,*args: ('rate', ','.join(series.part)))
    monkeypatch.setattr(selection, 'motion_over_time', lambda *args:'motion')
    monkeypatch.setattr(selection, 'contribution_charts', lambda *args:'cycles')
    monkeypatch.setattr(selection.DiagnosticStore, 'products', lambda self,parts,**options: (parts, {}))
    monkeypatch.setattr(selection.DiagnosticStore, 'with_clocks', lambda self,run,parts: [
        dict(p, clock_frame=None) for p in parts
    ])
    monkeypatch.setattr(selection, 'scoped_products', lambda *args: {})
    monkeypatch.setattr(selection, 'variation_diagnostics', lambda *args:'local variation')
    monkeypatch.setattr(selection, 'motion_diagnostics', lambda *args:'paired motion')
    monkeypatch.setattr(selection, 'phase_diagnostics', lambda *args:'phase patterns')
    monkeypatch.setattr(selection.SelectionContext, '_mechanical', lambda *args:'mechanics')
    monkeypatch.setattr(selection_environment, 'environment_for_selection', lambda run,parts,*args,**kwargs: ','.join(p['id'] for p in parts))
    monkeypatch.setattr(selection_environment, 'stability_for_selection', lambda *args,**kwargs:'stability')
    monkeypatch.setattr(selection_environment, 'amplitude_environment_for_selection', lambda *args,**kwargs:'')
    monkeypatch.setattr(selection_environment, 'clock_environment_for_selection', lambda *args,**kwargs:'clock environment')
    return selection.SelectionContext(run, tmp_path/'base', loaded=(audit,dict(shared_settings=dict(profile='synchronome',swing_period_s=2)),[first,later]), shared_manifest=base)


def test_ids_are_original_and_canonical_not_renumbered(tmp_path, monkeypatch):
    engine = context(tmp_path, monkeypatch)
    assert engine.validate_selection(['part-0007','part-0001']) == ('part-0001','part-0007')
    for ids in ([],['unknown'],['part-0001','part-0001'],'part-0001'):
        with pytest.raises(ValueError):
            engine.validate_selection(ids)
    assert [p['id'] for p in engine.available_recordings] == ['part-0001','part-0007']


def test_window_payload_preserves_source_rows_but_omits_outside_observations(tmp_path, monkeypatch):
    engine = context(tmp_path, monkeypatch)
    out = tmp_path / 'custom'
    ids = ['part-0001', 'part-0007']
    window = TimeWindow('custom', 4010, 4050)
    result = engine.build(ids, out, window=window)
    assert result['selection']['recordings'] == ids
    assert result['selection']['time_window'] == window.as_dict()
    assert list(result['scopes']) == ['all']
    assert 'full recording' in result['scopes']['all']['quality']
    meta, = result['observations']['parts']
    assert (meta['id'], meta['rows']) == ('part-0007', 20)
    chunk, = meta['chunks']
    assert chunk['id'] != 'part-0007-00000'
    saved = json.loads((out / chunk['url']).read_text().partition(']=')[2].removesuffix(';\n'))
    rows = pd.DataFrame(saved['rows'], columns=saved['columns'])
    assert rows.utc.tolist() == list(range(4010, 4050, 2))
    assert rows.source_row.tolist() == list(range(7, 27))
    assert rows.row_index.tolist() == list(range(5, 25))


def test_later_only_default_has_no_historical_flags_and_no_unselected_rows(tmp_path, monkeypatch):
    engine = context(tmp_path, monkeypatch)
    captured = []
    result = engine.build(['part-0007'],tmp_path/'selected',row_sink=lambda rows: captured.append(rows.copy()))
    assert result['selection']['recordings'] == ['part-0007']
    assert result['selection']['compare_reference'] is False
    assert result['selection']['reference_rows'] == 0
    assert result['observations']['reference']['enabled'] is False
    assert result['observations']['reference']['start_utc'] == 1000
    assert result['observations']['events'] == []
    assert [p['id'] for p in result['observations']['parts']] == ['part-0007']
    assert len(captured) == 1 and set(captured[0].part_id) == {'part-0007'}
    assert len(captured[0]) == 510
    assert captured[0].full_threshold_us.isna().all()
    assert set(result['labels']) == {'all','part-0007'}
    assert result['scopes']['all']['environment'] == 'part-0007'
    assert 'part-0001' not in result['scopes']['all']['quality']
    assert '/base/assets/part-0007.csv' in result['scopes']['all']['pps']
    assert result['observations']['phase_history']['parts'][0]['eligible_rows'] == 510


def test_optional_reference_uses_only_selected_recordings(tmp_path, monkeypatch):
    engine = context(tmp_path, monkeypatch)
    alone = engine.build(['part-0007'],tmp_path/'alone',compare_reference=True)
    combined = engine.build(['part-0007','part-0001'],tmp_path/'combined',compare_reference=True)
    assert alone['selection']['reference_rows'] == 0
    assert alone['observations']['events'] == []
    assert 'No selected readings fall' in alone['scopes']['all']['referenceNote']
    assert combined['selection']['reference_rows'] == 450
    full = [e for e in combined['observations']['events'] if e['type']=='full_excursion']
    assert len(full) == 510 and {e['part_id'] for e in full} == {'part-0007'}
    assert combined['observations']['reference']['enabled'] is True
    assert combined['scopes']['all']['environment'] == 'part-0001,part-0007'
    assert combined['scopes']['part-0007']['environment'] == 'part-0007'


def test_display_pattern_preserves_shape_with_one_centre_per_direction(tmp_path, monkeypatch):
    halves = pd.DataFrame([dict(part=pid, phase=phase, error=value, reference=True)
                           for pid,offset in [('part-0001',0.),('part-0007',10.)]
                           for phase in range(30) for value in [offset+phase*2+delta for delta in (-1.,0.,1.)]])
    shared = selection.shared_distribution_spec(halves)
    monkeypatch.setattr(selection,'_render_phase_points',lambda *args,**kwargs:None)
    result = selection._pattern_chart(halves,tmp_path,'part-0007',shared)
    points = pd.read_csv(tmp_path/'assets/charts/part-0007/mechanical_half_phase_pattern.csv')
    selected,data = selection.distribution_data(halves,'part-0007',shared)
    expected=selected.groupby('phase').deviation_us.median()
    np.testing.assert_allclose(points.median_us, expected.to_numpy())
    assert points.median_us.nunique() > 2
    assert 'selected recordings' in result and 'direction' in result


def test_timing_switch_reaches_individual_phase_diagnostics(tmp_path, monkeypatch):
    engine = context(tmp_path, monkeypatch)
    def select(parts, reference):
        selected = []
        for item in parts:
            frame = item['frame'].copy()
            frame['full_pps_s'] = 2.001 if reference == 'exit' else 2.002
            selected.append(dict(item, frame=frame, settings=dict(item['settings'], timing_reference=reference)))
        return selected
    monkeypatch.setattr(selection, 'timing_parts', select)
    monkeypatch.setattr(selection, 'phase_diagnostics',
                        lambda parts,*args: f'contribution period {parts[0]["frame"].full_pps_s.iloc[0]}')
    result = engine.build(['part-0007'], tmp_path/'exit', timing_reference='exit')
    assert 'contribution period 2.001' in result['scopes']['part-0007']['mechanical']
    result = engine.build(['part-0007'], tmp_path/'midpoint', timing_reference='midpoint')
    assert 'contribution period 2.002' in result['scopes']['part-0007']['mechanical']


def test_restored_diagnostics_present_for_pooled_and_individual_views(tmp_path, monkeypatch):
    engine = context(tmp_path, monkeypatch)
    result = engine.build(['part-0001', 'part-0007'], tmp_path/'restored')
    for key in ('all', 'part-0001', 'part-0007'):
        view = result['scopes'][key]
        assert 'local variation' in view['general']
        assert 'paired motion' in view['general']
        assert 'stability' in view['general']
        assert 'Phase pattern and contributions' in view['mechanical']
        assert 'phase patterns' in view['mechanical']
        assert 'Capture-clock environmental response' in view['pps']
