"""Verify the offline deliverable against the selected acquisition and interval exports."""
import argparse
from collections import defaultdict
import csv
import gzip
from html.parser import HTMLParser
import json
from pathlib import Path
from urllib.parse import unquote, urlsplit

import numpy as np
import pandas as pd


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = set()
        self.ids = []
        self.folded = {}

    def handle_starttag(self, tag, attributes):
        a = dict(attributes)
        self.urls.update(a[k] for k in ('href', 'src') if k in a)
        if 'id' in a:
            self.ids.append(a['id'])
            if tag == 'details':
                self.folded[a['id']] = 'open' not in a


def payload(path, split):
    return json.loads(path.read_text().partition(split)[2].removesuffix(';\n'))


def verify_saved_windows(root, manifest, scopes, receipt_times):
    ranges = manifest.get('time_ranges')
    if ranges is None:
        return {}
    start, end = (pd.Timestamp(manifest[key]).timestamp() for key in ('selected_start', 'selected_end'))
    assert manifest['initial_range'] == scopes['initial_range'] == '7d'
    assert ranges == scopes['timeRanges']
    assert {'24h', '48h', '7d', '30d', 'all'}.issubset(ranges)
    assert ranges['all'] == dict(preset='all', start=start, end=end, url=None)
    for preset, duration in [('24h', 1), ('48h', 2), ('7d', 7), ('30d', 30)]:
        assert ranges[preset]['start'] == end - duration * 86400
    for preset, window in ranges.items():
        assert window['preset'] == preset and window['end'] == end and window['start'] < end
        url = window['url']
        if url is None:
            assert window['start'] <= start
            continue
        assert url == f'ranges/{preset}/payload.js'
        saved = payload(root / url, f'window.REVIEW_RANGES[{json.dumps(preset)}]=')
        assert saved['selection']['time_window'] == {key: window[key] for key in ('preset', 'start', 'end')}
        assert list(saved['scopes']) == ['all']
        links = Links()
        for value in saved['scopes']['all'].values():
            if isinstance(value, str):
                links.feed(value)
        found = {}
        for part in saved['observations']['parts']:
            ident = part['id']
            assert ident not in found
            found[ident] = part['rows']
            expected = receipt_times[ident]
            expected = expected[expected.ge(window['start']) & expected.lt(end)]
            assert part['rows'] == len(expected)
            assert part['start_utc'] == expected.min() and part['end_utc'] == expected.max()
            assert sum(chunk['rows'] for chunk in part['chunks']) == len(expected)
            links.urls.update(chunk['url'] for chunk in part['chunks'])
            for chunk in part['chunks']:
                assert window['start'] <= chunk['start_utc'] <= chunk['end_utc'] < end
        assert found == {ident: count for ident, times in receipt_times.items()
                         if (count := int((times.ge(window['start']) & times.lt(end)).sum()))}
        links.urls.update(chunk['url'] for chunk in saved['observations'].get('event_chunks', []))
        for link in links.urls:
            path = unquote(urlsplit(link).path)
            if path:
                target = (root / path).resolve()
                assert target.is_relative_to(root) and target.is_file(), link
    history = json.loads((root / 'assets/daily-history.json').read_text())
    assert history == scopes['dailyHistory']
    if scopes.get('dailyHistoryChart'):
        assert scopes['dailyHistoryChart'] == 'assets/daily-history.png'
        assert (root / scopes['dailyHistoryChart']).is_file()
    days = history['days']
    assert days[0]['start_utc'] == start and days[-1]['end_utc'] == end
    assert all(left['end_utc'] == right['start_utc'] for left, right in zip(days, days[1:]))
    assert history['reused_days'] + history['computed_days'] == len(days)
    daily_receipts = np.sort(pd.concat(receipt_times.values(), ignore_index=True).dropna().to_numpy())
    for day in [*days, history['latest']]:
        left, right = day['start_utc'], day['end_utc']
        left_index, right_index = np.searchsorted(daily_receipts, [left, right])
        assert day['recorded_rows'] == right_index - left_index
        assert 0 <= day['periods'] <= day['eligible_rows'] <= day['recorded_rows']
    assert history['latest']['start_utc'] == max(start, end - 86400) and history['latest']['end_utc'] == end
    return dict(time_ranges=len(ranges), daily_history_days=len(days), daily_history_reused=history['reused_days'])


def _verify_nullable_values(actual, expected, *, rtol=1e-5, atol=1e-8):
    # Pandas leaves JSON columns containing only nulls as object arrays of None.
    if actual.isna().all():
        actual = actual.to_numpy(dtype=float)
    np.testing.assert_allclose(actual, expected, rtol=rtol, atol=atol, equal_nan=True)


