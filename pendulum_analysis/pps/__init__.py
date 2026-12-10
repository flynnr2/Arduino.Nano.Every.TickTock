"""Historical capture diagnostics. Current reports use pendulum_analysis.suite."""
from pathlib import Path
from typing import Any, Optional, Union

from .core import PpsConfig, PpsResult, analyze_files, analyze_frame
from .timescale import TimescaleConfig, PpsTimescale, build_timescale


def run_analysis(input_path: Path, output_dir: Path, config: Optional[PpsConfig] = None,
                 export_intervals: bool = False, *,
                 config_overrides: Optional[dict[str, Any]] = None,
                 progress=print, collection_mode='separate', operator_context=None,
                 detail_reports=False, regimes=None) -> Union[PpsResult, dict[str, Any]]:
    """Report on one input or assemble rotated recordings before PPS analysis.

    Single inputs retain the PpsResult return contract. Collections return the
    shared report index; each group resolves its own recorded nominal frequency.
    """
    if collection_mode not in {'separate', 'combined'}:
        raise ValueError('collection_mode must be separate or combined')
    from ..suite.collection import is_collection, run_collection
    from ..operator_context import load_operator_context
    context = load_operator_context(operator_context)
    from ..pooled_regression import load_regimes
    regimes = load_regimes(regimes)
    if regimes['regimes'] and collection_mode != 'combined':
        raise ValueError('Regime-aware analysis requires combined mode')
    if is_collection(input_path):
        def run_single(source, out, cfg, export, _progress, *, render_detail=True):
            return _run_single(source, out, cfg, export, config_overrides, render_detail=render_detail).summary

        return run_collection(input_path, output_dir, config, export_intervals,
                              progress, run_single, required_roles=('pcps',), collection_mode=collection_mode,
                              operator_context=context, detail_reports=detail_reports, regimes=regimes)
    if collection_mode == 'combined':
        from ..combined import write_combined_report
        source = Path(input_path).resolve()
        out = Path(output_dir).resolve()
        if out == source or source.is_relative_to(out) or (source.is_file() and out == source.parent):
            raise ValueError('Output must be a separate analysis directory')
        product = out / ('part-0001' if detail_reports else 'data/run-0001')
        result = _run_single(input_path, product, config, True, config_overrides,
                             operator_context=context, render_detail=detail_reports)
        combined = write_combined_report([product], out, operator_context=context, regimes=regimes, detail_reports=detail_reports)
        result.summary['combined_report'] = combined
        return result
    return _run_single(input_path, output_dir, config, export_intervals, config_overrides, operator_context=context)


def _run_single(input_path, output_dir, config, export_intervals, config_overrides, *, operator_context=None, render_detail=True):
    from .report import write_report
    result = analyze_files(input_path, config, config_overrides=config_overrides)
    write_report(result, Path(output_dir), export_intervals=export_intervals, render_detail=render_detail)
    if operator_context:
        from ..operator_context import apply_operator_context
        from ..suite.common import write_json
        apply_operator_context(output_dir, result.summary, operator_context)
        write_json(Path(output_dir) / 'summary.json', result.summary)
    return result


__all__ = ["PpsConfig", "PpsResult", "analyze_files", "analyze_frame", "run_analysis", "TimescaleConfig", "PpsTimescale", "build_timescale"]
