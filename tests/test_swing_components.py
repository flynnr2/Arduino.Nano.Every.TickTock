import json
import re
import numpy as np
import pandas as pd
import pytest
from scipy.integrate import trapezoid
from pendulum_analysis.swing_components import core
from pendulum_analysis.swing_components.distributions import layout_hints
from pendulum_analysis.swing_components.rendering import safe_json


def events(n=240,nominal=2.):
    seq=np.arange(n);t=nominal*seq
    return dict(sequence=seq,phase=seq%15,epoch=np.zeros(n,int),source_row=seq+2,
        valid=np.ones(n,bool),error_us=10*np.sin(seq*.31)+.02*seq,start_s=t,end_s=t+nominal,nominal_s=nominal)


@pytest.mark.parametrize('nominal',[2.,3.])
def test_rolling_means_ranges_and_local_sd_never_bridge_gap(nominal):
    e=events(nominal=nominal);e['valid'][70]=False
    dense,sparse,_=core.rolling(e)
    for s in [dense,sparse]:
        for i in np.flatnonzero(np.isfinite(s.range)):
            mask=(s.run==s.run[i])&(s.t>s.t[i]-120)&(s.t<=s.t[i])
            assert s.range[i]==pytest.approx(np.ptp(s.mean[mask]),abs=1e-10)
            assert s.sd[i]==pytest.approx(np.std(s.mean[mask]),abs=1e-10)
        for rid in np.unique(s.run):
            indices=np.flatnonzero(s.run==rid)
            assert np.isnan(s.range[indices][s.t[indices]-s.t[indices[0]]<120]).all()
    cycles=core.cycles(e)
    np.testing.assert_array_equal(sparse.seq,cycles['seq']+14)
    np.testing.assert_allclose(sparse.mean,cycles['mean'])
    for i,seq in enumerate(dense.seq):
        support=np.arange(seq-14,seq+1)
        assert e['valid'][support].all()
        assert dense.mean[i]==pytest.approx(e['error_us'][support].mean())


def test_known_spectral_frequency_keeps_physical_power():
    n=8192;t=np.arange(n)*30.;y=2*np.sin(2*np.pi*t/94.)
    spectra,_=core.spectra(dict(mean=y,seq=np.arange(n)*15,t=t,runs=[slice(0,n)]))
    for s in spectra:
        f,p=s['frequency_hz'],s['psd_us2_per_hz']
        assert abs(f[np.argmax(p)]-1/94.)<=1/(s['segment_cycles']*30.)
        assert trapezoid(p,f)==pytest.approx(2.,abs=.05)


def test_layout_hints_are_local_and_not_a_fixed_impulse_mask():
    a=np.random.default_rng(0).normal(0,20,(2000,15));a[:,6]+=3000;a[:,7]+=1500
    _,seeds,_=layout_hints(a);assert seeds==[6,7]
    _,seeds,_=layout_hints(np.random.default_rng(1).normal(0,500,(2000,15)))
    assert seeds==[]


def test_embedded_json_preserves_data_without_script_end_tag():
    value={'label':'</script><script>example</script>'}
    encoded=safe_json(value)
    assert '</script>' not in encoded
    assert json.loads(encoded)==value


def test_stability_matches_direct_block_differences_and_pca_recovers_rank_two():
    f=np.sin(np.arange(120)*.17)*2e-6+np.arange(120)*1e-9
    c=dict(mean=(2/(1+f)-2)*1e6,seq=np.arange(120)*15,t=np.arange(120)*30.,runs=[slice(0,120)])
    table,_=core.stability(c);actual=2/(2+c['mean']/1e6)-1
    for row in table.itertuples():
        m=row.averaging_cycles
        direct=np.array([actual[i:i+m].mean() for i in range(len(actual)-m+1)])
        adev=np.sqrt(np.mean((direct[m:]-direct[:-m])**2)/2)*1e6
        hdev=np.sqrt(np.mean((direct[2*m:]-2*direct[m:-m]+direct[:-2*m])**2)/6)*1e6
        np.testing.assert_allclose([row.adev_ppm,row.hdev_ppm],[adev,hdev],rtol=1e-7,atol=1e-10)
    scores=np.column_stack([np.sin(np.arange(500)*.11)*50,np.cos(np.arange(500)*.07)*10])
    loading=np.zeros((2,15));loading[0,6:8]=[1,1];loading[1,6:8]=[-1,1]
    a=scores@loading+np.arange(15)
    model=core.pca(dict(phases=a))
    assert model['fraction'][:2].sum()==pytest.approx(1)
    np.testing.assert_allclose(model['scores']@model['loadings'][:3]+model['phase_means_us'],a,atol=1e-10)


