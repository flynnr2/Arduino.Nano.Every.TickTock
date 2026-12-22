/* Recalculate the chosen recordings through the local review service. */
(() => {
  'use strict';
  const host = document.getElementById('recording-selection');
  const live = window.REVIEW?.live;
  if (!host) return;
  if (!live || !/^https?:$/.test(location.protocol)) {
    host.hidden = true;
    return;
  }

  host.hidden = false;
  host.innerHTML = `<form class="recording-picker">
    <fieldset><legend>Include recordings</legend>
      <p>Choose the recordings used for pooling, then apply the selection to recalculate the report.</p>
      <div class="recording-options" id="recording-options"></div>
      <label>Timing reference <select id="recording-timing"><option value="midpoint">Optical midpoint (default)</option><option value="exit">Optical exit (comparison)</option></select></label>
      <label class="recording-compare"><input type="checkbox" id="recording-compare"> Compare with earlier window</label>
      <p id="recording-reference-description"></p>
    </fieldset>
    <div class="recording-actions">
      <button type="button" id="recording-all">Select all</button>
      <button type="button" id="recording-clear">Clear selection</button>
      <button type="submit" id="recording-apply">Apply selection</button>
      <button type="button" id="recording-retry" hidden>Retry loading recordings</button>
      <a id="recording-snapshot" hidden>Open saved selection</a>
    </div>
    <p id="recording-status" role="status" aria-live="polite"></p>
  </form>`;
  const get = id => document.getElementById(id);
  const form = host.querySelector('form');
  const options = get('recording-options');
  const allButton = get('recording-all');
  const clearButton = get('recording-clear');
  const applyButton = get('recording-apply');
  const retryButton = get('recording-retry');
  const snapshot = get('recording-snapshot');
  const status = get('recording-status');
  const compare = get('recording-compare');
  const timingReference = get('recording-timing');
  const api = String(live.apiPrefix || '/api').replace(/\/$/, '');
  let recordings = [], boxes = [], applied = [], busy = true, generation = 0;
  let appliedCompare = false, appliedTiming = 'midpoint', referenceAvailable = true;
  let baseSelection;
  let snapshotUrl = '';

  function sameSelection(left, right) {
    return left.length === right.length && left.every((id, i) => id === right[i]);
  }

  function selected() {
    return boxes.filter(box => box.checked).map(box => box.value);
  }

  function describe(count) {
    return count + ' recording' + (count === 1 ? '' : 's');
  }

  function setStatus(message, state = '') {
    status.textContent = message;
    status.dataset.state = state;
  }

  function controls() {
    const ids = selected(), dirty = !sameSelection(ids, applied) || compare.checked !== appliedCompare || timingReference.value !== appliedTiming;
    for (const box of boxes) box.disabled = busy;
    compare.disabled = busy || !referenceAvailable;
    timingReference.disabled = busy;
    allButton.disabled = busy || ids.length === recordings.length;
    clearButton.disabled = busy || !ids.length;
    applyButton.disabled = busy || !ids.length || !dirty;
    snapshot.hidden = busy || dirty || !snapshotUrl;
    snapshot.href = snapshotUrl;
    form.setAttribute('aria-busy', String(busy));
  }

  function changed() {
    controls();
    const ids = selected();
    if (!ids.length) {
      setStatus('Choose at least one recording to recalculate.');
    } else if (!sameSelection(ids, applied) || compare.checked !== appliedCompare || timingReference.value !== appliedTiming) {
      setStatus(describe(ids.length) + ' chosen. Apply selection to update the analysis.');
    } else {
      setStatus('The report includes ' + describe(applied.length) + '.');
    }
  }

  function localUrl(value) {
    const url = new URL(value, location.href);
    if (url.origin !== location.origin) throw new Error('The review service returned an invalid result address.');
    return url.href;
  }

  async function jsonRequest(url, init = {}) {
    const response = await fetch(localUrl(url), {
      cache: 'no-store',
      ...init,
      headers: {Accept: 'application/json', ...init.headers}
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.message || result.error || 'The review service could not complete the request.');
    return result;
  }

  const pause = () => new Promise(resolve => setTimeout(resolve, 750));

  async function apply(dates) {
    if (busy || !recordings.length) {
      if (dates) throw new Error('Wait for the recording calculator to finish loading or recalculating.');
      return;
    }
    const requested = dates ? recordings.map(recording => recording.id) : selected();
    const requestedCompare = dates ? false : compare.checked;
    const requestedTiming = dates ? appliedTiming : timingReference.value;
    if (!requested.length || (!dates && sameSelection(requested, applied) && requestedCompare === appliedCompare && requestedTiming === appliedTiming)) return;
    const token = ++generation;
    busy = true;
    controls();
    setStatus('Recalculating ' + describe(requested.length) + '…', 'running');
    try {
      let job = await jsonRequest(api + '/select', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({recordings: requested, compare_reference: requestedCompare, timing_reference: requestedTiming, ...dates})
      });
      const immediatelyCached = job.status === 'ready' && job.cached === true;
      while (job.status === 'running' || job.status === 'queued') {
        if (token !== generation) return;
        setStatus(job.message || 'Recalculating ' + describe(requested.length) + '…', 'running');
        await pause();
        if (token !== generation) return;
        if (!job.url) throw new Error('The calculation has no progress address.');
        job = await jsonRequest(job.url);
      }
      if (token !== generation) return;
      if (job.status === 'error') throw new Error(job.message || job.error || 'The selection could not be recalculated.');
      if (job.status !== 'ready' || !job.payload_url) throw new Error('The calculation returned an incomplete result.');
      const payload = await jsonRequest(job.payload_url);
      if (token !== generation) return;
      if (!payload.observations || !payload.scopes || !payload.labels) throw new Error('The selection result is incomplete.');
      const resultIds = payload.selection?.recordings || requested;
      if (!Array.isArray(resultIds)) throw new Error('The calculation returned an invalid recording selection.');
      const resultSelection = recordings.filter(recording => resultIds.includes(recording.id)).map(recording => recording.id);
      if (!sameSelection(resultSelection, requested) || resultIds.length !== requested.length) throw new Error('The calculation returned a different recording selection.');
      const resultCompare = payload.selection?.compare_reference ?? requestedCompare;
      if (resultCompare !== requestedCompare) throw new Error('The calculation returned a different comparison option.');
      const resultTiming = payload.selection?.timing_reference ?? requestedTiming;
      if (resultTiming !== requestedTiming) throw new Error('The calculation returned a different timing reference.');
      if (dates) {
        const calculatedWindow = payload.selection?.time_window;
        const start = Date.parse(dates.start_date + 'T00:00:00Z') / 1000;
        const end = Date.parse(dates.end_date + 'T00:00:00Z') / 1000 + 86400;
        if (calculatedWindow?.preset !== 'custom' || calculatedWindow.start !== start || calculatedWindow.end !== end) {
          throw new Error('The calculation returned a different time range.');
        }
      }
      const resultSnapshotUrl = job.report_url ? localUrl(job.report_url) : '';
      if (typeof window.applyReviewSelection !== 'function') throw new Error('The report cannot display this selection.');
      await window.applyReviewSelection(payload);
      if (token !== generation) return;
      applied = resultSelection;
      appliedCompare = requestedCompare;
      appliedTiming = requestedTiming;
      compare.checked = appliedCompare;
      timingReference.value = appliedTiming;
      for (const box of boxes) box.checked = applied.includes(box.value);
      snapshotUrl = resultSnapshotUrl;
      const url = new URL(location.href);
      if (applied.length === recordings.length) url.searchParams.delete('recordings');
      else url.searchParams.set('recordings', applied.join(','));
      if (appliedTiming === 'exit') url.searchParams.set('timing', 'exit');
      else url.searchParams.delete('timing');
      if (appliedCompare) url.searchParams.set('compare', '1');
      else url.searchParams.delete('compare');
      if (dates) {
        url.searchParams.set('start', dates.start_date);
        url.searchParams.set('end', dates.end_date);
        url.searchParams.set('range', 'custom');
      } else {
        url.searchParams.delete('start');
        url.searchParams.delete('end');
        url.searchParams.delete('range');
      }
      try { history.replaceState(null, '', url); } catch { /* Results remain usable if history is restricted. */ }
      const cached = immediatelyCached || job.cached === true;
      const seconds = Number(job.elapsed_seconds);
      const timing = Number.isFinite(seconds) ? ' in ' + seconds.toFixed(seconds < 10 ? 1 : 0) + ' seconds' : '';
      setStatus(cached
        ? 'Loaded cached results for ' + describe(applied.length) + '.'
        : 'Recalculated ' + describe(applied.length) + timing + '.', 'ready');
    } catch (error) {
      if (token !== generation) return;
      setStatus(error.message + ' The displayed report still uses ' + describe(applied.length) + '.', 'error');
      if (dates) throw error;
    } finally {
      if (token === generation) {
        busy = false;
        controls();
      }
    }
  }

  async function loadCatalog() {
    const token = ++generation;
    busy = true;
    retryButton.hidden = true;
    controls();
    setStatus('Loading available recordings…', 'running');
    try {
      const catalog = await jsonRequest(api + '/catalog');
      if (token !== generation) return;
      if (!Array.isArray(catalog.recordings) || !catalog.recordings.length) throw new Error('No recordings are available in this review.');
      recordings = catalog.recordings;
      referenceAvailable = catalog.reference_available !== false;
      const loadedSelection = window.REVIEW_BASE_SELECTION || window.REVIEW.selection;
      const current = loadedSelection?.recordings || catalog.selected || recordings.map(recording => recording.id);
      applied = recordings.filter(recording => current.includes(recording.id)).map(recording => recording.id);
      appliedCompare = (loadedSelection?.compare_reference ?? catalog.compare_reference) === true;
      compare.checked = appliedCompare;
      appliedTiming = loadedSelection ? (loadedSelection.timing_reference || window.REVIEW.timing_reference || 'exit') : (catalog.timing_reference || 'midpoint');
      timingReference.value = appliedTiming;
      baseSelection = {
        recordings: applied,
        compare: appliedCompare,
        timing: appliedTiming
      };
      const reference = catalog.reference_label ? 'Compare timing patterns with ' + catalog.reference_label + '. ' : 'Compare timing patterns with the earlier reference window. ';
      get('recording-reference-description').textContent = referenceAvailable
        ? reference + 'Rate and stability do not need this comparison.'
        : 'No supported earlier comparison window is available. Rate, stability and swing behaviour remain available.';
      boxes = [];
      options.replaceChildren();
      for (const recording of recordings) {
        const label = document.createElement('label');
        label.className = 'recording-option';
        label.style.setProperty('--recording-colour', recording.colour || '#486066');
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.value = recording.id;
        checkbox.checked = applied.includes(recording.id);
        checkbox.addEventListener('change', changed);
        const text = document.createElement('span');
        text.textContent = recording.label;
        if (Number.isFinite(Number(recording.rows))) {
          const detail = document.createElement('small');
          detail.textContent = Number(recording.rows).toLocaleString('en-GB') + ' recorded periods';
          text.appendChild(detail);
        }
        label.append(checkbox, text);
        options.appendChild(label);
        boxes.push(checkbox);
      }
      busy = false;
      const params = new URL(location.href).searchParams;
      const restore = params.get('recordings');
      if (restore) {
        const ids = restore.split(',');
        const valid = recordings.filter(recording => ids.includes(recording.id)).map(recording => recording.id);
        if (valid.length) for (const box of boxes) box.checked = valid.includes(box.value);
      }
      const restoreTiming = params.get('timing');
      if (['midpoint', 'exit'].includes(restoreTiming)) timingReference.value = restoreTiming;
      if (params.has('compare')) compare.checked = params.get('compare') === '1';
      if (!referenceAvailable) compare.checked = false;
      changed();
      const start = params.get('start'), end = params.get('end');
      if (loadedSelection?.time_window?.preset !== 'custom' && start && end) {
        await apply({start_date: start, end_date: end});
      } else if (!sameSelection(selected(), applied) || compare.checked !== appliedCompare || timingReference.value !== appliedTiming) {
        await apply();
      }
    } catch (error) {
      if (token !== generation) return;
      busy = false;
      retryButton.hidden = false;
      setStatus(error.message, 'error');
      controls();
    }
  }

  window.calculateReviewDates = (start, end) => apply({start_date: start, end_date: end});
  window.restoreReviewRecordings = () => {
    if (!baseSelection) return;
    generation++;
    busy = false;
    applied = baseSelection.recordings;
    appliedCompare = compare.checked = baseSelection.compare;
    appliedTiming = timingReference.value = baseSelection.timing;
    for (const box of boxes) box.checked = applied.includes(box.value);
    snapshotUrl = '';
    const url = new URL(location.href);
    for (const param of ['recordings', 'timing', 'compare', 'start', 'end']) url.searchParams.delete(param);
    try { history.replaceState(null, '', url); } catch { /* Results remain usable if history is restricted. */ }
    changed();
  };

  form.addEventListener('submit', event => {event.preventDefault(); apply();});
  allButton.addEventListener('click', () => {for (const box of boxes) box.checked = true; changed();});
  clearButton.addEventListener('click', () => {for (const box of boxes) box.checked = false; changed();});
  compare.addEventListener('change', changed);
  timingReference.addEventListener('change', changed);
  retryButton.addEventListener('click', loadCatalog);
  window.addEventListener('pagehide', () => {generation++;});
  loadCatalog();
})();
