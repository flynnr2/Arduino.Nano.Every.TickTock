'use strict';
// Synthetic status fixtures exercise the live optical cycle display only.
const assert=require('node:assert/strict');
const {createCycle,html,node,source}=require('./cycle_fixture.cjs');
const operations={},elements={};
function element(id){
 if(!elements[id]){
  const drawing=new Proxy({},{get:(_,method)=>typeof method==='string'? (...args)=>(operations[id]??=[]).push([method,...args]):undefined,set:()=>true});
  elements[id]=Object.assign(node(),{
   checked:id==='cycle-outer-range',clientWidth:1000,
   getContext:()=>drawing,getBoundingClientRect:()=>({left:0,width:1000}),
  });
 }
 return elements[id];
}
const chart=createCycle(element);
const motion={available:true,learning:true,count:45,cycle:{periods:15,half_phases:30,complete_cycles:3,sample_count:45,ready:true,candidate_phase:7,points:Array.from({length:30},(_,phase)=>({phase,side:phase%2?'tock':'tick',count:3,half_period_count:3,half_period_deviation_us:phase-15,half_period_p25_us:phase-17,half_period_p75_us:phase-12,velocity_mm_s:200+phase/10,amplitude_deg:3+phase/100}))}};
const original=JSON.stringify(motion);
chart.update(motion,false,'PPS',true);
assert.equal(element('cycle-badge').textContent,'Learning');assert.equal(element('cycle-plots').hidden,false);
assert.match(element('cycle-samples').textContent,/45\/300 fresh periods.*3 motion samples per phase; 3 midpoint swing-duration samples per phase/);
assert.match(element('cycle-spread-note').textContent,/median.*middle 50%.*middle 90%/);
assert.match(element('cycle-candidate').textContent,/position 4, tock.*heuristic.*does not locate or measure the impulse/);
assert.equal(element('cycle-rows').children.length,30);
assert.equal(element('cycle-rows').children[7].children.length,7);
assert.equal(element('cycle-rows').children[7].children[4].textContent,'-8.00');
assert.equal(operations['cycle-half-period-chart'].filter(x=>x[0]==='arc').length,30);
assert.equal(operations['cycle-half-period-chart'].filter(x=>x[0]==='lineTo').length,34,'5 grid lines, zero and 28 direction links in the timing pattern');
assert.equal(operations['cycle-half-period-variation-chart'].filter(x=>x[0]==='lineTo').length,96,'5 grid lines, zero and 30 capped IQR bars in timing variation; no outer whiskers without bounds');
assert.equal(operations['cycle-velocity-chart'].filter(x=>x[0]==='arc').length,30);
assert.equal(operations['cycle-amplitude-chart'].filter(x=>x[0]==='arc').length,30);
assert.equal(operations['cycle-velocity-chart'].filter(x=>x[0]==='lineTo').length,33,'5 grid lines plus 14 links for each direction');
assert(operations['cycle-velocity-chart'].some(x=>x[0]==='setLineDash'&&x[1].join(',')==='5,3'),'Tock uses dashed links');
assert.equal(JSON.stringify(motion),original,'Display must preserve status values');
chart.cursor=7;chart.draw();assert.match(element('cycle-cursor').textContent,/Position 4 · tock · Swing duration minus direction median: median -8.00 µs; middle 50% -10.00 to -5.00 µs; 5–95% unavailable; 3 samples.*Velocity: median 200.70 mm\/s.*Semi-amplitude: median 3.070 °/);
chart.update({...motion,learning:false,count:300},false,'PPS',true);
assert.equal(element('cycle-badge').textContent,'Learning','Cycle uses its explicit selected sample count');
chart.update({...motion,cycle:{...motion.cycle,complete_cycles:20,sample_count:300}},false,'HOLDOVER',true);
assert.equal(element('cycle-badge').textContent,'PPS holdover · Fresh');assert.match(element('cycle-state').textContent,/last qualified PPS calibration/);
chart.update(motion,false,'HOLDOVER',true);assert.equal(element('cycle-badge').textContent,'PPS holdover · Learning');
for(const [state,stale,available,label] of [[motion,true,true,'Stale'],[{...motion,stale:true},false,true,'Stale'],[motion,false,false,'Waiting'],[{...motion,available:false},false,true,'Waiting'],[null,false,true,'Waiting'],[{...motion,cycle:{complete_cycles:0,points:[]}},false,true,'Waiting']]){
 chart.update(motion,false,'PPS',true);chart.cursor=7;chart.draw();assert.match(element('cycle-cursor').textContent,/200.70/);
 chart.update(state,stale,'PPS',available);assert.equal(element('cycle-cursor').textContent,'Waiting for fresh calibrated passages.');assert.equal(chart.cursor,null);assert.equal(element('cycle-badge').textContent,label);assert.equal(element('cycle-plots').hidden,true);assert.equal(element('cycle-values').hidden,true);assert.equal(element('cycle-samples').textContent,'');assert.equal(element('cycle-candidate').textContent,'');assert.equal(element('cycle-rows').children.length,0);
}
operations['cycle-velocity-chart']=[];
chart.update({...motion,cycle:{...motion.cycle,points:motion.cycle.points.filter(p=>p.phase!==2)}},false,'PPS',true);
assert.equal(operations['cycle-velocity-chart'].filter(x=>x[0]==='lineTo').length,31,'Missing phase leaves a gap; no interpolation');
chart.update({...motion,cycle:{...motion.cycle,sample_count:14,ready:false}},false,'PPS',true);
assert.equal(element('cycle-plots').hidden,true);assert.match(element('cycle-state').textContent,/15 fresh calibrated periods \(14\/15\)/);
chart.update({...motion,cycle:{...motion.cycle,sample_count:15}},false,'PPS',true);
assert.equal(element('cycle-plots').hidden,false);assert.equal(element('cycle-badge').textContent,'Learning');
operations['cycle-half-period-chart']=[];
operations['cycle-half-period-variation-chart']=[];
chart.update({...motion,cycle:{...motion.cycle,points:motion.cycle.points.map(p=>p.phase===2?{...p,half_period_count:0,half_period_deviation_us:null}:p)}},false,'PPS',true);
assert.equal(operations['cycle-half-period-chart'].filter(x=>x[0]==='arc').length,29,'Missing boundary half has no timing dot');
assert.equal(operations['cycle-half-period-chart'].filter(x=>x[0]==='lineTo').length,32,'Missing midpoint phase leaves a pattern gap');
assert.equal(operations['cycle-half-period-variation-chart'].filter(x=>x[0]==='lineTo').length,93,'Missing midpoint phase has no capped bar even if old bounds remain');
assert.equal(operations['cycle-half-period-variation-chart'].filter(x=>x[0]==='arc').length,29,'Missing midpoint phase has no variation dot');
assert(!/fetch\(|setTimeout|setInterval|\/api\//.test(source),'Cycle display has no requests or independent polling');
assert.match(html,/Nano sequence modulo 15[^<]*arbitrary origin that may reset/);assert(!/response-prepared|response-range|response.js|view-response/.test(html));
console.log('PASS: status-only cycle medians, distinct directions, samples, cursor, profile gaps and fresh/learning/holdover/stale/waiting states.');