def test_rolling_display_limits_keep_extreme_values_and_full_range(tmp_path, monkeypatch):
    from pendulum_analysis.swing_components import plots
    from matplotlib import pyplot as plt
    n = 202
    means = np.sin(np.arange(n)*.2); means[0], means[-1] = -1000, 1000
    ranges = np.full(n, 2.); ranges[-1] = 1000
    series = core.Series(np.arange(n)*2., means, np.arange(n)+14, np.zeros(n, int),
                         ranges, np.full(n, 60), means-ranges/2, means+ranges/2, ranges/4)
    before = series.frame().copy(deep=True)
    bounds = []
    def capture(fig, path):
        bounds.extend(ax.get_ylim() for ax in fig.axes)
        plt.close(fig)
    monkeypatch.setattr(plots, 'save', capture)
    rows = plots.rolling(series, tmp_path/'rolling.png', 'Synthetic epoch')
    assert bounds[0][0] > -10 and bounds[0][1] < 10
    assert bounds[1][0] == 0 and bounds[1][1] < 3
    assert {row['value'] for row in rows} == {-1000., 1000.}
    assert {row['end_seq'] for row in rows} == {14, n+13}
    assert (tmp_path/'rolling_full_range.png').is_file()
    pd.testing.assert_frame_equal(before, series.frame())


def test_stability_uses_clear_open_support_markers_and_thicker_lines(tmp_path, monkeypatch):
    from pendulum_analysis.swing_components import plots
    from matplotlib import pyplot as plt
    table = pd.DataFrame(dict(tau_s=[30., 60., 120.], adev_ppm=[1., .8, .6],
                              hdev_ppm=[.9, .7, .5], low_support=[False, False, True]))
    before = table.copy(deep=True)
    inspected = []
    def capture(fig, path):
        ax = fig.axes[0]
        assert all(line.get_linewidth() >= 2 for line in ax.lines)
        for collection in ax.collections:
            x = collection.get_offsets()[:, 0]
            if (x == 120).any():
                assert x.tolist() == [120.]
                np.testing.assert_array_equal(collection.get_facecolors()[0], [1., 1., 1., 1.])
            else:
                assert 120. not in x
        labels = [text.get_text() for text in ax.get_legend().get_texts()]
        assert any('Filled: ≥10' in label for label in labels)
        assert any('Open: <10' in label for label in labels)
        inspected.append(True); plt.close(fig)
    monkeypatch.setattr(plots, 'save', capture)
    plots.stability(table, tmp_path/'stability.png', 'Synthetic')
    assert inspected
    pd.testing.assert_frame_equal(table, before)


def test_local_rolling_support_csv_and_full_range_chart_are_linked(tmp_path):
    from pendulum_analysis.swing_components.variation import render
    from pendulum_analysis.suite.common import Settings
    from pendulum_analysis.suite.report import _table
    data = events(n=600)
    result = render(data,core.cycles(data),0,tmp_path,Settings(),_table)
    assert 'swing_e0_average_and_range_full_range.png' in result['plots']
    assert 'Full-range variation and off-scale observations' in result['html']
    assert 'variation-e0--extent' in result['html']
    assert 'swing_e0_variation_offscale_points.csv' in result['html']
