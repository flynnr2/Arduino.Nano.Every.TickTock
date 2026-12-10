"""Regression checks for the comparison dates and the headline rate basis."""
from datetime import datetime, timezone

import pandas as pd
import pytest

from pendulum_analysis.review.trends import trend_section
from pendulum_analysis.review.selection import SelectionContext
from .test_selection import context


def timestamp(day, hour=0):
    return datetime(2026, 11, day, hour, tzinfo=timezone.utc).isoformat()


def test_missing_historical_window_does_not_block_assessment(tmp_path, monkeypatch):
    engine = context(tmp_path, monkeypatch)
    assert engine.reference == (1000., 1900.)
    engine.audit['operator_context'] = {}
    unbounded = SelectionContext(engine.run, engine.base_root,
        loaded=(engine.audit, engine.pooled, engine.parts), shared_manifest=engine.base)
    result = unbounded.build(['part-0007'], tmp_path / 'no-history')
    assert not result['referenceAvailable']
    assert result['selection']['compare_reference'] is False
    assert 'rate' in result['scopes']['all']['metrics']
    with pytest.raises(ValueError, match='No supported historical'):
        unbounded.build(['part-0007'], tmp_path / 'unsupported', compare_reference=True)


def test_headline_hour_and_same_setting_use_distinct_populations(tmp_path):
    # Use measured cycles in two settings plus an incomplete final clock hour.
    start = pd.Timestamp(timestamp(1)).timestamp()
    cycles = []
    for hour,setting,pid,rate,number in [(1,'a','part-0001',1,120),(2,'b','part-0001',-.1,100),
                                        (3,'b','part-0002',-.3,110),(4,'b','part-0002',10,2)]:
        period=2/(1+rate/86400)
        for n in range(number):
            t=start+hour*3600+n*30
            cycles.append(dict(first=t,last=t+28,epoch=0,series_run=1,part=pid,regime=setting,n=15,
                               duration=15*period,period=period,arc=2.34))
    frame=pd.DataFrame(cycles)
    result,_=trend_section(frame,'all',2,tmp_path,[],{'a':'Setting 1','b':'Setting 2'},
                           {'part-0001':'blue','part-0002':'orange'},15)
    assert '-0.300 s/day' in result and '1,650 periods' in result
    used=frame.loc[frame.regime.eq('b')]
    average=86400*(2*used.n.sum()/used.duration.sum()-1)
    assert f'{average:+.3f} s/day' in result and 'across 2 recordings' in result
    assert '2.340°' in result and 'latest 300 periods' in result
