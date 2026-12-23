'use strict';
// Run with `node tests/raspberry_pi/test_charts.cjs`; no browser or packages needed.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDirectory = path.resolve(__dirname, '../../Raspberry.Pi/pendulum_pi/static');
const context = vm.createContext({window: {devicePixelRatio: 1},document:{querySelectorAll:()=>[]}});
vm.runInContext(
  fs.readFileSync(path.join(staticDirectory, 'charts.js'), 'utf8') +
  '\nglobalThis.History = ObservatoryHistory;', context,
);

// Record data strokes, excluding axis/grid strokes, using the real renderer.
function renderPoints(points, options = {}) {
  const strokes = [];
  let currentPath = [], dash = [];
  const drawing = {
    scale() {}, fillText() {}, save() {}, restore() {}, rect() {}, clip() {},
    arc() {}, fill() {}, closePath() {},
    beginPath() {currentPath = [];},
    moveTo(x, y) {currentPath.push(['move', x, y]);},
    lineTo(x, y) {currentPath.push(['line', x, y]);},
    setLineDash(value) {dash = Array.from(value);},
    stroke() {
      if (this.strokeStyle === '#test') strokes.push({path: [...currentPath], dash});
    },
  };
  const canvas = {clientWidth: 600, clientHeight: 200, getContext() {return drawing;}};
  const chart = Object.create(context.History.prototype);
  chart.el = () => canvas;
  chart.axisValue = point => point.time;
  chart.domain = [0, 12];
  chart.formatTime = String;
  chart.points = points;
  chart.data = options.data;
  chart.draw({id: 'test', ...options, series: [{
    color: '#test', value: point => point.value, learning: point => point.learning,
  }]});
  return strokes;
}

const point = (time, overrides = {}) => ({time, value: 2, session: 'A', segment: 'a', ...overrides});
assert.equal(renderPoints([point(0), point(1)]).length, 1, 'Compatible observations join');
assert.equal(renderPoints([point(0),point(10)],{data:{operator_context:{events:[{receipt_utc:'1970-01-01T00:00:05Z',event:'Rating adjustment',approximate:true}]}}}).length,1,'Operator adjustments annotate without splitting a verified trace');
for (const [name, points] of [
  ['missing metric', [point(0), point(1, {value: null}), point(2)]],
  ['recording pause', [point(0), point(1, {gap_reason: 'recording_disabled'}), point(2)]],
  ['segment boundary', [point(0), point(1, {segment: 'b'})]],
  ['session boundary', [point(0), point(1, {session: 'B'})]],
  ['backward host time', [point(1), point(0)]],
  ['duplicate host time', [point(1), point(1)]],
  ['unknown continuity', [point(0, {segment: null}), point(1, {segment: null})]],
]) {
  assert.equal(renderPoints(points).length, 0, `${name} must break the trace`);
}
assert.equal(renderPoints([
  point(0), point(1), point(2, {value: null}), point(3), point(4),
]).length, 2, 'Rendering resumes independently after a gap');
assert.deepEqual(renderPoints([point(0, {learning: true}), point(1)])[0].dash,
  [5, 4], 'A learning transition is visibly dashed');

// Exercise the user-visible disclosure of downsampling limitations.
const chart = Object.create(context.History.prototype);
const reference={occurred_at:'2001-02-03T12:00:00Z',notes:'Synthetic operator note.'};
const boundary=Date.parse(reference.occurred_at)/1000;
assert.equal(chart.referenceSummary(null,boundary-1,boundary+1),'');
assert.match(chart.referenceSummary(reference,boundary-1,boundary),/precedes.*2001-02-03 12:00:00 UTC/);
assert.match(chart.referenceSummary(reference,boundary-1,boundary+1),/spans.*Synthetic operator note/);
assert.match(chart.referenceSummary(reference,boundary,boundary+1),/starts.*Capture validity/);
chart.points = [point(0, {source: 'demo'})];
assert.match(chart.summary({reduced: true}), /extrema retained/);
const limited = chart.summary({reduced: true, budget_limited: true});
assert.match(limited, /point budget reached/i);
assert.match(limited, /some extrema may be omitted/i);
assert.match(limited, /narrower range/i);
assert.doesNotMatch(limited, /extrema retained/);
assert.match(limited, /source: demo/);
chart.points = [];
assert.match(chart.summary({budget_limited: true}), /narrower range/i);

