'use strict';
/* Local, bounded canvas plots. Central scaling never changes retained values. */
const ppsHoldoverColor = '#773da5';

class ObservatoryHistory {
 constructor(request) {
  this.request=request; this.points=[]; this.sessions=[]; this.rangeSeconds=900;
  this.live=true; this.daysSelected=false; this.fixed=null; this.resetRange=null; this.cursor=null; this.busy=false;
  this.version=0; this.data=null; this.plots=[];this.loading=false;this.nextPollAt=0;
  this.el=id=>document.getElementById(id);
  document.querySelectorAll('[data-range]').forEach(button=>button.addEventListener('click',()=>{
   this.showRangeForm();
   this.selectLiveRange(Number(button.dataset.range));
  }));
  this.el('days-toggle').onclick=()=>{
   const opening=this.el('history-days').hidden;
   this.showRangeForm(opening?'history-days':null);
   if(opening)this.el('history-day-count').focus();
  };
  this.el('history-days').onsubmit=event=>{
   event.preventDefault();
   const days=this.el('history-day-count').valueAsNumber;
   if(!Number.isInteger(days)||days<1||days>366)return;
   this.showRangeForm();
   this.el('days-toggle').focus();
   this.selectLiveRange(days*86400,true);
  };
  this.el('custom-toggle').onclick=()=>this.showRangeForm(this.el('history-custom').hidden?'history-custom':null);
  this.el('history-custom').onsubmit=event=>{event.preventDefault();const start=new Date(this.el('history-start').value).getTime()/1000,end=new Date(this.el('history-end').value).getTime()/1000;if(!(end>start)){this.el('history-state').textContent='Choose an end after the start.';return;}this.live=false;this.fixed=[start,end];this.resetRange=[start,end];this.changed();};
  this.el('chart-metric').onchange=()=>this.render();
  this.el('chart-scale').onchange=()=>this.render();
  this.el('show-startup-estimates').onchange=()=>{this.el('chart-cursor').textContent='Move across a chart to inspect aligned readings. Drag across a chart to zoom.';this.inspect(this.cursor);this.render();};
  this.el('chart-axis').onchange=()=>{if(this.el('chart-axis').value==='elapsed' && !this.el('history-session').value){const session=this.sessions[this.sessions.length-1];if(session)this.el('history-session').value=session.session;}this.changed();};
  this.el('history-session').onchange=()=>{if(!this.el('history-session').value)this.el('chart-axis').value='host';this.changed();};
  this.el('return-live').onclick=()=>this.selectLiveRange(this.rangeSeconds,this.daysSelected);
  this.el('reset-zoom').onclick=()=>{if(this.resetRange){this.live=false;this.fixed=[...this.resetRange];}else{this.live=true;this.fixed=null;}this.changed();};
  this.el('zoom-in').onclick=()=>{const [start,end]=this.bounds();this.zoom(start+(end-start)*.25,end-(end-start)*.25);};
  for(const id of ['timing-chart','velocity-chart','amplitude-chart','temperature-chart','pressure-chart','density-chart','humidity-chart'])this.bindPointer(this.el(id));
  this.resizeObserver=new ResizeObserver(()=>this.render());
  for(const id of ['history-charts','velocity-chart','amplitude-chart'])this.resizeObserver.observe(this.el(id));
  this.timer=setInterval(()=>{if(this.live&&!document.hidden&&!this.el('view-history').hidden&&!this.busy&&Date.now()>=this.nextPollAt)this.load();},10000);
 }
 showRangeForm(activeForm){
  for(const [button,form] of [['days-toggle','history-days'],['custom-toggle','history-custom']]){
   const open=form===activeForm;
   this.el(form).hidden=!open;
   this.el(button).setAttribute('aria-expanded',String(open));
  }
 }
 selectLiveRange(seconds,daysSelected=false){
  this.rangeSeconds=seconds;
  this.daysSelected=daysSelected;
  this.live=true;
  this.fixed=null;
  this.resetRange=null;
  this.changed();
 }
 summary(data){
  const sources=[...new Set(this.points.map(point=>point.source).filter(Boolean))];
  const coverage=Number.isFinite(data.available_start) && Number.isFinite(data.start) && data.available_start>data.start+30 ? ` Retained history starts ${new Date(data.available_start*1000).toLocaleString()}; the earlier part of this selection is unavailable. Check the display-history disk budget and retention in configuration.` : '';
  const reduction=data.budget_limited ? ' · point budget reached; some extrema may be omitted. Choose a narrower range to inspect more detail' : data.reduced ? ' · reduced with extrema retained' : '';
  return this.points.length ? `${this.points.length.toLocaleString()} retained display observations${reduction} · source: ${sources.join(', ') || 'unknown'}.${coverage}` : `No retained observations in this range. Recording may be paused, history may be new, or older points may have expired.${data.budget_limited ? ' Point budget reached. Choose a narrower range.' : ''}`;
 }
 pollInterval(){return this.rangeSeconds<86400?10000:this.rangeSeconds===86400?30000:60000;}
 showLoading(){this.loading=true;this.el('history-state').textContent=`Loading history…${this.data?' Showing the previous plot until the requested range is ready.':''}`;this.el('history-live').textContent=this.data?'Previous plot · loading':'Loading history';}
 changed(){
  this.version++;this.cursor=null;
  document.querySelectorAll('[data-range]').forEach(button=>button.setAttribute('aria-pressed',String(this.live&&!this.daysSelected&&Number(button.dataset.range)===this.rangeSeconds)));
  this.el('days-toggle').setAttribute('data-selected',String(this.live&&this.daysSelected));
  this.showLoading();this.load();
 }
 bounds(){const end=Date.now()/1000;return this.fixed || [end-this.rangeSeconds,end];}
 async load(){
  if(this.busy){this.reloadPending=true;return;}this.busy=true;this.showLoading();this.nextPollAt=Date.now()+this.pollInterval();const version=this.version;
  const [start,end]=this.bounds(),session=this.el('history-session').value;
  const query=new URLSearchParams({start:String(start),end:String(end),max_points:'1200',series:'window_period_s,window_rate_s_day,temperature_C,humidity_pct,pressure_hPa,tick_velocity_mm_s,tock_velocity_mm_s,tick_amplitude_deg,tock_amplitude_deg'});if(session)query.set('session',session);
  try{
   const data=await this.request(`/api/history?${query}`);if(version!==this.version)return;
   this.data=data;this.points=Array.isArray(data.points)?data.points:[];this.loadedBounds=[start,end];this.loading=false;
   if(window.dispatchEvent&&typeof CustomEvent!=='undefined')window.dispatchEvent(new CustomEvent('observatory:history-range',{detail:[start,end]}));
   if(Array.isArray(data.sessions)){
    // Session choices are metadata, never inferred from or merged into traces.
    this.sessions=[...new Map([...this.sessions,...data.sessions].map(item=>[item.session,item])).values()].sort((a,b)=>a.start-b.start).slice(-200);
    const select=this.el('history-session');select.replaceChildren(new Option('All retained sessions',''));
    for(const item of this.sessions){const startLabel=Number.isFinite(item.start)?new Date(item.start*1000).toLocaleString():item.session;select.add(new Option(`${item.source || 'Unknown source'} · ${startLabel}`,item.session));}
    select.value=session;
    if(this.el('chart-axis').value==='elapsed' && !session && this.sessions.length){select.value=this.sessions[this.sessions.length-1].session;this.changed();return;}
   }
   this.el('history-state').textContent=this.summary(data);
   this.el('history-clean-boundary').textContent=data.reference_boundary_error || this.referenceSummary(data.reference_boundary,start,end);
   const events=data.operator_context?.events||[];
   this.el('history-adjustments').replaceChildren();
   for(const event of events){const item=document.createElement('li');item.textContent=`${new Date(event.receipt_utc).toLocaleString()}${event.approximate?' (approximate)':''}: ${event.event}`;this.el('history-adjustments').append(item);}
   this.el('history-adjustment-note').textContent=data.operator_context_error?data.operator_context_error:events.length?'Operator-reported adjustments are annotations. They do not split valid recordings, calibration or rolling windows. Changed operating settings can confound environmental associations.':'No operator adjustment annotations supplied for this period.';
   const boundaries=[...new Set(this.points.flatMap(point=>[...(point.boundary || []),point.gap_reason].filter(Boolean)))];
   this.el('history-boundaries').textContent=boundaries.length ? `Visible boundaries / gaps: ${boundaries.map(item=>item.replaceAll('_',' ')).join('; ')}.` : 'No boundary reported in this selection. Separate sessions, invalid readings and continuity segments are never joined.';
   this.render();
  }catch(error){if(version===this.version){this.loading=false;this.el('history-state').textContent=`History unavailable: ${error.message}. ${this.data ? 'Showing the last successful history response.' : 'Live measurements remain independent.'}`;this.el('history-live').textContent='History unavailable';}}
  finally{this.busy=false;if(this.reloadPending){this.reloadPending=false;this.load();}}
 }
 referenceSummary(reference,start,end){
  const clean=Date.parse(reference?.occurred_at)/1000;
  if(!Number.isFinite(clean))return '';
  const timestamp=reference.occurred_at.replace('T',' ').replace(/(?:\.0+)?Z$/,' UTC');
  const selection=end<=clean?'This selection precedes the operator-declared clean period':
   start<clean?'This selection spans the operator-declared clean boundary':'Operator-declared clean period starts';
  const note=reference.notes? ` ${reference.notes}` : '';
  const warning=start<clean && clean<end?' Interpret earlier measurements separately.':'';
  return `${selection} (${timestamp}).${note}${warning} Capture validity and continuity still apply.`;
 }
 zoom(start,end){if(!(end>start))return;if(!this.resetRange&&!this.live)this.resetRange=[...this.bounds()];this.fixed=[start,end];this.live=false;this.changed();}
 axisValue(point){return this.el('chart-axis').value==='elapsed' ? point.elapsed_seconds : point.time;}
 formatTime(value){if(this.el('chart-axis').value==='elapsed'){const sign=value<0?'-':'';const seconds=Math.abs(value);return `${sign}${Math.floor(seconds/3600)}h ${Math.floor(seconds%3600/60)}m ${Math.floor(seconds%60)}s`;}return new Date(value*1000).toLocaleString(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:this.domain&&this.domain[1]-this.domain[0]<3600?'2-digit':undefined});}
 timingValue(point,name,rate,hourly){
  if(this.learning(point,name) && !this.el('show-startup-estimates').checked)return null;
  const value=point[`${name}_${rate?'rate_s_day':'period_s'}`];
  return Number.isFinite(value)?value/(rate&&hourly?24:1):null;
 }
 joinable(previous,point,spec){
  const group=spec.continuity;
  const continuity=p=>group && p.continuity ? p.continuity[group] : p.segment;
  if(point.session!==previous.session || continuity(point)==null)return false;
  if(continuity(point)===continuity(previous))return true;
  if(!point.config_revision ||
    point.config_revision!==previous.config_revision || !point.recording_session ||
    point.recording_session!==previous.recording_session || point.source!==previous.source)return false;
  const before=previous.quality?.timebase,after=point.quality?.timebase;
  const reasons=point.boundary || [];
  const delay=point.monotonic-previous.monotonic;
  if(!Number.isFinite(delay) || delay<=0 || delay>30 ||
   !['drop_ir','drop_swing'].every(key=>Number.isFinite(point.capture?.[key]) && point.capture[key]===previous.capture?.[key]))return false;
  // Join a quality-only switch between PPS and its retained calibration.
  // If the history query skipped an observation here, it may have skipped a gap.
  if((group==='timing' || group==='motion') && before!==after &&
   [before,after].every(state=>state==='PPS' || state==='HOLDOVER')){
   return (continuity(previous)!=null &&
    (!Number.isInteger(point.id) || !Number.isInteger(previous.id) || point.id===previous.id+1) &&
    reasons.includes('timebase_changed') &&
    reasons.every(r=>['timebase_changed','utc_quality_changed','observation_delay','environment_quality_changed'].includes(r) ||
     (group==='timing' && r==='motion_changed')));
  }
  // Older persisted observations have only a shared segment. Permit narrowly
  // identified diagnostic boundaries with matching measurement provenance.
  return !point.continuity && !previous.continuity && before===after && reasons.length>0 &&
   reasons.every(r=>['utc_quality_changed','observation_gap'].includes(r));
 }
 motionValue(point,key){return this.learning(point,'motion') && !this.el('show-startup-estimates').checked ? null : point[key];}
 learning(point,name){return Boolean(point.quality?.[`${name}_learning`]);}
 displayRange(seriesValues){
  const central=this.el('chart-scale').value!=='full';
  const ranges=seriesValues.filter(values=>values.length).map(values=>{
   const sorted=[...values].sort((a,b)=>a-b),trim=central?Math.floor(sorted.length*.01):0;
   return {low:sorted[trim],high:sorted[sorted.length-1-trim],trim};
  });
  // Bound each trace separately before combining, preserving tick/tock and
  // density-formula offsets even when their populations differ in size.
  return {low:ranges.length?Math.min(...ranges.map(r=>r.low)):0,
   high:ranges.length?Math.max(...ranges.map(r=>r.high)):1,
   central,trimmed:ranges.some(r=>r.trim>0)};
 }
 render(){
  const elapsed=this.el('chart-axis').value==='elapsed',rate=this.el('chart-metric').value==='rate',hourly=this.el('rate-unit').value==='hour';
  const liveLabel=this.daysSelected?`Live range · last ${this.rangeSeconds/86400} ${this.rangeSeconds===86400?'day':'days'}`:'Live range';
  this.el('history-live').textContent=this.loading?(this.data?'Previous plot · loading':'Loading history'):this.live?liveLabel:'Historical range';
  this.el('timing-chart-title').textContent=rate?'300-period mean · Gain / loss':'300-period mean · Full period';this.el('timing-chart-unit').textContent=rate?(hourly?'seconds/hour':'seconds/day'):'seconds';
  this.el('history-learning-note').textContent=this.el('show-startup-estimates').checked?'Startup estimates also dashed':'Startup estimates hidden';
  this.el('history-scale-note').textContent=this.el('chart-scale').value==='full'?'Full range: all visible readings set the vertical scale.':'Central 98%: readings outside the central range appear as triangles in the top/bottom margins, with gaps in the line. Hover for original readings or choose Full range. Traces with fewer than 100 readings use their full range.';
  this.el('history-provenance').textContent=`${elapsed?'Axis: elapsed monotonic observation time within the selected session.':'Axis: Pi observation time; cross-session ordering is uncertain when host UTC is unverified. Wall-clock corrections create boundaries.'} These are sampled display estimates, not exact Nano event UTC. Historical rates retain each point’s recorded target and estimator identity. History uses the recorded 300-period means. Calibration method changes create segment boundaries. Environmental association does not establish causation.`;
  const coordinates=this.points.map(point=>this.axisValue(point)).filter(Number.isFinite);
  this.domain=elapsed?(coordinates.length?[Math.min(...coordinates),Math.max(...coordinates)]:[0,this.rangeSeconds]):(this.loadedBounds || this.bounds());
  if(this.domain[0]===this.domain[1])this.domain=[this.domain[0]-.5,this.domain[1]+.5];
  const timingValue=(point,horizon)=>this.timingValue(point,horizon,rate,hourly);
  const hiddenStartup=this.points.some(p=>this.learning(p,'window') && !p.gap_reason && Number.isFinite(p[rate?'window_rate_s_day':'window_period_s'])) && !this.el('show-startup-estimates').checked;
  const specs=[
   {id:'timing-chart',continuity:'timing',zero:rate,flatPad:rate?(hourly?.1/24:.1):.000001,emptyMessage:hiddenStartup?'Startup estimates hidden':null,series:[{color:'#356fa0',holdoverColor:ppsHoldoverColor,name:'Period mean',value:p=>timingValue(p,'window'),learning:p=>this.learning(p,'window')}]},
   ...['velocity','amplitude'].map(metric=>({id:`${metric}-chart`,continuity:'motion',minPad:metric==='velocity'?.01:.0001,decimals:metric==='velocity'?2:4,emptyMessage:'No settled motion estimates; enable startup estimates while the window fills',series:['tick','tock'].map((side,i)=>({color:i?'#bb7541':'#497eae',holdoverColor:i?'#a62c59':ppsHoldoverColor,value:p=>this.motionValue(p,`${side}_${metric}_${metric==='velocity'?'mm_s':'deg'}`),learning:p=>this.learning(p,'motion')}))})),
   {id:'density-chart',environment:true,minPad:.0001,decimals:6,series:[{color:'#217c65',value:p=>p.density_kg_m3}]},
   {id:'temperature-chart',continuity:'sht4x',environment:true,minPad:.05,decimals:2,series:[{color:'#b86d3e',value:p=>p.temperature_C}]},
   {id:'pressure-chart',continuity:'bmp280',environment:true,minPad:.1,decimals:2,series:[{color:'#547e99',value:p=>p.pressure_hPa}]},
   {id:'humidity-chart',continuity:'sht4x',environment:true,minPad:.1,decimals:1,series:[{color:'#6a8462',value:p=>p.humidity_pct}]}
  ];
  this.plots=specs.filter(spec=>this.el(spec.id).clientWidth>0).map(spec=>this.draw(spec));
 }
 draw(spec){
  const canvas=this.el(spec.id),width=canvas.clientWidth||600,height=canvas.clientHeight||150,dpr=window.devicePixelRatio||1;
  canvas.width=Math.round(width*dpr);canvas.height=Math.round(height*dpr);
  const ctx=canvas.getContext('2d');ctx.scale(dpr,dpr);ctx.font='11px system-ui';
  const left=70,right=18,top=14,bottom=34,w=Math.max(1,width-left-right),h=height-top-bottom;
  const invalid=point=>spec.environment ? ['recording_disabled','storage_unavailable'].includes(point.gap_reason) : Boolean(point.gap_reason);
  const visible=point=>!invalid(point) && Number.isFinite(this.axisValue(point));
  const seriesValues=spec.series.map(series=>this.points.filter(visible).map(point=>series.value(point)).filter(Number.isFinite));
  const values=seriesValues.flat(),range=this.displayRange(seriesValues);
  let {low,high}=range;
  const cap=value=>Math.max(range.low,Math.min(range.high,value));
  const capped=values.filter(value=>value<range.low || value>range.high).length;
  this.el(`${spec.id}-scale`).textContent=!values.length?'':!range.central?'Full range':!range.trimmed?'Full range · fewer than 100 readings per trace':`${capped} value${capped===1?'':'s'} outside central range · triangles in chart margins; gaps in the line`;
  if(spec.zero){low=Math.min(0,low);high=Math.max(0,high);}const pad=Math.max((high-low)*.12,spec.minPad || (high===low?spec.flatPad || .000001:.000001));low-=pad;high+=pad;
  const x=value=>left+(value-this.domain[0])/(this.domain[1]-this.domain[0])*w,y=value=>top+(high-value)/(high-low)*h;
  const decimals=spec.decimals ?? (high-low<.01?6:high-low<1?3:high-low<10?2:1);
  ctx.fillStyle='#708179';ctx.strokeStyle='#e4eae5';ctx.textAlign='right';
  for(let i=0;i<4;i++){const v=low+(high-low)*i/3,py=y(v);ctx.beginPath();ctx.moveTo(left,py);ctx.lineTo(width-right,py);ctx.stroke();ctx.fillText(v.toFixed(decimals),left-8,py+4);}
  if(spec.zero){ctx.strokeStyle='#a5b6ad';ctx.setLineDash([3,3]);ctx.beginPath();ctx.moveTo(left,y(0));ctx.lineTo(width-right,y(0));ctx.stroke();ctx.setLineDash([]);}
  ctx.textAlign='center';const ticks=width<500?2:4;
  for(let i=0;i<=ticks;i++){const value=this.domain[0]+(this.domain[1]-this.domain[0])*i/ticks;ctx.textAlign=i===0?'left':i===ticks?'right':'center';ctx.fillText(this.formatTime(value),x(value),height-10);}
  ctx.save();ctx.beginPath();ctx.rect(left,top,w,h);ctx.clip();
  for(const series of spec.series){
   let previous=null,holdoverDistance=0;ctx.lineWidth=1.8;
   for(const point of this.points){const value=invalid(point)?null:series.value(point),time=this.axisValue(point);
    // Keep off-range indicators separate from the trace so their markers cannot
    // add stems or overlap ordinary neighbours.
    if(!Number.isFinite(value)||!Number.isFinite(time)||value!==cap(value)){previous=null;holdoverDistance=0;continue;}
    const px=x(time),py=y(value),learning=Boolean(series.learning?.(point));
    const holdover=Boolean(series.holdoverColor && point.quality?.timebase==='HOLDOVER');
    const joined=previous && time>previous.time && this.joinable(previous.point,point,spec);
    const holdoverLine=joined && (holdover || previous.holdover);
    if(!holdoverLine)holdoverDistance=0;
    if(joined){
     ctx.strokeStyle=holdoverLine?series.holdoverColor:series.color;
     ctx.setLineDash(holdoverLine || learning || previous.learning?[5,4]:(series.dash||[]));
     ctx.lineDashOffset=-holdoverDistance;
     ctx.beginPath();ctx.moveTo(previous.x,previous.y);ctx.lineTo(px,py);ctx.stroke();
     if(holdoverLine)holdoverDistance+=Math.hypot(px-previous.x,py-previous.y);
    }
    if(!joined || holdover!==previous.holdover){
     ctx.fillStyle=holdover?series.holdoverColor:series.color;
     ctx.beginPath();ctx.arc(px,py,2,0,Math.PI*2);ctx.fill();
    }
    previous={x:px,y:py,time,point,learning,holdover};
   }
  }
  ctx.setLineDash([]);ctx.lineDashOffset=0;
  if(this.el('chart-axis').value!=='elapsed')for(const event of this.data?.operator_context?.events||[]){
   const stamp=Date.parse(event.receipt_utc)/1000;if(stamp<this.domain[0]||stamp>this.domain[1])continue;
   ctx.save();ctx.strokeStyle='#a78b52';ctx.setLineDash(event.approximate?[2,5]:[4,3]);ctx.beginPath();ctx.moveTo(x(stamp),top);ctx.lineTo(x(stamp),height-bottom);ctx.stroke();ctx.restore();
  }
  window.observatoryLogbook?.draw(ctx,{x,top,height,bottom,domain:this.domain,elapsed:this.el('chart-axis').value==='elapsed'});
  if(Number.isFinite(this.cursor)){ctx.strokeStyle='#344f45';ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(x(this.cursor),top);ctx.lineTo(x(this.cursor),height-bottom);ctx.stroke();}
  if(this.drag){ctx.fillStyle='rgba(35,118,99,.12)';const x1=x(this.drag.start),x2=x(this.drag.end);ctx.fillRect(Math.min(x1,x2),top,Math.abs(x2-x1),h);}
  ctx.restore();
  // Markers sit outside the clipped plot, away from unmodified trace values.
  // Keep their actual time; cursor inspection still reads the original value.
  for(const series of spec.series){
   ctx.fillStyle=series.color;
   for(const point of this.points){const value=series.value(point),time=this.axisValue(point);
    if(!visible(point)||!Number.isFinite(value)||value===cap(value))continue;
    const px=x(time),direction=value>range.high?-1:1,py=direction<0?top-7:top+h+7;
    if(px<left||px>left+w)continue;
    ctx.beginPath();ctx.moveTo(px,py+direction*5);ctx.lineTo(px-4,py-direction*3);ctx.lineTo(px+4,py-direction*3);ctx.closePath();ctx.fill();
   }
  }
  if(!values.length){ctx.fillStyle='#708179';ctx.textAlign='center';ctx.fillText(spec.emptyMessage || (spec.zero?'No rate values — a recorded target is required':'No available readings in this range'),left+w/2,top+h/2);}
  return {canvas,left,w,x,range,capped};
 }
 position(canvas,event){const rect=canvas.getBoundingClientRect(),plot=this.plots.find(item=>item.canvas===canvas);if(!plot)return null;const fraction=Math.max(0,Math.min(1,(event.clientX-rect.left-plot.left)/plot.w));return this.domain[0]+fraction*(this.domain[1]-this.domain[0]);}
 bindPointer(canvas){
  canvas.onpointerdown=event=>{if(event.button!==0)return;const value=this.position(canvas,event);if(value===null)return;this.drag={start:value,end:value};canvas.setPointerCapture(event.pointerId);};
  canvas.onpointermove=event=>{const value=this.position(canvas,event);if(value===null)return;this.cursor=value;if(this.drag)this.drag.end=value;this.inspect(value);this.render();};
  canvas.onpointerleave=()=>{if(!this.drag){this.cursor=null;this.render();}};
  canvas.onpointercancel=()=>{this.drag=null;this.render();};
  canvas.onpointerup=event=>{
   if(!this.drag)return;let start=Math.min(this.drag.start,this.drag.end),end=Math.max(this.drag.start,this.drag.end);this.drag=null;
   if(canvas.hasPointerCapture(event.pointerId))canvas.releasePointerCapture(event.pointerId);
   if(end-start<(this.domain[1]-this.domain[0])*.01){if(this.el('chart-axis').value!=='elapsed')window.observatoryLogbook?.pick((start+end)/2,(this.domain[1]-this.domain[0])*.015);this.render();return;}
   if(this.el('chart-axis').value==='elapsed'){const points=this.points.filter(point=>Number.isFinite(point.elapsed_seconds));if(!points.length)return;const nearest=value=>points.reduce((a,b)=>Math.abs(a.elapsed_seconds-value)<Math.abs(b.elapsed_seconds-value)?a:b);start=nearest(start).time;end=nearest(end).time;}
   if(!(end>start)){this.el('history-state').textContent='This selection crosses a host clock correction. Choose a range on one side of the boundary.';this.render();return;}this.zoom(start,end);
  };
 }
 inspect(value){
  if(!Number.isFinite(value))return;
  const points=this.points.filter(point=>Number.isFinite(this.axisValue(point)));if(!points.length){this.el('chart-cursor').textContent='No observations in this selection.';return;}
  const point=points.reduce((a,b)=>Math.abs(this.axisValue(a)-value)<Math.abs(this.axisValue(b)-value)?a:b);
  const nearest=this.axisValue(point),rate=this.el('chart-metric').value==='rate',hourly=this.el('rate-unit').value==='hour';
  const fmt=(v,digits=3)=>Number.isFinite(v)?v.toFixed(digits):'—';
  const timing=name=>this.learning(point,name) && !this.el('show-startup-estimates').checked?'startup estimate hidden':`${fmt(this.timingValue(point,name,rate,hourly),rate?3:6)} ${rate?(hourly?'s/hour':'s/day'):'s'}${this.learning(point,name)?' (learning)':''}`;
  this.el('chart-cursor').textContent=`Nearest observation: ${this.formatTime(nearest)} · ${point.source || 'unknown source'} · ${point.gap_reason?`Gap: ${point.gap_reason.replaceAll('_',' ')}`:`300-period mean ${timing('window')}`} · ${fmt(point.temperature_C,2)} °C · ${fmt(point.pressure_hPa,2)} hPa · ${fmt(point.humidity_pct,1)} % RH · density ${fmt(point.density_kg_m3,6)} kg/m³ · Tick / tock speed ${fmt(this.motionValue(point,'tick_velocity_mm_s'),2)} / ${fmt(this.motionValue(point,'tock_velocity_mm_s'),2)} mm/s · amplitude ${fmt(this.motionValue(point,'tick_amplitude_deg'),3)} / ${fmt(this.motionValue(point,'tock_amplitude_deg'),3)}° · estimator ${point.settings?.estimator_model || 'legacy mean / unspecified'} · target ${fmt(point.settings?.target_period_s,6)} s · ${point.quality?.timebase || 'unknown timebase'}${Number.isFinite(point.quality?.calibration_age_seconds)?` · calibration ${fmt(point.quality.calibration_age_seconds,1)} s old`:''}`;
 }
}
