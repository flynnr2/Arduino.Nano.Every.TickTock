/* Pure interval support and extrema-preserving display reduction checks. */
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');
const source = fs.readFileSync(path.join(__dirname, '../../pendulum_analysis/review/variation.js'), 'utf8');
const window = {};
const context = vm.createContext({window, document: {}});
vm.runInContext(source, context);
const {statistics, decimate, windowGroups, plotSegments} = window.VariationDiagnostics;

const stats = statistics([null, NaN, 0, 10, 20, 30]);
assert.strictEqual(stats.count, 4);
assert.strictEqual(stats.median, 15);
assert.strictEqual(stats.mean, 15);
assert.strictEqual(stats.min, 0);
assert.strictEqual(stats.max, 30);
assert(Math.abs(stats.sd - Math.sqrt(125)) < 1e-10);
assert.strictEqual(statistics([null, NaN]).count, 0);
assert.strictEqual(statistics([null]).median, null);

const points = Array.from({length: 10000}, (_, i) => [i, 0]);
points[52][1] = -1000; points[73][1] = 2000;
points[9997][1] = -4000;
const reduced = decimate(points, 0, 10000, 100);
assert(reduced.length <= 400);
assert(reduced.includes(points[0]) && reduced.includes(points[9999]));
assert(reduced.includes(points[52]) && reduced.includes(points[73]) && reduced.includes(points[9997]));
assert(reduced.every((point, i) => i === 0 || point[0] > reduced[i - 1][0]));
assert.strictEqual(statistics(points.map(row => row[1])).count, 10000, 'Statistics precede drawing reduction');

const fields = ['receipt_end_utc', 'elapsed_end_s', 'end_seq', 'mean_period_minus_nominal_us', 'trailing_range_us'];
const at = Object.fromEntries(fields.map((name, i) => [name, i]));
const data = {fields, groups: [
  {report_id: 'a', analysis_epoch: 'a:e0', sampling: 'dense', run: 0,
    rows: [[100, 0, 14, 1, null], [102, 2, 15, 2, null], [104, 4, 16, 3, 8]]},
  {report_id: 'a', analysis_epoch: 'a:e0', sampling: 'dense', run: 1,
    rows: [[108, 8, 18, 100, null], [110, 10, 19, 200, null]]},
  {report_id: 'b', analysis_epoch: 'b:e0', sampling: 'dense', run: 0, rows: [[104, 0, 14, 1000, 99]]},
  {report_id: 'a', analysis_epoch: 'a:e0', sampling: 'cycle', run: 0, rows: [[104, 4, 14, 10, null]]}
]};
const groups = windowGroups(data, {start: 102, duration: 8, cadence: 'dense', segment: 'a|a:e0'});
assert.strictEqual(groups.length, 2, 'Runs remain separate');
assert.strictEqual(groups.reduce((n, group) => n + group.rows.length, 0), 3, 'Window is start inclusive, end exclusive');
assert(groups.every(group => group.report_id === 'a'));
assert.strictEqual(statistics(groups.flatMap(group => group.rows.map(row => row[at.trailing_range_us]))).count, 1,
  'Unsupported trailing windows remain absent from statistics');
const gap = {sampling: 'dense', rows: [[100, 0, 14, 1, null], [102, 2, 15, null, null],
  [104, 4, 16, 3, 8], [108, 8, 19, 4, 9], [107, 10, 20, 5, 10]]};
assert.strictEqual(plotSegments(gap, 'mean_period_minus_nominal_us', at).length, 4,
  'Missing values, sequence gaps and backward UTC interrupt traces');
assert.strictEqual(windowGroups(data, {start: 0, duration: 1000, cadence: 'cycle', segment: ''}).length, 1);
assert.strictEqual(typeof window.initVariationDiagnostics, 'function');
let bound = false;
const host = {dataset: {}, open: false, addEventListener(name) {bound = name === 'toggle';}};
window.initVariationDiagnostics({querySelectorAll: () => [host]});
assert(bound, 'Dynamically inserted panel binds a deferred loader without executing injected scripts');
assert.strictEqual(host.dataset.bound, 'true');

// Exercise real activation and controls against a small DOM/canvas harness.
class Element {
  constructor(tag) {this.tagName = tag; this.children = []; this.style = {}; this.events = {}; this.dataset = {}; this.value = '';}
  appendChild(child) {this.children.push(child); return child;}
  replaceChildren(...children) {this.children = children;}
  addEventListener(name, callback) {this.events[name] = callback;}
  getContext() {return new Proxy({}, {get: () => () => {}, set: () => true});}
}
const controls = new Element('div'), status = new Element('p'), canvas = new Element('canvas'), table = new Element('div');
const activeHost = new Element('details');
activeHost.open = true; activeHost.dataset.key = 'native';
activeHost.querySelector = selector => ({'.variation-controls': controls, '.variation-status': status,
  '.variation-canvas': canvas, '.variation-stats': table})[selector];
context.document.createElement = tag => new Element(tag);
window.VARIATION_DATA.native = data;
window.initVariationDiagnostics({querySelectorAll: () => [activeHost]});
(async () => {
  for (let i = 0; i < 5; i++) await Promise.resolve();
  assert.strictEqual(activeHost.dataset.active, 'true', 'A newly injected open panel activates from cached native data');
  assert(status.textContent.includes('6 native endpoints'), 'Initial interval includes all actual dense endpoints');
  assert.strictEqual(table.children[0].tagName, 'table');
  const buttons = controls.children.filter(child => child.tagName === 'button');
  assert.deepStrictEqual(buttons.map(button => button.textContent), ['2 minutes', '4 hours', 'Full span', 'Earlier', 'Later']);
  buttons.find(button => button.textContent === 'Later').events.click();
  assert(status.textContent.includes('0 native endpoints'), 'Moving into an unsupported interval leaves it empty');
  buttons.find(button => button.textContent === 'Full span').events.click();
  assert(status.textContent.includes('6 native endpoints'), 'Full span restores all endpoint support');
  console.log('Variation interval activation, controls, statistics, source/run support and extrema reduction passed.');
})();
