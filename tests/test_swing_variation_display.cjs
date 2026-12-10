// Real interactive renderer, synthetic data: display limits never filter statistics.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const zlib = require('node:zlib');

function packed() {
  const n = 202, t = Array.from({length:n},(_,i)=>i*2);
  const mean = t.map((_,i)=>Math.sin(i*.2));
  mean[0] = -1000; mean[n-1] = 1000;
  const range = t.map((_,i)=>2+Math.sin(i*.2)**2); range[n-1] = 1000;
  const fields = {t,mean,range,low:mean.map((v,i)=>v-range[i]/2),
    seq:t.map((_,i)=>i+14),run:t.map((_,i)=>Number(i>100))};
  const columns = {}, buffers = []; let offset = 0;
  for (const [name,values] of Object.entries(fields)) {
    const bytes = Buffer.alloc(n*8); values.forEach((v,i)=>bytes.writeDoubleLE(v,i*8));
    columns[name] = {offset,length:n,type:'Float64Array'}; buffers.push(bytes); offset += bytes.length;
  }
  return {columns,gzip_base64:zlib.gzipSync(Buffer.concat(buffers)).toString('base64')};
}

(async()=>{
  const data = packed(), spec = {nominal:2,series:{dense:data,cycle:data}}, before = JSON.stringify(spec);
  const nodes = {}, labels = [];
  const context = new Proxy({measureText:s=>({width:s.length*6}),fillText:s=>labels.push(s)},
    {get:(target,key)=>key in target?target[key]:()=>{}});
  const defaults = {sampling:'dense',units:'period',scale:'visible',extent:'central'};
  function node(id) {
    return nodes[id] ||= {value:defaults[id]||'',textContent:'',innerHTML:'',style:{},clientWidth:1000,
      getContext:()=>context,getBoundingClientRect:()=>({left:0})};
  }
  node('plot-data').textContent=JSON.stringify(spec);
  const sandbox={document:{getElementById:node},window:{devicePixelRatio:1},
    atob:s=>Buffer.from(s,'base64').toString('binary'),Blob,Response,DecompressionStream,
    ResizeObserver:class{observe(){}},requestAnimationFrame:()=>1,cancelAnimationFrame:()=>{}};
  const code=fs.readFileSync('pendulum_analysis/swing_components/assets/variation.js','utf8');
  await vm.runInNewContext(code,sandbox);
  assert.match(node('status').textContent,/202 averaged periods/);
  assert.match(node('status').textContent,/98% display/);
  assert.match(node('status').textContent,/black X: 2 mean points, 1 range points/);
  assert.match(node('selected-stats').innerHTML,/2,000/,'Selected statistics retain both extreme mean values');
  assert.match(node('selected-stats').innerHTML,/Linear trend R²/);
  node('rolling-chart').onpointermove({clientX:76});
  assert.match(node('hover').textContent,/-1,000/,'Hover shows actual off-scale value');
  assert.match(node('hover').textContent,/outside displayed y-axis range/);
  const stats=node('selected-stats').innerHTML;
  node('extent').value='full'; node('extent').onchange();
  assert.match(node('status').textContent,/full range/);
  assert.match(node('status').textContent,/black X: 0 mean points, 0 range points/);
  assert.equal(node('selected-stats').innerHTML,stats,'Full-range switch changes no statistics');
  assert.equal(JSON.stringify(spec),before,'No input data changes');
  node('extent').value='central';node('extent').onchange();
  assert.match(node('status').textContent,/black X: 2 mean points, 1 range points/);
  console.log('PASS: central98 display, counted extremes, raw hover, unchanged statistics and full-range switch.');
})().catch(error=>{console.error(error);process.exitCode=1;});