def independent_timing(frame, acquisition, reference, hz, archived_reference='exit'):
    """Recompute timing from archived source owners, without the production projector.

    Missing historical settings mean exit timing. Preserve and audit those exact
    exit intervals before deriving any centres; PPS durations are archived
    metrology inputs, while raw durations are checked against captured edges.
    """
    assert reference in ('exit', 'midpoint')
    frame, acquisition = frame.copy(), acquisition.copy()
    fields = [p+s for p in ('tick_half', 'tock_half', 'full') for s in ('_s', '_pps_s')]
    fields += ['raw_valid', 'calibrated_valid', 'elapsed_cycles']
    for data in (frame, acquisition):
        for name in fields:
            if 'exit_'+name in data:
                data[name] = data['exit_'+name]
            elif archived_reference != 'exit' and data is frame:
                raise AssertionError('Midpoint archive is missing preserved exit field: '+name)
    src = acquisition.set_index('source_row', drop=False, verify_integrity=True)
    assert not frame.source_row.duplicated().any()
    increments = np.diff(src[[f'edge{i}_tcb0' for i in range(5)]].to_numpy(float), axis=1) % (2**32)
    raw = {'tick_half_s': increments[:, :2].sum(axis=1)/hz,
           'tock_half_s': increments[:, 2:].sum(axis=1)/hz,
           'full_s': increments.sum(axis=1)/hz}
    for name, expected in raw.items():
        good = src.raw_valid.to_numpy(bool)
        np.testing.assert_allclose(src.loc[good, name], expected[good], rtol=0, atol=1e-12)
    # Audit every eligible exit half against its actual frozen source owner.
    for side in ('tick', 'tock'):
        owner = frame.get(side+'_source_row', frame.source_row)
        source_rows = src.reindex(owner.to_numpy())
        good = frame.calibrated_valid.to_numpy(bool)
        assert source_rows.loc[good, 'calibrated_valid'].all()
        np.testing.assert_array_equal(source_rows.loc[good, 'epoch'], frame.loc[good, 'epoch'])
        if side+'_source_sequence' in frame:
            np.testing.assert_array_equal(source_rows.loc[good, 'sequence_extended'], frame.loc[good, side+'_source_sequence'])
        for suffix in ('_s', '_pps_s'):
            name = side+'_half'+suffix
            np.testing.assert_allclose(frame.loc[good, name], source_rows.loc[good, name], rtol=0, atol=1e-12)
    good = frame.calibrated_valid.to_numpy(bool)
    np.testing.assert_allclose(frame.loc[good, 'full_pps_s'],
                               frame.loc[good, 'tick_half_pps_s']+frame.loc[good, 'tock_half_pps_s'], rtol=0, atol=1e-12)
    if reference == 'exit':
        return frame

    # A tick centre starts in the preceding contiguous acquisition record;
    # a tock centre starts at the tick blocked passage of its own owner.
    previous = src.shift()
    adjacent = (src.source_row.eq(previous.source_row+1)
                & src.sequence_extended.eq(previous.sequence_extended+1)
                & src.epoch.eq(previous.epoch) & src.edge0_tcb0.eq(previous.edge4_tcb0))
    for suffix, validity in (('_s', 'raw_valid'), ('_pps_s', 'calibrated_valid')):
        computed = {}
        starts = {}
        for side in ('tick', 'tock'):
            owner = frame.get(side+'_source_row', frame.source_row).to_numpy()
            end = src[side+'_blocked'+suffix]
            start = previous['tock_blocked'+suffix] if side == 'tick' else src['tick_blocked'+suffix]
            support = src[validity].astype(bool)
            if side == 'tick':
                support = support & adjacent & previous[validity].fillna(False).astype(bool)
                if suffix == '_pps_s' and 'calibration_counter_segment' in src:
                    support &= src.calibration_counter_segment.eq(previous.calibration_counter_segment)
            support &= np.isfinite(start) & np.isfinite(end) & start.gt(0) & end.gt(0)
            # Compute in source order first, then bind each half to its frozen owner.
            duration = (src[side+'_half'+suffix] + start/2 - end/2).where(support)
            computed[side] = duration.reindex(owner).to_numpy(float)
            starts[side] = start.where(support).reindex(owner).to_numpy(float)
            frame[side+'_half'+suffix] = computed[side]
        frame['full'+suffix] = computed['tick']+computed['tock']
        frame[validity] &= np.isfinite(frame['full'+suffix]) & frame['full'+suffix].gt(0)
        if suffix == '_s':
            first_tick = frame.get('tick_phase30', 2*frame.phase15).mod(2).eq(0)
            start = np.where(first_tick, starts['tick'], starts['tock'])
            frame.elapsed_cycles -= np.nan_to_num(start, nan=0)*hz/2
    return frame


def verify_phase_history(part, history, intervals, receipts, nominal, *, weekly=False):
    """Recompute each saved bin from the archived periods within its source-row bounds."""
    config = history['weekly'] if weekly else history
    points = part['weekly_points' if weekly else 'points']
    source = intervals.loc[intervals.calibrated_valid & intervals.impulse_aligned].copy()
    assert part['source_rows'] == len(intervals) and part['eligible_rows'] == len(source)
    if source.empty:
        assert not points and not part['runs']
        return 0
    source['utc'] = receipts.selection_epoch
    source['error'] = (source.full_pps_s - nominal) * 1e6
    seconds, origin = config['bin_seconds'], config.get('origin', 0)
    source['bin_utc'] = np.floor((source.utc-origin)/seconds)*seconds+origin
    runs = pd.DataFrame(part['runs']).sort_values('start_source_row')
    owners = pd.IntervalIndex.from_arrays(runs.start_source_row, runs.end_source_row, closed='both')
    assert owners.is_non_overlapping_monotonic
    run_idx = owners.get_indexer(source.index)
    assert (run_idx >= 0).all()
    source['run'] = runs.run.to_numpy()[run_idx]
    group = ['epoch', 'run', 'phase', 'bin_utc']
    source['phase'] = source.phase15.astype(int)
    grouped = source.groupby(group).error
    expected = grouped.agg(['size', 'min', 'median', 'max'])
    saved = pd.DataFrame(points, columns=config['columns']).set_index(group).sort_index()
    pd.testing.assert_index_equal(saved.index, expected.index, exact=False)
    np.testing.assert_array_equal(saved['count'], expected['size'])
    for field, quantile in (('q25_us', .25), ('q75_us', .75)):
        if field in saved:
            np.testing.assert_allclose(saved[field], grouped.quantile(quantile), rtol=0, atol=1e-6)
    if 'values_us' in saved:
        expected_values = source.sort_values('error').groupby(group).error.agg(list)
        np.testing.assert_array_equal(saved.values_us.map(len), expected['size'])
        np.testing.assert_allclose(np.concatenate(saved.values_us.tolist()),
                                   np.concatenate(expected_values.tolist()), rtol=0, atol=1e-6)
    for name in ('min', 'median', 'max'):
        np.testing.assert_allclose(saved[name+'_us'], expected[name], rtol=0, atol=1e-6)
        records = source.loc[saved[name+'_source_row']]
        np.testing.assert_array_equal(records.sequence_extended, saved[name+'_seq'])
        np.testing.assert_allclose(records.utc, saved[name+'_utc'], rtol=0, atol=1e-6)
        pd.testing.assert_index_equal(records.set_index(group).index, saved.index, exact=False)
        field = 'median_observed_us' if name == 'median' else name+'_us'
        np.testing.assert_allclose(records.error, saved[field], rtol=0, atol=1e-6)
    return len(saved)


def verify_phase_history_exports(root, scopes, history, timing_reference):
    from .phase_diagnostics import phase_history_table

    for scope, view in scopes.items():
        folder = root/'assets/charts'/scope
        for weekly, stem in ((False, 'full_phase_five_minute_history'), (True, 'full_phase_weekly_history')):
            expected = phase_history_table(history, scope, weekly=weekly)
            export = folder/(stem+'.csv.gz')
            if expected.empty:
                assert not export.exists()
            else:
                assert stem+'.csv.gz' in view['historyExports'] and stem+'.png' in view['historyExports']
                assert stem+'.png' not in view['mechanical']
                expected['timing_reference'] = timing_reference
                pd.testing.assert_frame_equal(pd.read_csv(export), expected, check_dtype=False, rtol=1e-12, atol=1e-9)


