'use strict';
// Exercise the shipped Cycle renderer with synthetic data and recording canvases.
const assert=require('node:assert/strict');
const {createCycle,html,node}=require('./cycle_fixture.cjs');
const nodes=Object.fromEntries([...html.matchAll(/id="([^"]+)"/g)].map(match=>[match[1],node()]));
const control=nodes['cycle-outer-range'];
control.checked=/id="cycle-outer-range"[^>]*\bchecked\b/.test(html);
assert(control.checked,'Outer whiskers are enabled by default in the shipped HTML');

const plotPairs=['half-period','velocity','amplitude'].map(metric=>({
 pattern:'cycle-'+metric+'-chart',variation:'cycle-'+metric+'-variation-chart',
 details:'cycle-'+metric+'-variation',summary:'cycle-'+metric+'-variation-summary',
}));
for(const [index,{pattern,variation,details,summary}] of plotPairs.entries()){
 const unit=['µs','mm/s','°'][index];
 const disclosure=html.match(new RegExp(`(<details [^>]*id="${details}"[^>]*>)([\\s\\S]*?)</details>`));
 assert(disclosure,`${variation} has a native disclosure`);
 assert.doesNotMatch(disclosure[1],/\sopen(?:\s|=|>)/,`${variation} starts collapsed`);
 nodes[details].open=false;
 const header=disclosure[2].match(/^\s*<summary(?: [^>]*)?>([\s\S]*?)<\/summary>/);
 assert(header?.[1].includes(`id="${summary}"`),'Typical widths stay visible in the closed disclosure summary');
 assert(disclosure[2].slice(header[0].length).includes(`id="${variation}"`),'The variation canvas is in the expandable portion');
 for(const id of [pattern,variation]){
  const canvas=html.match(new RegExp(`<canvas [^>]*id="${id}"[^>]*>`))?.[0];
  const title=canvas?.match(/aria-labelledby="([^"]+)"/)?.[1];
  const markup=id===variation?header[1]:html;
  const tag=id===variation?'span':'h3';
  const heading=markup.match(new RegExp(`<${tag} [^>]*id="${title}"[^>]*>([^<]+)</${tag}>`))?.[1];
  assert(heading?.includes(`(${unit})`),`${id} has units in its visible and accessible title`);
 }
}
const recordings={};
for(const id of plotPairs.flatMap(({pattern,variation})=>[pattern,variation])){
 const records={strokes:[],guides:[],dots:[],labels:[]};recordings[id]=records;
 let drawingPath=[],dash=[];
 const drawing={globalAlpha:1,scale(){},beginPath(){drawingPath=[];},
  moveTo(x,y){drawingPath.push([x,y]);},lineTo(x,y){drawingPath.push([x,y]);},
  arc(x,y,radius){records.dots.push({x,y,radius});},fill(){},
  setLineDash(value){dash=Array.from(value);},fillText(value){records.labels.push(value);},
  stroke(){
   if(this.strokeStyle==='#c6cfcb')records.guides.push([...drawingPath]);
   if(['#497eae','#bb7541'].includes(this.strokeStyle))records.strokes.push({
    path:[...drawingPath],width:this.lineWidth,alpha:this.globalAlpha,dash:[...dash],
   });
  },
 };
 Object.assign(nodes[id],{clientWidth:600,getContext:()=>drawing,getBoundingClientRect:()=>({left:0})});
}
const cycle=createCycle(id=>nodes[id]);

