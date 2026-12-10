'use strict';

const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const directory = path.resolve(__dirname, '../../Raspberry.Pi/pendulum_pi/static');
const html = fs.readFileSync(path.join(directory, 'index.html'), 'utf8');
const source = fs.readFileSync(path.join(directory, 'cycle.js'), 'utf8');

function node() {
 return {
  textContent: '',
  children: [],
  replaceChildren(...children) { this.children = children; },
  append(child) { this.children.push(child); },
 };
}

function createCycle(getElementById) {
 const context = vm.createContext({
  document: { getElementById, createElement: node },
  window: { devicePixelRatio: 1 },
  ResizeObserver: class { observe() {} },
 });
 vm.runInContext(source + '\nglobalThis.Cycle = PendulumCycle;', context);
 return new context.Cycle();
}

module.exports = { createCycle, html, node, source };