// History uses retained canonical values; no recomputation or EWMA fallback.
const meanPoint={window_period_s:2,window_rate_s_day:43.2,
 quality:{window_learning:true},settings:{target_period_s:2,estimator_model:'period_mean_300periods_pps_dual_ewma_v2'}};
const startup={checked:false};chart.el=()=>startup;
assert.equal(chart.timingValue(meanPoint,'window',false,false),null,'Learning period is hidden by default');
assert.equal(chart.timingValue(meanPoint,'window',true,false),null,'Learning rate is hidden by default');
startup.checked=true;
assert.equal(chart.timingValue(meanPoint,'window',false,false),2);
assert.equal(chart.timingValue(meanPoint,'window',true,false),43.2);
assert.equal(chart.timingValue(meanPoint,'window',true,true),1.8);
assert.equal(chart.learning(meanPoint,'window'),true);
assert.equal(chart.timingValue({short_period_s:2,long_period_s:2},'window',false,false),null);
const cursor={textContent:''};chart.el=id=>id==='chart-cursor'?cursor:id==='show-startup-estimates'?startup:{value:id==='chart-metric'?'period':'day'};
chart.axisValue=point=>point.time;chart.formatTime=String;chart.points=[{...meanPoint,time:1}];chart.inspect(1);
assert.match(cursor.textContent,/300-period mean 2.000000 s/);
assert.match(cursor.textContent,/estimator period_mean_300periods_pps_dual_ewma_v2/);
assert.doesNotMatch(cursor.textContent,/Short|Long|Blended|half-lives/);
startup.checked=false;chart.inspect(1);
assert.match(cursor.textContent,/startup estimate hidden/);
assert.doesNotMatch(cursor.textContent,/300-period mean 2\.000000 s/);
assert.equal(chart.timingValue({...meanPoint,quality:{window_learning:false,timebase:'HOLDOVER'}},'window',false,false),2,'Settled holdover is retained');

const unrelated=[point(0,{continuity:{timing:'t',sht4x:'s'}}),point(1,{segment:'b',continuity:{timing:'t',sht4x:'s'}})];
assert.equal(renderPoints(unrelated,{continuity:'timing'}).length,1,'Unrelated sensor boundary does not break valid period');
assert.equal(renderPoints(unrelated,{continuity:'sht4x',environment:true}).length,1,'Independent environmental continuity joins');
assert.equal(renderPoints([point(0),point(1,{gap_reason:'stale'})],{environment:true}).length,1,'Fresh sensor values survive stale timing');
assert.equal(renderPoints([point(0),point(1,{gap_reason:'recording_disabled'})],{environment:true}).length,0,'Recording pause still breaks environment');

const legacy=point(0,{config_revision:'config',recording_session:'recording',source:'serial',monotonic:100,capture:{drop_ir:0,drop_swing:0},quality:{timebase:'PPS'}});
const legacyTimeout={...legacy,time:5,monotonic:105,segment:'b',boundary:['utc_quality_changed']};
assert.equal(renderPoints([legacy,legacyTimeout]).length,1,'Old recorded diagnostic boundary can be safely joined');
assert.equal(renderPoints([legacy,{...legacyTimeout,boundary:['observation_gap']}]).length,1,'Old short publication pause can be joined');
assert.equal(renderPoints([legacy,{...legacyTimeout,monotonic:140}]).length,0,'Long old observation gap remains a gap');
assert.equal(renderPoints([legacy,{...legacyTimeout,boundary:['capture_loss','utc_quality_changed']}]).length,0,'Old real capture loss remains a gap');

