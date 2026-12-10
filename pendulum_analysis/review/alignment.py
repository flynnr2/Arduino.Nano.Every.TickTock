"""Check accepted swing position assignments against independently saved acquisition-order intervals."""
import numpy as np
import pandas as pd


def check_alignment(frame, source, profile, anchors, dataset):
    """Every eligible mechanical half must have one unique, contiguous source passage."""
    original = source.set_index('source_row', verify_integrity=True)
    if not original.index.equals(pd.Index(frame.source_row)) or not np.array_equal(original.seq, frame.seq):
        raise ValueError(f'{dataset}: acquisition-order intervals have different row identities')
    eligible = frame.calibrated_valid
    aligned = eligible & frame.impulse_aligned
    selected = frame.loc[aligned]
    n = profile.cycle_events

    def require(condition, description):
        if not np.all(condition):
            raise ValueError(f'{dataset}: {description}')

    anchor_by_epoch = {int(a['epoch']): int(a['anchor_phase30']) for a in anchors if a['status'] == 'aligned'}
    anchor = selected.epoch.map(anchor_by_epoch)
    require(anchor.notna(), 'missing accepted epoch anchor')
    for side, offset in [('tick', 0), ('tock', 1)]:
        rows = selected[side+'_source_row']
        require(rows.isin(original.index) & ~rows.duplicated(), f'missing or repeated {side} source half')
        src = original.loc[rows].reset_index(drop=True)
        require(src.calibrated_valid, f'ineligible source {side}')
        seq = src.sequence_extended.to_numpy()
        require(seq == selected[side+'_source_sequence'], f'{side} sequence mismatch')
        require(src.epoch.to_numpy() == selected.epoch, f'{side} crosses an epoch')
        phase = (2*seq + offset - anchor.to_numpy()) % (2*n)
        require(phase == selected[side+'_phase30'], f'{side} mechanical swing position mismatch')
        require(phase//2 == selected.phase15, f'{side} assigned to wrong mechanical period')
        for component in ('half', 'open', 'blocked'):
            for suffix in ('_s', '_pps_s'):
                key = f'{side}_{component}{suffix}'
                require(np.isclose(src[key], selected[key], rtol=0, atol=1e-12), f'{key} differs from source half')
    odd = selected.tick_source_row != selected.tock_source_row
    pairs = selected.loc[odd]
    if len(pairs):
        first = original.loc[pairs.tock_source_row]
        second = original.loc[pairs.tick_source_row]
        require(second.index.to_numpy() == first.index.to_numpy()+1, 'nonadjacent re-pairing')
        require(second.sequence_extended.to_numpy() == first.sequence_extended.to_numpy()+1, 'sequence break in pair')
        require(second.edge0_tcb0.to_numpy() == first.edge4_tcb0.to_numpy(), 'optical edge break in pair')
    require(np.isclose(selected.tick_half_pps_s + selected.tock_half_pps_s, selected.full_pps_s,
                       rtol=0, atol=1e-12), 'calibrated halves do not sum to the full period')
    source_valid = original.calibrated_valid.to_numpy()
    require(~eligible | source_valid, 'paired period has an ineligible starting source row')
    for column in ('calibrated_valid', 'full_pps_s', 'tick_half_pps_s', 'tock_half_pps_s'):
        frame['source_' + column] = original[column].to_numpy()
    return dict(dataset=dataset, recorded=len(frame), source_eligible=int(source_valid.sum()),
                uncalibrated=int((~source_valid).sum()), lost_to_pairing=int((source_valid & ~eligible).sum()),
                unanchored=int((eligible & ~aligned).sum()), same_row=int((~odd).sum()),
                adjacent_rows=int(odd.sum()), aligned=len(selected), halves=2*len(selected))
