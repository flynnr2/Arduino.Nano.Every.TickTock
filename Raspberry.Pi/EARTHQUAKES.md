# Offline earthquake analysis

The current Pi recorder and dashboard do not run an earthquake watch. There is
no on-Pi catalogue polling, station discovery, waveform download, earthquake
supervisor, or `/api/earthquakes` endpoint. The dashboard cannot display saved
seismic comparisons. These analyses run separately on a computer using the
optional seismic tools in the analysis package.

## Offline reports

From the complete merged repository checkout, install the optional dependency
in a separate analysis environment on your computer:

```sh
python -m pip install '.[seismic]'
```

The commands below run in the analysis environment and keep private settings
and provenance under a user-controlled cache directory. Substitute a real period
report path when preparing a report. The address and coordinates shown are
synthetic examples; `locate` contacts its configured geocoding service, while
`configure` writes the supplied coordinates and does not geocode them.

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

The `update` command performs the comparison and report attachment on the
computer. `report` can display a saved context without upstream networking. The
former Pi `--context-url` flow is retired; no Pi earthquake context endpoint
exists. The period suite and combined-report CLI can also accept
`--earthquake-context` with a saved context JSON; this attaches offline results
and does not download seismic data.

For prepared pendulum response analysis and its separate importable display
artifact, see [offline response analysis](OFFLINE_RESPONSE.md). The response
viewer reads imported prepared results; it does not schedule analysis jobs.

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