// Use the production render path for both metrics, including vertical axes.
function historyView(points,metric='rate',unit='day'){
 const chart=Object.create(context.History.prototype), elements={}, drawings={};
 chart.points=points;chart.rangeSeconds=604800;chart.loadedBounds=[0,12];chart.live=false;
 chart.el=id=>{
  if(!elements[id])elements[id]={value:id==='chart-metric'?metric:id==='rate-unit'?unit:id==='chart-scale'?'full':'host',checked:false,textContent:''};
  return elements[id];
 };
 for(const id of ['timing-chart','velocity-chart','amplitude-chart','temperature-chart','pressure-chart','density-chart','humidity-chart']){
  const labels=[],strokes=[],markers=[],paths=[],colors=[],dashOffsets=[],dots=[];
  let dash=[],path=[],closed=false,circle=null;
  const drawing={scale(){},save(){},restore(){},rect(){},clip(){},arc(x,y){circle=[x,y];},
   fill(){if(closed)markers.push([...path]);if(circle)dots.push({position:circle,color:this.fillStyle});},
   closePath(){closed=true;},beginPath(){path=[];closed=false;circle=null;},
   moveTo(x,y){path.push([x,y]);},lineTo(x,y){path.push([x,y]);},
   fillText(value){labels.push(value);},setLineDash(value){dash=Array.from(value);},
   stroke(){if(this.lineWidth===1.8){strokes.push([...dash]);paths.push([...path]);colors.push(this.strokeStyle);dashOffsets.push(this.lineDashOffset);}}};
  elements[id]={clientWidth:600,clientHeight:200,getContext(){drawing.lineWidth=1;return drawing;}};
  drawings[id]={labels,strokes,markers,paths,colors,dashOffsets,dots};
 }
 chart.formatTime=String;
 const render=()=>{for(const d of Object.values(drawings))for(const records of Object.values(d))records.length=0;chart.render();};
 return {chart,elements,drawings,render};
}
const settled=time=>point(time,{window_period_s:2.00002+time*1e-7,window_rate_s_day:-.8-time*.01,
 temperature_C:20+time,humidity_pct:50+time,pressure_hPa:1020+time,quality:{window_learning:false,timebase:'PPS'}});
const warm={...settled(2),window_period_s:1.9998467531705069,window_rate_s_day:6.620770340131088,quality:{window_learning:true,timebase:'PPS'}};
for(const [metric,unit] of [['period','day'],['rate','day'],['rate','hour']]){
 const view=historyView([settled(0),settled(1),warm,settled(3),settled(4)],metric,unit);
 view.render();const hiddenTicks=view.drawings['timing-chart'].labels.slice(0,4);
 assert.equal(view.drawings['timing-chart'].strokes.length,2,'Hidden learning observation breaks the timing trace');
 const reference=historyView([settled(0),settled(1),{...warm,window_period_s:null,window_rate_s_day:null},settled(3),settled(4)],metric,unit);
 reference.render();assert.deepEqual(hiddenTicks,reference.drawings['timing-chart'].labels.slice(0,4),'Hidden outlier cannot set the vertical scale');
 const environment=view.drawings['temperature-chart'].labels.slice();
 view.elements['show-startup-estimates'].checked=true;view.render();
 assert.notDeepEqual(hiddenTicks,view.drawings['timing-chart'].labels.slice(0,4),'Opt-in restores startup scale');
 assert.deepEqual(view.drawings['timing-chart'].strokes,[[],[5,4],[5,4],[]],'Opt-in restores dashed learning transitions');
 assert.deepEqual(environment,view.drawings['temperature-chart'].labels,'Environment readings and scale stay visible');
 assert.match(view.elements['history-learning-note'].textContent,/Startup estimates also dashed/);
 view.elements['show-startup-estimates'].checked=false;view.render();
 assert.deepEqual(hiddenTicks,view.drawings['timing-chart'].labels.slice(0,4),'Turning the control off restores settled scale');
}
const filling=historyView([warm]);filling.render();
assert.ok(filling.drawings['timing-chart'].labels.includes('Startup estimates hidden'),'All-learning range explains the empty chart');
const noTarget=historyView([{...warm,window_rate_s_day:null}]);noTarget.render();
assert.ok(noTarget.drawings['timing-chart'].labels.includes('No rate values — a recorded target is required'),'Unset target keeps its own explanation');
const ppsPoint=(time,segment,timebase='PPS',boundary=[])=>({...settled(time),id:time+1,segment,
 monotonic:100+time,source:'serial',recording_session:'recording',config_revision:'config',
 continuity:{timing:segment,motion:segment,sht4x:'sht'},boundary,capture:{drop_ir:0,drop_swing:0},
 quality:{window_learning:false,motion_learning:false,timebase},tick_velocity_mm_s:162,tock_velocity_mm_s:163,
 tick_amplitude_deg:2.38,tock_amplitude_deg:2.39});
