# Reusing completed receiver analyses

The audited daily workflow reuses verified native PPS or period reports for
closed receiver sessions. It computes fresh reports for the active session and
whenever activity is unknown. Retrieval, capture selection, RAW receipt checks
and continuity checks run for every daily result. Pooled reports, regime
comparisons and seismic context are rebuilt from the independent results.

## Daily commands

Use the clean checkout bound by `production-checkout.json`. Prepare
`run-context.json`, `download-audit.json`, `selection-audit.json`,
`operator-context.json` and the per-panel inputs first. `previous_target` in the
run context identifies the preceding publication, when available. The daily
runner binds child imports to the selected checkout.

```text
python -m pendulum_analysis.daily RUN pps
python -m pendulum_analysis.daily RUN swing
```

The daily period calculation uses the Synchronome profile, impulse alignment,
full interval exports and 24-hour motion distributions. Once the child checks
and annotations finish, build the combined indexes and seal the native files.
Attach seismic context or top-level coverage after sealing.

```text
python -m pendulum_analysis.daily RUN seal
python -m pendulum_analysis.daily RUN verify
```

Sealing refreshes [Acquisition System Diagnostics](Clock_Swing_Analysis.md#acquisition-system-diagnostics)
in `RUN/pps_analysis/report.html`. Run final verification before publishing the
latest result. Copied outputs are independent of the preceding run.

## What invalidates reuse

Reuse requires matching prepared files, receipt witnesses, receiver identity,
contract, calibration support, settings, operator context, analysis code,
assets and runtime dependencies. Even an operator note outside the selected
range invalidates the request. A documentation-only commit can reuse the same
analysis when its inputs and implementation still match.

The runner verifies every sealed output before, during and after copying.
Missing, changed, extra or symlinked files reject the candidate. Verified input
and receipt paths are rebound to the new run and product bytes are retained.

`analysis_origin` and native `production_source` identify the original computation
revision. `validation_source` identifies the current committed implementation that
validated reuse. The execution logs distinguish `computed` and `reused`; the
combined report remains a fresh computation at the current revision.

## Initial published-evidence baseline

For a report predating reuse manifests, `--bootstrap-previous` can seed reuse
from the preceding verified publication. It compares protected input and product
hashes, resolved settings, recorded dependencies and the archived implementation
against the selected and original commits. It seals a temporary copy.

Bootstrap provenance states its scope: it certifies the validated published
products and seals their full present inventory, rather than claiming every
historical byte was independently rederived. Dependencies missing from legacy
provenance are recorded as a current validation snapshot, not an invented original
runtime. That snapshot is part of subsequent invalidation. Future runs use the
normal sealed manifests and need no bootstrap option.

The generic `pendulum_analysis.report_reuse` API exposes `build_request`,
`seal_report`, `verify_report` and `try_reuse` for other audited callers. It requires
explicit freeze evidence and supports atomic no-replace publication on the normal
macOS and Linux analysis hosts. Its caller remains responsible for selection and
final scientific verification.
