"""Coverage rules for the simplified pooled complete-cycle chart."""
import pandas as pd

from pendulum_analysis.review.stability_chart import supported_points


def test_requires_two_epochs_and_disjoint_support_without_filling_gaps():
    data = pd.DataFrame([
        dict(tau_s=30, adev_ppm=1.1, epochs=3, disjoint_allan_spans=25, status="available"),
        dict(tau_s=60, adev_ppm=.8, epochs=1, disjoint_allan_spans=40, status="available"),
        dict(tau_s=90, adev_ppm=.7, epochs=2, disjoint_allan_spans=19, status="available"),
        dict(tau_s=120, adev_ppm=.6, epochs=2, disjoint_allan_spans=20, status="available"),
        dict(tau_s=150, adev_ppm=.5, epochs=2, disjoint_allan_spans=20, status="cadences differ"),
    ])
    points = supported_points(data)
    assert points.tau_s.tolist() == [30, 120]
