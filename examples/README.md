# Examples

## Analyze a short recording

Run from the repository root in a Python environment with the analysis package installed.

```sh
python -m pip install -e .
pendulum-analyze examples/synthetic --out analysis_test/synthetic \
    --operator-context examples/operator-context.json
```

Open `analysis_test/synthetic/report.html` to see the calibrated period and PPS
results. The approximate rating adjustment appears under **Operator recording
context**. The CSVs have host receipt timestamps and omit the audited receipt
provenance needed to put the adjustment on a calendar plot. The synthetic data
covers about 90 seconds of PPS and 60 seconds of pendulum periods. Use a longer
recording to evaluate long-term stability or environmental effects. See the
[analysis guide](../Docs/Analysis/Clock_Swing_Analysis.md) for other inputs and options.

## Compare current capture CSVs

The Pi and laptop recorder both write `pendulum-measurement-csv.v1`. Each firmware
profile changes the fields sent over the wire. The recorders use the same
13-column `PCSW.CSV` header and 15-column `PCPS.CSV` header across builds.

| Nano build profile                                         | Active reference | PPS capture diagnostic cells | PPS UTC cells                      | Sample                                                    |
| ---------------------------------------------------------- | ---------------- | ---------------------------- | ---------------------------------- | --------------------------------------------------------- |
| `every-event` or `latency-trace`                           | External PPS     | Populated                    | Blank                              | [Full recording PCPS](synthetic/PCPS.CSV)                 |
| `every-event` or `latency-trace`                           | Managed GNSS     | Populated                    | Populated when a label is accepted | [Full GNSS](csv-formats/pcps-production-gnss.csv)         |
| `production`, `capture-only`, `spike-only` or `gnss-stats` | External PPS     | Blank                        | Blank                              | [Compact PPS only](csv-formats/pcps-compact-pps-only.csv) |
| `production`, `capture-only`, `spike-only` or `gnss-stats` | Managed GNSS     | Blank                        | Populated when a label is accepted | [Compact GNSS](csv-formats/pcps-compact-gnss.csv)         |

- **Build profile** determines the PPS wire schema. The every-event profile
  uses `canonical_pps_v1` and provides `cap16`, `latency16` and `now32`. The
  compact `canonical_pps_v2` schema omits those wire fields and the recorder
  writes empty cells in their places.
- **GNSS target and active reference** determine UTC label availability.
  `adafruit`, `neo-m8t`, `neo-f10t`, `max-m10s` and `zed-f9t` can send
  qualified RMC labels while their managed GNSS reference is active.
  The `pps-only` target and GNSS builds using external PPS leave both UTC cells
  blank. The sample rows demonstrate formatting. Use the commissioning
  procedure to verify UTC association on your hardware.
- **Delayed UTC labels** are joined by matching capture sequence and tick.
  The GNSS receiver provides the whole UTC second and the recorder keeps the
  host receipt time separately. Both UTC cells stay blank if no eligible label
  arrives while the row is pending, as in the middle row of each GNSS sample.
- **Environmental fields** are blank on the laptop and when Pi measurements
  are unavailable. The [full recording PCSW](synthetic/PCSW.CSV) includes
  synthetic temperature, humidity and pressure. Older PCPS files can omit
  both UTC columns entirely.

The three-row CSVs are excerpts for comparing formats. Use `examples/synthetic`
for the complete runnable example. See the
[measurement CSV contract](../Docs/Raspberry.Pi/DATA_FORMAT.md#measurement-csvs) and
[build profile inventory](../Docs/Development/Config_Defines_Guide.md#diagnostic-inventory-by-build-profile).

## Configure a station reference

[station-reference.json](station-reference.json) is a synthetic template for
declaring a clean-period boundary for Pi history and prepared offline response.
Replace its timestamp and optional note with your station's values. See the
[station configuration instructions](../Docs/Raspberry.Pi/OBSERVATORY.md#station-reference).