// Both between-phase shape and tick/tock baselines are large compared with
// within-phase spreads. The last 15 phases have twice the spread of the first 15.
const points=Array.from({length:30},(_,phase)=>{
 const tock=phase%2,scale=phase<15?1:2;
 const half=(phase-14)*17+tock*8,velocity=200+phase*5+tock*30,amplitude=3+phase/10+tock;
 return {
  phase,side:tock?'tock':'tick',count:20,half_period_count:phase===0?19:20,
  half_period_deviation_us:half,half_period_p05_us:half-8*scale,half_period_p25_us:half-scale,
  half_period_p75_us:half+3*scale,half_period_p95_us:half+12.5*scale,
  velocity_mm_s:velocity,velocity_p05_mm_s:velocity-3*scale,velocity_p25_mm_s:velocity-.5*scale,
  velocity_p75_mm_s:velocity+.75*scale,velocity_p95_mm_s:velocity+5*scale,
  amplitude_deg:amplitude,amplitude_p05_deg:amplitude-.0015*scale,amplitude_p25_deg:amplitude-.000004*scale,
  amplitude_p75_deg:amplitude+.000008*scale,amplitude_p95_deg:amplitude+.0025*scale,
 };
});
const original=JSON.stringify(points);
const clear=()=>{for(const records of Object.values(recordings))for(const values of Object.values(records))values.length=0;};
const update=(selected=points,overrides={})=>{
 clear();cycle.update({available:true,cycle:{sample_count:300,ready:true,points:selected},...overrides},false,'PPS',true);
};
const innerBars=records=>records.strokes.filter(stroke=>stroke.width===4);
const outerBars=records=>records.strokes.filter(stroke=>stroke.alpha===.85&&stroke.path.length===2);
const closeTo=(actual,expected,message)=>assert(Math.abs(actual-expected)<1e-8,`${message}: ${actual} vs ${expected}`);
update();
assert.equal(nodes['cycle-rows'].children[0].children[5].children[0].textContent,'Middle 50%: 199.50 to 200.75 mm/s');
assert.equal(nodes['cycle-rows'].children[0].children[5].children[1].textContent,'5–95%: 197.00 to 205.00 mm/s');

const expectations=[
 {inner:[-1,3],outer:[-8,12.5],summary:'Typical middle 50% width: 6.00 µs · middle 90% width: 30.75 µs'},
 {inner:[-.5,.75],outer:[-3,5],summary:'Typical middle 50% width: 1.88 mm/s · middle 90% width: 12.00 mm/s'},
 {inner:[-.000004,.000008],outer:[-.0015,.0025],summary:'Typical middle 50% width: 0.000018 ° · middle 90% width: 0.0060 °'},
];
const patternBefore=[],variationAxes=[];
for(const [index,{pattern,variation,summary}] of plotPairs.entries()){
 const expected=expectations[index];
 const shape=recordings[pattern],spread=recordings[variation];
 assert.equal(shape.dots.length,30,`${pattern} retains the phase medians`);
 assert.equal(shape.strokes.length,28,'Each direction links its 15 medians');
 assert(shape.strokes.every(stroke=>stroke.width===1.8),'The pattern contains only median traces');
 assert.equal(shape.strokes.filter(stroke=>stroke.dash.join(',')==='5,3').length,14,'Tock traces stay dashed');
 assert(new Set(shape.dots.map(dot=>dot.y)).size>15,'Pattern preserves differences in phase medians');
 assert.equal(spread.dots.length,30);
 assert(spread.dots.every(dot=>dot.y===spread.dots[0].y),'Variation is centered at the common zero line');
 assert.equal(innerBars(spread).length,30);
 assert.equal(outerBars(spread).length,30);
 assert(!spread.strokes.some(stroke=>stroke.width===1.8),'Variation has no connecting traces');
 assert(spread.labels[0].startsWith('-')&&spread.labels[4].startsWith('+'),'Variation axes show signed offsets');
 assert.equal(spread.labels[0].slice(1),spread.labels[4].slice(1),'Variation axes are symmetric');
 assert(nodes[summary].textContent.startsWith(expected.summary),nodes[summary].textContent);

 const visibleExtent=Number(spread.labels[4]),dataExtent=2*expected.outer[1];
 assert(visibleExtent>=dataExtent&&visibleExtent<1.5*dataExtent,'Only centered offsets set the variation scale');
 const zero=spread.dots[0].y;
 const pixelsPerUnit=(zero-outerBars(spread)[15].path[1][1])/(2*expected.outer[1]);
 for(const [bars,offsets] of [[innerBars(spread),expected.inner],[outerBars(spread),expected.outer]]){
  bars.forEach((bar,phase)=>{
   const factor=phase<15?1:2;
   for(const [endpoint,[x,y]] of bar.path.entries()){
    assert.equal(x,spread.dots[phase].x,'A bound is drawn at its own phase');
    closeTo(y,zero-offsets[endpoint]*factor*pixelsPerUnit,'Endpoints keep their signed distance from their own phase median');
   }
  });
 }
 patternBefore.push(JSON.stringify(shape));
 variationAxes.push(spread.labels.slice(0,5));
}
assert.equal(JSON.stringify(points),original,'Plotting offsets leaves the input percentiles intact');

