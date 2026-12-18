"""Disruption presentation must not turn absent diagnostics into health."""
import pandas as pd

from pendulum_analysis.dual_pps.disruption_report import write_disruption_section


def test_disruption_overview_exposes_missing_rx_and_escapes_notes():
    summary = {'full': {'headline': 'No observed post-startup PPS breaks'},
               'warnings': ['Receiver rx evidence unavailable <unknown>']}
    html = write_disruption_section(summary, {}, compact=True)
    assert 'No observed post-startup PPS breaks' in html
    assert 'Receiver rx evidence unavailable &lt;unknown&gt;' in html
    assert '<unknown>' not in html
    assert '#tab-health' in html


def test_disruption_tables_keep_scope_and_bound_html_without_hiding_exports():
    summary = {'full': {'physical': {'sequence_gaps': 0},
                        'diagnostics': {'rx': {'missing': 4, 'present_zero': 0}}},
               'new': {'physical': {'sequence_gaps': 1}}, 'warnings': []}
    issues = pd.DataFrame({'issue': ['rejected frame'] * 101, 'phase': ['post_startup'] * 101,
                           'raw': ['<unsafe>'] * 101})
    html = write_disruption_section(summary, {'disruption_issues': issues})
    assert 'New since baseline' in html and 'rx / missing' in html
    assert 'first 100 of 101' in html and 'csv/disruption_issues.csv' in html
    assert '<unsafe>' not in html
    assert 'not counts of faulty sentences or independent incidents' in html
    assert 'does not prove a missing PPS edge' in html


def test_physical_break_positions_and_export_are_visible():
    physical = pd.DataFrame({'kind': ['sequence_gap'], 'path': ['PCPS'],
                             'seq': [42], 'pps_utc': ['2033-01-01T00:00:42Z']})
    html = write_disruption_section({'full': {'physical': {'sequence_gap': 1}}},
                                    {'disruption_physical': physical})
    assert '2033-01-01T00:00:42Z' in html and 'sequence_gap' in html
    assert 'csv/disruption_physical.csv' in html