def _has_motion_timeline(intervals, receipt_epochs, path_mm, radius_mm):
    if path_mm <= 0 or radius_mm <= 0:
        return False
    valid = intervals.calibrated_valid & intervals.full_pps_s.gt(0) & np.isfinite(intervals.full_pps_s)
    for side in ('tick', 'tock'):
        blocked = intervals[side+'_blocked_pps_s']
        owners = intervals[side+'_source_row'] if side+'_source_row' in intervals else intervals.index.to_series()
        if (valid & np.isfinite(blocked) & blocked.gt(0) & owners.map(receipt_epochs).notna()).any():
            return True
    return False


def verify_motion_charts(root, scopes, motion, timeline_scopes):
    """Recompute plotted phase distributions from archived acquisition passages."""
    all_halves = pd.concat(motion, ignore_index=True)
    checked = 0
    for scope, view in scopes.items():
        selected = all_halves if scope == 'all' else all_halves.loc[all_halves.part.eq(scope)]
        mechanical = view['mechanical']
        general = view['general']
        consolidated = 'id="motion-by-phase"' in general
        motion_html = general if consolidated else mechanical
        for metric, stem in (('speed_mm_s', 'mechanical_half_phase_speed'),
                             ('amplitude_deg', 'mechanical_half_phase_amplitude')):
            path = root/'assets/charts'/scope/(stem+'.csv')
            image = root/'assets/charts'/scope/(stem+'.png')
            if consolidated:
                assert stem not in mechanical
            available = selected.loc[np.isfinite(selected[metric])] if not selected.empty else selected
            if available.empty:
                assert not path.exists() and not image.exists()
                assert stem not in motion_html
                continue
            assert path.is_file() and image.is_file()
            assert path.relative_to(root).as_posix() in motion_html
            assert image.relative_to(root).as_posix() in motion_html
            chart = pd.read_csv(path).set_index('phase')
            expected = available.groupby('phase')[metric].agg(
                count='size', median='median', p25=lambda x: x.quantile(.25),
                p75=lambda x: x.quantile(.75))
            assert chart.index.is_unique and chart.index.tolist() == expected.index.tolist()
            assert chart.aligned_direction.tolist() == [
                'tick' if phase % 2 == 0 else 'tock' for phase in chart.index]
            np.testing.assert_array_equal(chart['count'], expected['count'])
            for actual, expected_name in ((f'median_{metric}', 'median'),
                                          (f'p25_{metric}', 'p25'),
                                          (f'p75_{metric}', 'p75')):
                np.testing.assert_allclose(chart[actual], expected[expected_name], rtol=0, atol=1e-8)
            checked += 1
        timeline = 'assets/charts/'+scope+'/motion_over_time'
        has_timeline = bool(timeline_scopes) if scope == 'all' else scope in timeline_scopes
        for extension in ('.png', '.csv'):
            assert (timeline+extension in general) == has_timeline
            assert (root/(timeline+extension)).is_file() == has_timeline
        if not has_timeline:
            assert 'No calibrated optical passages are available in this view.' in general
        assert 'shared_swing_motion.png' not in general
        assert 'motion_time_series.png' not in general
        assert not (root/'assets/charts'/scope/'shared_swing_motion.png').exists()
        assert not list((root/'assets/charts'/scope).glob('swing_e*_motion_time_series.png'))
    return checked


def verify_contributions(root, source, pid, view, intervals):
    """Select complete cycles afresh and check every signed exported component."""
    settings = json.loads((source/'swing_analysis'/pid/'summary.json').read_text())['settings']
    nominal = float(settings['swing_period_s'])
    hz = float(settings['nominal_hz'])
    general = view['general']
    base = root/'assets/charts'/pid
    # The maintained mechanical section now exports anchored native cycles in
    # one scope-local table. Legacy sequence-only panels remain optional; when
    # present, retain their independent archived-source checks below.
    if ('Full-period phase pattern' in view.get('mechanical', '')
            and not list(base.glob('signed_cycle_e*_values.csv.gz'))):
        return 0
    n_cycles = 0
    epochs = set()
    for epoch, frame in intervals.groupby('epoch', sort=True):
        frame = frame.reset_index()
        phases = frame.phase15.to_numpy(dtype=int)
        starts = np.flatnonzero(phases == 0)
        starts = starts[starts+15 <= len(frame)]
        if not len(starts):
            continue
        positions = starts[:, None] + np.arange(15)
        sequences = frame.sequence_extended.to_numpy(dtype=np.int64)
        source_rows = frame.source_row.to_numpy(dtype=np.int64)
        full = frame.full_pps_s.to_numpy(dtype=float)
        valid = frame.calibrated_valid.to_numpy(dtype=bool) & np.isfinite(full)
        good = (valid[positions].all(axis=1)
                & (phases[positions] == np.arange(15)).all(axis=1)
                & (sequences[positions] == sequences[starts, None]+np.arange(15)).all(axis=1)
                & (source_rows[positions] == source_rows[starts, None]+np.arange(15)).all(axis=1))
        positions = positions[good]
        if not len(positions):
            continue
        first = positions[:, 0]
        last = positions[:, -1]
        values = (full[positions]-nominal)*1e6
        medians = np.median(values, axis=0)
        departures = values-medians
        seq = sequences[first]
        src = source_rows[first]
        runs = np.cumsum(np.r_[False, (np.diff(seq) != 15) | (np.diff(src) != 15)])
        elapsed = frame.elapsed_cycles.to_numpy(dtype=float)/hz
        mid = (elapsed[first]+elapsed[last])/2+nominal/2
        stem = f'signed_cycle_e{int(epoch)}'
        csv_path = base/(stem+'_values.csv.gz')
        assert csv_path.is_file()
        assert csv_path.relative_to(root).as_posix() in general
        for mode in ('nominal', 'comparison'):
            chart = base/(stem+'_'+mode+'.png')
            assert chart.is_file() and chart.relative_to(root).as_posix() in general
        chart = pd.read_csv(csv_path)
        assert len(chart) == len(values)
        for name, expected in (('epoch', np.full(len(values), epoch)),
                               ('start_seq', seq), ('end_seq', seq+14),
                               ('first_csv_line', src), ('last_csv_line', source_rows[last]),
                               ('continuity_run', runs)):
            np.testing.assert_array_equal(chart[name], expected)
        np.testing.assert_allclose(chart.elapsed_mid_s, mid, rtol=0, atol=1e-6)
        np.testing.assert_allclose(chart.cycle_error_vs_nominal_us, values.sum(axis=1), rtol=0, atol=1e-6)
        np.testing.assert_allclose(chart.cycle_error_vs_phase_medians_us, departures.sum(axis=1), rtol=0, atol=1e-6)
        for phase in range(15):
            for label, expected in (('nominal', values[:, phase]), ('departure', departures[:, phase])):
                np.testing.assert_allclose(chart[f'phase{phase}_{label}_us'], expected, rtol=0, atol=1e-6)
        anchored = frame.impulse_aligned.to_numpy(dtype=bool)[positions].all()
        if not anchored:
            assert 'Sequence-based phases only' in general
            assert 'cannot locate the mechanical impulse' in general
        n_cycles += len(values)
        epochs.add(int(epoch))
    actual = {int(path.name.split('_')[2][1:]) for path in base.glob('signed_cycle_e*_values.csv.gz')}
    assert actual == epochs
    return n_cycles


