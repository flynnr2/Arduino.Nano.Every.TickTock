# Analysis documentation

Start with a Nano USB recording, a Pi export or the bundled synthetic example.
PCPS supplies the clock reference. Add PCSW for period and swing analysis.

## Start a report

- [Build your first report](Clock_Swing_Analysis.md#run)
- [Export recordings from the Pi](../Raspberry.Pi/STORAGE.md#summaries-and-analysis)
- [Find synthetic recordings and sample CSVs](../../examples/README.md)
- [Interpret periods, swings and capture fields](Pendulum_Data_Record_Guide.md)

## Other workflows

- [Pooled clock reports](Pooled_Clock_Report.md) for audited daily runs. The
  optional PDF export requires Chrome or Chromium.
- [Reusing completed receiver analyses](Analysis_Reuse.md)
- [Dual-PPS acquisition analysis](Dual_PPS_Analysis.md) for comparing two capture paths against the same PPS signal
- [Offline response analysis](OFFLINE_RESPONSE.md) for environmental response
  and the prepared-result viewer. Preparing results requires Python 3.11 or
  newer and the Pi reader package alongside `pendulum-analysis`.
- [Offline earthquake analysis](EARTHQUAKES.md) requires the `seismic` extra
  for ObsPy.
