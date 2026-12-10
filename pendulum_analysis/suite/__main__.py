"""Run the complete local clock and pendulum suite without legacy configuration."""
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path
import argparse
import json
import platform
import shutil
import tempfile
import time

from .common import Settings,discover,read_numeric,fingerprint,write_json
from .clock import REQUIRED as CLOCK_REQUIRED,analyze_clock
from .swings import REQUIRED as SWING_REQUIRED,analyze_swings
from ..measurement_csv import nominal_from_manifest, read_measurement_manifest


def run(input_path,out,cfg=None,export_intervals=False,progress=print,*,collection_mode='separate',operator_context=None,detail_reports=False,regimes=None,recorded_nominal=False):
    if collection_mode not in {'separate', 'combined'}:
        raise ValueError('collection_mode must be separate or combined')
    from .collection import is_collection, run_collection
    from ..operator_context import load_operator_context
    context = load_operator_context(operator_context)
    from ..pooled_regression import load_regimes
    regimes = load_regimes(regimes)
    if regimes['regimes'] and collection_mode != 'combined':
        raise ValueError('Regime-aware analysis requires combined mode')
    recorded_nominal = recorded_nominal or cfg is None
    run_single = partial(_run_single, recorded_nominal=recorded_nominal)
    if is_collection(input_path):
        return run_collection(input_path, out, cfg, export_intervals, progress, run_single,
                              collection_mode=collection_mode, operator_context=context,
                              detail_reports=detail_reports, regimes=regimes)
    if collection_mode == 'combined':
        from ..combined import write_combined_report
        inputs = discover(input_path)
        out = Path(out).resolve()
        if out in inputs.values() or out == inputs['pcps'].parent or inputs['pcps'].is_relative_to(out):
            raise ValueError('Output must be a separate analysis directory')
        product = out / ('part-0001' if detail_reports else 'data/run-0001')
        run_single(input_path, product, cfg, True, progress, operator_context=context, render_detail=detail_reports)
        return write_combined_report([product], out, operator_context=context, regimes=regimes, detail_reports=detail_reports)
    return run_single(input_path, out, cfg, export_intervals, progress, operator_context=context)


def _run_single(input_path,out,cfg=None,export_intervals=False,progress=print,*,operator_context=None,render_detail=True,recorded_nominal=False):
    import numpy as np
    import pandas as pd
    inputs=discover(input_path)
    cfg=cfg or Settings()
    if recorded_nominal:
        cfg=replace(cfg, nominal_hz=nominal_from_manifest(inputs["pcps"], cfg.nominal_hz))
    out=Path(out).resolve()
    if out in inputs.values() or out==inputs["pcps"].parent:
        raise ValueError("Output must be a separate analysis directory, not the input directory/file")
    started=time.monotonic()
    progress("Reading PCPS and calculating clock validity, frequency, phase and stability …")
    source=read_numeric(inputs["pcps"],CLOCK_REQUIRED)
    clock=analyze_clock(source,cfg)
    del source
    swing=None
    if "pcsw" in inputs:
        progress("Reading PCSW, assigning sequence phases and calibrating complete periods …")
        swing=analyze_swings(read_numeric(inputs["pcsw"],SWING_REQUIRED),clock,cfg)
        for warning in swing.summary.get("impulse_alignment", {}).get("warnings", []):
            progress("WARNING: " + warning)
    status=[]
    if "sts" in inputs:
        status=pd.read_csv(inputs["sts"]).to_dict("records")
    summary=dict(schema="pendulum-clock-swing-suite.v1",settings=asdict(cfg),clock=clock.summary,
        swings=swing.summary if swing else None,status_records=status,complete=False,
        provenance=dict(inputs={k:fingerprint(p) for k,p in inputs.items()},
            implementation={str(p.relative_to(Path(__file__).parent.parent)):fingerprint(p)["sha256"] for p in list(Path(__file__).parent.glob("*.py")) + [Path(__file__).parent.parent/'phase_colors.py', Path(__file__).parent.parent/'environment_presentation.py', Path(__file__).parent.parent/'environment_fit_quality.py', Path(__file__).parent.parent/'pps_presentation.py', Path(__file__).parent.parent/'combined.py', Path(__file__).parent.parent/'measurement_csv.py'] + list((Path(__file__).parent.parent/"pps").glob("*.py")) + [p for p in (Path(__file__).parent.parent/'swing_components').rglob('*') if p.suffix in ('.py','.js','.html')]},
            python=platform.python_version(),numpy=np.__version__,pandas=pd.__version__),
        input_contract="PCPS required; PCSW optional. STS is metadata. Nominal frequency uses the recording manifest or defaults to 16 MHz unless explicitly set.")
    manifest = read_measurement_manifest(inputs["pcps"])
    if manifest is not None:
        summary["provenance"]["recording_manifest"] = fingerprint(inputs["pcps"].with_name("manifest.json"))
        summary["capture_session"] = manifest.get("session")
    from ..environment_presentation import preference_metadata
    environment_rows = []
    for response, result, table in (('clock_ppm', clock, 'clock_environment_fits'),
            ('swing_period_us', swing, 'swing_environment_all_fits')):
        if result is not None and table in result.tables:
            environment_rows.extend(dict(row, response_kind=response)
                                    for row in result.tables[table].to_dict('records'))
    summary.update(preference_metadata(environment_rows,
        unavailable_reason='No matched temperature and density fit is available.'))
    progress("Writing time series, phase evolution, tables and the report …")
    from .report import write_report
    out.parent.mkdir(parents=True,exist_ok=True)
    # A plotting/export failure leaves an earlier completed report intact.
    with tempfile.TemporaryDirectory(prefix=".clock-swing-build-",dir=out.parent) as temporary:
        stage=Path(temporary)
        plots=write_report(stage,clock,swing,cfg,summary,render_detail=render_detail)
        if export_intervals:
            clock.frame.to_csv(stage/"csv"/"clock_intervals.csv.gz",index=False)
            if swing:swing.frame.to_csv(stage/"csv"/"swing_intervals.csv.gz",index=False)
            if swing and swing.source_frame is not None:
                swing.source_frame.to_csv(stage/"csv"/"swing_source_intervals.csv.gz",index=False)
        summary.update(complete=True,plots=plots,detail_report=render_detail,elapsed_seconds=time.monotonic()-started)
        from ..operator_context import apply_operator_context
        apply_operator_context(stage, summary, operator_context)
        write_json(stage/"summary.json",summary)
        shutil.copytree(stage,out,dirs_exist_ok=True)
    progress(f"Complete: {out/('report.html' if render_detail else 'summary.json')}")
    return summary


