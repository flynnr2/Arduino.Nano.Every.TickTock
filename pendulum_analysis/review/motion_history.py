"""Saved motion timelines from the same individual optical passages as the phase plots."""
from datetime import timezone
from pathlib import Path

import numpy as np
import pandas as pd

from .observations import passage_motion


def individual_passages(parts, reference, regimes):
    """Preserve each acquisition half's own receipt, reconstructed period and verified phase."""
    passages = []
    setting_edges = np.array(sorted({r[k] for r in regimes for k in ('start_utc','end_utc')}))
    for part in parts:
        frame = part['frame']
        cfg = part['settings']
        valid = frame.calibrated_valid & frame.full_pps_s.gt(0) & np.isfinite(frame.full_pps_s)
        if not valid.any():
            continue
        breaks = (~valid | ~valid.shift(fill_value=False) | frame.epoch.ne(frame.epoch.shift())
                  | frame.sequence_extended.diff().ne(1) | frame.source_row.diff().ne(1)
                  | frame.receipt_utc.diff().lt(0))
        for column in ('calibration_counter_segment','impulse_aligned'):
            if column in frame:
                breaks |= frame[column].ne(frame[column].shift())
        if 'boundary' in frame:
            breaks |= frame.boundary.fillna(True).astype(bool)
        run = breaks.cumsum().loc[valid]
        used = frame.loc[valid]
        receipts = frame.set_index('source_row').receipt_utc
        times = {side: used.get(side+'_source_row',used.source_row).map(receipts) for side in ('tick','tock')}
        in_reference = np.logical_and.reduce([t.between(*reference,inclusive='left') for t in times.values()])
        for side, time in times.items():
            # Unaligned source timing remains useful in the direction-neutral time series.
            phase = pd.Series(np.nan,index=used.index)
            if cfg.get('profile')=='synchronome' and side+'_phase30' in used:
                phase = used[side+'_phase30'].where(used.impulse_aligned)
            speed, amplitude = passage_motion(used[side+'_blocked_pps_s'],used.full_pps_s,cfg)
            passages.append(pd.DataFrame(dict(part=part['id'],source_row=used.get(side+'_source_row',used.source_row),
                        epoch=used.epoch,run=run,
                        setting=np.searchsorted(setting_edges,time,side='right'),utc=time,
                        side=side,phase=phase,speed_mm_s=speed,amplitude_deg=amplitude,
                        error=(used[side+'_half_pps_s']-cfg['swing_period_s']/2)*1e6,reference=in_reference)))
    return pd.concat(passages,ignore_index=True) if passages else pd.DataFrame()


def time_summary(passages, scope):
    if passages.empty:
        return pd.DataFrame(), 0
    sample = passages if scope=='all' else passages.loc[passages.part.eq(scope)]
    sample = sample.dropna(subset=['utc','speed_mm_s','amplitude_deg']).copy()
    if sample.empty:
        return pd.DataFrame(), 0
    duration = sample.utc.max() - sample.utc.min()
    seconds = 3600 if duration>2*86400 else 600 if duration>2*3600 else 60
    sample['bin_utc'] = np.floor(sample.utc/seconds).astype('int64') * seconds
    sample['direction'] = np.select([sample.phase.mod(2).eq(0),sample.phase.mod(2).eq(1)],
                                     ['aligned tick','aligned tock'],default='both directions')
    keys = ['part','epoch','run','setting','direction','bin_utc']
    grouped = sample.groupby(keys,observed=True)
    stats = grouped[['speed_mm_s','amplitude_deg']].quantile([.25,.5,.75]).unstack()
    stats.columns = [f'{column}_p{round(q*100)}' for column,q in stats.columns]
    stats['passages'] = grouped.size()
    stats['median_receipt_utc'] = grouped.utc.median()
    stats['bin_seconds'] = seconds
    return stats.reset_index(), seconds


def motion_over_time(passages, out, scope):
    import matplotlib.dates as mdates
    from matplotlib import pyplot as plt

    stats, seconds = time_summary(passages,scope)
    if stats.empty:
        return '<p>No calibrated optical passages are available in this view.</p>'
    base = Path('assets/charts') / scope
    (out/base).mkdir(parents=True,exist_ok=True)
    stats.to_csv(out/base/'motion_over_time.csv',index=False)
    fig, axes = plt.subplots(2,1,figsize=(11,5.8),sharex=True,layout='constrained')
    styles = {'aligned tick':('#147b92','-'), 'aligned tock':('#bd6730','--'),
              'both directions':('#616a73','none')}
    for ax, metric, unit in zip(axes,['speed_mm_s','amplitude_deg'],
                                   ['Passage speed (mm/s)','Estimated semi-amplitude (°)']):
        labels = set()
        for (_,_,_,_,direction), rows in stats.groupby(['part','epoch','run','setting','direction']):
            colour,style = styles[direction]
            for _, segment in rows.groupby(rows.bin_utc.diff().ne(seconds).cumsum()):
                median = segment[metric+'_p50']
                spread = [median-segment[metric+'_p25'],segment[metric+'_p75']-median]
                name = ('Both directions · unaligned' if direction=='both directions' else direction.title())
                ax.errorbar(pd.to_datetime(segment.median_receipt_utc,unit='s',utc=True),median,yerr=spread,
                            fmt='o',markersize=2.5,linestyle=style,color=colour,lw=1,elinewidth=.65,capsize=1.3,
                            label=name if direction not in labels else None)
                labels.add(direction)
        ax.set_ylabel(unit)
        ax.grid(axis='y',alpha=.18)
        ax.spines[['top','right']].set_visible(False)
    axes[0].legend(ncol=3,fontsize=8,frameon=False)
    ticks = mdates.AutoDateLocator(minticks=3,maxticks=9)
    axes[-1].xaxis.set_major_locator(ticks)
    axes[-1].xaxis.set_major_formatter(mdates.ConciseDateFormatter(ticks,tz=timezone.utc))
    axes[-1].set_xlabel('Source receipt time (GMT)')
    image = base/'motion_over_time.png'
    fig.savefig(out/image,dpi=135)
    plt.close(fig)
    length = {60:'one minute',600:'ten minutes',3600:'one hour'}[seconds]
    caption = f'Each dot is the median of individual passages in a clock bin of {length}. Whiskers cover the middle 50%. '
    if stats.direction.ne('both directions').any():
        caption += 'Solid lines follow aligned tick and dashed lines follow aligned tock within a continuous run. '
    if stats.direction.eq('both directions').any():
        caption += 'Grey dots combine both directions where the impulse anchor is unavailable. '
    return (f'<figure><a href="{image.as_posix()}"><img loading="lazy" src="{image.as_posix()}" '
            'alt="Passage speed and estimated semi-amplitude over time, with medians and interquartile whiskers"></a>'
            f'<figcaption>{caption}<a href="{(base/"motion_over_time.csv").as_posix()}">Chart values (CSV)</a>.</figcaption></figure>')
