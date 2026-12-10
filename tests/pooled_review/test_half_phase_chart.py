"""Checks for individual-half pooling after mechanical phase alignment."""
import pandas as pd

from pendulum_analysis.review.half_phase_chart import phase_changes, half_phase_chart


def _halves():
    rows = []
    for phase, side, error in ((0, "tick", 1.), (0, "tock", 3.),
                               (1, "tock", -2.), (1, "tick", 2.)):
        rows.append(dict(part="reference", side=side, phase=phase,
                         error=error, reference=True))
    for part, side, error in (("a", "tick", 1.), ("a", "tick", 2.),
                              ("a", "tick", 3.), ("a", "tick", 4.),
                              ("b", "tock", 30.)):
        rows.append(dict(part=part, side=side, phase=0,
                         error=error, reference=False))
    rows.append(dict(part="b", side="tick", phase=1, error=4., reference=False))
    return pd.DataFrame(rows)


def test_pooled_median_uses_all_individual_halves_regardless_of_original_side():
    points = phase_changes(_halves(), "all").set_index("phase")
    assert points.loc[0, "count"] == 7
    assert points.loc[0, "reference_median_us"] == 2
    assert points.loc[0, "median_us"] == 1  # raw median 3, minus reference 2
    assert points.loc[0, "aligned_direction"] == "tick"
    assert points.loc[1, "aligned_direction"] == "tock"


def test_single_chart_uses_mechanical_parity_and_excludes_unreferenced_phase(tmp_path):
    rows = _halves()
    rows.loc[len(rows)] = dict(part="a", side="tock", phase=2, error=5., reference=False)
    assert phase_changes(rows, "a").phase.tolist() == [0]
    html = half_phase_chart(rows, tmp_path, "all")
    assert "Even phases" in html
    values = pd.read_csv(tmp_path / "assets/charts/all/mechanical_half_phase_change.csv")
    assert values.aligned_direction.tolist() == ["tick", "tock"]
    assert (tmp_path / "assets/charts/all/mechanical_half_phase_change.png").is_file()
