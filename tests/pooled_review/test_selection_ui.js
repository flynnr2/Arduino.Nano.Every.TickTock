/* Local DOM checks for selection requests, cache hits and asynchronous results. */
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');
const source = fs.readFileSync(path.join(__dirname, '..', '..', 'pendulum_analysis', 'review', 'selection.js'), 'utf8');

const recordings = [
  {id: 'a', label: 'Recording 1 · 1–2 Nov', colour: '#147b92', rows: 120},
  {id: 'b', label: 'Recording 2 · 2–3 Nov', colour: '#bd6730', rows: 240},
  {id: 'c', label: 'Recording 3 · 3–4 Nov', colour: '#6d58a5', rows: 360}
];
const catalog = {recordings, selected: ['a', 'b', 'c'], compare_reference: false, reference_label: '1–6 November'};
const payload = (ids, compare = false) => ({
  labels: {all: 'Selected recordings'},
  scopes: {all: {}},
  observations: {parts: ids.map(id => ({id}))},
  selection: {recordings: ids, compare_reference: compare}
});

class Element {
  constructor(tag, elements) {
    this.tagName = tag.toUpperCase();
    this.elements = elements;
    this.children = [];
    this.events = {};
    this.dataset = {};
    this.style = {setProperty() {}};
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = '';
    this.attributes = {};
  }
  set innerHTML(value) {
    this.html = value;
    for (const match of value.matchAll(/id="([^"]+)"/g)) {
      const element = new Element('div', this.elements);
      element.hidden = new RegExp('id="' + match[1] + '"[^>]* hidden').test(value);
      this.elements.set(match[1], element);
    }
    if (value.includes('<form')) this.form = new Element('form', this.elements);
  }
  set textContent(value) {this.text = String(value); this.children = [];}
  get textContent() {return (this.text || '') + this.children.map(child => child.textContent).join('');}
  querySelector(selector) {if (selector === 'form') return this.form; return null;}
  appendChild(child) {this.children.push(child); return child;}
  append(...children) {this.children.push(...children);}
  replaceChildren(...children) {this.children = children;}
  setAttribute(name, value) {this.attributes[name] = value;}
  addEventListener(name, callback) {this.events[name] = callback;}
  trigger(name) {this.events[name]?.({preventDefault() {}});}
}

function harness(options = {}) {
  const elements = new Map();
  const host = new Element('div', elements);
  elements.set('recording-selection', host);
  const calls = [], timers = [], applied = [], listeners = new Map();
  const location = new URL(options.url || 'http://127.0.0.1:9000/report.html');
  const window = {
    REVIEW: options.noLive ? {} : {live: {apiPrefix: '/api'}, selection: options.selection},
    addEventListener(name, callback) {listeners.set(name, callback);},
    async applyReviewSelection(value) {applied.push(value); window.REVIEW = value;}
  };
  const context = vm.createContext({
    window, location, URL,
    history: {replaceState(_, __, url) {location.href = String(url);}},
    document: {getElementById: id => elements.get(id), createElement: tag => new Element(tag, elements)},
    setTimeout: callback => timers.push(callback),
    async fetch(url, init) {
      calls.push({url: String(url), init});
      let result;
      if (String(url).endsWith('/api/catalog')) result = options.catalog || catalog;
      else result = await options.respond(String(url), init);
      const status = result.httpStatus || 200;
      const body = result.body || result;
      return {ok: status >= 200 && status < 300, async json() {return body;}};
    }
  });
  vm.runInContext(source, context);
  const settle = async () => {for (let i = 0; i < 25; i++) await Promise.resolve();};
  const boxes = () => elements.get('recording-options').children.map(label => label.children[0]);
  return {
    elements, host, calls, timers, applied, location, listeners, settle, boxes,
    get: id => elements.get(id),
    async check(ids, compare = false) {
      for (const box of boxes()) box.checked = ids.includes(box.value);
      elements.get('recording-compare').checked = compare;
      elements.get('recording-compare').trigger('change');
      await settle();
    },
    async submit() {host.form.trigger('submit'); await settle();},
    async poll() {assert(timers.length, 'A running calculation schedules a poll'); timers.shift()(); await settle();}
  };
}

