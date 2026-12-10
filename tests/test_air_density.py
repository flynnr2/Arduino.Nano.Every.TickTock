"""Numerical reference, validity, broadcasting and moist-air behaviour."""
import math
import numpy as np
import pytest
from pendulum_analysis.air_density import cipm2007, legacy_density, density_array, density_values


def test_reference_values_and_original_equation():
    # Independent full-precision evaluation of Picard eq. (1), Appendix A;
    # benchmark at p=101325 Pa, t=20 °C, h=.5, xCO2=.0004.
    assert cipm2007(20,50,1013.25) == pytest.approx(1.1993138954744933, abs=2e-13)
    assert cipm2007(20,0,1013.25) == pytest.approx(1.2045573416280522, abs=2e-13)
    assert legacy_density(20,50,1013.25) == pytest.approx(1.198866258805397, abs=2e-13)
    assert cipm2007(20,100,1013.25) < cipm2007(20,50,1013.25) < cipm2007(20,0,1013.25)
    assert cipm2007(20,50,1013.25,800) > cipm2007(20,50,1013.25,400)
    assert cipm2007(21,50,1013.25) < cipm2007(20,50,1013.25)
    assert cipm2007(20,50,1020) > cipm2007(20,50,1013.25)


@pytest.mark.parametrize('values',[(14.99,50,1000),(27.01,50,1000),(20,-1,1000),(20,101,1000),(20,50,599),(20,50,1101),(None,50,1000),(True,50,1000),(math.nan,50,1000),(20,math.inf,1000)])
def test_unavailable_outside_recommended_range(values):
    assert cipm2007(*values) is None


@pytest.mark.parametrize('t,reference', [(0,1.2916247681483926),(5,1.2677096381431936),
                                        (9,1.249036628590448),(40,1.1119887690097336)])
def test_operating_range_matches_coolprop_reference(t, reference):
    # CoolProp 7.2.0 ASHRAE RP-1485 moist-air density at 50% RH and 1013.25 hPa.
    values = density_values(t,50,1013.25)
    assert cipm2007(t,50,1013.25) is None
    assert values['density_extrapolated'] is True
    assert values['density_kg_m3'] == pytest.approx(reference, rel=5e-5)
    assert density_array(t,50,1013.25) == values['density_kg_m3']


def test_boundary_units_and_array_adapter():
    assert cipm2007(15,0,600) is not None
    assert cipm2007(27,100,1100) is not None
    assert cipm2007(20,50,101325) is None  # Pa must not silently pass as hPa.
    actual=density_array([[20],[21]], [0,50,100],1013.25)
    assert actual.shape==(2,3)
    assert actual[0,1]==cipm2007(20,50,1013.25)
    assert density_values(15,50,1000)['density_extrapolated'] is False
    assert density_values(27,50,1000)['density_extrapolated'] is False
    assert density_values(14.99,50,1000)['density_kg_m3'] > cipm2007(15,50,1000)
    assert density_values(27.01,50,1000)['density_kg_m3'] < cipm2007(27,50,1000)
    assert np.isnan(density_array([-0.01,40.01],50,1000)).all()
    assert density_values(5,50,101325)['density_extrapolated'] is None
    assert density_values(5,None,1000)['density_kg_m3'] is None
