"""Session-local signed complete-cycle accounting, including unanchored epochs.

The optional native component plots are not required: use the same native cycle
selector on the caller's fingerprint-checked interval frame. Never substitute a
pooled reference or the median of cycle totals for the sum of phase medians.
"""
from html import escape
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from pendulum_analysis.swing_components.core import cycles


def contribution_cycles(part):
    """Return epoch cycles and their exact nominal/departure export tables.

    Source/sequence continuity, calibrated validity and every phase 0..14 are
    required by the maintained cycle selector. An impulse anchor is optional;
    without it the phase names only express the acquisition sequence.
    """
    # Importing report imports matplotlib; keep the data-only path lightweight.
    cfg = SimpleNamespace(**part["settings"])
    nominal = cfg.swing_period_s
    results = []
    for epoch, frame in part["frame"].groupby("epoch", sort=True):
        events = dict(sequence=np.nan_to_num(frame.sequence_extended.to_numpy(float), nan=-1).astype(np.int64),
                      phase=frame.phase15.to_numpy(np.int64), epoch=frame.epoch.to_numpy(np.int64),
                      source_row=frame.source_row.to_numpy(np.int64), valid=frame.calibrated_valid.to_numpy(bool),
                      error_us=(frame.full_pps_s.to_numpy(float)-nominal)*1e6,
                      start_s=frame.elapsed_cycles.to_numpy(float)/cfg.nominal_hz,
                      nominal_s=nominal)
        try:
            cycle = cycles(events)
        except ValueError as error:
            if str(error) != "No complete phase-0..14 cycles":
                raise
            continue
        if not np.isfinite(cycle["t"]).all() or np.any(np.diff(cycle["t"]) <= 0):
            raise ValueError("Complete-cycle elapsed times must be finite and chronological")
        a = cycle["phases"]
        medians = np.median(a, axis=0)
        departures = a-medians
        total = a.sum(axis=1)
        direct = ((nominal+a/1e6).sum(axis=1)-15*nominal)*1e6
        if not np.allclose(total, direct, rtol=0, atol=1e-6):
            raise ValueError("Signed complete-cycle accounting failed")
        aligned_rows = frame.set_index("source_row").impulse_aligned.fillna(False)
        sources = cycle["source_first"][:, None]+np.arange(15)
        anchored = aligned_rows.reindex(sources.ravel()).to_numpy().reshape(-1, 15).all()
        run_ids = np.full(len(a), -1, dtype=int)
        for rid, section in enumerate(cycle["runs"]):
            run_ids[section] = rid
        table = pd.DataFrame(dict(epoch=epoch, start_seq=cycle["seq"], end_seq=cycle["seq"]+14,
            first_csv_line=cycle["source_first"], last_csv_line=cycle["source_last"],
            elapsed_mid_s=cycle["t"], continuity_run=run_ids,
            cycle_error_vs_nominal_us=total, cycle_error_vs_phase_medians_us=departures.sum(axis=1)))
        for p in range(15):
            table[f"phase{p}_nominal_us"] = a[:, p]
            table[f"phase{p}_departure_us"] = departures[:, p]
        results.append(dict(epoch=int(epoch), cycle=cycle, table=table, medians=medians,
                            departures=departures, anchored=bool(anchored)))
    return results


def _draw(ax, cycle, values, colours):
    from matplotlib.collections import PolyCollection

    x = cycle["t"]/86400
    width = 7*cycle["nominal_s"]/86400
    positive, negative = np.zeros(len(x)), np.zeros(len(x))
    for phase, colour in enumerate(colours):
        y = values[:, phase]/1000
        base = np.where(y >= 0, positive, negative)
        top = base+y
        vertices = np.stack([np.column_stack([x-width, base]), np.column_stack([x+width, base]),
                             np.column_stack([x+width, top]), np.column_stack([x-width, top])], axis=1)
        ax.add_collection(PolyCollection(vertices, facecolors=colour, edgecolors="none", rasterized=True))
        positive += np.maximum(y, 0)
        negative += np.minimum(y, 0)
    total = values.sum(axis=1)/1000
    for section in cycle["runs"]:
        ax.plot(x[section], total[section], color="#111111", lw=.7, zorder=4)
    low, high = min(negative.min(), total.min()), max(positive.max(), total.max())
    pad = max(.1, (high-low)*.04)
    ax.set(xlim=(x[0]-width, x[-1]+width), ylim=(low-pad, high+pad),
           xlabel="Observed elapsed days within this recording", ylabel="Signed cycle deviation (ms)")
    ax.axhline(0, color="#555555", lw=.6)
    ax.grid(axis="y", alpha=.16)
    ax.set_axisbelow(True)


