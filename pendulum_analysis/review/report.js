(() => {
  const doc = id => document.getElementById(id);
  let review = window.REVIEW;
  document.title = review.title;
  doc('title').textContent = review.title;
  doc('coverage').textContent = review.coverage.replace(/^1 selected recordings\b/, '1 selected recording');
  doc('session-key').innerHTML = review.legend;
  function decodeObservations() {
    for (const part of review.observations.parts) {
      if (part.overviewRows) {
        part.overview = part.overviewRows.map(row => Object.fromEntries(part.overviewFields.map((name,i) => [name,row[i]])));
        delete part.overviewRows;
      }
    }
  }
  decodeObservations();
  const selector = doc('scope');
  selector.replaceChildren();
  Object.entries(review.labels).forEach(([key, value]) => selector.add(new Option(value,key)));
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
    doc('scope-range').textContent = scope.span;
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
    if (id === 'all' || review.observations.parts.some(p => p.id === id)) {
      window.showObservations(id);
    } else {
      doc('assessment-content').textContent = 'This dataset contains PPS captures only.';
      doc('general-content').textContent = 'No period records available.';
    }
    window.initVariationDiagnostics?.();
    bindChartSwitchers();
    const url = new URL(location.href);
    if (id === 'all') url.searchParams.delete('dataset'); else url.searchParams.set('dataset',id);
    try { history.replaceState(null,'',url); } catch { /* The selector also works for restricted local files. */ }
  }
  window.selectReviewScope = select;
  window.applyReviewSelection = function(payload) {
    if (!payload?.scopes?.all || !payload.observations?.parts?.length) throw new Error('The calculated selection has no usable report.');
    window.resetObservationCache?.();
    review = payload;
    window.REVIEW = payload;
    decodeObservations();
    doc('coverage').textContent = review.coverage.replace(/^1 selected recordings\b/, '1 selected recording');
    doc('session-key').innerHTML = review.legend;
    selector.replaceChildren();
    Object.entries(review.labels).forEach(([key,value]) => selector.add(new Option(value,key)));
    select('all');
  };
  selector.addEventListener('change',() => select(selector.value));
  for (const element of document.querySelectorAll('nav a, #exceptions a')) {
    element.addEventListener('click',() => {
      let target = doc(element.hash.slice(1));
      while (target) {
        if (target.tagName === 'DETAILS') target.open = true;
        target = target.parentElement;
      }
    });
  }
  select(new URL(location.href).searchParams.get('dataset') || (review.observations.parts.length === 1 && Object.keys(review.scopes).length === 2 ? review.observations.parts[0].id : 'all'));
})();
