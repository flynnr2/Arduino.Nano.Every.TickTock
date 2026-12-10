import numpy as np
import pandas as pd

from pendulum_analysis.review.motion_history import individual_passages, time_summary


def test_time_quantiles_use_receipt_of_each_source_half_on_odd_anchor():
    frame = pd.DataFrame(dict(source_row=[1,2,3], sequence_extended=[10,11,12], epoch=0,
                              receipt_utc=[59.7,61.7,63.7], calibrated_valid=[True,True,False],
                              tick_source_row=[2,3,np.nan], tock_source_row=[1,2,3],
                              impulse_aligned=True, tick_phase30=[1,3,5], tock_phase30=[0,2,4],
                              tick_blocked_pps_s=[.02,.025,.025], tock_blocked_pps_s=[.01,.015,.02],
                              full_pps_s=[1.999,2.001,2.0], tick_half_pps_s=1.0, tock_half_pps_s=1.0))
    part=dict(id='part-0003', frame=frame, settings=dict(profile='synchronome', swing_period_s=2.,
                                                        optical_path_mm=3., pivot_to_beam_mm=1200.))
    obs=individual_passages([part],(0,60),[])
    assert not obs.reference.any()
    curves,seconds=time_summary(obs,'all')
    assert seconds==60
    first=curves.loc[(curves.direction=='aligned tick')&(curves.bin_utc==0)].iloc[0]
    assert first.passages==1 and first.speed_mm_s_p50==300
    assert np.isclose(first.amplitude_deg_p50,np.rad2deg(300*1.999/(2*np.pi*1200)))
    tick=curves.loc[curves.direction=='aligned tock'].iloc[0]
    assert tick.passages==2 and tick.bin_utc==60
    np.testing.assert_allclose([tick.speed_mm_s_p25,tick.speed_mm_s_p50,tick.speed_mm_s_p75],
                               np.percentile([150.,120.],[25,50,75]))


def test_unanchored_passages_are_neutral_and_receivers_stay_separate():
    obs=pd.DataFrame(dict(part=['a','a','a','b'], epoch=0,run=[1,1,2,1],setting=0,utc=[6.,8.,10.,6.],
                     phase=[np.nan]*4,speed_mm_s=[2.,4.,8.,10.],amplitude_deg=[.1,.3,.4,.5]))
    result,_=time_summary(obs,'all')
    assert set(result.direction)=={'both directions'}
    assert result.passages.tolist()==[2,1,1]
    np.testing.assert_allclose(result.speed_mm_s_p50,[3.,8.,10.])
    selected,_=time_summary(obs,'b')
    assert len(selected)==1 and selected.amplitude_deg_p50.iloc[0]==.5