def contribution_charts(part, out):
    """Write both panels per eligible epoch; return HTML for General horology.

    Assets are derived only from this individual part, independently per epoch.
    Plotting every actual complete cycle preserves gaps and avoids dependence on
    optional component analysis being enabled in the source report.
    """
    if Path(part["id"]).name != part["id"]:
        raise ValueError("Invalid contribution chart scope")
    results = contribution_cycles(part)
    if not results:
        return "<p>No complete consecutive eligible 15-period cycles for signed contributions.</p>"
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.patches import Patch
    from pendulum_analysis.swing_components.rendering import COLORS

    relative = Path("assets/charts") / part["id"]
    (Path(out)/relative).mkdir(parents=True, exist_ok=True)
    body = ('<h3>Signed contributions to complete cycles</h3>'
            '<p>These plots show whether timing changes at different positions cancel or change the total duration of the 30-second cycle.</p>')
    for result in results:
        epoch, cycle = result["epoch"], result["cycle"]
        table, medians = result["table"], result["medians"]
        status = ("Impulse-aligned mechanical phases" if result["anchored"] else
                  "Sequence-based phases only · no accepted mechanical alignment for every contributing period")
        export = relative/f"signed_cycle_e{epoch}_values.csv.gz"
        table.to_csv(Path(out)/export, index=False)
        body += (f'<p><strong>Continuous segment {epoch+1} · {escape(status)}.</strong> '
                 f'{len(table):,} complete 15-period cycles. Each bar shows one cycle. '
                 'Colours show the 15 signed contributions. The black line is their sum and breaks at gaps.</p>'
                 '<div class="contribution-pair">')
        for mode, values, title, caption in (
            ("nominal", cycle["phases"], "Signed contributions vs nominal",
             f'Each phase contributes its measured full period minus {cycle["nominal_s"]:g} seconds. '
             f'The black sum is actual cycle duration minus {15*cycle["nominal_s"]:g} seconds.'),
            ("comparison", result["departures"], "Signed contributions vs segment phase medians",
             'Each phase contributes its departure from its own median across complete cycles in this continuous segment.')):
            chart = relative/f"signed_cycle_e{epoch}_{mode}.png"
            fig, ax = plt.subplots(figsize=(11, 4.5))
            _draw(ax, cycle, values, COLORS)
            ax.set_title(title, loc="left", fontsize=11)
            fig.legend(handles=[Patch(facecolor=c, label=f"Phase {p}") for p, c in enumerate(COLORS)],
                       ncol=8, loc="upper center", frameon=False, fontsize=8)
            fig.tight_layout(rect=(0, 0, 1, .87))
            fig.savefig(Path(out)/chart, dpi=140)
            plt.close(fig)
            url = escape(chart.as_posix(), quote=True)
            body += (f'<figure><a href="{url}"><img loading="lazy" src="{url}" '
                     f'alt="{escape(title, quote=True)}; continuous segment {epoch+1}; {escape(status, quote=True)}"></a>'
                     f'<figcaption><strong>{escape(title)}.</strong> {caption}</figcaption></figure>')
        body += (f'</div><p>The sum of the 15 phase medians is {medians.sum()/1000:+.4f} ms relative to nominal. '
                 + ('Sequence phases support within-segment timing accounting only; they cannot locate the mechanical impulse '
                    'or be compared as mechanical positions across recordings. ' if not result["anchored"] else '')
                 + f'<a href="{escape(export.as_posix(), quote=True)}">Every retained cycle and phase contribution (CSV)</a>.</p>')
    return body