def main(argv=None):
    parser=argparse.ArgumentParser(description="Analyze PCPS clock and PCSW pendulum timing with sequence-correct phase bins")
    parser.add_argument("input",type=Path,help="Run/segment directory, recording collection, catalogue.json or PCPS.CSV[.gz]")
    parser.add_argument("--out",type=Path,help="Default: RUN/analysis_suite")
    parser.add_argument("--nominal-hz",type=float,help="Override the recording manifest's nominal rate (fallback 16 MHz)")
    parser.add_argument("--pps-window-seconds",type=float,default=61.,help="Centered local quadratic PPS phase fit window")
    parser.add_argument("--profile",choices=("synchronome","generic"),default="synchronome")
    parser.add_argument("--nominal-period", "--swing-period", dest="nominal_period", type=float, default=2.,
                        help="Nominal pendulum period in seconds (two beats)")
    parser.add_argument("--phase-origin",type=int,default=0,help="Fixed sequence origin for phase zero; never a row index")
    parser.add_argument("--timing-reference",choices=("midpoint","exit"),default="midpoint",
                        help="Physical interval convention (default: optical midpoint); exit timings are also exported for comparison")
    parser.add_argument('--earthquake-context',type=Path,help='Attach saved event context after analysis; implies interval exports; never downloads')
    parser.add_argument('--operator-context',type=Path,help='JSON operator interventions: annotations only, never capture or phase boundaries')
    parser.add_argument("--impulse-alignment",action="store_true",help="Synchronome: align a clear, stable adjacent half-period impulse signature to phase 0; warn and retain sequence phases otherwise")
    parser.add_argument("--stale-seconds",type=int,default=3600)
    parser.add_argument("--max-blocked-fraction",type=float,default=.20,help="Synchronome: maximum fraction of either swing spent blocking the beam")
    parser.add_argument("--half-period-tolerance",type=float,default=.25,help="Synchronome: allowed fractional departure from nominal half period")
    parser.add_argument("--export-intervals",action="store_true",help="Export complete derived frames as gzip CSV")
    parser.add_argument("--collection-mode",choices=("separate","combined"),default="combined",help="Shared panels across valid runs (default), or legacy separate detail reports")
    parser.add_argument('--detail-reports',action='store_true',help='Also render independent run reports in combined mode')
    parser.add_argument('--regimes',type=Path,help='Explicit operating-regime UTC ranges for pooled regression baselines')
    parser.add_argument("--diagnostics",action="store_true",help="Add detailed PPS tables and optional supporting diagnostics")
    parser.add_argument("--raw-phase-charts",action="store_true",help="Request raw phase charts; excluded by default")
    parser.add_argument("--phase-polars",action="store_true",help="Request polar phase charts; excluded by default")
    parser.add_argument("--period-pca", "--swing-pca", dest="swing_pca",action="store_true",help="Include optional dataset-local phase PCA")
    parser.add_argument("--period-spectra", "--swing-spectra", dest="swing_spectra",action="store_true",help="Include optional physical-power period spectra")
    parser.add_argument("--no-pendulum-components", "--no-swing-components", dest="no_swing_components",action="store_true",help="Omit the four pendulum analysis components")
    parser.add_argument("--optical-path-mm",type=float,default=3.79,help="Provisional effective blocked path for passage speed (default 3.79 mm)")
    parser.add_argument("--pivot-to-beam-mm",type=float,default=1242.,help="Pivot-to-beam radius for estimated semi-amplitude (default 1242 mm)")
    parser.add_argument("--motion-distributions",action="store_true",help="Add paired-motion box/violin distributions with time-interval splitting")
    parser.add_argument("--motion-split-hours",type=float,default=24.,help="Elapsed-hour width for optional distribution splits (default 24; widened if needed to limit to 96 intervals)")
    parser.add_argument("--motion-tail-pairs",type=int,nargs=2,metavar=("FIRST","LAST"),help="Optional per-cycle later-phase line reference, inclusive pairs 0..14; at least three pairs")
    parser.add_argument("--motion-pairing-checks",action="store_true",help="Compare ordinary pairs with adjacent pairs shifted by one passage, inside complete cycles")
    parser.add_argument("--motion-decay-pairs",type=int,nargs=2,metavar=("FIRST","LAST"),help="Optional smooth-decay interpolation check on explicitly selected inclusive pairs 0..13")
    parser.add_argument("--detail-start-hours",type=float,help="Start of an optional calibrated period detail window, in observed elapsed hours")
    parser.add_argument("--detail-duration-seconds",type=float,default=90.,help="Detail window duration (default 90 seconds)")
    parser.add_argument("--autocorrelation",action="store_true",help="Add gap-aware autocorrelation of complete 15-period averages")
    args=parser.parse_args(argv)
    try:
        cfg=Settings(pps_window_seconds=args.pps_window_seconds,profile=args.profile,nominal_hz=args.nominal_hz if args.nominal_hz is not None else Settings.nominal_hz,swing_period_s=args.nominal_period,phase_origin=args.phase_origin,impulse_alignment=args.impulse_alignment,timing_reference=args.timing_reference,stale_seconds=args.stale_seconds,
                     max_blocked_fraction=args.max_blocked_fraction,half_period_tolerance=args.half_period_tolerance,
                     diagnostics=args.diagnostics,raw_phase_charts=args.raw_phase_charts,phase_polars=args.phase_polars,
                     swing_components=not args.no_swing_components,swing_pca=args.swing_pca,swing_spectra=args.swing_spectra,
                     optical_path_mm=args.optical_path_mm,pivot_to_beam_mm=args.pivot_to_beam_mm,
                     motion_distributions=args.motion_distributions,motion_split_hours=args.motion_split_hours,
                     motion_tail_pairs=tuple(args.motion_tail_pairs) if args.motion_tail_pairs else None,
                     motion_pairing_checks=args.motion_pairing_checks,
                     motion_decay_pairs=tuple(args.motion_decay_pairs) if args.motion_decay_pairs else None,
                     detail_start_hours=args.detail_start_hours,
                     detail_duration_seconds=args.detail_duration_seconds,autocorrelation=args.autocorrelation)
        directory=args.input if args.input.is_dir() else args.input.parent
        output=args.out or directory/"analysis_suite"
        run(args.input,output,cfg,args.export_intervals or args.earthquake_context is not None,progress=lambda message:print(message,flush=True),collection_mode=args.collection_mode,operator_context=args.operator_context,detail_reports=args.detail_reports,regimes=args.regimes,recorded_nominal=args.nominal_hz is None)
        if args.earthquake_context:
            from pendulum_analysis.seismic.report import attach
            attach(output,args.earthquake_context)
    except (OSError,ValueError,TypeError) as exc:
        parser.exit(2,f"Analysis failed: {exc}\n")
    return 0


if __name__=="__main__":
    raise SystemExit(main())
