(() => {
  const doc = id => document.getElementById(id);
  const base = window.REVIEW;
  let review = base;
  const rangeControls = doc('report-range-controls');
  const rangePicker = doc('report-range');
  const customForm = doc('custom-range');
  const presets = base.timeRanges;
  const live = base.live && /^https?:$/.test(new URL(location.href).protocol);
  const defaultRange = base.initial_range || 'all';
  const rangeLabels = {
    '24h': 'Last 24 hours', '48h': 'Last 48 hours', '7d': 'Last 7 days',
    '30d': 'Last 30 days', 'since-rating': 'Since last rating', all: 'All data',
    recordings: 'Selected recordings', custom: 'Custom dates'
  };
  const selector = doc('scope');
  let activeRange = 'all', pendingRange = 0;
  window.REVIEW_BASE_SELECTION = base.selection;
  const gmtDate = new Intl.DateTimeFormat('en-GB', {
    day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
    timeZone: 'UTC'
  });
  const gmtSpan = (start, end) => gmtDate.format(start * 1000) + ' – ' + gmtDate.format(end * 1000) + ' GMT';

  function decodeObservations() {
    for (const part of review.observations.parts) {
      if (part.overviewRows) {
        part.overview = part.overviewRows.map(row => Object.fromEntries(part.overviewFields.map((name,i) => [name,row[i]])));
        delete part.overviewRows;
      }
    }
  }

  function installReport(payload, scope = 'all') {
    window.resetObservationCache?.();
    review = window.REVIEW = payload;
    decodeObservations();
    document.title = review.title;
    doc('title').textContent = review.title;
    doc('coverage').textContent = review.coverage.replace(/^1 selected recordings\b/, '1 selected recording');
    doc('session-key').innerHTML = review.legend;
    selector.replaceChildren();
    Object.entries(review.labels).forEach(([key, value]) => selector.add(new Option(value, key)));
    if (presets && Object.hasOwn(presets, activeRange) && review !== base) {
      for (const [key, value] of Object.entries(base.labels)) {
        if (!Object.hasOwn(review.labels, key)) selector.add(new Option(value, key));
      }
    }
    doc('scope-picker').hidden = selector.options.length < 2;
    select(scope);
  }
  function bindChartSwitchers() {
    for (const host of document.querySelectorAll('[data-chart-switcher]')) {
      if (host.dataset.bound) continue;
      const controls = Array.from(host.querySelectorAll(':scope > .chart-switch-controls select[data-chart-select]'));
      const panels = host.querySelectorAll(':scope > [data-chart-view]');
      const showSelection = () => {
        const key = controls.map(control => control.value).join(':');
        for (const panel of panels) panel.hidden = panel.dataset.chartView !== key;
      };
      for (const control of controls) control.addEventListener('change', showSelection);
      host.dataset.bound = 'true';
      showSelection();
    }
  }
  function select(id) {
    if (!Object.hasOwn(review.scopes,id)) id = 'all';
    selector.value = id;
    const scope = review.scopes[id];
    const range = presets?.[activeRange] || review.selection?.time_window;
    doc('scope-range').textContent = id === 'all' && range && Number.isFinite(range.start) && Number.isFinite(range.end)
      ? gmtSpan(range.start, range.end) + ' · ' + scope.span : scope.span;
    doc('metrics').innerHTML = scope.metrics.replace(/\bacross 1 recordings\b/g, 'across 1 recording');
    doc('reference-note').innerHTML = scope.referenceNote;
    doc('context').innerHTML = scope.context;
    doc('trend').innerHTML = scope.trend;
    doc('general-evidence').innerHTML = scope.general;
    doc('environment').innerHTML = scope.environment;
    doc('profile-content').innerHTML = scope.mechanical;
    doc('mechanism').hidden = !scope.mechanical;
    doc('profile-link').hidden = !scope.mechanical;
    const box = doc('exceptions');
    box.hidden = !scope.exceptions.length;
    box.open = false;
    box.querySelector('summary').textContent = scope.exceptionTitle;
    box.querySelector('ul').replaceChildren(...scope.exceptions.map(line => {
      const li = document.createElement('li'); li.textContent = line; return li;
    }));
    for (const key of ['pps','quality']) {
      doc(key).open = false;
      doc(key).querySelector('div').innerHTML = scope[key];
    }
    bindChartSwitchers();
    if (!review.observations.parts.length && range) {
      doc('assessment-content').replaceChildren();
      doc('general-content').textContent = 'No recorded periods in this time range.';
    } else if (id === 'all' || review.observations.parts.some(p => p.id === id)) {
      window.showObservations(id);
    } else {
      doc('assessment-content').textContent = 'This dataset contains PPS captures only.';
      doc('general-content').textContent = 'No period records available.';
    }
    window.initVariationDiagnostics?.();
    const url = new URL(location.href);
    if (id === 'all') url.searchParams.delete('dataset'); else url.searchParams.set('dataset',id);
    if (presets && activeRange !== 'custom' && activeRange !== 'recordings') {
      if (activeRange === defaultRange) url.searchParams.delete('range');
      else url.searchParams.set('range', activeRange);
    }
    try { history.replaceState(null,'',url); } catch { /* The selector also works for restricted local files. */ }
  }

  function rangeStatus(message = '', state = '') {
    const status = doc('range-status');
    status.textContent = message;
    status.dataset.state = state;
  }

  function setRangePicker(value) {
    rangePicker.value = value;
    customForm.hidden = value !== 'custom';
  }

  function loadRange(value) {
    const saved = window.REVIEW_RANGES?.[value];
    if (saved) return saved;
    const path = presets[value].url;
    if (!path) return base;
    return new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = path;
      script.onload = () => {
        const payload = window.REVIEW_RANGES?.[value];
        if (payload?.scopes?.all && Array.isArray(payload.observations?.parts)) resolve(payload);
        else reject(new Error('The time range has no saved analysis.'));
      };
      script.onerror = () => reject(new Error('The saved time range could not be loaded.'));
      document.head.appendChild(script);
    });
  }

  async function openRange(value, scope = 'all', initial = false) {
    const token = ++pendingRange;
    setRangePicker(value);
    rangeStatus('Loading analysis…');
    try {
      const source = loadRange(value);
      const payload = source instanceof Promise ? await source : source;
      if (token !== pendingRange) return;
      const previousRange = activeRange;
      activeRange = value;
      installReport(payload, scope);
      if (['recordings', 'custom'].includes(previousRange)) {
        Array.from(rangePicker.options).find(option => option.value === 'recordings')?.remove();
        window.restoreReviewRecordings?.();
      }
      rangeStatus();
    } catch (error) {
      if (token !== pendingRange) return;
      if (initial) installReport(base);
      setRangePicker(activeRange);
      rangeStatus(error.message, 'error');
    }
  }

  function renderDailyHistory() {
    const history = base.dailyHistory;
    if (!history) return;
    const latest = history.latest;
    const format = (value, digits = 0) => value == null ? '—' :
      Number(value).toLocaleString('en-GB', {maximumFractionDigits: digits});
    const hours = seconds => seconds == null ? '—' : format(seconds / 3600, 2);
    if (latest) {
      doc('latest-day').hidden = false;
      doc('latest-day-range').textContent = gmtSpan(latest.start_utc, latest.end_utc);
      const metrics = [
        ['Periods used for rate', format(latest.periods)],
        ['Measured hours', hours(latest.measured_seconds)],
        ['Mean rate (s/day)', format(latest.rate_s_day, 4)],
        ['Mean semi-arc (°)', format(latest.arc_deg, 3)],
        ['Mean temperature (°C)', format(latest.temperature_C, 2)]
      ];
      doc('latest-day-metrics').innerHTML = '<div class="metric-grid">' +
        metrics.map(([label, value]) => '<div><span>' + label + '</span><strong>' + value + '</strong></div>').join('') +
        '</div>';
      doc('latest-day-open').hidden = !presets?.['24h'];
      doc('latest-day-open').addEventListener('click', () => openRange('24h'));
    }
    if (history.days?.length) {
      const rows = history.days.slice().reverse().filter(row => /^\d{4}-\d{2}-\d{2}$/.test(row.day));
      doc('daily-history').hidden = false;
      if (base.dailyHistoryChart) {
        doc('daily-history-chart').src = base.dailyHistoryChart;
        doc('daily-history-figure').hidden = false;
      }
      doc('daily-history-rows').innerHTML = '<table><thead><tr><th>UTC day</th><th>Recorded periods</th>' +
        '<th>Periods used for rate</th><th>Measured hours</th><th>Mean rate (s/day)</th></tr></thead><tbody>' +
        rows.map(row => '<tr><th scope="row">' + row.day + '</th><td>' + format(row.recorded_rows) + '</td><td>' +
          format(row.periods) + '</td><td>' + hours(row.measured_seconds) + '</td><td>' +
          format(row.rate_s_day, 4) + '</td></tr>').join('') + '</tbody></table>';
    }
  }

  window.selectReviewScope = function(id) {
    if (id !== 'all' && presets && activeRange !== 'all' && Object.hasOwn(presets, activeRange)
        && Object.hasOwn(base.scopes, id)) return openRange('all', id);
    select(id);
  };
  window.applyReviewSelection = function(payload) {
    if (!payload?.scopes?.all || !payload.observations?.parts?.length) throw new Error('The calculated selection has no usable report.');
    if (presets) {
      pendingRange++;
      activeRange = payload.selection?.time_window?.preset === 'custom' ? 'custom' : 'recordings';
      if (activeRange === 'recordings' && !Array.from(rangePicker.options).some(option => option.value === 'recordings')) {
        rangePicker.add(new Option(rangeLabels.recordings, 'recordings'));
      }
      setRangePicker(activeRange);
      rangeStatus();
    }
    installReport(payload);
  };
  selector.addEventListener('change',() => window.selectReviewScope(selector.value));
  for (const element of document.querySelectorAll('nav a, #exceptions a')) {
    element.addEventListener('click',() => {
      let target = doc(element.hash.slice(1));
      while (target) {
        if (target.tagName === 'DETAILS') target.open = true;
        target = target.parentElement;
      }
    });
  }
  const params = new URL(location.href).searchParams;
  const dataset = params.get('dataset');
  if (presets) {
    rangeControls.hidden = false;
    doc('range-start').value = params.get('start') ?? '';
    doc('range-end').value = params.get('end') ?? '';
    for (const [key, label] of Object.entries(rangeLabels)) {
      if (presets[key] || (key === 'custom' && live)) rangePicker.add(new Option(label, key));
    }
    if (!live) {
      const option = new Option('Custom dates require the local calculator', 'custom');
      option.disabled = true;
      rangePicker.add(option);
    }
    rangePicker.addEventListener('change', () => {
      const value = rangePicker.value;
      if (value === 'custom') {
        pendingRange++;
        setRangePicker('custom');
        rangeStatus();
      } else if (Object.hasOwn(presets, value)) {
        openRange(value);
      }
    });
    customForm.addEventListener('submit', async event => {
      event.preventDefault();
      const start = doc('range-start').value, end = doc('range-end').value;
      if (!start || !end || start > end) {
        rangeStatus('Enter a start date and an end date on or after it.', 'error');
        return;
      }
      if (!window.calculateReviewDates) {
        rangeStatus('The local calculator is loading. Try applying the dates again.', 'error');
        return;
      }
      const button = customForm.querySelector('button');
      const latestButton = doc('latest-day-open');
      button.disabled = rangePicker.disabled = selector.disabled = latestButton.disabled = true;
      rangeStatus('Calculating the custom date range…');
      try {
        await window.calculateReviewDates(start, end);
        rangeStatus();
      } catch (error) {
        rangeStatus(error.message, 'error');
      } finally {
        button.disabled = rangePicker.disabled = selector.disabled = latestButton.disabled = false;
      }
    });
    renderDailyHistory();
    const requested = params.get('range');
    const initial = dataset && dataset !== 'all' ? 'all' : Object.hasOwn(presets, requested) ? requested : defaultRange;
    openRange(initial, dataset || 'all', true);
  } else {
    const singleRecording = base.observations.parts.length === 1 && Object.keys(base.scopes).length === 2;
    installReport(base, dataset || base.initial_scope || (singleRecording ? base.observations.parts[0].id : 'all'));
  }
})();