def independent_diagnostic_frames(intervals, acquisition=None):
    """Reconstruct the diagnostic epoch boundaries without importing its builder."""
    frame = intervals.reset_index() if 'source_row' not in intervals else intervals.copy()
    frame = frame.reset_index(drop=True)
    capture = frame.set_index('source_row')
    acquisition = capture if acquisition is None else (acquisition.set_index('source_row')
        if 'source_row' in acquisition else acquisition)
    tick, tock = frame.get('tick_source_row', frame.source_row), frame.get('tock_source_row', frame.source_row)
    excluded = pd.Series(False, index=frame.index)
    for name in ('calibration_counter_segment',):
        metadata = acquisition if name in acquisition else capture
        if name in metadata:
            first, second = tick.map(metadata[name]), tock.map(metadata[name])
            excluded |= first.notna() & second.notna() & first.ne(second)
    metadata = acquisition if 'boundary' in acquisition else capture
    if 'boundary' in metadata:
        later = pd.concat([tick, tock], axis=1).max(axis=1)
        excluded |= tick.ne(tock) & later.map(metadata.boundary).fillna(False).astype(bool)
    frame['calibrated_valid'] &= ~excluded
    breaks = frame.epoch.ne(frame.epoch.shift())
    if 'boundary' in frame:
        breaks |= frame.boundary.fillna(False).astype(bool)
    for name in ('calibration_counter_segment',):
        if name in frame:
            domain = frame[name]
            breaks |= domain.notna() & domain.shift().notna() & domain.ne(domain.shift())
    accepted = frame.impulse_aligned.fillna(False).astype(bool)
    breaks |= accepted.ne(accepted.shift())
    frame['diagnostic_epoch'] = breaks.cumsum().astype(int)-1
    return frame


def independent_diagnostic_cycles(pid, intervals, settings, acquisition=None):
    """Direct archived-source complete-cycle selection and local phase baselines."""
    nominal, hz = float(settings['swing_period_s']), float(settings['nominal_hz'])
    pieces = []
    for epoch, frame in independent_diagnostic_frames(intervals, acquisition).groupby('diagnostic_epoch', sort=False):
        # Native mechanical pooling accepts the whole diagnostic segment only
        # when all its source records have the frozen accepted anchor.
        if not frame.impulse_aligned.fillna(False).all():
            continue
        frame = frame.reset_index(drop=True)
        phases = frame.phase15.to_numpy(dtype=int)
        starts = np.flatnonzero(phases == 0)
        starts = starts[starts+14 < len(frame)]
        if not len(starts):
            continue
        positions = starts[:, None]+np.arange(15)
        seq = frame.sequence_extended.to_numpy(dtype=np.int64)
        source = frame.source_row.to_numpy(dtype=np.int64)
        periods = frame.full_pps_s.to_numpy(float)
        valid = frame.calibrated_valid.to_numpy(bool) & np.isfinite(periods)
        good = (valid[positions].all(axis=1)
                & (phases[positions] == np.arange(15)).all(axis=1)
                & (seq[positions] == seq[starts, None]+np.arange(15)).all(axis=1)
                & (source[positions] == source[starts, None]+np.arange(15)).all(axis=1))
        positions = positions[good]
        if not len(positions):
            continue
        first, last = positions[:, 0], positions[:, -1]
        values = (periods[positions]-nominal)*1e6
        medians = np.median(values, axis=0)
        departures = values-medians
        elapsed = frame.elapsed_cycles.to_numpy(float)/hz
        table = pd.DataFrame(dict(report_id=pid, analysis_epoch=f'{pid}:e{epoch}',
            local_epoch=int(epoch), start_seq=seq[first], end_seq=seq[last],
            source_first=source[first], source_last=source[last],
            run=np.cumsum(np.r_[False, (np.diff(seq[first]) != 15) | (np.diff(source[first]) != 15)]),
            elapsed_mid_s=(elapsed[first]+elapsed[last]+nominal)/2,
            nominal_s=nominal, cycle_error_us=values.sum(axis=1),
            comparison_error_us=departures.sum(axis=1), reference_sum_phase_medians_us=medians.sum()))
        for phase in range(15):
            table[f'phase{phase}_us'] = values[:, phase]
            table[f'phase{phase}_departure_us'] = departures[:, phase]
        pieces.append(table)
    return pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame()


