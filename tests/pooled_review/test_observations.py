"""Synthetic acceptance cases for pooled review individual-event evidence."""
import json
import numpy as np
import pandas as pd

from pendulum_analysis.review import observations as module


def part(n=510, ident='a', aligned=True):
    i=np.arange(n)
    # Exactly repeating per-phase patterns, with realistic tick/tock imbalance.
    tick=1+(i%15)*1e-6
    tock=1-(i%15)*1e-6
    frame=pd.DataFrame(dict(source_row=i+2,sequence_extended=i,epoch=0,phase15=i%15,
        receipt_utc=1000+2*i,elapsed_cycles=i*32000000,calibrated_valid=True,raw_valid=True,
        tick_half_pps_s=tick,tock_half_pps_s=tock,full_pps_s=tick+tock,
        tick_blocked_pps_s=.024,tock_blocked_pps_s=.025,impulse_aligned=aligned,
        tick_source_row=i+2,tock_source_row=i+2,tick_source_sequence=i,tock_source_sequence=i,
        tick_phase30=2*(i%15),tock_phase30=2*(i%15)+1))
    return dict(id=ident,session=ident,folder='synthetic',frame=frame,
        settings=dict(profile='synchronome',swing_period_s=2,nominal_hz=16000000,
                      optical_path_mm=3.79,pivot_to_beam_mm=1242),summary={})


def build(tmp_path, parts):
    return module.build_observations(parts,tmp_path,[dict(id='reference',start_utc=1000,end_utc=1900),
        dict(id='later',start_utc=1900,end_utc=10000)],(1000,1900),'synchronome')


def test_frozen_reference_cancellation_and_follow_through(tmp_path):
    p=part()
    f=p['frame']
    f.loc[450,'tick_half_pps_s']+=.001
    f.loc[450,'tock_half_pps_s']-=.0009
    f.loc[450,'full_pps_s']=f.loc[450,['tick_half_pps_s','tock_half_pps_s']].sum()
    f.loc[451:453,'tick_half_pps_s']+=.0002
    f.loc[451:453,'full_pps_s']+=.0002
    result=build(tmp_path,[p])
    e=next(e for e in result['events'] if e['source_row']==452 and e.get('side')=='tick')
    assert abs(e['residual_us']-1000)<1e-6
    assert e['cancellation_fraction']>.94
    assert abs(e['follow_through_us']-200)<1e-6
    assert e['follow_through_screened']
    assert all(t['n']==30 for t in result['thresholds'])
    json.dumps(result,allow_nan=False)


def test_all_rows_and_odd_anchor_provenance_survive(tmp_path):
    p=part(30)
    p['frame'].loc[3,'calibrated_valid']=False
    p['frame'].loc[2,'tick_source_row']=5
    p['frame'].loc[2,'tick_source_sequence']=3
    p['frame'].loc[2,'tick_phase30']=5
    p['frame'].loc[2,'tock_phase30']=4
    result=build(tmp_path,[p])
    meta=result['parts'][0]
    text=(tmp_path/meta['chunks'][0]['url']).read_text()
    payload=json.loads(text.split(']=',1)[1].rstrip(';\n'))
    rows=[dict(zip(payload['columns'],r)) for r in payload['rows']]
    assert len(rows)==30 and not rows[3]['valid']
    assert rows[2]['tick_source_row']==5
    assert rows[2]['tick_source_sequence']==3
    assert rows[2]['tick_utc']==1006
    assert rows[2]['tick_phase30']==5 and rows[2]['tock_phase30']==4
    assert any(e['type']=='excluded' for e in result['events'])


def test_unaligned_captures_and_geometry_have_separate_references(tmp_path):
    a,b,c,d=part(30,'a',False),part(30,'b',False),part(30,'c'),part(30,'d')
    d['settings']['optical_path_mm']=4
    result=build(tmp_path,[a,b,c,d])
    assert len(result['groups'])==4
    assert all(x['mean_period_error_us'] is not None for x in result['assessments'])
    assert all(t['threshold_us'] is None for t in result['thresholds'])


def test_cycles_and_follow_through_do_not_cross_invalid_gap(tmp_path):
    p=part()
    p['frame'].loc[451,'calibrated_valid']=False
    p['frame'].loc[450,'tick_half_pps_s']+=.001
    p['frame'].loc[450,'full_pps_s']+=.001
    result=build(tmp_path,[p])
    e=next(e for e in result['events'] if e.get('side')=='tick')
    assert e['follow_through_us'] is None
    pooled=next(a for a in result['assessments'] if a['scope']=='pooled')
    assert pooled['complete_cycles']==33
    assert pooled['cycle_pairs']==31


def test_gap_not_counted_as_exposure_and_rate_sign(tmp_path):
    p=part(30)
    p['frame'].loc[15:,'receipt_utc']+=100000
    p['frame']['full_pps_s']+=20e-6
    result=build(tmp_path,[p])
    pooled=next(a for a in result['assessments'] if a['scope']=='pooled')
    assert abs(pooled['exposure_hours']-60/3600)<1e-12
    assert abs(pooled['rate_s_day']-86400*(2/2.00002-1))<1e-8


def test_chunk_boundaries_preserve_navigation_metadata(tmp_path,monkeypatch):
    monkeypatch.setattr(module,'CHUNK_ROWS',17)
    result=build(tmp_path,[part(40)])
    chunks=result['parts'][0]['chunks']
    assert [c['rows'] for c in chunks]==[17,17,6]
    assert chunks[0]['last_source_row']+1==chunks[1]['first_source_row']
    assert chunks[-1]['end_row']==39


