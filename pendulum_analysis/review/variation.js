/* Interval inspection uses every native value for statistics; only the drawing is reduced. */
(() => {
  'use strict';
  const finite = value => typeof value === 'number' && Number.isFinite(value);
  const quantile = (sorted, p) => {
    if (!sorted.length) return null;
    const at = (sorted.length - 1) * p, lower = Math.floor(at), upper = Math.ceil(at);
    return sorted[lower] + (sorted[upper] - sorted[lower]) * (at - lower);
  };
  function statistics(values) {
    const sorted = values.filter(finite).sort((a, b) => a - b);
    if (!sorted.length) return {count: 0, min: null, max: null, median: null, mean: null, sd: null, q01: null, q99: null};
    let mean = 0, square = 0;
    sorted.forEach((value, i) => {const delta = value - mean; mean += delta / (i + 1); square += delta * (value - mean);});
    return {count: sorted.length, min: sorted[0], max: sorted[sorted.length - 1], median: quantile(sorted, .5),
      mean, sd: Math.sqrt(Math.max(0, square / sorted.length)), q01: quantile(sorted, .01), q99: quantile(sorted, .99)};
  }
  function decimate(points, start, end, pixels) {
    // Called independently for each metric and uninterrupted trace. Keep actual
    // observations in source order, never a bucket mean or an invented extremum.
    if (points.length <= pixels * 4) return points.slice();
    const buckets = new Map();
    points.forEach((point, index) => {
      const pixel = Math.max(0, Math.min(pixels - 1, Math.floor((point[0] - start) / (end - start) * pixels)));
      if (!buckets.has(pixel)) buckets.set(pixel, []);
      const selected = buckets.get(pixel);
      if (!selected.length) selected.push(index, index, index, index);
      selected[3] = index;
      if (point[1] < points[selected[1]][1]) selected[1] = index;
      if (point[1] > points[selected[2]][1]) selected[2] = index;
    });
    return [...new Set([...buckets.values()].flat())].sort((a, b) => a - b).map(index => points[index]);
  }
  function windowGroups(data, state) {
    const at = Object.fromEntries(data.fields.map((field, index) => [field, index]));
    const end = state.start + state.duration;
    return data.groups.filter(group => group.sampling === state.cadence &&
      (!state.segment || `${group.report_id}|${group.analysis_epoch}` === state.segment)).map(group => ({...group,
      rows: group.rows.filter(row => finite(row[at.receipt_end_utc]) &&
        row[at.receipt_end_utc] >= state.start && row[at.receipt_end_utc] < end)})).filter(group => group.rows.length);
  }
  function plotSegments(group, metric, at) {
    const sections = [];
    let section = [], previous = null;
    for (const row of group.rows) {
      const time = row[at.receipt_end_utc], value = row[at[metric]];
      const valid = finite(time) && finite(value);
      const step = group.sampling === 'cycle' ? 15 : 1;
      const broken = !valid || (previous && (row[at.end_seq] - previous[at.end_seq] !== step ||
        row[at.elapsed_end_s] <= previous[at.elapsed_end_s] || time < previous[at.receipt_end_utc]));
      if (broken && section.length) {sections.push(section); section = [];}
      if (valid) section.push([time, value]);
      previous = valid ? row : null;
    }
    if (section.length) sections.push(section);
    return sections;
  }
  window.VariationDiagnostics = {statistics, decimate, windowGroups, plotSegments};
  window.VARIATION_DATA = window.VARIATION_DATA || {};
  const loading = new Map();
  function load(host) {
    const key = host.dataset.key;
    if (window.VARIATION_DATA[key]) return Promise.resolve(window.VARIATION_DATA[key]);
    if (!loading.has(key)) loading.set(key, new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = host.querySelector('a.variation-data').href;
      script.onload = () => window.VARIATION_DATA[key] ? resolve(window.VARIATION_DATA[key]) : reject(new Error('Interval data did not register.'));
      script.onerror = () => {loading.delete(key); reject(new Error('Interval values could not be loaded.'));};
      document.head.appendChild(script);
    }));
    return loading.get(key);
  }
  const metrics = [
    ['mean_period_minus_nominal_us', '15-period mean minus nominal (µs)', '#147b92'],
    ['trailing_range_us', 'Trailing two-minute range (µs)', '#bd6730'],
    ['trailing_sd_us', 'Trailing two-minute SD (µs)', '#6d58a5']
  ];
  const number = value => value === null ? 'Unavailable' : value.toLocaleString(undefined, {maximumFractionDigits: 5});
  const utcInput = seconds => new Date(seconds * 1000).toISOString().slice(0, 19);
  function activate(host, data) {
    if (host.dataset.active) return;
    host.dataset.active = 'true';
    const at = Object.fromEntries(data.fields.map((field, i) => [field, i]));
    const controls = host.querySelector('.variation-controls');
    const status = host.querySelector('.variation-status');
    const canvas = host.querySelector('.variation-canvas');
    const table = host.querySelector('.variation-stats');
    const state = {segment: '', cadence: 'dense', start: 0, duration: 120, scale: 'central98'};
    function element(tag, parent, text) {
      const result = document.createElement(tag);
      if (text !== undefined) result.textContent = text;
      parent.appendChild(result); return result;
    }
    function select(label, values) {
      const wrap = element('label', controls, label + ' '), input = element('select', wrap);
      for (const [value, text] of values) {const option = element('option', input, text); option.value = value;}
      return input;
    }
    const segments = [...new Map(data.groups.map(group => [`${group.report_id}|${group.analysis_epoch}`,
      `Recording ${Number(group.report_id.split('-').pop())} · segment ${Number(group.analysis_epoch.split(':e').pop()) + 1}`])).entries()];
    const segment = select('Recording / segment', [['', 'All selected segments'], ...segments]);
    const cadence = select('Cadence', [['dense', 'Dense · every period'], ['cycle', 'Cycle · every 15 periods']]);
    const scale = select('Y scale', [['central98', 'Central 98% + off-scale markers'], ['full', 'Full observed range']]);
    const startLabel = element('label', controls, 'Start UTC '), start = element('input', startLabel);
    start.type = 'datetime-local'; start.step = '1';
    const durationLabel = element('label', controls, 'Duration (seconds) '), duration = element('input', durationLabel);
    duration.type = 'number'; duration.min = '1'; duration.step = '1'; duration.value = '120';
    function availableSpan() {
      let low = Infinity, high = -Infinity;
      for (const group of data.groups) {
        if (group.sampling !== state.cadence || state.segment && `${group.report_id}|${group.analysis_epoch}` !== state.segment) continue;
        for (const row of group.rows) {const time = row[at.receipt_end_utc]; if (finite(time)) {low = Math.min(low, time); high = Math.max(high, time);}}
      }
      return finite(low) ? [low, high] : null;
    }
    function sync() {start.value = utcInput(state.start); duration.value = String(state.duration);}
    function draw() {
      const groups = windowGroups(data, state), end = state.start + state.duration;
      const summaries = metrics.map(([metric]) => statistics(groups.flatMap(group => group.rows.map(row => row[at[metric]]))));
      status.textContent = `${groups.reduce((sum, group) => sum + group.rows.length, 0).toLocaleString()} native endpoints in ${new Date(state.start * 1000).toISOString()} to ${new Date(end * 1000).toISOString()} (end excluded). Statistics include every supported value; drawing alone is reduced.`;
      table.replaceChildren();
      const tab = element('table', table), head = element('tr', element('thead', tab));
      for (const label of ['Metric', 'Supported', 'Unavailable', 'Median', 'Minimum', 'Maximum', 'Mean', 'SD of values']) element('th', head, label);
      const tbody = element('tbody', tab), endpoints = groups.reduce((sum, group) => sum + group.rows.length, 0);
      metrics.forEach(([, label], index) => {
        const summary = summaries[index], row = element('tr', tbody);
        for (const value of [label, summary.count.toLocaleString(), (endpoints - summary.count).toLocaleString(),
          ...['median', 'min', 'max', 'mean', 'sd'].map(key => number(summary[key]))]) element('td', row, value);
      });
      const width = Math.max(600, canvas.clientWidth || 900), height = 510;
      const ratio = window.devicePixelRatio || 1;
      canvas.width = width * ratio; canvas.height = height * ratio;
      canvas.style.height = height + 'px';
      const ctx = canvas.getContext('2d'); ctx.scale(ratio, ratio); ctx.clearRect(0, 0, width, height);
      const left = 85, right = width - 18, plotWidth = right - left;
      metrics.forEach(([metric, label, colour], index) => {
        const summary = summaries[index], top = index * 165 + 24, bottom = top + 112;
        let low = state.scale === 'full' ? summary.min : summary.q01;
        let high = state.scale === 'full' ? summary.max : summary.q99;
        if (low === null) {low = 0; high = 1;}
        const pad = Math.max((high - low) * .05, .001); low -= pad; high += pad;
        const xx = time => left + (time - state.start) / state.duration * plotWidth;
        const yy = value => bottom - (value - low) / (high - low) * (bottom - top);
        ctx.font = '12px system-ui'; ctx.fillStyle = '#233941'; ctx.textAlign = 'left'; ctx.fillText(label, left, top - 8);
        ctx.strokeStyle = '#b6c3c8'; ctx.lineWidth = .6; ctx.strokeRect(left, top, plotWidth, bottom - top);
        ctx.textAlign = 'right'; ctx.fillText(number(high), left - 8, top + 5); ctx.fillText(number(low), left - 8, bottom);
        let below = 0, above = 0;
        for (const group of groups) for (const section of plotSegments(group, metric, at)) {
          const traceColour = window.REVIEW?.sessionColours?.[group.report_id] || colour;
          // Count tails on all values before reducing the trace.
          below += section.filter(point => point[1] < low).length;
          above += section.filter(point => point[1] > high).length;
          const points = decimate(section, state.start, end, Math.max(1, Math.floor(plotWidth)));
          ctx.save(); ctx.beginPath(); ctx.rect(left, top, plotWidth, bottom - top); ctx.clip();
          ctx.strokeStyle = traceColour; ctx.lineWidth = 1; ctx.beginPath();
          points.forEach((point, position) => {const x = xx(point[0]), y = yy(point[1]); if (position) ctx.lineTo(x, y); else ctx.moveTo(x, y);}); ctx.stroke();
          ctx.fillStyle = traceColour;
          for (const point of points) {
            const x = xx(point[0]), y = Math.max(top + 2, Math.min(bottom - 2, yy(point[1])));
            if (point[1] < low || point[1] > high) {
              ctx.fillStyle = '#9b372e'; ctx.beginPath(); const direction = point[1] > high ? 1 : -1;
              ctx.moveTo(x, y); ctx.lineTo(x - 3, y + direction * 5); ctx.lineTo(x + 3, y + direction * 5); ctx.closePath(); ctx.fill(); ctx.fillStyle = traceColour;
            } else if (points.length === 1) {ctx.fillRect(x - 1, y - 1, 3, 3);}
          }
          ctx.restore();
        }
        ctx.textAlign = 'left'; ctx.fillStyle = '#52656c';
        ctx.fillText(`${below.toLocaleString()} below / ${above.toLocaleString()} above scale`, left, bottom + 17);
        ctx.textAlign = 'right'; ctx.fillText(new Date(end * 1000).toISOString().slice(0, 19) + ' UTC', right, bottom + 32);
        ctx.textAlign = 'left'; ctx.fillText(new Date(state.start * 1000).toISOString().slice(0, 19) + ' UTC', left, bottom + 32);
      });
    }
    function changeSource() {
      state.segment = segment.value; state.cadence = cadence.value;
      const span = availableSpan();
      if (!span) {
        status.textContent = 'No native endpoints with receipt UTC for this segment and cadence.';
        table.replaceChildren(); canvas.getContext('2d').clearRect(0, 0, canvas.width, canvas.height); return;
      }
      state.start = span[0]; sync(); draw();
    }
    segment.addEventListener('change', changeSource); cadence.addEventListener('change', changeSource);
    scale.addEventListener('change', () => {state.scale = scale.value; draw();});
    function applyInputs() {
      const parsed = Date.parse(start.value + 'Z') / 1000, seconds = Number(duration.value);
      if (!finite(parsed) || !finite(seconds) || seconds <= 0) {status.textContent = 'Enter a valid UTC start and positive duration.'; return;}
      state.start = parsed; state.duration = seconds; draw();
    }
    start.addEventListener('change', applyInputs); duration.addEventListener('change', applyInputs);
    for (const [text, action] of [
      ['2 minutes', () => {state.duration = 120;}], ['4 hours', () => {state.duration = 14400;}],
      ['Full span', () => {const span = availableSpan(); if (span) {state.start = span[0]; state.duration = Math.max(1, span[1] - span[0] + 1);}}],
      ['Earlier', () => {state.start -= state.duration;}], ['Later', () => {state.start += state.duration;}]
    ]) {const button = element('button', controls, text); button.type = 'button'; button.addEventListener('click', () => {action(); sync(); draw();});}
    const span = availableSpan();
    if (!span) {status.textContent = 'No native endpoints with receipt UTC.'; return;}
    state.start = span[0]; sync(); draw();
  }
  window.initVariationDiagnostics = function(root = document) {
    for (const host of root.querySelectorAll('.variation-diagnostics')) {
      if (host.dataset.bound) continue;
      host.dataset.bound = 'true';
      const open = async () => {
        if (!host.open || host.dataset.active) return;
        const status = host.querySelector('.variation-status');
        status.textContent = 'Loading every native endpoint for this selection…';
        try {activate(host, await load(host));} catch (error) {status.textContent = error.message;}
      };
      host.addEventListener('toggle', open);
      if (host.open) open();
    }
  };
})();