const holdoverPoints=[
 ppsPoint(0,'a'),ppsPoint(1,'a'),ppsPoint(2,'b','HOLDOVER',['timebase_changed','utc_quality_changed']),
 ppsPoint(3,'b','HOLDOVER'),ppsPoint(4,'c','PPS',['timebase_changed']),ppsPoint(5,'c'),
];
for(const [metric,unit] of [['period','day'],['rate','day'],['rate','hour']]){
 const holding=historyView(holdoverPoints,metric,unit);holding.render();
 const timing=holding.drawings['timing-chart'];
 assert.deepEqual(timing.strokes,[[],[5,4],[5,4],[5,4],[]],'Holdover is continuous and dashed through both transitions');
 assert.deepEqual(timing.colors,['#356fa0','#773da5','#773da5','#773da5','#356fa0']);
 assert.deepEqual(timing.dots.map(dot=>dot.position[0]),[0,2,4].map(holding.chart.plots[0].x),'Both transition dots remain');
 assert(timing.dashOffsets[2]<0 && timing.dashOffsets[3]<timing.dashOffsets[2],'Dash phase continues across observations');
 for(const id of ['velocity-chart','amplitude-chart']){
  const motion=holding.drawings[id];
  assert.deepEqual(motion.colors,['#497eae','#773da5','#773da5','#773da5','#497eae',
   '#bb7541','#a62c59','#a62c59','#a62c59','#bb7541'],'Both motion traces keep distinct holdover colours');
  assert.equal(motion.dots.length,6);
 }
 assert(holding.drawings['temperature-chart'].strokes.every(dash=>!dash.length),'Sensor traces remain solid');
}
const enterHoldover=holdoverPoints[2];
for(const [label,change] of [
 ['capture loss',{boundary:['timebase_changed','capture_loss']}],
 ['estimator reset',{boundary:['timebase_changed','estimator_reset']}],
 ['settings change',{config_revision:'new'}],
 ['restart',{session:'new'}],
 ['recording session change',{recording_session:'new'}],
 ['clock correction',{boundary:['timebase_changed','wall_clock_correction']}],
 ['stale readings',{gap_reason:'stale'}],
 ['missing metric',{window_period_s:null}],
 ['long observation gap',{monotonic:140}],
 ['omitted observation',{id:10}],
 ['changed drop counter',{capture:{drop_ir:1,drop_swing:0}}],
 ['missing timebase boundary',{boundary:['utc_quality_changed']}],
]){
 const view=historyView([holdoverPoints[1],{...enterHoldover,...change}],'period');view.render();
 assert.equal(view.drawings['timing-chart'].strokes.length,0,`Holdover must leave the ${label} gap visible`);
}
for(const nullable of [null,undefined]){
 const legacyHoldover=holdoverPoints.map(p=>({...p,continuity:nullable}));
 const view=historyView(legacyHoldover);view.render();
 assert.equal(view.drawings['timing-chart'].strokes.length,5,'Legacy history preserves holdover continuity');
}
const html=fs.readFileSync(path.join(staticDirectory,'index.html'),'utf8');
assert.match(html,/<label class="startup-control"><input id="show-startup-estimates" type="checkbox">Show startup estimates<\/label>/,'Startup control is labelled and unchecked by default');
// Toggling a seven-day view must not submit more history/environment jobs.
const controls=historyView([]);let historyRequests=0,environmentRequests=0;
context.document.getElementById=id=>controls.chart.el(id);
context.EnvironmentalRelationships=class{load(){environmentRequests++;}invalidate(){}};
context.ResizeObserver=class{observe(){}};context.setInterval=()=>0;
context.URLSearchParams=URLSearchParams;
const browserChart=new context.History(()=>{historyRequests++;return new Promise(()=>{});});
browserChart.points=[settled(0),warm];browserChart.loadedBounds=[0,604800];
controls.elements['show-startup-estimates'].checked=true;controls.elements['show-startup-estimates'].onchange();
controls.elements['show-startup-estimates'].checked=false;controls.elements['show-startup-estimates'].onchange();
assert.equal(historyRequests,0,'Hidden history and startup toggles do not request data');
assert.equal(environmentRequests,0,'No online environmental analysis exists');
controls.elements['chart-scale'].value='full';controls.elements['chart-scale'].onchange();
controls.elements['chart-scale'].value='central';controls.elements['chart-scale'].onchange();
assert.equal(historyRequests,0,'Scale changes redraw loaded history without another query');
assert.equal(environmentRequests,0,'Scale changes never refit environmental models');
console.log('PASS: startup visibility, axes, gaps, holdover, environment, cursor and canonical mean history.');

