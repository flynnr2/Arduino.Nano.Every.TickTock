"""Synthetic recurrence checks; no captured experiment data belongs here."""
import numpy as np
import pandas as pd

from pendulum_analysis.dual_pps.features import analyze_features


def test_known_five_minute_signal_has_repeated_correlation_peaks():
    t = np.arange(200)
    gates = pd.DataFrame(dict(gate_seconds=60, elapsed_midpoint_seconds=t*60.,
                              direct_error_hz=.2*np.sin(2*np.pi*t/5)))
    result = analyze_features(gates, 16_000_000)
    acf = result['tables']['rate_autocorrelation'].set_index('lag_minutes').correlation
    assert acf[5] > .9 and acf[5] > acf[4] and acf[5] > acf[6]
    assert acf[10] > .8


def test_missing_gate_splits_operations_instead_of_joining_short_runs():
    t = np.r_[np.arange(30), np.arange(31, 61)]
    gates = pd.DataFrame(dict(gate_seconds=60, elapsed_midpoint_seconds=t*60., direct_error_hz=np.zeros(len(t))))
    result = analyze_features(gates, 16_000_000)
    assert result['tables']['rate_autocorrelation'].empty


def test_cycle_and_phase_units_on_a_synthetic_five_minute_excursion():
    x = np.zeros(31);x[15] = -.08
    gates = pd.DataFrame(dict(gate_seconds=300, elapsed_midpoint_seconds=np.arange(31)*300.,
                             direct_error_hz=x, ir_error_hz=x))
    event = analyze_features(gates, 8_000_000)['summary']['selected_dips'][0]
    assert event['extra_cycles'] == -24
    assert event['equivalent_phase_ns'] == -3000
    assert event['ir_minus_direct_hz'] == 0
