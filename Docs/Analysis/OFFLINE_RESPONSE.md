# Offline response analysis

Prepare historical pendulum response on a computer from a verified Pi backup.
The Pi dashboard presents its own live causal estimates and saved observations.

## Prepare a result on a computer

From the repository root, use Python 3.11 or newer for the Pi reader:

```sh
python3 -m venv .venv-offline
. .venv-offline/bin/activate
python -m pip install . ./Raspberry.Pi
```

Use the copied data and archive roots from a [verified backup](../Raspberry.Pi/BACKUP.md).
Keep the complete recording union, including `ANALYSIS.jsonl`, RAW receipts,
manifests, lifecycle and catalogue files, and the online SQLite backup of
`.response-history/captures.sqlite3`. A dashboard date-range download supplies
selected closed recordings. Use the backup for this workflow and keep the
workspace and output outside the copied roots.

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

`pendulum-response prepare` accepts the same options. Replace the synthetic
start/end with your receipt-time range in UTC, an explicit timezone offset, or
Unix seconds. Each request can cover up to 366 days. Omit `--archive-root` when
the data copy contains all evidence.
`--session` requires a saved observation UUID and its copied history database.
`--target-period` supplies the display comparison value.

The reader uses accepted capture rows, unique RAW receipt associations and
existing environmental readings. It hashes copied segment members before and
after calculation and rejects a changed input inventory.

`--reference-cache` seeds a new workspace with a read-only online SQLite backup
of the supplied frozen cache and records its SHA-256 identity. Supply a snapshot
without a live WAL/journal. Keep the workspace for subsequent runs: its frozen
references are scientific state, not an expendable UI cache. Reusing it with a
different source reference identity is rejected. If a reviewed analysis truly
needs a new reference lineage, choose a fresh workspace and explicitly replace
`--reference-cache ...` with `--new-reference`. That decision is recorded in the
result; missing historical references never silently become new ones.

The calculation uses qualified PPS, verified counter epochs and rotations,
independent complete 15-period cycles, and a frozen 20-cycle phase reference.
The JSON field `swings` contains individual periods. Display reduction preserves
extrema in each continuous run. Inferred startup receipt labels preserve the
original RAW timestamp and an inference flag.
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

Open `WORK/response.html` directly from disk. The viewer links the UTC zoom for
cycle means and phase-corrected individual periods. Hover reads original values.
Gain per day requires a positive artifact target. Rendering validates the JSON
and refuses an existing output path. The Pi's live **Cycle shape** view is
documented in the [Observatory guide](../Raspberry.Pi/OBSERVATORY.md).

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

Limits are 16 MiB per prepared artifact, 160,000 combined display points and
512 MiB for the workspace. Exceeding the workspace limit fails without eviction.
Keep the JSON with the HTML, and retain the complete backup and frozen reference
independently. See [offline earthquake analysis](EARTHQUAKES.md) for seismic work.
