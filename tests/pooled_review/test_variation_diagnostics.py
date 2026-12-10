"""Native support and exact-value exports for local variation."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from pendulum_analysis.pooled_swing import _collect
from pendulum_analysis.review.variation_diagnostics import variation_data, variation_diagnostics, variation_summary
from tests.test_pooled_swing import part


def test_native_rolling_values_and_missing_fresh_support_are_exported_unchanged():
    a = part("a", n=240)
    a["frame"].loc[100, "calibrated_valid"] = False
    native = _collect([a])
    rolling, payload = variation_data(native)
    assert len(rolling) == sum(len(group["rows"]) for group in payload["groups"])
    assert set(group["sampling"] for group in payload["groups"]) == {"dense", "cycle"}
    fields = payload["fields"]
    for group in payload["groups"]:
        rows = pd.DataFrame(group["rows"], columns=fields)
        source = rolling.loc[rolling.report_id.eq(group["report_id"]) &
            rolling.analysis_epoch.eq(group["analysis_epoch"]) & rolling.sampling.eq(group["sampling"]) &
            rolling.valid_run.eq(group["run"])].sort_values("elapsed_end_s")
        np.testing.assert_allclose(rows.mean_period_minus_nominal_us, source.mean_period_minus_nominal_us)
        assert rows.end_seq.tolist() == source.end_seq.tolist()
        fresh = rows.elapsed_end_s-rows.elapsed_end_s.iloc[0] < 120
        assert rows.loc[fresh, "trailing_range_us"].isna().all()
        assert rows.loc[fresh, "trailing_sd_us"].isna().all()
    assert rolling.groupby("sampling").valid_run.nunique().to_dict() == {"cycle": 2, "dense": 2}
    json.dumps(payload, allow_nan=False)


def test_support_summary_counts_every_value_without_imputing_ranges():
    products = _collect([part("a", n=60), part("b", n=240, offset=500)])
    rolling, _ = variation_data(products)
    summary = variation_summary(rolling)
    assert len(summary) == 6
    for row in summary.itertuples():
        selected = rolling.loc[rolling.sampling.eq(row.sampling), row.metric]
        values = selected[np.isfinite(selected)]
        assert row.native_points == len(selected)
        assert row.available_points == len(values)
        assert row.unavailable_points == len(selected)-len(values)
        assert row.minimum == values.min()
        assert row.maximum == values.max()
    assert set(summary.recordings) == {2}


def test_artifacts_are_scoped_and_deferred_data_is_a_rebasable_anchor(tmp_path):
    a = part("selected", n=90)
    products = _collect([a])
    html = variation_diagnostics([a], products, tmp_path, "selected")
    folder = tmp_path/"assets/charts/selected"
    assert (folder/"local_variation_central98.png").is_file()
    assert (folder/"local_variation_full.png").is_file()
    table = pd.read_csv(folder/"local_variation_values.csv.gz")
    assert len(table) == len(products["rolling"])
    assert set(table.report_id) == {"selected"}
    scripts = list(folder.glob("variation-*.js"))
    assert len(scripts) == 1
    source = scripts[0].read_text()
    assert "window.VARIATION_DATA[" in source
    assert "NaN" not in source
    assert f'href="assets/charts/selected/{scripts[0].name}"' in html
    assert 'class="variation-data"' in html
    assert "data-url=" not in html and "<script" not in html
    assert "central 98%" in html and "Inspect a time interval" in html
    assert not (tmp_path/"assets/charts/all").exists()


def test_short_or_empty_support_remains_unavailable(tmp_path):
    html = variation_diagnostics([], {}, tmp_path, "all")
    assert "No consecutive eligible 15-period means" in html
    products = _collect([part("a", n=30)])
    summary = variation_summary(variation_data(products)[0])
    assert summary.loc[summary.metric.eq("trailing_range_us"), "available_points"].eq(0).all()
