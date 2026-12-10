"""Synthetic acquisition-order checks for the pooled mechanical coordinate."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.review.alignment import check_alignment


def odd_anchor_pair():
    source = pd.DataFrame(dict(source_row=[2,3], seq=[7,8], sequence_extended=[7,8], epoch=[0,0],
                               edge0_tcb0=[11,31], edge4_tcb0=[31,51], calibrated_valid=[True,True]))
    for side, values in [('tick',[.99, .98]), ('tock',[1.01,1.02])]:
        for suffix in ('_s','_pps_s'):
            source[side + '_half'+suffix] = values
            source[side + '_blocked'+suffix] = [.02,.02]
            source[side + '_open'+suffix] = np.array(values)-.02
    source['full_pps_s'] = source.tick_half_pps_s+source.tock_half_pps_s
    paired = source.copy()
    paired['calibrated_valid'] = [True,False]
    paired['tick_source_row'], paired['tock_source_row'] = [3,np.nan], [2,3]
    paired['tick_source_sequence'], paired['tock_source_sequence'] = [8,np.nan], [7,8]
    paired['tick_phase30'],paired['tock_phase30'],paired['phase15'] = [1,3],[0,2],[0,1]
    paired['impulse_aligned'] = True
    for name in source.filter(regex='^tick_').columns:
        paired[name] = source[name].shift(-1)
    paired['full_pps_s'] = paired.tick_half_pps_s+paired.tock_half_pps_s
    return paired,source


def check(paired,source):
    return check_alignment(paired,source,SimpleNamespace(cycle_events=15),
                           [dict(epoch=0,anchor_phase30=15,status='aligned')], 'synthetic')


def test_odd_anchor_uses_the_next_tick_and_counts_the_unpaired_end():
    p, s = odd_anchor_pair()
    counts = check(p,s)
    assert (counts['adjacent_rows'], counts['halves'], counts['lost_to_pairing']) == (1,2,1)
    assert p.at[1,'source_calibrated_valid']
    assert p.at[0,'source_tick_half_pps_s']==.99 and p.at[0,'tick_half_pps_s']==.98


@pytest.mark.parametrize('problem',['wrong_phase','broken_edge','wrong_duration','duplicate_half'])
def test_unverified_mechanical_pair_is_rejected(problem):
    p,s=odd_anchor_pair()
    if problem=='wrong_phase':
        p.at[0,'tick_phase30']=0
    elif problem=='broken_edge':
        s.at[1,'edge0_tcb0']=32
    elif problem=='wrong_duration':
        p.at[0,'tick_half_pps_s']=.99
    else:
        p.at[1,'calibrated_valid']=True
        p.at[1,'tick_source_row']=3
    with pytest.raises(ValueError):
        check(p,s)