// Motion traces use their own learning and continuity rather than period priming.
const motionPoint={...settled(1),tick_velocity_mm_s:162,tock_velocity_mm_s:163,tick_amplitude_deg:2.38,tock_amplitude_deg:2.39,quality:{window_learning:false,motion_learning:true}};
const motionView=historyView([motionPoint]);motionView.render();
assert.equal(motionView.chart.motionValue(motionPoint,'tick_velocity_mm_s'),null);
motionView.elements['show-startup-estimates'].checked=true;motionView.render();
assert.equal(motionView.chart.motionValue(motionPoint,'tick_velocity_mm_s'),162);
motionView.chart.inspect(1);assert.match(motionView.elements['chart-cursor'].textContent,/Tick \/ tock speed 162.00 \/ 163.00 mm\/s/);
assert.equal(renderPoints([point(0,{continuity:{motion:'a'}}),point(1,{continuity:{motion:'b'}})],{continuity:'motion'}).length,0,'Invalid motion starts an independent history trace');

chart.points=[point(0)];assert.match(chart.summary({start:0,available_start:100}),/Retained history starts.*earlier part.*disk budget/);

// Two extreme observations must not flatten the seven charts. Exercise the
// renderer, its disclosures and both traces where applicable using synthetic data.
const fields={window_period_s:2,window_rate_s_day:0,tick_velocity_mm_s:160,tock_velocity_mm_s:163,
 tick_amplitude_deg:2.3,tock_amplitude_deg:2.4,temperature_C:20,pressure_hPa:1020,
 density_kg_m3:1.2,density_legacy_kg_m3:1.1995,humidity_pct:50};
const population=Array.from({length:200},(_,i)=>({...settled(i/20),
 ...Object.fromEntries(Object.entries(fields).map(([key,value])=>[key,value+(i%20)*.00001]))}));
for(const key of Object.keys(fields)){population[0][key]=-10000;population[199][key]=10000;}
const originals=JSON.stringify(population),central=historyView(population,'period');central.chart.el('chart-scale').value='central';central.render();
for(const plot of central.chart.plots){
 assert(plot.range.high-plot.range.low<4,`${plot.canvas}: ordinary variation sets the scale`);
 const id=Object.keys(central.elements).find(id=>central.elements[id]===plot.canvas);
 const double=['velocity-chart','amplitude-chart'].includes(id);
 assert.equal(plot.capped,double?4:2,`${id}: count capped values across traces`);
 assert.equal(central.drawings[id].markers.length,plot.capped,`${id}: every capped value gets a triangle`);
 assert.match(central.elements[`${id}-scale`].textContent,/values outside central range/);
 for(const triangle of central.drawings[id].markers){
  assert(triangle.flat().every(Number.isFinite),'Markers have finite coordinates');
  assert(triangle.every(([,y])=>y<14)||triangle.every(([,y])=>y>166),'Markers stay in the margins, away from ordinary readings');
 }
}
assert.equal(JSON.stringify(population),originals,'Display capping must never mutate retained observations');
central.chart.inspect(0);
assert.match(central.elements['chart-cursor'].textContent,/300-period mean -10000.000000 s/);
assert.match(central.elements['chart-cursor'].textContent,/density -10000.000000 kg\/m³/,'Density hover retains original values too');
central.elements['chart-scale'].value='full';central.render();
for(const plot of central.chart.plots){assert.equal(plot.capped,0);assert.equal(plot.range.low,-10000);assert.equal(plot.range.high,10000);}
assert(Object.values(central.drawings).every(d=>d.markers.length===0),'Full range removes every capping marker');
const sparseScale=historyView(population.slice(0,99),'period');sparseScale.chart.el('chart-scale').value='central';sparseScale.render();
assert.equal(sparseScale.chart.plots[0].capped,0,'Short selections retain their full range');
assert.match(sparseScale.elements['timing-chart-scale'].textContent,/fewer than 100/);
const paused=historyView([...population.slice(1,199),{...population[0],gap_reason:'recording_disabled'}],'period');paused.render();
assert(paused.chart.plots.every(p=>p.range.low>0),'Recording gaps never contribute to any vertical scale');
assert.match(html,/<select id="chart-scale"><option value="full">Full range<\/option><option value="central">Central 98%/,'Full range is the default vertical scale for timing, motion and environment');

