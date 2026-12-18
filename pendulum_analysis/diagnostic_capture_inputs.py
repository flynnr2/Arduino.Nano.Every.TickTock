"""Resolve the native PPS measurements for a selected diagnostic trace cohort."""

import hashlib
import json
import math
from pathlib import Path


def _object(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _json(path, sha256=None):
    data = path.read_bytes()
    if sha256 is not None and hashlib.sha256(data).hexdigest() != sha256:
        return {}
    return _object(json.loads(data))


def _file(path):
    if not isinstance(path, str) or not path:
        return None
    result = Path(path).resolve()
    return result if result.is_file() else None


def _native_summaries(summary, report_directory):
    provenance = _object(summary.get('provenance'))
    if 'independent_reports' in provenance:
        for row in _rows(provenance['independent_reports']):
            entry = _object(row.get('summary'))
            path = _file(entry.get('path'))
            sha256 = entry.get('sha256')
            if path is not None and isinstance(sha256, str) and sha256:
                yield path, sha256
        return
    for row in _rows(summary.get('reports')):
        name = row.get('path')
        if isinstance(name, str) and name:
            path = _file(str(report_directory / name / 'summary.json'))
            if path is not None and path.is_relative_to(report_directory):
                yield path, None


def _stitched_panel(context_run, source_directory, session):
    inventory_path = context_run / 'trace-cohort-inventory.json'
    if session is None or not inventory_path.is_file():
        return None
    inventory = _json(inventory_path)
    views = [row for row in _rows(inventory.get('stitched_views'))
             if isinstance(row.get('path'), str) and row.get('session') == session
             and (context_run / row['path']).resolve() == source_directory]
    if len(views) != 1:
        return None
    panel = views[0].get('panel')
    if not isinstance(panel, str) or not panel or Path(panel).name != panel or panel in ('.', '..'):
        return None
    selection = _json(context_run / 'selection-audit.json')
    matches = [row for row in _rows(selection.get('pps_panels'))
               if row.get('id') == panel and row.get('session') == session]
    return panel if len(matches) == 1 else None


def _verified_input(entry, expected_parent=None):
    entry = _object(entry)
    path = _file(entry.get('path'))
    expected = entry.get('sha256')
    if path is None or not isinstance(expected, str):
        return None
    if expected_parent is not None and path.parent != expected_parent:
        return None
    digest = hashlib.sha256()
    try:
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
    except OSError:
        return None
    return (path, expected) if digest.hexdigest() == expected else None


def resolve_capture_inputs(evidence, summary, report_directory, context_run=None):
    """Return verified native inputs for the selected cohort when available.

    A standalone capture shares a directory with its diagnostic trace. A daily
    stitched trace must explicitly map to a session and PPS panel in the saved
    inventory and selection audit. Only that panel's bound native report can
    provide measurements. The optional pcps, pcsw and pcsw_receipt entries
    contain a path and SHA-256. The optional swing_period_s comes from the same
    native analysis. Callers can recheck the hashes before publishing products.
    """
    try:
        selected = _object(evidence.get('coverage')).get('selected_cohort')
        if selected is None:
            return {}
        cohorts = [row for row in _rows(_object(evidence.get('nano')).get('cohorts'))
                   if row.get('id') == selected]
        if len(cohorts) != 1:
            return {}
        source = _file(cohorts[0].get('source'))
        if source is None:
            return {}
        report_directory = Path(report_directory).resolve()
        context = Path(context_run).resolve() if context_run is not None else None
        panel = _stitched_panel(context, source.parent, cohorts[0].get('session')) if context else None
        candidates = {}
        expected_parent = (context / 'parts' / panel / 'window').resolve() if panel is not None else source.parent
        for native_path, native_sha in _native_summaries(summary, report_directory):
            if panel is not None:
                panel_summary = (report_directory / panel / 'summary.json').resolve()
                if native_sha is None or native_path != panel_summary:
                    continue
            native = _json(native_path, native_sha)
            provenance = _object(native.get('provenance'))
            inputs = _object(provenance.get('inputs'))
            pcps = _file(_object(inputs.get('pcps')).get('path'))
            if pcps is not None and pcps.parent == expected_parent:
                candidates[native_path] = native
        if len(candidates) != 1:
            return {}
        native = next(iter(candidates.values()))
        provenance = _object(native.get('provenance'))
        inputs = _object(provenance.get('inputs'))
        resolved = {}
        for role in ('pcps', 'pcsw'):
            if (witness := _verified_input(inputs.get(role), expected_parent)) is not None:
                resolved[role] = witness
        if 'pcsw' in resolved:
            receipt = _object(provenance.get('receipt_files')).get('pcsw')
            if (witness := _verified_input(receipt)) is not None:
                resolved['pcsw_receipt'] = witness
        period = _object(native.get('config')).get('swing_period_s')
        if resolved and type(period) in (float, int) and math.isfinite(period) and period > 0:
            resolved['swing_period_s'] = period
        return resolved
    except (OSError, ValueError, RuntimeError, OverflowError):
        return {}
