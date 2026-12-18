# Offline response analysis

The Pi records and serves saved observations. Historical response calibration,
phase fitting, environmental regressions and earthquake processing do not run
from browser requests or a saved-view service. The causal live estimator and
capture-time environmental enrichment remain separate and unchanged.

## Prepare a result on a computer

Install the full analysis package and the Pi reader in a computer environment:

```sh
python3 -m venv .venv-offline
. .venv-offline/bin/activate
python -m pip install . ./Raspberry.Pi
```

Use a verified, quiescent **copy** of the complete enriched data and archive
union. Preserve every original member, including `ANALYSIS.jsonl` associations,
RAW receipts, manifests, lifecycle/provenance files, catalogue and the copied
`.response-history/captures.sqlite3`. A normal date-range dashboard download
contains selected closed recording sets; it is not a complete analysis backup.
The supported complete handoff is the verified backup's copied data and archive
recording roots, with the frozen cache captured through SQLite online backup.
Point the command at those roots wherever the backup stores them; it does not
require the Pi's absolute directory layout. Do not point it at live originals.

```sh
python -m pendulum_pi.response_history prepare \
  --data-root COPY/data \
  --archive-root COPY/archive \
  --reference-cache COPY/data/.response-history/captures.sqlite3 \
  --cache-dir WORK/response \
  --start 2001-02-03T12:00:00Z \
  --end 2001-02-04T12:00:00Z \
  --target-period 2.0 \
  --output WORK/response.json
```

These are working command entry points. Installed environments also expose
`pendulum-response prepare` with the same options.
Omit `--archive-root` only when every retained evidence family is in the copied
data root. `--session` accepts a saved observation UUID and requires the copied
history database. `--target-period` is the display comparison target, not a fit.
These dates are synthetic. Use your recording's start and end with explicit
timezones, or supply Unix seconds.

The command hashes every copied segment member before and after calculation,
rejects changed copies, and writes only its separate workspace and output. It
reads canonical accepted PPS/period captures and their unique RAW receipt
associations from the active/archive union. Existing captured environmental
associations stay byte-identical; the command does not reconstruct them.

`--reference-cache` seeds a new workspace with a read-only online SQLite backup
of the supplied frozen cache and records its SHA-256 identity. Supply a snapshot
without a live WAL/journal. Keep the workspace for subsequent runs: its frozen
references are scientific state, not an expendable UI cache. Reusing it with a
different source reference identity is rejected. If a reviewed analysis truly
needs a new reference lineage, choose a fresh workspace and explicitly replace
`--reference-cache ...` with `--new-reference`. That decision is recorded in the
result; missing historical references never silently become new ones.

The native historical algorithm is retained: qualified PPS calibration, verified
counter epochs and rotations, explicit gaps/resets, complete independent
15-period cycles and a frozen 20-cycle phase reference. The v1 JSON
field `swings` contains individual period observations. Display reduction keeps
original extrema per continuous run. Retrospective support and RAW receipt UTC
labels are explicit; these plots are not the live causal estimate. Inferred
startup receipt labels retain the original RAW timestamp and an inference flag.
If your station has a [declared clean-period boundary](../Raspberry.Pi/OBSERVATORY.md#station-reference),
add `--station-reference FILE` with a copy of its declaration. Artifact coverage
records the timestamp and whether the requested range spans it. With no
declaration, the boundary is null. Capture validity and continuity checks
still apply. Saved artifacts retain the declaration they were prepared with.

## View the result offline

From the repository on the computer, render the prepared artifact to a new,
self-contained HTML file:

```sh
python tools/render_prepared_response.py WORK/response.json --output WORK/response.html
```

Open `WORK/response.html` in a browser on that computer. It needs no network or
running server. The tool validates the original artifact and embeds its preserved
values, references and provenance without reading recording paths, refitting or
writing the input. An existing output path is refused. The viewer shows two
independent vertical scales for the 15-period cycle means and phase-corrected
individual periods; hover inspects original values, and dragging zooms both UTC
axes together. A gain-per-day choice is available only for a positive target
recorded in the artifact. Zoom does not recompute coverage counts or manufacture
additional points; reset returns to the complete prepared interval.

Detailed response results stay on the computer. The Pi dashboard instead shows
**Cycle shape**, a lightweight live median optical-motion profile already
calculated by its normal estimator. It has no prepared-response viewer or
`/api/response` route, and this workflow requires no result transfer or import to
the Pi. Previously imported derived artifacts are preserved by the web update.

## Artifact contract

`pendulum.prepared-response.v1` contains exact selected coverage and display
resolution; the scientific model and algorithm version; implementation,
frozen-reference and input-inventory SHA-256 identities; preserved-cache or
explicit-new-reference lineage; and the original calculator's result payload.
The inventory records copied root identity, relative path, byte count and hash
for every segment member, including enrichment not consumed by this metrology.
The result retains source audits, reference training bounds, exclusions,
continuous panels, original counts and plotting points. Its content-addressed
ID covers the complete document. Hashes detect corruption and identify inputs;
they do not authenticate an untrusted analyst or establish independent physical
accuracy. Review the origin before interpreting or sharing an artifact.

Prepared output is at most 16 MiB and at most 160,000 combined display points.
Keep the original JSON alongside its offline HTML and preserve the complete
source backup and frozen reference state independently. The report is a derived
view, not a substitute for the golden recordings or a full recovery backup.

The offline workspace has a 512 MiB aggregate file budget. Exceeding it stops
analysis and preserves evidence and frozen references; it does not evict state.
Choose a reviewed new workspace with preserved reference provenance if a larger
investigation needs subdivision. The size limit is a bounded failure policy,
not proof of measured resource performance on a Pi.

Earthquake work remains available separately on a computer through the optional
analysis installation, `python -m pip install '.[seismic]'`, and
`python -m pendulum_analysis.seismic --help`. The recorder/dashboard default has
no earthquake supervisor, catalogue downloads or waveform dependency.