(async () => {
  const offline = harness({url: 'file:///report.html'});
  await offline.settle();
  assert(offline.host.hidden && !offline.calls.length, 'Saved offline report does not contact a service');
  const inactive = harness({noLive: true});
  await inactive.settle();
  assert(inactive.host.hidden && !inactive.calls.length, 'Live opt-in is required');

  const snapshotRecordings = [
    {id: 'part-0001', label: 'Recording 1', rows: 120},
    {id: 'part-0002', label: 'Recording 2', rows: 240},
    {id: 'part-0007', label: 'Recording 7', rows: 360}
  ];
  const openedSnapshot = harness({
    url: 'http://127.0.0.1:9000/cache/saved-2-7/report.html',
    catalog: {recordings: snapshotRecordings, selected: snapshotRecordings.map(recording => recording.id), compare_reference: false},
    selection: {recordings: ['part-0002', 'part-0007'], compare_reference: true, key: 'saved-2-7'},
    respond() {throw new Error('Opening an existing snapshot should not recalculate.');}
  });
  await openedSnapshot.settle();
  assert.deepStrictEqual(openedSnapshot.boxes().filter(box => box.checked).map(box => box.value), ['part-0002', 'part-0007']);
  assert(openedSnapshot.get('recording-compare').checked, 'Snapshot comparison mode overrides catalog default');
  assert(openedSnapshot.get('recording-apply').disabled, 'Snapshot selection initially matches the displayed result');
  assert.strictEqual(openedSnapshot.get('recording-timing').value, 'exit', 'A legacy saved selection without timing metadata means exit');
  assert.strictEqual(openedSnapshot.calls.length, 1, 'Opening a snapshot only loads the catalog');

  const idle = harness();
  await idle.settle();
  assert.strictEqual(idle.boxes().length, 3);
  assert(idle.get('recording-apply').disabled, 'Unchanged selection cannot submit');
  assert(idle.get('recording-reference-description').textContent.includes('1–6 November'));
  assert.strictEqual(idle.get('recording-timing').value, 'midpoint', 'Midpoint is the default timing reference');
  assert(!idle.get('recording-compare').checked, 'Earlier comparison is optional');
  idle.get('recording-clear').trigger('click');
  assert(idle.get('recording-apply').disabled, 'Empty selection cannot submit');
  await idle.submit();
  assert.strictEqual(idle.calls.length, 1, 'No calculation runs for an empty selection');
  idle.get('recording-all').trigger('click');
  assert(idle.boxes().every(box => box.checked));
  await idle.check(['a', 'c']);
  assert(!idle.get('recording-apply').disabled);
  assert.strictEqual(idle.calls.length, 1, 'Checkbox changes do not calculate automatically');

  let posts = 0, jobPolls = 0;
  const running = harness({respond(url, init) {
    if (url.endsWith('/api/select')) {
      posts++;
      assert.deepStrictEqual(JSON.parse(init.body), {recordings: ['a', 'c'], compare_reference: true, timing_reference: 'midpoint'});
      return {httpStatus: 202, body: {key: 'ac-reference', status: 'running', url: '/api/jobs/ac-reference'}};
    }
    if (url.endsWith('/api/jobs/ac-reference')) {
      jobPolls++;
      return jobPolls === 1
        ? {status: 'running', url: '/api/jobs/ac-reference', message: 'Drawing the selected charts…'}
        : {status: 'ready', payload_url: '/results/ac-reference.json', report_url: '/results/ac-reference/report.html', elapsed_seconds: 2.4, cached: false};
    }
    if (url.endsWith('/results/ac-reference.json')) return payload(['c', 'a'], true);
    throw new Error('Unexpected request ' + url);
  }});
  await running.settle();
  await running.check(['a', 'c'], true);
  await running.submit();
  assert(running.boxes().every(box => box.disabled) && running.get('recording-compare').disabled);
  assert.strictEqual(running.applied.length, 0, 'Previous report stays displayed during calculation');
  await running.submit();
  assert.strictEqual(posts, 1, 'Repeated submit cannot start a second calculation');
  await running.poll();
  assert(running.get('recording-status').textContent.includes('Drawing'));
  await running.poll();
  assert.strictEqual(running.applied.length, 1);
  assert.strictEqual(running.location.searchParams.get('recordings'), 'a,c');
  assert.strictEqual(running.location.searchParams.get('compare'), '1');
  assert(running.get('recording-status').textContent.includes('Recalculated 2 recordings in 2.4 seconds'));
  assert(!running.get('recording-snapshot').hidden);
  assert.strictEqual(running.get('recording-snapshot').href, 'http://127.0.0.1:9000/results/ac-reference/report.html');

  const cached = harness({respond(url, init) {
    if (url.endsWith('/api/select')) {
      assert.strictEqual(JSON.parse(init.body).compare_reference, false);
      return {status: 'ready', payload_url: '/results/b.json', cached: true};
    }
    return payload(['b']);
  }});
  await cached.settle();
  await cached.check(['b']);
  await cached.submit();
  assert.strictEqual(cached.timers.length, 0, 'Ready cached result needs no progress polling');
  assert(cached.get('recording-status').textContent.includes('Loaded cached results for 1 recording.'));
  assert.strictEqual(cached.location.searchParams.get('compare'), null);

  const exitComparison = harness({respond(url, init) {
    if (url.endsWith('/api/select')) {
      assert.strictEqual(JSON.parse(init.body).timing_reference, 'exit');
      return {status: 'ready', payload_url: '/results/exit.json', cached: true};
    }
    return {...payload(['a', 'b', 'c']), selection: {recordings: ['a', 'b', 'c'], compare_reference: false, timing_reference: 'exit'}};
  }});
  await exitComparison.settle();
  exitComparison.get('recording-timing').value = 'exit';
  exitComparison.get('recording-timing').trigger('change');
  assert(!exitComparison.get('recording-apply').disabled, 'Changing only timing reference recalculates');
  await exitComparison.submit();
  assert.strictEqual(exitComparison.applied.length, 1);
  assert.strictEqual(exitComparison.location.searchParams.get('timing'), 'exit');

  let attempt = 0;
  const retry = harness({respond(url) {
    if (url.endsWith('/api/select')) {
      attempt++;
      return attempt === 1 ? {status: 'error', message: 'The model calculation failed.'}
        : {status: 'ready', payload_url: '/results/b.json', cached: true};
    }
    return payload(['b']);
  }});
  await retry.settle();
  await retry.check(['b']);
  await retry.submit();
  assert(!retry.applied.length && !retry.get('recording-apply').disabled);
  assert.strictEqual(retry.location.search, '', 'Failed selection does not update the URL');
  assert(retry.get('recording-status').textContent.includes('displayed report still uses 3 recordings'));
  await retry.submit();
  assert.strictEqual(retry.applied.length, 1, 'Failed selection can be retried');

  const wrongMode = harness({respond(url) {
    return url.endsWith('/api/select') ? {status: 'ready', payload_url: '/wrong.json'} : payload(['b'], false);
  }});
  await wrongMode.settle();
  await wrongMode.check(['b'], true);
  await wrongMode.submit();
  assert(!wrongMode.applied.length && wrongMode.get('recording-status').textContent.includes('different comparison option'));
  assert.strictEqual(wrongMode.location.search, '');

  let resolvePost;
  const stale = harness({respond: () => new Promise(resolve => {resolvePost = resolve;})});
  await stale.settle();
  await stale.check(['b']);
  await stale.submit();
  stale.listeners.get('pagehide')();
  resolvePost({status: 'ready', payload_url: '/stale.json'});
  await stale.settle();
  assert(!stale.applied.length && stale.calls.length === 2, 'Late result from a departed page cannot apply');

  const restored = harness({url: 'http://127.0.0.1:9000/report.html?recordings=b&compare=1', respond(url, init) {
    if (url.endsWith('/api/select')) {
      assert.deepStrictEqual(JSON.parse(init.body), {recordings: ['b'], compare_reference: true, timing_reference: 'midpoint'});
      return {status: 'ready', payload_url: '/restored.json', cached: true};
    }
    return payload(['b'], true);
  }});
  await restored.settle();
  assert.strictEqual(restored.applied.length, 1, 'A saved selection URL restores its chosen recordings and comparison');

  console.log(JSON.stringify({status: 'PASS', checks: 'selection, comparison, pending work, cache, empty input, retries, stale results, saved URL'}));
})().catch(error => {console.error(error); process.exitCode = 1;});