def independent_diagnostic_rolling(pid, intervals, settings, receipts, acquisition=None):
    """Rebuild exact 15-row supports and trailing statistics from archive rows."""
    nominal, hz = float(settings['swing_period_s']), float(settings['nominal_hz'])
    pieces = []
    for epoch, frame in independent_diagnostic_frames(intervals, acquisition).groupby('diagnostic_epoch', sort=False):
        frame = frame.reset_index(drop=True)
        seq, source = frame.sequence_extended, frame.source_row
        elapsed = frame.elapsed_cycles/hz+frame.full_s
        valid = frame.calibrated_valid.astype(bool) & np.isfinite(frame.full_pps_s) & np.isfinite(elapsed)
        breaks = (~valid | ~valid.shift(fill_value=False) | seq.diff().ne(1) | source.diff().ne(1))
        local = []
        for _, section in frame.loc[valid].groupby(breaks.loc[valid].cumsum(), sort=False):
            if len(section) < 15:
                continue
            error = (section.full_pps_s-nominal)*1e6
            endpoint = section.iloc[14:]
            values = error.rolling(15, min_periods=15).mean().iloc[14:]
            owner = endpoint.source_row.copy()
            for side in ('tick', 'tock'):
                if side+'_source_row' in endpoint:
                    owner = pd.concat([owner, endpoint[side+'_source_row']], axis=1).max(axis=1)
            local.append(pd.DataFrame(dict(end_seq=endpoint.sequence_extended,
                source_endpoint=endpoint.source_row, phase15=endpoint.phase15,
                elapsed_end_s=endpoint.elapsed_cycles/hz+endpoint.full_s,
                receipt_end_utc=owner.map(receipts.selection_epoch),
                mean_period_minus_nominal_us=values)))
        if not local:
            continue
        dense = pd.concat(local, ignore_index=True)
        for cadence, selected in (('dense', dense), ('cycle', dense.loc[dense.phase15.eq(14)])):
            selected = selected.copy().reset_index(drop=True)
            if selected.empty:
                continue
            step = 1 if cadence == 'dense' else 15
            selected['valid_run'] = (selected.end_seq.diff().ne(step)
                                     | selected.source_endpoint.diff().ne(step)).cumsum()-1
            selected['trailing_range_us'] = np.nan
            selected['trailing_sd_us'] = np.nan
            selected['points_in_range_window'] = 0
            for _, group in selected.groupby('valid_run', sort=False):
                series = pd.Series(group.mean_period_minus_nominal_us.to_numpy(),
                    index=pd.to_timedelta(group.elapsed_end_s.to_numpy(), unit='s'))
                window = series.rolling(pd.Timedelta(seconds=120), closed='right')
                fresh = group.elapsed_end_s-group.elapsed_end_s.iloc[0] >= 120
                selected.loc[group.index, 'trailing_range_us'] = np.where(fresh, (window.max()-window.min()).to_numpy(), np.nan)
                selected.loc[group.index, 'trailing_sd_us'] = np.where(fresh, window.std(ddof=0).to_numpy(), np.nan)
                selected.loc[group.index, 'points_in_range_window'] = window.count().to_numpy(int)
            selected['mean_period_s'] = nominal+selected.mean_period_minus_nominal_us/1e6
            selected['frequency_offset_ppm'] = (nominal/selected.mean_period_s-1)*1e6
            selected['range_available'] = np.isfinite(selected.trailing_range_us)
            pieces.append(selected.assign(report_id=pid, analysis_epoch=f'{pid}:e{epoch}', sampling=cadence))
    return pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame()


def verify_diagnostic_exports(root, scopes, expected_cycles, expected_rolling, timing_reference=None):
    """Audit every scope against source-derived products, including pooled weights."""
    totals = dict(pooled_contribution_scope_cycles=0, local_variation_scope_points=0)
    for scope, view in scopes.items():
        base = root/'assets/charts'/scope
        selected_cycles = (expected_cycles if scope == 'all' or expected_cycles.empty
                           else expected_cycles.loc[expected_cycles.report_id.eq(scope)])
        selected_rolling = (expected_rolling if scope == 'all' or expected_rolling.empty
                            else expected_rolling.loc[expected_rolling.report_id.eq(scope)])
        for expected, filename, html_key, keys, figures, total_key in (
            (selected_cycles, 'pooled_signed_cycle_values.csv.gz', 'mechanical',
             ['report_id', 'analysis_epoch', 'start_seq'], ['pooled_signed_cycle_nominal.png', 'pooled_signed_cycle_comparison.png'],
             'pooled_contribution_scope_cycles'),
            (selected_rolling, 'local_variation_values.csv.gz', 'general',
             ['report_id', 'analysis_epoch', 'sampling', 'end_seq'], ['local_variation_central98.png', 'local_variation_full.png'],
             'local_variation_scope_points')):
            path = base/filename
            if expected.empty:
                assert not path.exists(), f'Unsupported diagnostic export: {path}'
                continue
            assert path.is_file(), f'Missing restored diagnostic export: {path}'
            fragment = view.get(html_key, '')
            assert path.relative_to(root).as_posix() in fragment
            for figure in figures:
                image = base/figure
                assert image.is_file() and image.relative_to(root).as_posix() in fragment
            actual = pd.read_csv(path).sort_values(keys).reset_index(drop=True)
            expected = expected.sort_values(keys).reset_index(drop=True)
            assert len(actual) == len(expected)
            assert not actual.duplicated(keys).any()
            if timing_reference is not None:
                assert 'timing_reference' in actual and actual.timing_reference.eq(timing_reference).all()
            for name in keys:
                np.testing.assert_array_equal(actual[name], expected[name])
            for name in expected.columns.difference(keys+['phase15', 'source_endpoint']):
                if name in {'report_id', 'analysis_epoch', 'sampling'}:
                    continue
                np.testing.assert_allclose(actual[name], expected[name], rtol=0, atol=1e-6, equal_nan=True,
                                           err_msg=f'{scope}: {filename}: {name}')
            totals[total_key] += len(actual)
    return totals


def verify_diagnostic_inventory(manifest, scopes):
    required = {'individual_swings_and_halves', 'local_variation', 'optical_motion_and_pairs',
                'allan_and_hadamard', 'environmental_models', 'amplitude_squared_models',
                'phase_pattern_and_contributions', 'pps_clock_environment', 'data_quality'}
    for document in (manifest, scopes):
        inventory = document.get('diagnostic_sections', [])
        assert len(inventory) == len(set(inventory))
        assert set(inventory) == required, 'Missing restored diagnostic sections in build inventory'
    assert manifest['diagnostic_sections'] == scopes['diagnostic_sections']
    return len(required)