// Interior outliers used to pull the line up/down to a forced limit, producing
// thin stems among ordinary observations. Neither stems nor bridges are allowed.
const interior=Array.from({length:200},(_,i)=>({...settled(i*12/199),window_rate_s_day:.4+.05*Math.sin(i/9)}));
interior[70].window_rate_s_day=100;interior[130].window_rate_s_day=-100;
const gaps=historyView(interior);gaps.chart.el('chart-scale').value='central';gaps.render();
const centralPaths=gaps.drawings['timing-chart'].paths.map(p=>p.map(pair=>[...pair]));
const blocked=gaps.chart.plots[0].x;
for(const index of [70,130]){
 const px=blocked(interior[index].time);
 assert(centralPaths.every(path=>path.every(([x])=>Math.abs(x-px)>1e-8)),'No trace endpoint may be drawn at an out-of-range observation');
 assert(centralPaths.every(path=>!(path[0][0]<px && path[1][0]>px)),'The trace must not bridge an out-of-range observation');
}
gaps.elements['chart-scale'].value='full';gaps.render();
const fullPaths=gaps.drawings['timing-chart'].paths;
assert.equal(fullPaths.length,199,'Full range still connects all eligible original observations');
// Every retained segment must differ only by one affine vertical rescaling.
const first=centralPaths[0],findFull=path=>fullPaths.find(p=>p[0][0]===path[0][0] && p[1][0]===path[1][0]);
const fullFirst=findFull(first),factor=(first[1][1]-first[0][1])/(fullFirst[1][1]-fullFirst[0][1]);
const offset=first[0][1]-factor*fullFirst[0][1];
for(const segment of centralPaths){const full=findFull(segment);assert(full,'Ordinary segments retain the same adjacent observations');
 for(let i=0;i<2;i++)assert(Math.abs(segment[i][1]-(factor*full[i][1]+offset))<1e-6,'Non-extreme values are only rescaled, never displaced');
}
console.log('PASS: central chart scale, unchanged ordinary readings, margin markers, gaps, cursor and local redraws.');

