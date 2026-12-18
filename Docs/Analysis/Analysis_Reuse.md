# Reusing completed receiver analyses

The daily workflow can reuse a verified native PPS or period report for a receiver
session that is no longer active. Fresh retrieval, capture selection, RAW receipt
matching and continuity checks still run. The active session always runs both
normal analysis packages, even when its input bytes happen to match. Unknown
activity disables reuse. Pooled reports, operating-regime comparisons and saved
seismic context are rebuilt from the current independent children.

This changes execution cost, not calibration, phase assignment, interval
eligibility, complete cycles, rolling windows or reset handling. A mechanical
adjustment is still an annotation. No computation is joined across a reset.

## Daily commands

Use a clean committed checkout and its absolute `PYTHONPATH`, as required by the
audited capture workflow. A run must already contain `production-checkout.json`,
`run-context.json`, `download-audit.json`, `selection-audit.json`, normalized
`operator-context.json`, prepared per-panel inputs and the preceding published
run identified by `previous_target`.

```text
python -m pendulum_analysis.daily RUN pps
python -m pendulum_analysis.daily RUN swing
```

Each independent pendulum analysis keeps the Synchronome profile, impulse
alignment, interval exports, all four components and 24-hour motion distributions.
Activity comes from the freshly retrieved active session identity, never a panel
number. The guarded runner verifies the selected commit, checkout cleanliness and
actual imported module paths before and after execution.

After all child checks and report annotations, build the combined indexes normally
and seal the final native child files. Do not change a sealed child afterward.
Seismic attachment and top-level coverage annotations can follow because they do
not change native children.

```text
python -m pendulum_analysis.daily RUN seal
python -m pendulum_analysis.daily RUN verify
```

After writing the reuse audit, the seal refreshes Acquisition System Diagnostics
at `RUN/pps_analysis/report.html`. Three primary tabs cover PPS ISR and
oscillator behaviour, IR ISR and oscillator behaviour, and the IR/PPS ISR
comparison. The supporting sections show the available Nano, Pi and recording
evidence and disclose missing inputs. The final presentation preserves sealed
native reports and stored PPS calculations. See [Acquisition System Diagnostics](Clock_Swing_Analysis.md#acquisition-system-diagnostics).

The existing final verifier and atomic latest-result publication remain required.
Copies are independent files, not links to the preceding run; deleting the prior
publication does not remove current input, receipt or derived evidence.

## What invalidates reuse

The content key includes all actual prepared files and receipt witnesses, optional
status/period inputs, PPS calibration support, receiver/contract identity, resolved
settings and output options, normalized operator observations, analysis code and
assets, and validation runtime/dependency versions. Operator-context matching is
conservative: a change anywhere in the supplied normalized context invalidates the
request. Changing only a Git revision or documentation does not invalidate
byte-identical analysis implementations.

Every sealed output file and directory is checked before copying, during copying
and before destination publication. Missing, changed, extra or symlinked files
cause rejection. A corrupt seal is never silently replaced with a new trusted
baseline. Copies retain CSV, plot and scientific asset bytes; verified input and
receipt paths are rebound to the new run. Source changes during copying cannot
publish a partially copied report.

`analysis_origin` and native `production_source` identify the original computation
revision. `validation_source` identifies the current committed implementation that
validated reuse. The execution logs distinguish `computed` and `reused`; the
combined report remains a fresh computation at the current revision.

## Initial published-evidence baseline

Older published reports predate reuse manifests. They normally miss the cache.
For a controlled first adoption, `--bootstrap-previous` explicitly permits a seed
from the preceding fully verified publication. It checks protected native output
and input hashes, resolved settings, recorded dependency versions, and the source
archive against both the selected and original computation commits. The seed is
made on a temporary copy; the published source report remains untouched.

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