function hover(id,phase){
 clear();nodes[id].onpointermove({clientX:70+phase*(600-88)/29});
 for(const [plot,records] of Object.entries(recordings)){
  assert.equal(records.guides.length,1,`${plot} follows hover on ${id}`);
  closeTo(records.guides[0][0][0],70+phase*(600-88)/29,'All six plots mark the same phase');
 }
 return nodes['cycle-cursor'].textContent;
}
assert.match(hover('cycle-velocity-chart',0),/Position 1 · tick.*Velocity: median 200\.00 mm\/s; middle 50% 199\.50 to 200\.75 mm\/s; 5–95% 197\.00 to 205\.00 mm\/s; 20 samples/);
const details=hover('cycle-amplitude-variation-chart',0);
assert.match(details,/Position 1 · tick.*median -238\.00 µs; middle 50% offset -1\.00 to \+3\.00 µs; 5–95% offset -8\.00 to \+12\.50 µs; 19 samples/);
assert.match(details,/Velocity: median 200\.00 mm\/s; middle 50% offset -0\.50 to \+0\.75 mm\/s/);
assert.match(details,/Semi-amplitude: median 3\.000 °; middle 50% offset -0\.000004 to \+0\.000008 °/);
assert.match(hover('cycle-half-period-variation-chart',3),/Position 2 · tock/);
clear();nodes['cycle-half-period-variation-chart'].onpointerleave();
assert(Object.values(recordings).every(records=>records.guides.length===0),'Leaving a variation chart clears the shared guide');
assert.match(nodes['cycle-cursor'].textContent,/Move across/);

clear();control.checked=false;control.onchange();
for(const [index,{pattern,variation,summary}] of plotPairs.entries()){
 assert.equal(JSON.stringify(recordings[pattern]),patternBefore[index],'Pattern geometry and scales stay unchanged');
 const spread=recordings[variation];
 assert.equal(outerBars(spread).length,0);
 assert.equal(innerBars(spread).length,30);
 assert.notDeepEqual(spread.labels.slice(0,5),variationAxes[index],'Hidden outer bounds no longer set the variation scale');
 assert(nodes[summary].textContent.startsWith(expectations[index].summary),'Both typical widths remain visible');
}
assert.doesNotMatch(nodes['cycle-spread-note'].textContent,/faint whiskers/);
assert.match(hover('cycle-velocity-variation-chart',0),/5–95% offset -3\.00 to \+5\.00 mm\/s/,'Outer numbers remain available for inspection');
update();assert.equal(control.checked,false,'Status refresh preserves the chosen range display');

// Sub-pixel amplitude IQRs keep their endpoints even on a narrow plot.
control.checked=true;
const amplitudeVariation=plotPairs[2].variation;
for(const width of [600,326,256]){
 nodes[amplitudeVariation].clientWidth=width;update();
 const records=recordings[amplitudeVariation],bars=innerBars(records),outer=outerBars(records);
 const caps=records.strokes.filter(stroke=>stroke.width===1.5&&stroke.alpha===1);
 assert.equal(caps.length,30);
 bars.forEach((bar,phase)=>{
  const height=bar.path[0][1]-bar.path[1][1];
  assert(height>0&&height<1,'Short IQRs retain their actual sub-pixel height');
  closeTo(height/(outer[phase].path[0][1]-outer[phase].path[1][1]),.003,'No minimum bar height inflates the IQR');
  const cap=caps[phase],dot=records.dots[phase],capWidth=cap.path[1][0]-cap.path[0][0];
  assert(capWidth>2*dot.radius&&capWidth<(width-88)/29,'Caps remain separate from the dot and adjacent phases');
  assert.equal(cap.path[0][1],bar.path[0][1]);
  assert.equal(cap.path[2][1],bar.path[1][1]);
 });
}
nodes[amplitudeVariation].clientWidth=600;