// A fake wall clock drives the shipped timer. Requests remain deferred so the
// tests can distinguish polling, user actions and obsolete in-flight responses.
function pollingView(){
 let now=1794000000000;
 const timers=[],requests=[],elements={},ranges=[900,86400,604800].map(range=>({dataset:{range:String(range)},listeners:{},addEventListener(name,fn){this.listeners[name]=fn;},setAttribute(){}}));
 const drawing=new Proxy({},{get:()=>()=>{},set:()=>true});
 const element=id=>elements[id]??=(
  {value:id==='chart-axis'?'host':id==='chart-scale'?'full':id==='chart-metric'?'period':id==='rate-unit'?'day':'',checked:false,hidden:false,textContent:'',children:[],clientWidth:600,clientHeight:190,
   setAttribute(){},getContext:()=>drawing,replaceChildren(...items){this.children=items;},append(item){this.children.push(item);},add(item){this.children.push(item);}}
 );
 const document={hidden:false,getElementById:element,querySelectorAll:()=>ranges,createElement:()=>({textContent:''})};
 class ClockDate extends Date{static now(){return now;}}
 const runtime=vm.createContext({window:{devicePixelRatio:1},document,Date:ClockDate,URLSearchParams,Option:class{constructor(text,value){this.text=text;this.value=value;}},ResizeObserver:class{observe(){}},
  setInterval(fn,interval){timers.push({fn,interval,next:now+interval});return timers.length;}});
 vm.runInContext(fs.readFileSync(path.join(staticDirectory,'charts.js'),'utf8')+'\nglobalThis.History=ObservatoryHistory;',runtime);
 const view=new runtime.History(url=>new Promise((resolve,reject)=>requests.push({url,resolve,reject})));
 const advance=milliseconds=>{const target=now+milliseconds;while(Math.min(...timers.map(timer=>timer.next))<=target){now=Math.min(...timers.map(timer=>timer.next));for(const timer of timers)if(timer.next===now){timer.next+=timer.interval;timer.fn();}}now=target;};
 const settle=async()=>{for(let i=0;i<8;i++)await Promise.resolve();};
 const reply=async(index,data={points:[],sessions:[]})=>{requests[index].resolve(data);await settle();};
 return {view,requests,element,document,advance,reply,ranges,settle};
}
module.exports=(async()=>{
 for(const [range,interval] of [[900,10000],[86399,10000],[86400,30000],[86401,60000],[604800,60000]]){
  const fixture=pollingView();fixture.view.rangeSeconds=range;fixture.view.load();await fixture.reply(0);
  fixture.advance(interval-10000);assert.equal(fixture.requests.length,1,`${range}s range waits its polling interval`);
  fixture.advance(10000);assert.equal(fixture.requests.length,2,`${range}s range refreshes after ${interval/1000}s`);
  assert.equal(new URL(fixture.requests[1].url,'http://test').searchParams.get('max_points'),'1200','Polling preserves the existing point budget');
  fixture.advance(interval*3);assert.equal(fixture.requests.length,2,'Busy polling never queues duplicate reads');
  await fixture.reply(1);assert.equal(fixture.requests.length,2,'Finishing a slow poll does not launch a queued duplicate');
 }
 for(const hidden of ['tab','document']){
  const fixture=pollingView();fixture.view.load();await fixture.reply(0);
  if(hidden==='tab')fixture.element('view-history').hidden=true;else fixture.document.hidden=true;
  fixture.advance(120000);assert.equal(fixture.requests.length,1,`Hidden ${hidden} does not poll`);
  fixture.element('view-history').hidden=false;fixture.document.hidden=false;
  fixture.advance(10000);assert.equal(fixture.requests.length,2,`Visible ${hidden} resumes overdue polling`);
 }
 const fixed=pollingView();fixed.view.live=false;fixed.view.fixed=[100,200];fixed.view.load();await fixed.reply(0);fixed.advance(120000);
 assert.equal(fixed.requests.length,1,'Fixed historical selections do not poll');

 const fixture=pollingView(),view=fixture.view;
 view.rangeSeconds=604800;view.load();await fixture.reply(0,{points:[{time:1,session:'A',segment:'a'}],sessions:[]});
 const previous=view.points,previousBounds=[...view.loadedBounds];
 fixture.ranges[0].listeners.click();assert.equal(fixture.requests.length,2,'Range selection reads immediately without waiting for the old 60s timer');
 assert.match(fixture.element('history-state').textContent,/Loading history.*previous plot/);
 assert.equal(fixture.element('history-live').textContent,'Previous plot · loading');
 assert.equal(view.points,previous,'Keep the previous observations while a range loads');
 assert.deepEqual(Array.from(view.loadedBounds),previousBounds,'Keep the previous plot axis while a range loads');
 view.render();assert.equal(fixture.element('history-live').textContent,'Previous plot · loading','A resize or local redraw retains the loading label');
 view.zoom(100,200);view.zoom(120,180);
 assert.equal(fixture.requests.length,2,'Busy guard coalesces user changes');
 assert.match(fixture.element('history-state').textContent,/Loading history/,'A busy request does not delay loading feedback');
 await fixture.reply(1,{points:[{time:999}],sessions:[]});
 assert.equal(fixture.requests.length,3,'Obsolete response starts the latest queued user selection immediately');
 assert.equal(view.points,previous,'Version guard discards obsolete response observations');
 assert.equal(new URL(fixture.requests[2].url,'http://test').searchParams.get('start'),'120');
 assert.equal(new URL(fixture.requests[2].url,'http://test').searchParams.get('end'),'180');
 assert.equal(fixture.element('history-live').textContent,'Previous plot · loading');
 await fixture.reply(2,{points:[{time:150}],sessions:[]});
 assert.equal(view.points[0].time,150);assert.equal(fixture.element('history-live').textContent,'Historical range');
 assert.doesNotMatch(fixture.element('history-state').textContent,/Loading history/);
 fixture.element('return-live').onclick();assert.equal(fixture.requests.length,4,'Return to live also loads immediately');await fixture.reply(3);
 fixture.element('history-live').textContent='sentinel';view.load();view.render();assert.equal(fixture.requests.length,5,'Explicit tab load is immediate even within a polling interval');
 assert.equal(fixture.element('history-live').textContent,'Previous plot · loading');
 fixture.requests[4].reject(new Error('synthetic failure'));await fixture.settle();
 assert.equal(view.loading,false);assert.equal(fixture.element('history-live').textContent,'History unavailable');
 assert.match(fixture.element('history-state').textContent,/Showing the last successful history response/);
 console.log('PASS: range-aware polling, visibility gates, unchanged budget, prompt loading, immediate actions, busy coalescing and version guards.');
})().catch(error=>{console.error(error);throw error;});