def verify_distributions(root, scopes, halves):
    """Recompute pooled quantiles, scope axes, bins and tail identities from raw halves."""
    reference = halves.loc[halves.reference]
    baseline = {name: float(np.median(reference.loc[reference.phase.mod(2).eq(parity), 'error']))
                for name, parity in (('tick', 0), ('tock', 1))}
    pooled = halves.copy()
    pooled['deviation'] = pooled.error - pooled.phase.mod(2).map(
        {0: baseline['tick'], 1: baseline['tock']})
    typical = float(np.median([
        np.subtract(*np.quantile(values, [.75, .25]))
        for _, values in pooled.groupby('phase').deviation]))
    width_expected = max(typical / 8, float(np.ptp(pooled.deviation)) / 2048, .001)

    def bounds(values):
        return [float(np.floor(values.min()/width_expected)*width_expected),
                float((np.floor(values.max()/width_expected)+1)*width_expected)]

    all_x = bounds(pooled.deviation)
    quantiles = {str(int(phase)): np.quantile(values, [.005, .995])
                 for phase, values in pooled.groupby('phase').deviation}
    group_x = {}
    for name, phases in (('0–1', range(2)), ('2–29', range(2, 30))):
        available = [quantiles[str(phase)] for phase in phases if str(phase) in quantiles]
        if not available:
            group_x[name] = all_x[:]
            continue
        lo = int(np.floor(min(q[0] for q in available)/width_expected))
        hi = max(lo+1, int(np.ceil(max(q[1] for q in available)/width_expected)))
        group_x[name] = [lo*width_expected, hi*width_expected]

    def visible_histogram(values, limits):
        edges = np.arange(round(limits[0]/width_expected), round(limits[1]/width_expected)+1)*width_expected
        visible = values[(values >= limits[0]) & (values <= limits[1])]
        return edges, np.histogram(visible, edges)[0]

    def compare_rows(actual, expected):
        keys = ['part', 'source_row', 'side', 'phase']
        assert set(keys).issubset(actual.columns)
        actual = actual.sort_values(keys).reset_index(drop=True)
        expected = expected.sort_values(keys).reset_index(drop=True)
        assert len(actual) == len(expected)
        for name in keys+['aligned_direction']:
            np.testing.assert_array_equal(actual[name], expected[name])
        for name in ('error', 'deviation_us'):
            np.testing.assert_allclose(actual[name].to_numpy(float), expected[name].to_numpy(float),
                                       rtol=0, atol=1e-7)
        return actual, expected

    checked = 0
    for scope, view in scopes.items():
        selected = halves if scope == 'all' else halves.loc[halves.part.eq(scope)]
        stem = root/'assets/charts'/scope/'mechanical_half_phase_distributions'
        mechanical = view['mechanical']
        if selected.empty:
            assert not list(stem.parent.glob(stem.name+'*'))
            assert 'mechanical_half_phase_distributions' not in mechanical
            continue
        json_path = stem.with_suffix('.json')
        observations_path = stem.parent/(stem.name+'_observations.csv.gz')
        outside_path = stem.parent/(stem.name+'_outside.csv.gz')
        images = [stem.with_suffix('.png'), stem.parent/(stem.name+'_all_common.png')]
        for path in (json_path, observations_path, outside_path, *images):
            assert path.is_file() and path.relative_to(root).as_posix() in mechanical
        assert 'Full observed range' in mechanical
        data = json.loads(json_path.read_text())
        assert data['count'] == len(selected)
        assert data['scale_rule'] == 'pooled_phase_central_99_groups_0_1_and_2_29'
        np.testing.assert_array_equal(data['quantile_probabilities'], [.005, .995])
        assert set(data['pooled_phase_quantiles_us']) == set(quantiles)
        for phase, expected in quantiles.items():
            np.testing.assert_allclose(data['pooled_phase_quantiles_us'][phase], expected, rtol=0, atol=1e-7)
        assert set(data['x_groups_us']) == set(group_x)
        for name, expected in group_x.items():
            np.testing.assert_allclose(data['x_groups_us'][name], expected, rtol=0, atol=1e-7)
        for name in ('tick', 'tock'):
            np.testing.assert_allclose(data['baseline_us'][name], baseline[name], rtol=0, atol=1e-8)
        expected_observations = selected.copy()
        expected_observations['aligned_direction'] = np.where(selected.phase.mod(2).eq(0), 'tick', 'tock')
        expected_observations['deviation_us'] = selected.error - selected.phase.mod(2).map(
            {0: baseline['tick'], 1: baseline['tock']})
        observations, expected_observations = compare_rows(pd.read_csv(observations_path), expected_observations)
        expected_ymax = {'default': 0., 'all_common': 0.}
        assert [p['phase'] for p in data['panels']] == list(range(30))
        width = float(data['bin_width_us'])
        np.testing.assert_allclose(width, width_expected, rtol=0, atol=1e-8)
        for panel in data['panels']:
            phase = panel['phase']
            direction = 'tick' if phase % 2 == 0 else 'tock'
            assert panel['aligned_direction'] == direction
            values = selected.loc[selected.phase.eq(phase), 'error'].to_numpy(float)-baseline[direction]
            edges = np.asarray(panel['edges_us'], dtype=float)
            counts = np.asarray(panel['counts'], dtype=int)
            assert panel['count'] == len(values)
            assert len(edges) == len(counts)+1 and np.all(np.diff(edges) > 0)
            np.testing.assert_allclose(np.diff(edges), width, rtol=0, atol=1e-7)
            np.testing.assert_allclose(edges/width, np.rint(edges/width), rtol=0, atol=1e-7)
            np.testing.assert_array_equal(counts, np.histogram(values, bins=edges)[0])
            assert counts.sum() == len(values)
            if len(values):
                np.testing.assert_allclose([edges[0], edges[-1]], bounds(values), rtol=0, atol=1e-7)
                np.testing.assert_allclose(panel['median_us'], np.median(values), rtol=0, atol=1e-7)
                np.testing.assert_allclose(panel['mean_us'], np.mean(values), rtol=0, atol=1e-7)
            else:
                assert panel['median_us'] is None and panel['mean_us'] is None
            assert 'own_xlim_us' not in panel and 'own_ylim_percent' not in panel
            assert set(panel['views']) == {'default', 'all_common'}
            group = '0–1' if phase < 2 else '2–29'
            assert panel['x_group'] == group
            for mode, expected_x, label in (
                    ('default', group_x[group], f'Phases {group} x scale'),
                    ('all_common', all_x, 'All phases x scale')):
                setting = panel['views'][mode]
                assert setting['scale'] == label
                np.testing.assert_allclose(setting['xlim_us'], expected_x, rtol=0, atol=1e-7)
                visible_edges, visible_counts = visible_histogram(values, expected_x)
                np.testing.assert_allclose(setting['edges_us'], visible_edges, rtol=0, atol=1e-7)
                np.testing.assert_array_equal(setting['counts'], visible_counts)
                below = int((values < expected_x[0]).sum())
                above = int((values > expected_x[1]).sum())
                assert setting['below_count'] == below and setting['above_count'] == above
                assert setting['visible_count'] == int(visible_counts.sum())
                assert below+above+setting['visible_count'] == len(values)
                # Every original phase reading remains in the percentage denominator.
                if len(values):
                    expected_ymax[mode] = max(expected_ymax[mode], float(max(visible_counts)/len(values)*108))
            checked += 1
        for mode, maximum in expected_ymax.items():
            expected_y = [0., maximum or 1.]
            for panel in data['panels']:
                np.testing.assert_allclose(panel['views'][mode]['ylim_percent'], expected_y, rtol=0, atol=1e-8)
            if mode == 'default':
                np.testing.assert_allclose(data['ylim_percent'], expected_y, rtol=0, atol=1e-8)
        lower = expected_observations.phase.map(lambda phase: group_x['0–1' if phase < 2 else '2–29'][0])
        upper = expected_observations.phase.map(lambda phase: group_x['0–1' if phase < 2 else '2–29'][1])
        below = expected_observations.deviation_us < lower
        above = expected_observations.deviation_us > upper
        outside = expected_observations.loc[below | above].copy()
        outside['outside'] = np.where(below.loc[outside.index], 'below', 'above')
        actual_outside, expected_outside = compare_rows(pd.read_csv(outside_path), outside)
        np.testing.assert_array_equal(actual_outside.outside, expected_outside.outside)
    return checked