// Finite outer bounds remain available even if the IQR was omitted.
const velocityVariation=plotPairs[1].variation;
update(points.map(point=>({...point,velocity_p25_mm_s:null,velocity_p75_mm_s:null})));
assert.equal(innerBars(recordings[velocityVariation]).length,0);
assert.equal(outerBars(recordings[velocityVariation]).length,30);
assert.match(nodes[plotPairs[1].summary].textContent,/middle 50% width: unavailable · middle 90% width: 12\.00 mm\/s/);
clear();control.checked=false;control.onchange();
assert.equal(recordings[velocityVariation].dots.length,0,'Hiding the only available range leaves no variation dot');
assert.equal(recordings[velocityVariation].strokes.length,0);
assert(recordings[velocityVariation].labels.includes('Variation not yet available'));
control.checked=true;

// Filling phases may have one observation; older snapshots may lack bounds.
update(points.map(point=>({...point,count:1,half_period_count:1})));
for(const {pattern,variation,summary} of plotPairs){
 assert.equal(recordings[pattern].dots.length,30,'Singleton medians remain visible');
 assert.equal(recordings[variation].strokes.length,0,'Singleton phases show no spread');
 assert.equal(recordings[variation].dots.length,0,'Singleton phases show no variation dot');
 assert(recordings[variation].labels.includes('Variation not yet available'));
 assert.match(nodes[summary].textContent,/middle 50% width: unavailable · middle 90% width: unavailable/);
}
assert.match(hover('cycle-half-period-chart',0),/middle 50% unavailable; 5–95% unavailable; 1 sample\b/);
update(points.map(({phase,side,count,velocity_mm_s,amplitude_deg})=>({phase,side,count,velocity_mm_s,amplitude_deg})));
for(const {variation} of plotPairs){
 assert.equal(recordings[variation].strokes.length,0,'Legacy summaries never invent percentile bounds');
 assert.equal(recordings[variation].dots.length,0);
}
assert.equal(recordings['cycle-half-period-chart'].dots.length,0,'Missing midpoint support remains absent');
assert.equal(recordings['cycle-velocity-chart'].dots.length,30,'Legacy optical medians are retained');
// Expanding a panel redraws at its visible width and clears the old hover guide.
update();
for(const [index,{pattern,variation,details}] of plotPairs.entries()){
 const disclosure=nodes[details],canvas=nodes[variation],width=460+index*29;
 assert.equal(disclosure.open,false,'Status refresh leaves collapsed panels closed');
 hover(pattern,3);
 clear();disclosure.open=true;canvas.clientWidth=width;disclosure.ontoggle();
 assert.equal(canvas.width,width,'Expansion uses the current canvas width');
 assert.equal(recordings[variation].dots.length,30,'Expansion draws the current data');
 assert(Object.values(recordings).every(records=>records.guides.length===0),'Toggling clears all hover guides');
 update();
 assert.equal(disclosure.open,true,'Status refresh leaves expanded panels open');
 assert(plotPairs.every(pair=>pair.details===details||!nodes[pair.details].open),'Other variation panels remain collapsed');
 disclosure.open=false;canvas.clientWidth=600;disclosure.ontoggle();
}
update(points,{stale:true});
assert.equal(nodes['cycle-plots'].hidden,true);
assert.equal(nodes['cycle-badge'].textContent,'Stale');
for(const records of Object.values(recordings))assert.equal(records.dots.length,0,'Stale measurements are not drawn');
console.log('PASS: Cycle median patterns, signed variation, true range heights, hover, range toggle and missing-data handling.');
