"""Selected-timing diagnostics, calculated locally before pooling.

Original capture frames stay unchanged. An analysis copy gives accepted mechanical
tick/tock labels a consistent sign, while retaining each half's source owner.
"""
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd

from pendulum_analysis.pooled_swing import _collect, _pool_stability
from .inputs import sha256


# File rotation and receipt-label changes do not interrupt proven Nano timing.
CONTINUITY_DOMAINS = ('calibration_counter_segment',)


def _owner_exclusions(part):
    """Reject known domain crossings in a borrowed half, without rewriting it.

    The original acquisition table owns calibration/boundary metadata; capture
    receipt metadata is recovered from the unmodified selected capture rows.
    Raw epoch numbers, file rotations, receipt labels and operator events do
    not add owner exclusions here. Existing native validity still applies.
    """
    frame = part['frame']
    source = part.get('source_frame', frame)
    capture = frame.set_index('source_row')
    acquisition = source.set_index('source_row')
    tick = frame.get('tick_source_row', frame.source_row)
    tock = frame.get('tock_source_row', frame.source_row)
    reasons = pd.Series('', index=frame.index, dtype=object)
    for name in CONTINUITY_DOMAINS:
        metadata = acquisition if name in acquisition else capture
        if name not in metadata:
            continue
        first, second = tick.map(metadata[name]), tock.map(metadata[name])
        crossed = first.notna() & second.notna() & first.ne(second)
        reasons.loc[crossed] += 'constituent owners cross ' + name + '; '
    metadata = acquisition if 'boundary' in acquisition else capture
    if 'boundary' in metadata:
        later = pd.concat([tick, tock], axis=1).max(axis=1)
        crossed = tick.ne(tock) & later.map(metadata.boundary).fillna(False).astype(bool)
        reasons.loc[crossed] += 'constituent owners cross explicit acquisition boundary; '
    return reasons.str.rstrip('; ')


def diagnostic_part(part):
    frame = part['frame'].copy()
    accepted = frame.get('impulse_aligned', pd.Series(False, index=frame.index)).fillna(False).astype(bool)
    flip = accepted & frame.get('tick_phase30', 2 * frame.phase15).mod(2).eq(1)
    for name in list(frame):
        match = re.match(r'^((?:exit_|midpoint_)?)tick_(.+)$', name)
        if not match:
            continue
        other = match[1] + 'tock_' + match[2]
        if other in frame:
            tick, tock = frame[name].copy(), frame[other].copy()
            frame[name] = tick.where(~flip, tock)
            frame[other] = tock.where(~flip, tick)
    frame['recorded_tick_is_aligned_tock'] = flip
    frame['diagnostic_exclusion_reason'] = _owner_exclusions(part)
    frame['calibrated_valid'] &= frame.diagnostic_exclusion_reason.eq('')
    frame['capture_epoch'] = frame.epoch
    breaks = frame.epoch.ne(frame.epoch.shift())
    if 'boundary' in frame:
        breaks |= frame.boundary.fillna(False).astype(bool)
    for name in CONTINUITY_DOMAINS:
        if name in frame:
            domain = frame[name]
            breaks |= domain.notna() & domain.shift().notna() & domain.ne(domain.shift())
    breaks |= accepted.ne(accepted.shift())
    frame['epoch'] = breaks.cumsum().astype(int) - 1
    frame['local_epoch'] = frame.epoch
    frame['analysis_epoch'] = part['id'] + ':e' + frame.epoch.astype(str)
    settings = dict(part['settings'], swing_components=True, motion_distributions=True)
    # A disabled optional split width is never silently changed to calendar days.
    settings.setdefault('motion_split_hours', 24.)
    epochs = []
    anchors = {int(a['epoch']): a for a in part.get('summary', {}).get('swings', {}).get('impulse_alignment', {}).get('epochs', [])}
    for epoch, group in frame.groupby('epoch', sort=False):
        aligned = bool(group.get('impulse_aligned', pd.Series(False, index=group.index)).all())
        original = int(group.capture_epoch.iloc[0])
        epochs.append(dict(anchors.get(original, {}), epoch=int(epoch),
                           capture_epoch=original, status='aligned' if aligned else 'fallback'))
    summary = dict(part.get('summary', {}))
    summary['swings'] = dict(summary.get('swings', {}), impulse_alignment=dict(epochs=epochs))
    return dict(part, frame=frame, settings=settings, summary=summary, package='swing')


def scoped_products(products, ids):
    ids = set(ids)
    result = {}
    for name, value in products.items():
        if not isinstance(value, pd.DataFrame):
            continue
        if 'report_id' in value:
            result[name] = value.loc[value.report_id.isin(ids)].copy()
        elif name != 'stability_pooled':
            result[name] = value.copy()
    result['stability_pooled'] = _pool_stability(result.get('stability_local', pd.DataFrame()))
    return result


class DiagnosticStore:
    """Reuse each recording's local diagnostics across requested subsets/scopes."""
    def __init__(self):
        self.cache = {}
        self.clocks = {}

    def products(self, parts, *, partial=()):
        groups, prepared = [], []
        for part in parts:
            key = (part['id'], part['settings'].get('timing_reference', 'exit'))
            if part['id'] in partial or key not in self.cache:
                local = diagnostic_part(part)
                products = _collect([local])
                for value in products.values():
                    if isinstance(value, pd.DataFrame):
                        value['timing_reference'] = key[1]
                if part['id'] not in partial:
                    self.cache[key] = (local, products)
            else:
                local, products = self.cache[key]
            prepared.append(local)
            groups.append(products)
        names = set().union(*(g.keys() for g in groups)) if groups else set()
        merged = {name: pd.concat([g[name] for g in groups if name in g and not g[name].empty], ignore_index=True)
                  for name in names if any(name in g and not g[name].empty for g in groups)}
        merged['stability_pooled'] = _pool_stability(merged.get('stability_local', pd.DataFrame()))
        return prepared, merged

    def with_clocks(self, run, parts):
        """Load the dedicated selected-window PPS population with receipt witnesses."""
        from pendulum_analysis.combined import _load
        run = Path(run)
        pool = json.loads((run / 'pps_analysis/summary.json').read_text())
        reports = pool.get('reports', [])
        witnesses = pool.get('provenance', {}).get('independent_reports', [])
        if not pool.get('complete') or len(reports) != len(witnesses):
            raise ValueError('Dedicated PPS source inventory is incomplete')
        checked = {r['path']: w for r, w in zip(reports, witnesses, strict=True)}
        if len(checked) != len(reports):
            raise ValueError('Duplicate dedicated PPS source identifier')
        result = []
        for part in parts:
            ident = part['id']
            if ident not in self.clocks:
                folder = run / 'pps_analysis' / ident
                if not (folder / 'summary.json').is_file():
                    self.clocks[ident] = None
                else:
                    witness = checked.get(ident, {})
                    for field in ('summary', 'intervals', 'receipt'):
                        record = witness.get(field, {})
                        path = Path(record.get('path', ''))
                        if not record.get('sha256') or not path.is_file() or sha256(path) != record['sha256']:
                            raise ValueError('Dedicated PPS source changed or lacks pooled verification: ' + ident + ' ' + field)
                    loaded = _load(folder, int(ident.split('-')[-1]))
                    clock = loaded['frame'].copy()
                    clock['epoch'] = clock.local_epoch
                    if loaded['summary'].get('panel_context', {}).get('session') != part['session']:
                        raise ValueError('Dedicated PPS session does not match selected recording')
                    self.clocks[ident] = clock
            result.append(dict(part, clock_frame=self.clocks[ident]))
        return result