def verify(root, source):
    shell = Links()
    shell.feed((root/'report.html').read_text())
    assert all(shell.folded.get(key) for key in ('exceptions','pps','quality'))
    order = [shell.ids.index(key) for key in ('session-key','exceptions','assessment','general','mechanism','pps','quality')]
    assert order == sorted(order)
    links = Links()
    scopes = payload(root/'assets/scopes.js', '=')
    for view in scopes['scopes'].values():
        for item in view.values():
            if isinstance(item,str):
                links.feed(item)
    for url in links.urls | shell.urls:
        path = unquote(urlsplit(url).path)
        if path:
            target = (root/path).resolve()
            assert target.is_relative_to(root) and target.is_file(), url
        elif url.startswith('#'):
            assert url[1:] in shell.ids or url[1:] in links.ids, url
    manifest = json.loads((root/'build.json').read_text())
    diagnostic_sections = verify_diagnostic_inventory(manifest, scopes)
    obs = payload(root/'assets/observations.js','=')
    history = payload(root/'assets/phase_history.js', '=')
    histories = {p['id']: p for p in history['parts']}
    assert list(histories) == [p['id'] for p in obs['parts']]
    if 'weekly' in history:
        verify_phase_history_exports(root, scopes['scopes'], history, manifest['timing_reference'])
    with gzip.open(root/'assets/event-register.csv.gz','rt') as stream:
        assert [e['id'] for e in csv.DictReader(stream)] == [e['id'] for e in obs['events']]
    events = defaultdict(list)
    for e in obs['events']:
        events[(e['part_id'],int(e['source_row']))].append(e)
    totals = dict(rows=0, eligible=0, halves=0, events=0, chunks=0, contribution_cycles=0,
                  phase_history_bins=0, phase_history_weekly_bins=0)
    distribution, motion = [], []
    receipt_times = {}
    timeline_scopes = set()
    diagnostic_cycles, diagnostic_rolling = [], []
    ref_start,ref_stop = [float(value) if isinstance(value, (int, float)) else pd.Timestamp(value).timestamp()
                         for value in manifest['reference']]
    compare = scopes.get('selection', {}).get('compare_reference', True)
    for part in obs['parts']:
        pid = part['id']
        csv_dir = source/'swing_analysis'/pid/'csv'
        settings = json.loads((source/'swing_analysis'/pid/'summary.json').read_text())['settings']
        path_mm = float(settings['optical_path_mm'])
        radius_mm = float(settings['pivot_to_beam_mm'])
        original = pd.read_csv(csv_dir/'swing_source_intervals.csv.gz')
        archived = pd.read_csv(csv_dir/'swing_intervals.csv.gz')
        archived_reference = settings.get('timing_reference', 'exit')
        selected_reference = manifest.get('timing_reference', 'exit')
        hz = float(settings['nominal_hz'])
        # Retain the established exact exit/phase-owner audit independently of
        # the selected reference and before altering any canonical durations.
        exit_frame = independent_timing(archived, original, 'exit', hz, archived_reference)
        exit_source = independent_timing(original, original, 'exit', hz, 'exit')
        if settings['profile'] == 'synchronome':
            from pendulum_analysis.profile import load_profile
            from .alignment import check_alignment
            saved = json.loads((source/'swing_analysis'/pid/'summary.json').read_text())
            check_alignment(exit_frame.copy(), exit_source, load_profile('synchronome'),
                            saved['swings']['impulse_alignment']['epochs'], pid)
        expected_references = {'exit': exit_frame.set_index('source_row'),
                               'midpoint': independent_timing(archived, original, 'midpoint', hz, archived_reference).set_index('source_row')}
        intervals = expected_references[selected_reference]
        original = independent_timing(original, original, selected_reference, hz, 'exit').set_index('source_row')
        totals['contribution_cycles'] += verify_contributions(
            root, source, pid, scopes['scopes'][pid], intervals)
        receipts = pd.read_csv(source/'parts'/pid/'swing_input/PCSW_provenance.csv').set_index('source_row')
        receipt_times[pid] = receipts.selection_epoch
        if _has_motion_timeline(intervals, receipts.selection_epoch, path_mm, radius_mm):
            timeline_scopes.add(pid)
        diagnostic_intervals = intervals.copy()
        for name in ('utc_basis', 'source_segment', 'source_session', 'measurement_source_row'):
            if name in receipts:
                diagnostic_intervals[name] = receipts[name].reindex(diagnostic_intervals.index)
        diagnostic_cycles.append(independent_diagnostic_cycles(pid, diagnostic_intervals, settings, original))
        diagnostic_rolling.append(independent_diagnostic_rolling(pid, diagnostic_intervals, settings, receipts, original))
        totals['phase_history_bins'] += verify_phase_history(histories[pid], history, intervals, receipts,
                                                           float(settings['swing_period_s']))
        if 'weekly' in history:
            totals['phase_history_weekly_bins'] += verify_phase_history(histories[pid], history, intervals, receipts,
                                                                      float(settings['swing_period_s']), weekly=True)
        checked_fields = {'impulse_aligned','tick_phase30','tock_phase30'}
        assert checked_fields.issubset(part['overviewFields'])
        assert len(part['overviewRows'])==min(2500, len(original))
        offset = 0
        for chunk in part['chunks']:
            c = payload(root/chunk['url'],']=')
            assert len(c['rows'])==chunk['rows'] and c['part_id']==pid
            rows = pd.DataFrame(c['rows'],columns=c['columns']).set_index('source_row')
            assert rows.index.equals(original.index[offset:offset+len(rows)])
            assert np.array_equal(rows.seq, intervals.loc[rows.index,'sequence_extended'])
            assert np.array_equal(rows.valid,intervals.loc[rows.index,'calibrated_valid'])
            for field in ('tick_source_row', 'tock_source_row', 'tick_phase30', 'tock_phase30'):
                if field in rows:
                    _verify_nullable_values(rows[field], intervals.loc[rows.index, field], rtol=0, atol=0)
            if 'elapsed_s' in rows:
                np.testing.assert_allclose(rows.elapsed_s, intervals.loc[rows.index, 'elapsed_cycles']/hz, rtol=0, atol=1e-6)
            if 'timing_reference' in rows:
                assert rows.timing_reference.eq(selected_reference).all()
            # New exports retain both conventions, even when exit is selected.
            # Check their numerical values independently, including NaN support.
            for timing, expected_frame in expected_references.items():
                for component in ('full', 'tick_half', 'tock_half'):
                    for suffix, unit in (('_s', '_raw_ms'), ('_pps_s', '_ms')):
                        field = timing+'_'+component+unit
                        if field in rows:
                            np.testing.assert_allclose(rows[field].to_numpy(float),
                                1000*expected_frame.loc[rows.index, component+suffix], rtol=0, atol=1e-8, equal_nan=True)
            assert np.allclose(rows.utc,receipts.loc[rows.index,'selection_epoch'],rtol=0,atol=1e-6)
            _verify_nullable_values(rows.full_period_ms, 1000*intervals.loc[rows.index,'full_pps_s'])
            _verify_nullable_values(rows.acquisition_full_ms, 1000*original.loc[rows.index,'full_pps_s'])
            usable = rows.loc[rows.valid & rows.impulse_aligned]
            if not usable.empty:
                reference = (usable.tick_utc.between(ref_start,ref_stop,inclusive='left')
                             & usable.tock_utc.between(ref_start,ref_stop,inclusive='left'))
                if not compare:
                    reference[:] = True  # Display centring uses every selected half.
                for side in ('tick','tock'):
                    source_rows = usable[side+'_source_row']
                    expected = (intervals.loc[usable.index,side+'_half_pps_s'].to_numpy()-usable.nominal_s/2)*1e6
                    assert np.allclose(usable[side+'_half_error_us'],expected,rtol=0,atol=1e-5)
                    assert np.allclose(usable[side+'_utc'],receipts.loc[source_rows,'selection_epoch'],rtol=0,atol=1e-6)
                    distribution.append(pd.DataFrame(dict(part=pid,source_row=usable[side+'_source_row'],side=side,phase=usable[side+'_phase30'],error=expected,
                                                          reference=reference)))
                    blocked = original.loc[source_rows,side+'_blocked_pps_s'].to_numpy(dtype=float)
                    full = intervals.loc[usable.index,'full_pps_s'].to_numpy(dtype=float)
                    speed = np.divide(path_mm, blocked, out=np.full(len(blocked), np.nan),
                                      where=np.isfinite(blocked) & (blocked > 0))
                    amplitude = np.rad2deg(speed*full/(2*np.pi*radius_mm))
                    motion.append(pd.DataFrame(dict(part=pid, phase=usable[side+'_phase30'].to_numpy(),
                                                    speed_mm_s=speed, amplitude_deg=amplitude)))
            for idx in rows.index:
                for e in events.get((pid,idx), ()):
                    assert e['record_id'] == pid+':'+str(rows.at[idx,'row_index'])
                    assert rows.at[idx,'seq']==e['seq']
                    if e['type']=='half_excursion':
                        side=e['side']
                        assert rows.at[idx,side+'_source_row']==e['source_half_row']
                        assert rows.at[idx,side+'_phase30']==e['mechanical_phase30']
                        if rows.at[idx,'impulse_aligned']:
                            assert e['aligned_side']==('tick','tock')[int(e['mechanical_phase30'])%2]
                    totals['events']+=1
            offset += len(rows)
            totals['rows'] += len(rows)
            totals['halves'] += 2*len(usable)
            totals['eligible'] += int(rows.valid.sum())
            totals['chunks'] += 1
        assert offset == len(original)
    halves = pd.concat(distribution, ignore_index=True)
    baseline = halves.loc[halves.reference].groupby('phase').error.median()
    direction = halves.groupby(halves.phase.mod(2)).error.median()
    for scope, sample in [('all',halves), *halves.groupby('part')]:
        name = 'mechanical_half_phase_change.csv' if compare else 'mechanical_half_phase_pattern.csv'
        chart = pd.read_csv(root/'assets/charts'/scope/name).set_index('phase')
        assert len(chart)==30 and chart['count'].sum()==len(sample)
        assert list(chart.aligned_direction)==['tick','tock']*15
        for phase, sample_phase in sample.groupby('phase'):
            centre = baseline[phase] if compare else direction[phase % 2]
            expected = np.percentile(sample_phase.error - centre, [25,50,75])
            np.testing.assert_allclose(chart.loc[phase,['p25_us','median_us','p75_us']].astype(float),expected,rtol=0,atol=1e-5)
    motion_charts = verify_motion_charts(root, scopes['scopes'], motion, timeline_scopes)
    distribution_panels = verify_distributions(root, scopes['scopes'], halves)
    diagnostic_totals = verify_diagnostic_exports(root, scopes['scopes'],
        pd.concat(diagnostic_cycles, ignore_index=True) if diagnostic_cycles else pd.DataFrame(),
        pd.concat(diagnostic_rolling, ignore_index=True) if diagnostic_rolling else pd.DataFrame(),
        manifest.get('timing_reference', 'exit'))
    assert totals['rows'] == manifest['swing_rows'] and totals['eligible'] == manifest['eligible']
    assert totals['events'] == manifest['events'] and totals['chunks'] == manifest['chunks']
    window_totals = verify_saved_windows(root, manifest, scopes, receipt_times)
    return dict(status='verified',scopes=len(scopes['scopes']),links=len(links.urls|shell.urls),
                diagnostic_sections=diagnostic_sections, motion_charts=motion_charts,
                distribution_panels=distribution_panels,**window_totals,**diagnostic_totals,**totals)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('review',type=Path)
    parser.add_argument('source',type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.review.resolve(), args.source.resolve()),indent=2))
