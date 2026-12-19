# Offline earthquake analysis

Use the optional seismic tools on an analysis computer to compare recorded
pendulum variation with archived earthquake and station data. The Pi recorder
and dashboard leave catalogue and waveform processing to this workflow.

## Offline reports

From the complete merged repository checkout, install the optional dependency
in a separate analysis environment on your computer:

```sh
python -m pip install '.[seismic]'
```

Use a complete [period report](Clock_Swing_Analysis.md) with full interval exports
and audited UTC receipt provenance. Keep the report's independent child outputs
at their recorded paths. The following location and paths are synthetic. Use
`locate` only if you need a geocoded location. `configure` stores coordinates
directly in the private cache.

```sh
python -m pendulum_analysis.seismic locate \
  --cache /PRIVATE/work/seismic-cache --address 'Example town'
python -m pendulum_analysis.seismic configure \
  --cache /PRIVATE/work/seismic-cache --latitude 50.0 --longitude 2.0
python -m pendulum_analysis.seismic update \
  --cache /PRIVATE/work/seismic-cache --clock-report /PRIVATE/reports/swing-report
python -m pendulum_analysis.seismic report \
  --context /PRIVATE/work/seismic-cache/snapshot.json \
  --clock-report /PRIVATE/reports/swing-report
```

`update` fetches upstream data, compares it with the clock report and attaches
the result. `report --context FILE` reattaches saved results offline. Check the
event context and comparison status in `seismic/report.html` under the clock
report directory. The suite and
combiner can also attach a snapshot via `--earthquake-context FILE`.

See [offline response analysis](OFFLINE_RESPONSE.md) for the separate prepared
response artifact and viewer.

Earthquake comparisons are retrospective screening, not a detector, warning,
calibrated significance test, or earthquake attribution. Raspberry Shake and BGS
use different vertical-velocity bands and their amplitudes are not interchangeable.
Missing archive coverage is unavailable, not zero motion; station UTC labels do
not establish independent field calibration.

Offline period reports use phase-corrected individual-period minute RMS. Each
arrival window requires complete matched clock/station minute coverage within a
single run. Its reference uses preceding same-run, same-duration clock windows
with at least 60 baseline minutes. The conservative 15-comparison correction is
an exploratory screening rule; background stationarity and the unknown
ground-motion-to-clock response remain limitations. Reports should retain provider
attribution and their input/provenance records.

[Raspberry Shake archive documentation](https://manual.raspberryshake.org/fdsn.html),
[USGS event service](https://earthquake.usgs.gov/fdsnws/event/1/),
[BGS waveform archive](https://www.earthquakes.bgs.ac.uk/data/data_archive.html),
and [Raspberry Shake instrument responses](https://manual.raspberryshake.org/metadata.html)
document relevant upstream data. Review applicable provider terms before use or
redistribution.
