"use strict";
/* Offline display transformations only: no fetching, fitting, or persistence. */
(function () {
 const hasTarget = target => typeof target === 'number' && Number.isFinite(target) && target > 0;
 const measure = (point, metric, target) => metric === 'rate' ?
  (hasTarget(target) ? 86400 * (target / point.period_s - 1) : null) : point.period_s;
 const canJoin = (previous, point) => Boolean(previous && previous.run === point.run);
 // Export the same display mathematics for a small standalone regression check.
 if (typeof module !== 'undefined' && module.exports) { module.exports = {hasTarget, measure, canJoin}; return; }
 const artifact = JSON.parse(document.getElementById('prepared-data').textContent), data = artifact.result;
 const el = id => document.getElementById(id), stamp = t => new Date(t * 1000).toISOString().replace('T', ' ').replace('Z', ' UTC');
 let range = [artifact.coverage.start, artifact.coverage.end], cursor = null, dragging = null;
 const metric = () => el('metric').value, value = p => measure(p, metric(), data.target_period_s);
 const text = (id, content) => { el(id).textContent = content; };
 text('coverage', `${stamp(range[0])} – ${stamp(range[1])}${artifact.coverage.session ? ' · session ' + artifact.coverage.session : ''}`);
 text('population', `${data.counts.cycles.toLocaleString()} complete cycles · ${data.counts.swings.toLocaleString()} phase-corrected individual periods. Target: ${hasTarget(data.target_period_s) ? data.target_period_s + ' s; positive gain means fast.' : 'not set; period view only.'}`);
 text('time', 'Time is RAW host receipt UTC, not independently verified Nano event UTC. Same-session inferred startup receipts remain flagged.');
 const warnings = [...data.warnings];
 const boundary = artifact.coverage.clean_boundary;
 if (artifact.coverage.spans_clean_boundary) warnings.push(`This selection spans the operator-declared clean-data boundary (${stamp(boundary)}). Interpret earlier measurements separately.`);
 else if (boundary !== null && artifact.coverage.start < boundary) warnings.push(`This selection starts before the operator-declared clean-data boundary (${stamp(boundary)}).`);
 for (const warning of warnings) { const li = document.createElement('li'); li.textContent = String(warning); el('warnings').append(li); }
 text('reference', `${data.references.length} frozen phase reference(s), trained on 20 complete cycles per continuous run. Reference identity: ${artifact.model.reference_sha256}. No references are refitted by this viewer.`);
 for (const ref of data.references) { const li = document.createElement('li'); li.textContent = `Run ${ref.run}: ${stamp(ref.training_start_receipt)} – ${stamp(ref.training_end_receipt)}; 20 training cycles.`; el('references').append(li); }
 text('reduction', data.reduced ? 'Display reduced to original first / last / minimum / maximum points; no extra averaging. Zooming cannot restore omitted measurements.' : 'All prepared display points are retained.');
 text('identity', JSON.stringify({id: artifact.id, created_at: artifact.created_at, coverage: artifact.coverage, model: artifact.model, reference_lineage: artifact.reference_lineage, inputs_sha256: artifact.inputs.sha256, input_file_count: artifact.inputs.files.length, time_semantics: data.time_semantics, message: data.message, counts: data.counts, displayed: {cycles: data.cycles.length, swings: data.swings.length}, panels: data.panels, source_audit: data.source_audit, references: data.references, warnings: data.warnings}, null, 2));
 function plot(id, individual) {
  const canvas = el(id), width = canvas.clientWidth || 600, height = 270, dpr = window.devicePixelRatio || 1;
  canvas.width = width * dpr; canvas.height = height * dpr;
  const c = canvas.getContext('2d'); c.scale(dpr, dpr); c.font = '11px system-ui';
  const left = Math.min(94, width / 4), right = 18, top = 22, bottom = 42, w = width - left - right, h = height - top - bottom;
  const [start, end] = range, visible = data[id].filter(p => p.time >= start && p.time <= end && Number.isFinite(value(p)));
  let low = Infinity, high = -Infinity;
  for (const p of visible) { low = Math.min(low, value(p)); high = Math.max(high, value(p)); }
  if (!visible.length) { low = 0; high = 1; }
  const rate = metric() === 'rate', pad = Math.max((high - low) * .12, rate ? .01 : 1e-7); low -= pad; high += pad;
  const x = t => left + (t - start) / (end - start) * w, y = v => top + (high - v) / (high - low) * h;
  c.fillStyle = '#53665e'; c.fillText(rate ? 'Gain (s/day)' : 'Period (s)', left, 13);
  for (const r of data.references) { const a = Math.max(start, r.training_start_receipt), b = Math.min(end, r.training_end_receipt); if (b > a) { c.fillStyle = '#edf0ec'; c.fillRect(x(a), top, x(b) - x(a), h); } }
  for (let i = 0; i < 5; i++) { const v = low + (high - low) * i / 4; c.strokeStyle = '#e1e7e2'; c.beginPath(); c.moveTo(left, y(v)); c.lineTo(width - right, y(v)); c.stroke(); c.fillStyle = '#53665e'; c.textAlign = 'right'; c.fillText(v.toFixed(rate ? 3 : 7), left - 8, y(v) + 4); }
  for (let i = 0; i < 5; i++) { const t = start + (end - start) * i / 4; c.textAlign = i === 0 ? 'left' : i === 4 ? 'right' : 'center'; const date = new Date(t * 1000); c.fillText(date.toISOString().slice(5, 10), x(t), height - 22); c.fillText(date.toISOString().slice(11, 19), x(t), height - 8); }
  for (const panel of data.panels) { const t = panel.first_receipt; if (t <= start || t >= end) continue; c.save(); c.strokeStyle = '#a38e70'; c.setLineDash([3, 4]); c.beginPath(); c.moveTo(x(t), top); c.lineTo(x(t), height - bottom); c.stroke(); c.restore(); }
  let previous = null;
  for (const p of visible) {
   if (!individual && canJoin(previous, p)) { c.strokeStyle = '#237663'; c.lineWidth = 1.5; c.beginPath(); c.moveTo(x(previous.time), y(value(previous))); c.lineTo(x(p.time), y(value(p))); c.stroke(); }
   c.fillStyle = individual ? 'rgba(55,111,162,.3)' : '#237663'; c.beginPath(); c.arc(x(p.time), y(value(p)), individual ? 1.5 : 2, 0, Math.PI * 2); c.fill(); previous = p;
  }
  if (!visible.length) { c.textAlign = 'center'; c.fillText('No prepared measurements in this time range', width / 2, 130); }
  if (cursor !== null) { c.strokeStyle = '#8a9991'; c.beginPath(); c.moveTo(x(cursor), top); c.lineTo(x(cursor), height - bottom); c.stroke(); }
  return {visible, left, w};
 }
 const draw = () => { plot('cycles', false); plot('swings', true); };
 function pointerTime(event, canvas) { const rect = canvas.getBoundingClientRect(), left = Math.min(94, rect.width / 4); return range[0] + Math.max(0, Math.min(1, (event.clientX - rect.left - left) / (rect.width - left - 18))) * (range[1] - range[0]); }
 for (const id of ['cycles', 'swings']) {
  const canvas = el(id);
  canvas.onpointermove = event => {
   cursor = pointerTime(event, canvas); const visible = data[id].filter(p => p.time >= range[0] && p.time <= range[1]);
   if (visible.length) { const p = visible.reduce((a, b) => Math.abs(a.time - cursor) <= Math.abs(b.time - cursor) ? a : b); text('cursor', `${stamp(p.time)} · ${id === 'cycles' ? '15-period cycle mean' : 'Phase-corrected individual period'}: ${value(p).toFixed(metric() === 'rate' ? 4 : 9)} ${metric() === 'rate' ? 's/day' : 's'} · run ${p.run}${id === 'swings' ? ` · raw period ${p.raw_period_s.toFixed(9)} s${p.reference_training ? ' · reference training' : ''}${p.inferred_receipt_utc ? ' · inferred startup receipt' : ''}` : ` · measured duration ${p.duration_s.toFixed(6)} s`}`); }
   draw();
  };
  canvas.onpointerleave = () => { if (dragging === null) { cursor = null; draw(); } };
  canvas.onpointerdown = event => { dragging = pointerTime(event, canvas); canvas.setPointerCapture(event.pointerId); };
  canvas.onpointerup = event => { if (dragging === null) return; const end = pointerTime(event, canvas), start = dragging; dragging = null; if (Math.abs(end - start) > (range[1] - range[0]) * .005) range = [Math.min(start, end), Math.max(start, end)]; cursor = null; draw(); };
  canvas.onpointercancel = () => { dragging = null; cursor = null; draw(); };
 }
 el('metric').onchange = () => { cursor = null; text('cursor', 'Hover over either plot to inspect a measurement.'); draw(); };
 el('reset').onclick = () => { range = [artifact.coverage.start, artifact.coverage.end]; cursor = null; draw(); };
 if (typeof ResizeObserver !== 'undefined') new ResizeObserver(draw).observe(el('cycles'));
 draw();
})();
