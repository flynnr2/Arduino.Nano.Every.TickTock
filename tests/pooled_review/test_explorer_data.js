/* Node-only schema and DOM-logic checks, without launching a browser. */
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert');
if (!process.argv[2]) {
  console.error('Usage: node test_explorer_data.js /path/to/generated/report-directory');
  process.exit(2);
}
const root=path.resolve(process.argv[2]);
const elements=new Map();
class Element {
  constructor(id=''){this.id=id;this.value='';this.dataset={};this._html='';this.disabled=false;this.hidden=false;}
  set innerHTML(v){this._html=v;for(const m of v.matchAll(/<[^<>]+\bid="([^"]+)"[^<>]*>/g)){const e=new Element(m[1]);e.hidden=/\s+hidden(?:\s|>)/.test(m[0]);elements.set(m[1],e);}}
  get innerHTML(){return this._html;}
  get textContent(){return this._text??this._html.replace(/<[^>]*>/g,' ');}
  set textContent(v){this._text=v;}
  querySelectorAll(s){if(s==='[data-event]')return [...this._html.matchAll(/data-event="(\d+)"/g)].map(m=>{const e=new Element();e.dataset.event=m[1];return e;});return [];}
  getBoundingClientRect(){return {width:1100,left:0,top:0};}
  getContext(){this.commands=[];return new Proxy({}, {get:(_,name)=>(...args)=>this.commands.push([name,...args]),set:()=>true});}
  insertAdjacentHTML(_,v){this._html+=v;}
  add(option){(this.options??=[]).push(option);}
  replaceChildren(){this.options=[];this._html='';}
  addEventListener(name,cb){this['on'+name]=cb;}
  querySelector(s){this.children??=new Map();if(!this.children.has(s))this.children.set(s,new Element());return this.children.get(s);}
}
for(const match of fs.readFileSync(path.join(root,'report.html'),'utf8').matchAll(/id="([^"]+)"/g))elements.set(match[1],new Element(match[1]));
const context=vm.createContext({console,setTimeout,clearTimeout,URL,location:{href:'file:///report.html?range=all'},history:{replaceState(){}},Option:class {constructor(text,value){this.text=text;this.value=value;}}});
context.window={addEventListener(){},devicePixelRatio:1};
const exclusionLink=new Element();exclusionLink.hash='#exclusion-reasons';
context.document={getElementById:id=>elements.get(id),querySelector:s=>elements.get(s.slice(1)),querySelectorAll:selector=>selector==='nav a, #exceptions a'?[exclusionLink]:[],createElement:()=>new Element(),
 head:{appendChild(s){try{vm.runInContext(fs.readFileSync(path.join(root,s.src),'utf8'),context);s.onload();}catch(e){s.onerror(e);}}}};
for(const name of ['scopes.js','observations.js',...(fs.existsSync(path.join(root,'assets','phase_history.js'))?['phase_history.js']:[]),'explorer.js','report.js'])vm.runInContext(fs.readFileSync(path.join(root,'assets',name),'utf8'),context);
const R=context.window.REVIEW,D=R.observations;
const flush=()=>new Promise(r=>setTimeout(r,0));
(async()=>{
 const reasons=elements.get('exclusion-reasons'),quality=elements.get('quality');
 if(reasons){quality.tagName='DETAILS';reasons.tagName='DETAILS';reasons.parentElement=quality;quality.open=false;reasons.open=false;exclusionLink.onclick();assert(quality.open&&reasons.open,'Top exclusion link expands both bottom sections');quality.open=false;reasons.open=false;}
 const laterHalves=D.events.filter(e=>e.type==='half_excursion'&&e.after_reference);
 const cancelledSwings=new Set(laterHalves.filter(e=>e.cancellation_fraction>=.8).map(e=>e.record_id)).size;
 if(D.reference?.enabled!==false){
   assert(elements.get('assessment-content').textContent.includes('In '+cancelledSwings.toLocaleString('en-GB')+' of those periods'),'Cancellation counts individual periods');
   assert(elements.get('assessment-content').textContent.includes('averages the next three periods'),'Follow-up describes the actual averaged calculation');
 }else assert(elements.get('assessment-content').textContent.includes('Rate and stability'),'Default assessment does not require historical comparison');
 const originalPhaseHistory=D.phase_history;
 if(originalPhaseHistory){
   assert.strictEqual(elements.get('ob-mode').value,'phase','Full-data phase history opens by default');
   assert(elements.get('ob-metric-control').hidden&&elements.get('ob-side-control').hidden,'Raw measurement and direction controls are hidden in phase history');
   const decode=p=>p.points.map(r=>Object.fromEntries(originalPhaseHistory.columns.map((key,i)=>[key,r[i]])));
   const usable=originalPhaseHistory.parts.find(p=>p.points.length),counts=originalPhaseHistory.parts.reduce((n,p)=>n+decode(p).reduce((a,q)=>a+q.count,0),0);
   assert(elements.get('ob-plot-status').textContent.includes(counts.toLocaleString('en-GB')+' eligible full periods'),'Full-data denominator independent of sampled overview');
   context.window.showObservations(usable.id,{phase:''});
   const fullScale=elements.get('ob-plot').commands.filter(c=>c[0]==='fillText').slice(0,5).map(c=>c[1]);
   context.window.showObservations(usable.id,{phase:'1'});
   assert.strictEqual(elements.get('ob-phase').value,'1','Direct phase parameter isolates phase');
   assert(elements.get('ob-phase-layout-control').hidden,'A single phase has no layout choice');
   assert.strictEqual(elements.get('ob-clear-phase').hidden,false,'An active phase filter can be reset');
   assert.notDeepStrictEqual(elements.get('ob-plot').commands.filter(c=>c[0]==='fillText').slice(0,5).map(c=>c[1]),fullScale,'Selected phase gets its own vertical scale');
   const values=()=>{const canvas=elements.get('ob-plot');return canvas.commands.filter(c=>c[0]==='arc').map(c=>{canvas.onmousemove({currentTarget:canvas,clientX:c[1],clientY:c[2]});return elements.get('ob-tooltip').textContent;});};
   assert(values().length>0&&values().every(v=>v.includes('phase 1 ·')),'Only selected phase is drawn');
   const selectedCount=values().length;
   elements.get('ob-clear-phase').onclick();
   assert.strictEqual(elements.get('ob-phase').value,'','Clear filter restores all phases');
   assert(elements.get('ob-clear-phase').hidden,'An inactive phase filter needs no reset button');
   assert(elements.get('ob-plot').commands.filter(c=>c[0]==='arc').length>selectedCount,'Restoring all phases restores other traces');
   assert(elements.get('ob-plot-status').textContent.includes('all 15 phases'),'Clear phase feedback');
   context.window.showObservations('all',{phase:'1'});
   if(elements.get('ob-inspect-representative')){
     elements.get('ob-phase').onchange({target:{value:'1'}});
     elements.get('ob-inspect-representative').onclick();await flush();await flush();
     assert.strictEqual(elements.get('ob-phase').value,'','Event drilldown clears phase so neighbours remain visible');
     assert.strictEqual(elements.get('ob-mode').value,'individual','Event opens original individual-row mode');
   }
   const noPhase=originalPhaseHistory.parts.find(p=>!p.points.length);
   if(noPhase){context.window.showObservations(noPhase.id,{phase:'1',mode:'phase'});assert.strictEqual(elements.get('ob-phase').value,'','Unanchored scope clears an inherited phase');assert(elements.get('ob-phase-control').hidden,'Unavailable mechanical phase control hidden');assert.strictEqual(elements.get('ob-mode').value,'overview','Unavailable phase history falls back to the raw default');assert(elements.get('ob-phase-context').textContent.includes('No eligible'),'Unaligned coverage explanation');}
   const savedParts=D.parts, start=1927843200, week=604800;
   const makeBin=(bin_utc,phase)=>({bin_utc,phase,count:1,min_us:phase,median_us:phase,max_us:phase,min_utc:bin_utc,median_utc:bin_utc,max_utc:bin_utc});
   const bins=[makeBin(start,0),makeBin(start,1),makeBin(start+week,0)];
   D.parts=[{...savedParts.find(p=>p.id===usable.id),start_utc:start,end_utc:start+week+200,overview:[],chunks:[]}];
   D.phase_history={bin_seconds:300,weekly:{bin_seconds:week,origin:start},parts:[{id:usable.id,points:bins,weekly_points:bins}]};
   context.window.showObservations(usable.id);
   assert.strictEqual(elements.get('ob-phase-layout-control').hidden,false,'Populated phases offer overlay and facets');
   assert.strictEqual(elements.get('ob-phase-resolution-control').hidden,false,'Two populated weeks offer both resolutions');
   assert(elements.get('ob-phase-scale-control').hidden,'Too few periods to estimate the central scale');
   elements.get('ob-phase-resolution').onchange({target:{value:'weekly'}});
   assert(elements.get('ob-plot-status').textContent.includes('weekly bins'),'Weekly choice redraws with weekly bins');
   elements.get('ob-phase-layout').onchange({target:{value:'facets'}});
   assert(!elements.get('ob-phase-facets').hidden,'Facets choice draws the side-by-side view');
   elements.get('ob-phase').onchange({target:{value:'1'}});
   assert(elements.get('ob-phase-layout-control').hidden&&elements.get('ob-phase-facets').hidden,'One measured phase uses the single plot');
   assert(elements.get('ob-phase-resolution-control').hidden,'A phase measured in one week has one supported resolution');
   assert(elements.get('ob-plot-status').textContent.includes('five-minute bins'),'Selecting an isolated phase falls back to five-minute bins');
   D.parts=savedParts;
 }
 // Keep the original raw-mode regression checks independent of phase summaries.
 delete D.phase_history;context.window.showObservations('all');
 assert(D.parts.length>0,'No swing datasets');assert(D.events.length>0,'No event register');
 assert.strictEqual(elements.get('scope').value,'all','Pooled opening view');
 assert.strictEqual(elements.get('scope').options.length,Object.keys(R.labels).length);
 assert(elements.get('ob-plot-status').textContent.includes(D.parts.reduce((n,p)=>n+p.overview.length,0).toLocaleString('en-GB')+' rows in window'),'Overview decoder');
 assert(elements.get('ob-event-count').textContent.includes(D.events.length.toLocaleString('en-GB')),'Full audit register count');
 const visibleEvents=D.events.filter(e=>e.type!=='excluded').length;
 assert(elements.get('ob-event-count').textContent.includes(visibleEvents.toLocaleString('en-GB')+' match'),'Default browsing hides excluded rows');
 elements.get('ob-event-audit').checked=true;elements.get('ob-event-audit').onchange();
 assert(elements.get('ob-event-count').textContent.includes(D.events.length.toLocaleString('en-GB')+' match'),'Audit browsing retains exclusions');
 elements.get('ob-event-type').value='excluded';
 elements.get('ob-event-audit').checked=false;elements.get('ob-event-audit').onchange();
 assert.strictEqual(elements.get('ob-event-type').value,'','Leaving audit clears excluded-only filter');
 assert(!elements.get('ob-event-type').innerHTML.includes('value="excluded"'),'Excluded filter is only available in audit');
 if(elements.get('ob-opposing')){
   elements.get('ob-opposing').onclick();await flush();await flush();
   assert.strictEqual(elements.get('ob-metric').value,'residual_overlay','Opposing halves overlay');
   assert(elements.get('ob-record').textContent.includes('Chronological source swings'),'Real event opens its evidence');
   assert(elements.get('ob-selection-status').textContent.includes('Focused period:'),'Selected period feedback');
   elements.get('ob-reset').onclick();
   assert.strictEqual(elements.get('ob-mode').value,'overview','Full span restores overview');
   assert(elements.get('ob-selection-status').textContent.includes('No focused'),'Full span clears selected period');
   assert(elements.get('ob-plot-status').textContent.includes(D.parts.reduce((n,p)=>n+(p.overview||p.overviewRows).length,0).toLocaleString('en-GB')+' rows in window'),'Full span restores complete overview');
 }
 let checkedRows=0,halfAssociations=0;const anchoredSamples=new Map();
 for(const part of D.parts){
   assert(R.labels[part.id],'Missing scope label');
   const selector=elements.get('scope');selector.value=part.id;selector.onchange();
   assert.strictEqual(elements.get('pps').open,false);assert.strictEqual(elements.get('quality').open,false);
   assert(!elements.get('assessment-content').textContent.includes('0/0'),'Invalid assessment denominator');
   assert(elements.get('ob-part').value===part.id,'Scoped selector');
   assert(elements.get('ob-part-control').hidden,'A single recording needs no source recording selector');
   assert(elements.get('general-content').innerHTML.includes('Full span · '+R.labels[part.id]),'Full span label follows scope');
   const originalChunks=part.chunks;
   part.chunks=Array.from({length:25},(_,i)=>({...originalChunks[0],id:'wide-'+i,start_utc:part.start_utc,end_utc:part.end_utc}));
   elements.get('ob-mode').value='individual';elements.get('ob-mode').onchange({target:elements.get('ob-mode')});await flush();
   assert(elements.get('ob-plot-status').textContent.includes('Overview shown'),'Wide detail window keeps useful overview');
   elements.get('ob-metric').onchange({target:{value:'half_overlay'}});
   assert(elements.get('ob-plot-status').textContent.includes('Evenly sampled'),'Fallback redraw stays sampled');
   part.chunks=originalChunks;elements.get('ob-reset').onclick();
   const chunk=part.chunks[0];
   vm.runInContext(fs.readFileSync(path.join(root,chunk.url),'utf8'),context);
   const payload=context.window.POOLED_CHUNKS[chunk.id];
   const rows=payload.rows.map(r=>Object.fromEntries(payload.columns.map((k,i)=>[k,r[i]])));
   const sourceTimes=new Map(rows.map(r=>[r.source_row,r.utc]));
   for(const row of rows){checkedRows++;if(row.impulse_aligned===true&&row.valid===true&&Number.isInteger(row.tick_phase30)&&Number.isInteger(row.tock_phase30))anchoredSamples.set(row.tick_phase30%2,row);for(const side of ['tick','tock'])if(sourceTimes.has(row[side+'_source_row'])){assert.strictEqual(row[side+'_utc'],sourceTimes.get(row[side+'_source_row']),'Wrong half source time');halfAssociations++;}}
   elements.get('ob-row').value=rows.at(-1).source_row;
   elements.get('ob-go').onclick();await flush();await flush();
   assert(elements.get('ob-record').textContent.includes('source row '+rows.at(-1).source_row),'Arbitrary source row drilldown');
   if(part.chunks.length>1){elements.get('ob-next').onclick();await flush();await flush();assert.strictEqual(Number(elements.get('ob-row').value),Number(part.chunks[1].first_source_row),'Cross-chunk adjacency');}
 }
 // Initial decoding and UTC units must not depend on report.js running first.
 const first=D.parts[0], originalOverview=first.overview;
 const toMs=v=>typeof v==='number'?(Math.abs(v)<1e11?v*1000:v):Date.parse(v);
 for(const format of [v=>toMs(v)/1000,v=>toMs(v),v=>new Date(toMs(v)).toISOString()]){
   first.overview=originalOverview.map(r=>({...r,utc:format(r.utc)}));
   context.window.showObservations(first.id);
   assert(elements.get('ob-plot-status').textContent.includes(originalOverview.length.toLocaleString('en-GB')+' rows in window'),'UTC representation retains full overview');
 }
 first.overview=originalOverview;
 const originalFields=first.overviewFields, originalPacked=first.overviewRows;
 first.overviewFields=Object.keys(originalOverview[0]);
 first.overviewRows=originalOverview.map(r=>first.overviewFields.map(k=>r[k]));delete first.overview;
 context.window.showObservations(first.id);
 assert(elements.get('ob-plot-status').textContent.includes(originalOverview.length.toLocaleString('en-GB')+' rows in window'),'Packed first-load overview decoded by explorer');
 first.overview=originalOverview;first.overviewFields=originalFields;first.overviewRows=originalPacked;
 // Every-row lines stop at epoch, time-gap, regime, boundary and invalid-row breaks.
 const savedParts=D.parts,base=1927886400;
 const fixtureRows=Array.from({length:9},(_,i)=>({utc:base+[0,2,4,16,18,20,22,24,26][i],source_row:i+1,seq:i+1,valid:i!==6,epoch:i<2?1:2,regime:i<4?'a':'b',continuity_boundary:i===5,period_error_us:i}));
 D.parts=[{...first,rows:9,valid_rows:8,start_utc:base,end_utc:base+26,overview:fixtureRows,chunks:[{id:'synthetic-continuity',start_utc:base,end_utc:base+26,data:{rows:fixtureRows}}]}];
 context.window.showObservations(first.id);
 elements.get('ob-mode').onchange({target:{value:'individual'}});await flush();await flush();
 assert.strictEqual(elements.get('ob-plot').commands.filter(c=>c[0]==='lineTo').length,7,'Only two consecutive valid segments plus five grid lines');
 const navRows=fixtureRows.slice(0,4).map((r,i)=>({...r,valid:i===0||i===3}));
 D.parts[0].chunks=[0,2].map((start,i)=>({id:'synthetic-navigation-'+i,start_utc:base,end_utc:base+26,first_source_row:start+1,last_source_row:start+2,data:{rows:navRows.slice(start,start+2)}}));
 context.window.showObservations(first.id);
 const go=async row=>{elements.get('ob-row').value=row;elements.get('ob-go').onclick();await flush();await flush();};
 const step=async direction=>{elements.get(direction==='next'?'ob-next':'ob-prev').onclick();await flush();await flush();await flush();};
 await go(1);await step('next');assert.strictEqual(Number(elements.get('ob-row').value),4,'Next skips invalid rows across chunks');
 await step('prev');assert.strictEqual(Number(elements.get('ob-row').value),1,'Previous skips invalid rows across chunks');
 await go(2);assert.strictEqual(Number(elements.get('ob-row').value),2,'Direct typed excluded source row remains reachable');
 elements.get('ob-event-audit').checked=true;elements.get('ob-event-audit').onchange();
 await step('next');assert.strictEqual(Number(elements.get('ob-row').value),3,'Audit navigation includes invalid rows across chunks');
 await step('prev');assert.strictEqual(Number(elements.get('ob-row').value),2,'Audit previous includes invalid rows');
 // Aligned labels follow saved mechanical-phase parity, never acquisition ownership.
 const sideSuffixes=['half_error_us','residual_us','blocked_ms','open_ms','speed_mm_s','amplitude_deg'];
 const alignmentRows=[0,1,2].map((i)=>({...fixtureRows[i],utc:base+2*i,valid:true,impulse_aligned:i<2,tick_phase30:i,tock_phase30:i+1,period_error_us:100+i,...Object.fromEntries(sideSuffixes.flatMap(suffix=>[['tick_'+suffix,11+i],['tock_'+suffix,21+i]]))}));
 const pointValues=()=>{
   const canvas=elements.get('ob-plot');return canvas.commands.filter(c=>c[0]==='arc').map(c=>{canvas.onmousemove({currentTarget:canvas,clientX:c[1],clientY:c[2]});return elements.get('ob-tooltip').textContent;});
 };
 const checkAlignment=async (sample,ident)=>{
   const fixture={...first,rows:sample.length,valid_rows:sample.length,start_utc:base,end_utc:base+2*(sample.length-1),overview:sample,chunks:[{id:ident,start_utc:base,end_utc:base+2*(sample.length-1),first_source_row:1,last_source_row:sample.length,data:{rows:sample}}]};
   D.parts=[fixture];context.window.showObservations(first.id);
   assert(elements.get('ob-side-control').hidden,'Direction labels have no effect on a whole period');
   for(const suffix of sideSuffixes)for(const side of ['tick','tock']){
     elements.get('ob-metric').onchange({target:{value:side+'_'+suffix}});
     const available=[0,1].filter(i=>{const recorded=sample[i].tick_phase30%2===(side==='tick'?0:1)?'tick':'tock';return sample[i][recorded+'_'+suffix]!==null&&Number.isFinite(Number(sample[i][recorded+'_'+suffix]));});
     if(!available.length){assert(elements.get('ob-side-control').hidden,'A metric without aligned values has no direction choice');continue;}
     assert.strictEqual(elements.get('ob-side-control').hidden,false,'Aligned swing values enable the direction selector');
     assert.strictEqual(elements.get('ob-side-mode').value,'aligned','Accepted mechanical anchor defaults aligned');
     const values=pointValues();assert.strictEqual(values.length,available.length,'Only anchored available halves appear in aligned plot');
     for(const [pointIndex,i] of available.entries()){
       const recorded=sample[i].tick_phase30%2===(side==='tick'?0:1)?'tick':'tock';
       const expected=Number(sample[i][recorded+'_'+suffix]).toLocaleString('en-GB',{maximumFractionDigits:3});
       assert(values[pointIndex].includes('Aligned '+side)&&values[pointIndex].includes(expected),'Aligned value follows '+recorded+' source side for '+ident+' '+suffix);
     }
   }
   elements.get('ob-metric').onchange({target:{value:'half_overlay'}});
   assert.strictEqual(pointValues().length,7,'Unanchored full period remains while its halves are omitted');
   elements.get('ob-side-mode').onchange({target:{value:'recorded'}});
   assert.strictEqual(pointValues().length,9,'Recorded overlay retains all acquisition halves');
   elements.get('ob-metric').onchange({target:{value:'tick_half_error_us'}});
   assert(pointValues()[1].includes(Number(sample[1].tick_half_error_us).toLocaleString('en-GB',{maximumFractionDigits:3})),'Recorded tick retains original acquisition side');
   await go(2);assert(elements.get('ob-record').textContent.includes('Recorded tick · aligned tock'),'Focused half table shows recorded and aligned side');
   D.parts=[{...fixture,overview:[sample[2]],rows:1,valid_rows:1}];context.window.showObservations(first.id);
   elements.get('ob-metric').onchange({target:{value:'tick_half_error_us'}});
   assert(elements.get('ob-side-control').hidden,'An unanchored scope only has recorded direction labels');
   assert.strictEqual(elements.get('ob-side-mode').value,'recorded','Short unanchored scope defaults recorded');
   assert(elements.get('ob-side-context').textContent.includes('No aligned swing values'),'Unanchored labels are explicit');
 };
 await checkAlignment(alignmentRows,'synthetic-alignment');
 assert.strictEqual(anchoredSamples.size,2,'Real captured rows cover even and odd anchors');
 const actualAlignmentRows=[anchoredSamples.get(0),anchoredSamples.get(1),alignmentRows[2]].map((row,i)=>({...row,utc:base+2*i,source_row:i+1,seq:i+1}));
 await checkAlignment(actualAlignmentRows,'actual-alignment');
 const originalEvents=D.events, originalAssessments=D.assessments;
 const originalReference=D.reference;
 D.reference={...D.reference,enabled:true};
 D.assessments=[{scope:'session',id:first.session,full_held_out_rows:1,held_out_rows:1}];
 D.events=[{id:'post',part_id:first.id,utc:base,seq:1,type:'full_excursion',after_reference:true,in_reference:false},{id:'boundary',part_id:first.id,utc:base,seq:2,type:'full_excursion',after_reference:false,in_reference:false},{id:'reference',part_id:first.id,utc:base,seq:3,type:'full_excursion',after_reference:false,in_reference:true}];
 context.window.showObservations(first.id);
 assert(elements.get('ob-event-type-control').hidden,'A single event type needs no filter');
 assert(elements.get('assessment-content').innerHTML.includes('<strong>1 of '),'After-reference metadata governs held-out flags');
 assert(elements.get('assessment-content').textContent.includes('1 additional full/half flags lie inside'),'Only actual in-reference flags counted as reference');
 D.events=originalEvents;
 D.assessments=originalAssessments;
 D.reference=originalReference;
 D.parts=savedParts;D.phase_history=originalPhaseHistory;
 const noSwing=Object.keys(R.labels).find(id=>id!=='all'&&!D.parts.some(p=>p.id===id));
 if(noSwing){context.window.showObservations(noSwing);assert(elements.get('general-content').textContent.includes('PPS-only'),'PPS-only scope');}
 if(R.timeRanges){
   assert.strictEqual(R.initial_range,'7d','Report defaults to a seven-day population');
   assert.strictEqual(elements.get('latest-day').hidden,false,'Latest 24-hour summary is visible');
   const picker=elements.get('report-range');
   picker.value='7d';picker.onchange();await flush();await flush();
   assert.strictEqual(elements.get('range-status').textContent,'','Saved range loads successfully');
   const recent=context.window.REVIEW.observations.parts;
   const week=R.timeRanges['7d'];
   assert(recent.every(part=>part.start_utc>=week.start && part.end_utc<week.end),'The recent view uses only in-range periods');
   await context.window.selectReviewScope(first.id);
   assert.strictEqual(context.window.REVIEW,R,'Recording diagnostics return to the full dataset');
   assert.strictEqual(elements.get('scope').value,first.id,'The chosen recording scope remains selected');
 }
 console.log(JSON.stringify({status:'PASS',parts:D.parts.length,events:D.events.length,checkedRows,halfAssociations,noSwingScope:noSwing||null}));
})().catch(e=>{console.error(e);process.exitCode=1;});
