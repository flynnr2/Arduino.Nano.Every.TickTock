"use strict";
/* Display the existing status snapshot. No requests, estimator or background job. */
const CYCLE_METRICS = [
 {id:'cycle-half-period-chart',variationId:'cycle-half-period-variation-chart',key:'half_period_deviation_us',prefix:'half_period',suffix:'us',digits:2,unit:'µs',label:'Swing duration minus direction median',count:'half_period_count'},
 {id:'cycle-velocity-chart',variationId:'cycle-velocity-variation-chart',key:'velocity_mm_s',prefix:'velocity',suffix:'mm_s',digits:2,unit:'mm/s',label:'Velocity',count:'count'},
 {id:'cycle-amplitude-chart',variationId:'cycle-amplitude-variation-chart',key:'amplitude_deg',prefix:'amplitude',suffix:'deg',digits:3,unit:'°',label:'Semi-amplitude',count:'count'},
];
class PendulumCycle {
 constructor(){
  this.el=id=>document.getElementById(id);this.points=[];this.ready=false;this.cursor=null;this.cursorVariation=false;
  this.el('cycle-outer-range').onchange=()=>this.draw();
  for(const metric of CYCLE_METRICS)this.el(metric.variationId.replace(/-chart$/,'')).ontoggle=()=>{this.cursor=null;this.cursorVariation=false;this.draw();};
  for(const metric of CYCLE_METRICS)for(const [id,variation] of [[metric.id,false],[metric.variationId,true]]){
   const canvas=this.el(id);
   canvas.onpointermove=event=>{const rect=canvas.getBoundingClientRect(),width=canvas.clientWidth||600;this.cursor=Math.round(Math.max(0,Math.min(1,(event.clientX-rect.left-70)/(width-88)))*29);this.cursorVariation=variation;this.draw();};
   canvas.onpointerleave=()=>{this.cursor=null;this.cursorVariation=false;this.draw();};
  }
  this.resize=new ResizeObserver(()=>this.draw());this.resize.observe(this.el('pendulum-cycle'));
 }
 update(motion,stale,timebase,available){
  const invalid=Boolean(stale||motion?.stale),cycle=motion?.cycle;
  this.points=available&&motion?.available&&!invalid?(cycle?.points||[]).filter(point=>Number.isInteger(point.phase)&&point.phase>=0&&point.phase<30&&point.side===(point.phase%2?'tock':'tick')&&point.count>0):[];
  this.points.sort((a,b)=>a.phase-b.phase);
  const cycles=cycle?.complete_cycles||0,count=cycle?.sample_count??cycles*15;
  this.ready=count>=15&&cycle?.ready!==false&&this.points.some(point=>Number.isFinite(point.half_period_deviation_us)||Number.isFinite(point.velocity_mm_s)||Number.isFinite(point.amplitude_deg));
  const learning=count<300,holdover=timebase==='HOLDOVER';
  this.el('cycle-badge').textContent=invalid?'Stale':!this.ready?'Waiting':`${holdover?'PPS holdover · ':''}${learning?'Learning':'Fresh'}`;
  this.el('cycle-state').textContent=invalid?'Measurements stale. Waiting for fresh calibrated crossings.':!this.ready?`Waiting for 15 fresh calibrated periods (${count}/15).`:`${holdover?'Using the last qualified PPS calibration':'PPS-calibrated crossings'} · ${learning?'filling the 300-period window':'tracking the latest 300 periods'}.`;
  const counts=this.points.map(point=>point.count),low=Math.min(...counts),high=Math.max(...counts);
  const halfCounts=this.points.map(point=>point.half_period_count||0),halfLow=Math.min(...halfCounts),halfHigh=Math.max(...halfCounts);
  this.el('cycle-samples').textContent=this.ready?`${count}/300 fresh periods · 15 periods / 30 passages per pattern · ${low===high?low:`${low}–${high}`} motion samples per phase; ${halfLow===halfHigh?halfLow:`${halfLow}–${halfHigh}`} midpoint swing-duration samples per phase.`:'';
  const candidate=cycle?.candidate_phase;
  this.el('cycle-candidate').textContent=this.ready&&Number.isInteger(candidate)&&candidate>=0&&candidate<30?`Optical speed-rise candidate: position ${Math.floor(candidate/2)+1}, ${candidate%2?'tock':'tick'}. This compares like-direction phase medians; it is a heuristic and does not locate or measure the impulse.`:'';
  this.el('cycle-plots').hidden=!this.ready;this.el('cycle-values').hidden=!this.ready;
  const rows=this.el('cycle-rows');rows.replaceChildren();
  if(this.ready)for(const point of this.points){
   const row=document.createElement('tr');
   for(const value of [Math.floor(point.phase/2)+1,point.side,point.count,point.half_period_count||0]){const cell=document.createElement('td');cell.textContent=String(value);row.append(cell);}
   for(const metric of CYCLE_METRICS){
    const cell=document.createElement('td');cell.textContent=this.format(point[metric.key],metric.digits);
    for(const outer of [false,true]){const range=document.createElement('small');range.className='cycle-value-range';range.textContent=`${outer?'5–95%':'Middle 50%'}: ${this.rangeText(point,metric,outer)}`;cell.append(range);}
    row.append(cell);
   }
   rows.append(row);
  }
  this.draw();
 }
 format(value,digits){return Number.isFinite(value)?(Math.abs(value)<.5*10**-digits?0:value).toFixed(digits):'—';}
 precision(metric,span){return span>0?Math.max(metric.digits,Math.min(8,Math.ceil(-Math.log10(span))+1)):metric.digits;}
 bounds(point,metric,outer=false,variation=false){
  const [a,b]=outer?['05','95']:['25','75'];
  const low=point[`${metric.prefix}_p${a}_${metric.suffix}`],high=point[`${metric.prefix}_p${b}_${metric.suffix}`];
  const median=point[metric.key];
  if(!(point[metric.count]>=2&&Number.isFinite(median)&&Number.isFinite(low)&&Number.isFinite(high)&&low<=high))return null;
  return variation?[low-median,high-median]:[low,high];
 }
 rangeText(point,metric,outer,variation=false){
  const bounds=this.bounds(point,metric,outer,variation);
  if(!bounds)return 'unavailable';
  const digits=variation?this.precision(metric,bounds[1]-bounds[0]):metric.digits;
  return `${bounds.map(value=>{const text=this.format(value,digits);return variation&&Number(text)>0?'+'+text:text;}).join(' to ')} ${metric.unit}`;
 }
 summary(metric){
  const typical=outer=>{
   const widths=this.points.map(point=>this.bounds(point,metric,outer)).filter(Boolean).map(([low,high])=>high-low).sort((a,b)=>a-b);
   if(!widths.length)return 'unavailable';
   const middle=(widths.length-1)/2,width=(widths[Math.floor(middle)]+widths[Math.ceil(middle)])/2;
   return `${this.format(width,this.precision(metric,width))} ${metric.unit}`;
  };
  this.el(metric.variationId.replace(/-chart$/,'-summary')).textContent=`Typical middle 50% width: ${typical(false)} · middle 90% width: ${typical(true)}.`;
 }
 describe(point,variation=false){
  const ranges=CYCLE_METRICS.map(metric=>{
   const count=point[metric.count]||0;
   return `${metric.label}: median ${this.format(point[metric.key],metric.digits)} ${metric.unit}; middle 50% ${variation?'offset ':''}${this.rangeText(point,metric,false,variation)}; 5–95% ${variation?'offset ':''}${this.rangeText(point,metric,true,variation)}; ${count} ${count===1?'sample':'samples'}`;
  });
  return `Position ${Math.floor(point.phase/2)+1} · ${point.side} · ${variation?'Variation relative to each metric’s own phase median · ':''}${ranges.join(' · ')}`;
 }
 draw(){
  if(!this.ready){this.cursor=null;this.el('cycle-cursor').textContent='Waiting for fresh calibrated passages.';return;}
  const outer=this.el('cycle-outer-range').checked;
  this.el('cycle-spread-note').textContent=`Pattern dots: phase medians. Variation panels: thick bars show the middle 50% (25–75%)${outer?'; faint whiskers show the middle 90% (5–95%)':''}. Spread is shown with at least two samples per phase.`;
  for(const metric of CYCLE_METRICS){this.plot(metric,outer);this.plot(metric,outer,true);this.summary(metric);}
  const point=Number.isInteger(this.cursor)?this.points.find(point=>point.phase===this.cursor):null;
  this.el('cycle-cursor').textContent=point?this.describe(point,this.cursorVariation):'Move across a pattern or variation chart to inspect a passage, its ranges and sample counts.';
 }
 plot(metric,outer,variation=false){
  const {key}=metric,id=variation?metric.variationId:metric.id;
  const canvas=this.el(id),width=canvas.clientWidth||600,height=190,dpr=window.devicePixelRatio||1;
  canvas.width=width*dpr;canvas.height=height*dpr;
  const c=canvas.getContext('2d');c.scale(dpr,dpr);c.font='11px system-ui';
  const left=70,right=18,top=15,bottom=36,w=width-left-right,h=height-top-bottom;
  const timing=key==='half_period_deviation_us';
  const values=this.points.flatMap(point=>{
   if(!Number.isFinite(point[key]))return [];
   if(!variation)return [point[key]];
   const inner=this.bounds(point,metric,false,true),tail=outer?this.bounds(point,metric,true,true):null;
   return inner||tail?[0,...(inner||[]),...(tail||[])]:[];
  });
  let low=values.length?Math.min(...values):0,high=values.length?Math.max(...values):1;
  if(variation){const extent=(values.length?Math.max(Math.abs(low),Math.abs(high)):0)||10**-metric.digits;low=-extent;high=extent;}
  else if(timing){low=Math.min(0,low);high=Math.max(0,high);}
  const pad=variation?(high-low)*.12:Math.max((high-low)*.12,timing?.01:key==='velocity_mm_s'?.01:.001);low-=pad;high+=pad;
  const digits=variation?this.precision(metric,(high-low)/4):metric.digits;
  const x=phase=>left+phase/29*w,y=value=>top+(high-value)/(high-low)*h;
  for(let i=0;i<5;i++){
   const value=low+(high-low)*i/4,text=this.format(value,digits);c.strokeStyle='#e1e7e2';c.beginPath();c.moveTo(left,y(value));c.lineTo(width-right,y(value));c.stroke();c.fillStyle='#52645e';c.textAlign='right';c.fillText(variation&&Number(text)>0?'+'+text:text,left-8,y(value)+4);
  }
  if(timing||variation){c.strokeStyle='#8a9991';c.setLineDash([3,3]);c.beginPath();c.moveTo(left,y(0));c.lineTo(width-right,y(0));c.stroke();c.setLineDash([]);}
  c.fillStyle='#52645e';c.textAlign='center';
  for(let i=0;i<15;i++)if(w/15>=14||i%2===0)c.fillText(String(i+1),x(i*2+.5),height-20);
  c.fillText('Sequence position in 15-period cycle',left+w/2,height-3);
  if(Number.isInteger(this.cursor)){c.strokeStyle='#c6cfcb';c.lineWidth=1;c.setLineDash([]);c.beginPath();c.moveTo(x(this.cursor),top);c.lineTo(x(this.cursor),height-bottom);c.stroke();}
  if(!values.length){c.fillText(variation?'Variation not yet available':'No values for this metric',left+w/2,top+h/2);return;}
  // Pattern panels retain the shape; variation panels show only centred ranges.
  if(!variation)for(const side of ['tick','tock']){
   c.strokeStyle=side==='tick'?'#497eae':'#bb7541';c.lineWidth=1.8;c.setLineDash(side==='tick'?[]:[5,3]);let previous=null;
   for(const point of this.points.filter(point=>point.side===side)){
    if(!Number.isFinite(point[key])){previous=null;continue;}
    if(previous&&point.phase===previous.phase+2){c.beginPath();c.moveTo(x(previous.phase),y(previous[key]));c.lineTo(x(point.phase),y(point[key]));c.stroke();}
    c.fillStyle=c.strokeStyle;c.beginPath();c.arc(x(point.phase),y(point[key]),2.5,0,Math.PI*2);c.fill();
    previous=point;
   }
  }
  // Caps widen the glyph, never its measured height. Limit them to the phase spacing.
  const outerCap=Math.min(6,w/29*.42),innerCap=Math.min(4,w/29*.30);
  const medianRadius=Math.min(1.75,innerCap*.7);
  if(variation)for(const point of this.points){
   const inner=this.bounds(point,metric,false,true),tail=outer?this.bounds(point,metric,true,true):null;
   if(!inner&&!tail)continue;
   c.strokeStyle=c.fillStyle=point.side==='tick'?'#497eae':'#bb7541';c.setLineDash([]);
   const whisker=(bounds,lineWidth,alpha,cap)=>{
    if(!bounds)return;
    c.lineWidth=lineWidth;c.globalAlpha=alpha;c.beginPath();c.moveTo(x(point.phase),y(bounds[0]));c.lineTo(x(point.phase),y(bounds[1]));c.stroke();
    c.lineWidth=1.5;c.beginPath();
    for(const value of bounds){c.moveTo(x(point.phase)-cap,y(value));c.lineTo(x(point.phase)+cap,y(value));}c.stroke();
   };
   whisker(tail,1.5,.85,outerCap);
   whisker(inner,4,1,innerCap);
   c.globalAlpha=1;c.beginPath();c.arc(x(point.phase),y(0),medianRadius,0,Math.PI*2);c.fill();
  }
  c.globalAlpha=1;
  c.setLineDash([]);
 }
}