// chart-v2 makes absent cursor/chart fields explicitly null. Feed both shapes
// through the actual renderer, startup controls, hover text and gap decisions.
const nullableV2=p=>{
 const result=JSON.parse(JSON.stringify(p));
 for(const key of ['monotonic','elapsed_seconds','recording_session','boundary','continuity','gap_reason','config_revision',
  'window_period_s','window_rate_s_day','temperature_C','humidity_pct','pressure_hPa','tick_velocity_mm_s','tock_velocity_mm_s',
  'tick_amplitude_deg','tock_amplitude_deg','density_kg_m3','density_legacy_kg_m3']){
  if(!(key in result))result[key]=null;
 }
 for(const [parent,fields] of Object.entries({quality:['timebase','calibration_age_seconds','window_learning','motion_learning'],
  settings:['target_period_s','estimator_model'],capture:['drop_ir','drop_swing']})){
  result[parent]??={};for(const key of fields){if(!(key in result[parent]))result[parent][key]=null;}
 }
 return result;
};
const chartContractPoints=Array.from({length:8},(_,i)=>({...settled(i),id:i,elapsed_seconds:i,
 quality:{timebase:'PPS',window_learning:i===3?true:i===4?null:false,motion_learning:i===2},
 ...(i<2?{continuity:{timing:'t',motion:'m',sht4x:'s',bmp280:'b'}}:{}),
 ...(i===2?{gap_reason:'recording_disabled'}:{}),
 ...(i>=5?{config_revision:'c',recording_session:'r',source:'serial',monotonic:100+i,
  segment:`legacy-${i}`,boundary:['utc_quality_changed'],capture:{drop_ir:0,drop_swing:0}}:{}),
 ...(i===6?{settings:{target_period_s:2.0000000000000004,estimator_model:'recorded-model'}}:{})}));
for(const [metric,unit] of [['period','day'],['rate','day'],['rate','hour']]){
 const prior=historyView(chartContractPoints,metric,unit),normalized=historyView(chartContractPoints.map(nullableV2),metric,unit);
 for(const showStartup of [false,true]){
  prior.elements['show-startup-estimates']={checked:showStartup};normalized.elements['show-startup-estimates']={checked:showStartup};
  prior.render();normalized.render();
  assert.deepEqual(normalized.drawings,prior.drawings,'Nullable fields preserve all plotted paths, scales, dashes and gaps');
  for(let i=0;i<chartContractPoints.length;i++){
   prior.chart.inspect(i);normalized.chart.inspect(i);
   assert.equal(normalized.elements['chart-cursor'].textContent,prior.elements['chart-cursor'].textContent,'Nullable fields preserve recorded targets and cursor text');
  }
 }
}
console.log('PASS: chart-v2 nullable fields preserve drawing and cursor observables.');
