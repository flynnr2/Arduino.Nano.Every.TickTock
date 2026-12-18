"""Run with python -m pendulum_analysis.dual_pps."""
import argparse
from pathlib import Path


def _integers(text):
    try:
        result = tuple(int(v.strip()) for v in text.split(','))
    except ValueError as exc:
        raise argparse.ArgumentTypeError('Use comma-separated integer seconds') from exc
    if not result or any(v <= 0 for v in result) or len(set(result)) != len(result):
        raise argparse.ArgumentTypeError('Seconds must be positive and distinct')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='Offline same-PPS diagnostics on direct and sensor capture paths.')
    parser.add_argument('input', type=Path, help='Recording directory, or a report containing snapshot/')
    parser.add_argument('--out', type=Path, required=True, help='New, separate private output directory')
    parser.add_argument('--baseline', type=Path, help='Earlier recording or report with a frozen snapshot')
    parser.add_argument('--nominal-hz', type=float, help='Override recorded nominal counter frequency')
    parser.add_argument('--rising-indices', choices=('1,3', '0,2,4'), default='1,3',
                        help='Physical rising PCSW indices; default assumes opticalBlockedHigh=1')
    parser.add_argument('--warmup-seconds', type=float, default=90.)
    parser.add_argument('--pps-window-seconds', type=int, default=61)
    parser.add_argument('--gates', type=_integers, default=(1,2,10,60,100,300,600,1000,3600))
    parser.add_argument('--compare-windows', type=_integers, nargs='?', const=(31,61,101,129,181,301), default=(),
                        help='Compare candidate odd fit windows; optional comma-separated list')
    parser.add_argument('--operator-notes', type=Path, help='Explicit wiring/context notes to retain with the private report')
    parser.add_argument('--utc-context', type=Path,
                        help='Optional JSON with analysis_start_utc, clock_boundaries and receipt_context; retained with the report')
    parser.add_argument('--raw-scatter', action='store_true',
                        help='Compatibility flag: raw points and their distribution are now always shown when available')
    args = parser.parse_args(argv)
    if args.pps_window_seconds < 5 or args.pps_window_seconds % 2 == 0:
        parser.error('--pps-window-seconds must be an odd integer of at least five seconds')
    if any(v < 5 or v % 2 == 0 for v in args.compare_windows):
        parser.error('--compare-windows requires odd integers of at least five seconds')
    from .pipeline import run_analysis
    try:
        result = run_analysis(args.input, args.out, baseline=args.baseline, nominal_hz=args.nominal_hz,
            rising_indices=tuple(int(v) for v in args.rising_indices.split(',')),
            warmup_seconds=args.warmup_seconds, pps_window_seconds=args.pps_window_seconds,
            gates=args.gates, comparison_windows=args.compare_windows,
            operator_notes=args.operator_notes, raw_scatter=args.raw_scatter, utc_context=args.utc_context)
    except (ValueError, OSError) as exc:
        parser.exit(2, f'dual-pps: {exc}\n')
    print(result['report'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
