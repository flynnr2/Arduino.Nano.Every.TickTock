#!/usr/bin/env python3
"""Render a validated prepared response as a self-contained, offline HTML view.

Usage: python scripts/render_prepared_response.py result.json --output result.html
No evidence, reference cache, or prepared result is modified or recalculated.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

# Permit direct execution from any working directory without installation.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Raspberry.Pi'))
from pendulum_pi.prepared_response import MAX_BYTES, validate_prepared_response


TEMPLATE = '''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'none'; img-src 'none'">
<title>Prepared pendulum response — offline</title>
<style>
body{margin:0;background:#f5f6f2;color:#243b36;font:15px/1.5 system-ui,sans-serif}main{max-width:1300px;margin:auto;padding:24px}h1{font-size:26px;margin:0}h2{font-size:18px;margin:12px 0 0}p{margin:8px 0}.card{background:white;border:1px solid #dbe3dc;border-radius:10px;padding:18px;margin:18px 0}.controls{display:flex;gap:14px;align-items:center;flex-wrap:wrap}select,button{padding:7px;font:inherit}canvas{width:100%;height:270px;display:block}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}li{overflow-wrap:anywhere}.muted{color:#53665e}#cursor{min-height:3em;font-variant-numeric:tabular-nums}#warnings{color:#7c4822}summary{cursor:pointer}noscript{color:#8b331b}
</style></head><body><main>
<h1>Prepared pendulum response</h1>
<p class="muted">Offline, read-only view of a validated saved result. No fitting or source access occurs.</p>
<noscript>Enable JavaScript to display the embedded plots. This file never needs a network connection.</noscript>
<div class="card"><p id="coverage"></p><p id="population"></p><p id="time"></p><ul id="warnings"></ul>
<div class="controls"><label>Vertical measure <select id="metric"><option value="period">Period (seconds)</option><!--RATE_OPTION--></select></label><button id="reset">Reset time range</button><span class="muted">Drag a plot to zoom both views; hover for the nearest preserved measurement. Times are UTC.</span></div></div>
<div class="card"><h2>Independent 15-period cycle means</h2><canvas id="cycles" aria-label="Independent 15-period cycle means"></canvas><h2>Phase-corrected individual periods</h2><canvas id="swings" aria-label="Phase-corrected individual periods"></canvas><p id="cursor" aria-live="polite">Hover over either plot to inspect a measurement.</p><p class="muted">Each plot has its own full vertical scale. Grey shading marks phase-reference training. Dashed lines mark recording boundaries. Lines join cycle means only within the same continuous run; individual periods are points.</p></div>
<div class="card"><h2>Frozen references and provenance</h2><p id="reference"></p><ul id="references"></ul><p id="reduction"></p><details><summary>Validated artifact identity and quality details</summary><pre id="identity"></pre></details></div>
</main><script id="prepared-data" type="application/json">__DATA__</script><script>__SCRIPT__</script></body></html>
'''


def render_html(value):
    """Validate and embed original values; never modify or refit the artifact."""
    validate_prepared_response(value)
    # JSON script data must not be able to close its containing element. Escaping
    # also protects HTML parsing with hostile warning/run/provenance strings.
    payload = json.dumps(value, ensure_ascii=True, allow_nan=False).replace('&', r'\u0026').replace('<', r'\u003c').replace('>', r'\u003e')
    target = value['result'].get('target_period_s')
    import math
    rate = type(target) in (int, float) and math.isfinite(target) and target > 0
    script = Path(__file__).with_name('prepared_response_viewer.js').read_text(encoding='utf-8')
    return TEMPLATE.replace('<!--RATE_OPTION-->', '<option value="rate">Gain (seconds/day)</option>' if rate else '').replace('__SCRIPT__', script).replace('__DATA__', payload)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='Prepared response JSON')
    parser.add_argument('--output', type=Path, required=True, help='New self-contained HTML file (must not exist)')
    args = parser.parse_args(argv)
    try:
        if args.input.resolve() == args.output.resolve():
            raise ValueError('Output must differ from the prepared input')
        with args.input.open('rb') as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError('Prepared response exceeds its size limit')
        def bad(value):
            raise ValueError('Non-finite JSON number: ' + value)
        html = render_html(json.loads(raw, parse_constant=bad))
        # Exclusive creation prevents accidental evidence or existing-view writes.
        with args.output.open('x', encoding='utf-8') as stream:
            stream.write(html)
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        parser.exit(1, f'Cannot render prepared response: {exc}\n')
    print(args.output.resolve())


if __name__ == '__main__':
    main()