def test_generic_reference_is_phase_free_and_available_with_30_rows(tmp_path):
    p=part(60,aligned=False)
    p['settings']['profile']='general'
    result=build(tmp_path,[p])
    assert len(result['thresholds'])==3
    assert all(t['phase30']==-1 and t['threshold_us'] is not None for t in result['thresholds'])
    assert result['reference']['groups'][0]['status']=='available'
    assert next(a for a in result['assessments'] if a['scope']=='pooled')['complete_cycles']==60


def test_odd_anchor_reference_requires_both_original_source_receipts(tmp_path):
    p=part()
    # Last reference record has one half in the following regime. It cannot
    # train the reference, even though the assembled row receipt is earlier.
    p['frame'].loc[449,'tick_source_row']=452
    p['frame']['measurement_source_row']=np.arange(510)%50
    result=build(tmp_path,[p])
    threshold=next(t for t in result['thresholds'] if t['side']=='tick' and t['phase30']==28)
    assert threshold['n']==29 and threshold['threshold_us'] is None
    row=result['parts'][0]['overview'][449]
    assert row['tick_utc']==1900
    assert not row['screening_available']


def test_counter_boundary_prevents_adjacent_cycle_difference(tmp_path):
    p=part(45)
    p['frame']['calibration_counter_segment']=np.repeat([0,1,1],15)
    result=build(tmp_path,[p])
    pooled=next(a for a in result['assessments'] if a['scope']=='pooled')
    assert pooled['complete_cycles']==3
    assert pooled['cycle_pairs']==1


def test_coherent_full_excursion_not_masked_by_large_opposite_half_scatter(tmp_path):
    p=part()
    f=p['frame']
    noise=np.sin(np.arange(len(f))//15)*100e-6
    f['tick_half_pps_s']+=noise
    f['tock_half_pps_s']-=noise
    f.loc[450,'tick_half_pps_s']+=20e-6
    f.loc[450,'tock_half_pps_s']+=20e-6
    f.loc[450,'full_pps_s']+=40e-6
    result=build(tmp_path,[p])
    events=[e for e in result['events'] if e['source_row']==452]
    assert any(e['type']=='full_excursion' for e in events)
    assert not any(e['type']=='half_excursion' for e in events)
    pooled=next(a for a in result['assessments'] if a['scope']=='pooled')
    assert pooled['full_held_out_rows']==60
    assert pooled['full_held_out_event_rows']==1


def test_mechanical_half_phase_reference_survives_swapped_source_ownership(tmp_path):
    a,b=part(450,'a'),part(30,'b')
    b['frame']['receipt_utc']+=1000
    f=b['frame']
    tick=f.tick_half_pps_s.copy()
    f['tick_half_pps_s']=f.tock_half_pps_s
    f['tock_half_pps_s']=tick
    f['tick_phase30']=2*f.phase15+1
    f['tock_phase30']=2*f.phase15
    f.loc[0,'tick_half_pps_s']+=.0001
    f.loc[0,'full_pps_s']+=.0001
    result=build(tmp_path,[a,b])
    event=next(e for e in result['events'] if e['part_id']=='b' and e['type']=='half_excursion')
    assert event['side']=='tick' and event['mechanical_phase30']==1
    assert abs(event['residual_us']-100)<1e-6
    assert event['source_half_row']==2 and event['source_half_receipt_utc']==2000
    assessment=next(x for x in result['assessments'] if x['scope']=='session' and x['id']=='b')
    assert assessment['screening_available_rows']==30
    assert len([e for e in result['events'] if e['part_id']=='b' and e['type']=='half_excursion'])==1


def test_adjustment_preserves_whole_cycles_in_the_overall_rate(tmp_path):
    sample = part(45)
    cutoff = sample["frame"].iloc[20].receipt_utc
    result = module.build_observations([sample], tmp_path,
        [dict(id="before", start_utc=0,end_utc=cutoff),
         dict(id="after",start_utc=cutoff,end_utc=10000)], (1000,1100),"synchronome")
    pooled = next(a for a in result["assessments"] if a["scope"]=="pooled")
    settings = [a for a in result["assessments"] if a["scope"]=="regime"]
    assert pooled["complete_cycles"] == 3
    assert sum(a["complete_cycles"] for a in settings) == 2


def test_built_wheel_contains_review_runtime_assets(tmp_path):
    """Offline report assets remain available when installed from a wheel."""
    import importlib.resources
    from pathlib import Path
    import shutil
    import subprocess
    import sys
    import zipfile

    assets = ('report.html', 'style.css', 'explorer.css', 'selection.css',
              'report.js', 'explorer.js', 'variation.js', 'selection.js')
    package = importlib.resources.files('pendulum_analysis.review')
    project = Path(__file__).resolve().parents[2]
    source = tmp_path / 'source'
    source.mkdir()
    for name in ('pyproject.toml', 'README.md'):
        shutil.copy2(project / name, source / name)
    shutil.copytree(project / 'pendulum_analysis', source / 'pendulum_analysis',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    result = subprocess.run(
        [sys.executable, '-c',
         'from setuptools.build_meta import build_wheel; build_wheel("dist")'],
        cwd=source, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    wheel, = (source / 'dist').glob('*.whl')
    with zipfile.ZipFile(wheel) as archive:
        for name in assets:
            assert archive.read('pendulum_analysis/review/' + name) == package.joinpath(name).read_bytes()
