'use strict';
// Exercise the shipped script entrypoint and tab/administrative flows without a browser.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const directory=path.resolve(__dirname,'../../Raspberry.Pi/pendulum_pi/static'),html=fs.readFileSync(path.join(directory,'index.html'),'utf8');
class Element{
 constructor(id=''){this.id=id;this.value='';this.textContent='';this.hidden=false;this.children=[];this.dataset={};this.attributes={};this.listeners={};this.clientWidth=900;this.clientHeight=190;}
 append(...items){this.children.push(...items);}replaceChildren(...items){this.children=items;}add(item){this.children.push(item);}
 setAttribute(name,value){this.attributes[name]=value;}addEventListener(name,fn){this.listeners[name]=fn;}focus(){this.focused=true;}
 querySelectorAll(selector){return this.children.flatMap(item=>item.tagName===selector ? [item] : item.querySelectorAll?.(selector)||[]);}
 getContext(){return new Proxy({},{get:()=>()=>{},set:()=>true});}
}
const nodes=Object.fromEntries([...html.matchAll(/id="([^"]+)"/g)].map(m=>[m[1],new Element(m[1])]));
for(const m of html.matchAll(/<(?:section|form|input|select|div|p|span|button|a|nav|table)[^>]*id="([^"]+)"[^>]*>/g)){
 nodes[m[1]].hidden=/\bhidden\b/.test(m[0]);
}
const tabs=['overview','history','cycle','configuration','data','health'].map(name=>{const node=nodes[`tab-${name}`];node.dataset.view=name;return node;});
const ranges=[...html.matchAll(/data-range="(\d+)"/g)].map(([,range])=>{const e=new Element();e.dataset.range=range;return e;});
for(const [id,value] of Object.entries({'rate-unit':'day','chart-axis':'host','chart-metric':'rate','chart-scale':'full','action':'get','parameter':'ppsFastShift'}))nodes[id].value=value;
const requests=[],intervals=[];let statusFailure=false,inventoryFailure=false;
const revision='0123456789abcdef0123456789abcdef01234567';
const inventory={sampled_utc:'2026-11-10T12:00:00Z',deployments:[
 {utc:'2026-11-10T11:55:00Z',revision,targets:['thingspeak'],result:'rolled_back',full:false},
 {utc:'2026-11-10T10:55:00Z',revision,targets:[],result:'activated',full:true},
],services:[
 {unit:'pendulum-raw.service',label:'Raw Nano capture',active_state:'active',sub_state:'running',
  revision,uptime_seconds:3725,restart_count:0,last_success_utc:'2026-11-10T11:59:59Z',
  last_success_label:'Nano data committed',backlog:{count:0,unit:'events'}},
 {unit:'pendulum-thingspeak.service',label:'ThingSpeak upload',active_state:'inactive',sub_state:'dead',
  revision,next_run_utc:'2026-11-10T12:30:00Z'},
 {unit:'pendulum-analyze.service',label:'Analysis',active_state:'active',sub_state:'running',
  backlog:{count:1.4,unit:'seconds'}},
 {unit:'pendulum-sensors.service',label:'Environmental readings',active_state:'failed',sub_state:'failed',
  restart_count:2},
 {unit:'pendulum-i2c-recovery.service',label:'I²C recovery',active_state:'active',sub_state:'running',
  recovery:{state:'restore_failed',attempts:2,blocked:true,pending_restore:true},
  last_success_utc:'2026-11-10T11:59:59Z',last_success_label:'Last watchdog heartbeat'},
 {unit:'pendulum-clock-save.service',label:'Boot clock save',active_state:'inactive',
  revision,revision_scope:'next_run'},
 {unit:'pendulum-health.service',label:'Host diagnostics',active_state:'active',
  revision,revision_scope:'running'},
]};
const state={source:'serial',healthy:true,connected:true,ready:true,capture_stale:false,last_capture_age_seconds:.2,logging:{enabled:true,active:true},display:{available:true,timebase:'PPS',target_period_s:2,window:{period_us:2000000,beats_per_minute:60,gain_seconds_per_day:.2,count:300,learning:false}},environment:{}};
const document={getElementById(id){assert(nodes[id],`Missing shipped DOM element: ${id}`);return nodes[id];},createElement(tag){const e=new Element();e.tagName=tag;return e;},querySelectorAll(selector){if(selector==='[data-view]')return tabs;if(selector==='[data-range]')return ranges;if(selector==='[data-go]')return [];throw Error(selector);}};
const context=vm.createContext({document,window:{devicePixelRatio:1},location:{hash:''},history:{replaceState(){}},ResizeObserver:class{observe(){}},Option:class{constructor(text,value){this.text=text;this.value=value;}},URLSearchParams,Date,AbortSignal:{timeout:()=>undefined},setInterval(fn){intervals.push(fn);return intervals.length;},setTimeout(fn){Promise.resolve().then(fn);},fetch:async(url,options)=>{
 requests.push({url,options});let data;
 if(url==='/api/status'){if(statusFailure)throw Error('Synthetic disconnected dashboard');data=state;}
 else if(url==='/api/health/services'){if(inventoryFailure)throw Error('Synthetic service inventory unavailable');data=requests.filter(r=>r.url===url).length===1 ? {...inventory,refreshing:true,sampled_utc:null} : inventory;}
 else if(url==='/api/config')data=options.method==='POST'?{saved:true}:{
  settings:{target_period_s:2,logging_enabled:true,optical_path_mm:null,pivot_to_beam_mm:null,
   replay_retention_days:7,replay_expiry_enabled:false,sensors_enabled:false,sensor_bus:1,baudrate:115200},
  editable:['target_period_s','logging_enabled','optical_path_mm','pivot_to_beam_mm','replay_retention_days'],
  nano_parameters:{ppsFastShift:{min:1,max:15,label:'Fast PPS shift',description:'Synthetic tunable description.'},
   ppsMetrologyGraceMs:{mutable:false,min:1,max:86400000}},
  administration_enabled:true,
 };
 else if(url.startsWith('/api/history?'))data={points:[],sessions:[]};
 else if(url.startsWith('/api/files?'))data={entries:[{name:'PCSW.CSV',path:'synthetic/segment-000001/PCSW.CSV',directory:false,bytes:1234,modified:1,label:'Pendulum periods',description:'Individual period records for analysis.',recording_start_utc:'2026-11-10T12:00:00Z',recording_end_utc:'2026-11-10T13:00:00Z',coverage_scope:'segment',recording_state:'closed'}],next_cursor:null};
 else if(url.startsWith('/api/catalogue?'))data={segments:[],total:0,next_cursor:null};
 else if(url==='/api/commands')data={id:'a'.repeat(32),state:'queued'};
 else if(url.startsWith('/api/commands/'))data={state:'ok',command:'get ppsFastShift',response:'STS,OK,get,ppsFastShift,3'};
 else throw Error(`Unexpected endpoint: ${url}`);
 return {ok:true,json:async()=>data};
}});
for(const name of ['charts.js','cycle.js','motion.js','app.js'])vm.runInContext(fs.readFileSync(path.join(directory,name),'utf8'),context,{filename:name});
const settle=async()=>{for(let i=0;i<15;i++)await Promise.resolve();};
module.exports=(async()=>{
 await settle();
 assert.equal(nodes['window-period'].textContent,'2.000000 s');
 state.display.motion={available:true,count:300,learning:false,cycle:{complete_cycles:20,points:Array.from({length:30},(_,phase)=>({phase,side:phase%2?'tock':'tick',count:20,velocity_mm_s:200+phase,amplitude_deg:3+phase/100}))}};
 await context.refreshStatus();assert.equal(nodes['cycle-badge'].textContent,'Fresh');assert.equal(nodes['cycle-plots'].hidden,false);
 state.display.stale=true;
 state.analysis={service_stale:true,data_through_utc:'2026-11-08T12:00:00Z',processing_lag_seconds:90};
 await context.refreshStatus();
 assert.equal(nodes['health'].textContent,'Acquisition healthy');
 assert.equal(nodes['freshness'].textContent,'Recent captures','Saved-analysis staleness must not mark fresh acquisition stale');
 assert.match(nodes['capture-age'].textContent,/Last capture: 0.2 s ago.*Saved results through.*Analysis 90.0 s behind/);
 assert.equal(nodes['window-period'].textContent,'Stale');assert.equal(nodes['window-rate'].textContent,'Unavailable');
 assert.equal(nodes['cycle-badge'].textContent,'Stale');assert.equal(nodes['cycle-plots'].hidden,true);
 assert.equal(nodes['motion-state'].textContent,'Stale');assert.equal(nodes['timebase'].textContent,'Unavailable');
 assert.equal(nodes['overview-freshness'].textContent,'Readings stale · check Health');
 delete state.display.stale;state.analysis={};
 const freshCapture={service_stale:false,stopped:false,capture_stale:false,connected:true,ready:true,healthy:true};
 for(const [flag,value] of [['service_stale',true],['stopped',true],['capture_stale',true],['connected',false],['ready',false]]){
  Object.assign(state,freshCapture,{[flag]:value,healthy:false});await context.refreshStatus();
  assert.equal(nodes['cycle-badge'].textContent,'Stale');assert.equal(nodes['cycle-plots'].hidden,true);
  assert.equal(nodes['freshness'].textContent,'Stale / unavailable',`${flag} must affect capture freshness`);
  assert.equal(nodes['window-period'].textContent,'Stale',`${flag} must mask displayed measurements`);
 }
 Object.assign(state,freshCapture);await context.refreshStatus();
 assert.equal(nodes['freshness'].textContent,'Recent captures');assert.equal(nodes['window-period'].textContent,'2.000000 s');
 Object.assign(state,{capture_stale:true,capture_state:'processing_backlog',healthy:false,
  capture_processing_lag_seconds:13,last_enqueued_capture_age_seconds:.4});
 await context.refreshStatus();
 assert.equal(nodes['health'].textContent,'Acquisition processing delayed');
 assert.match(nodes['notice'].textContent,/Recent capture candidates are queued.*13.0 seconds behind/);
 assert.match(nodes['capture-age'].textContent,/Latest queued capture candidate: 0.4 s ago/);
 assert.equal(nodes['window-period'].textContent,'Stale');
 state.service_stale=true;
 await context.refreshStatus();
 assert.match(nodes['notice'].textContent,/reader is receiving recent capture candidates.*status is stale/);
 Object.assign(state,freshCapture);
 delete state.capture_state;
 delete state.capture_processing_lag_seconds;
 delete state.last_enqueued_capture_age_seconds;
 await context.refreshStatus();


 assert.equal(nodes['backup-notice'].textContent,'No verified backup status available.');
 assert.equal(nodes['backup-status'].children.length,0);
 const boundary=new Date(Date.now()-3*3600000).toISOString();
 state.backup={state:'verified',verified_utc:'2026-11-08T12:00:00Z',snapshot_boundary_utc:boundary,physical_restore:'deferred',verified_files:1234,verified_bytes:2*1024**3,recovery_check:'hashes+sqlite+enriched-records+analysis-offsets',original_evidence_modified:false,manifest_sha256:'private-digest-sentinel',snapshot_id:'private-snapshot-sentinel',repository:'/synthetic/private/repository',enriched_samples:[{path:'/synthetic/private/sample',rows_decoded:99}],databases:['/synthetic/private/database']};
 await context.refreshStatus();
 assert.match(nodes['backup-notice'].textContent,/Backup verification recorded.*protected through.*Later recordings are not covered/);
 const backupFields=()=>Object.fromEntries(nodes['backup-status'].children.reduce((pairs,node,index,list)=>index%2 ? pairs : [...pairs,[node.textContent,list[index+1].textContent]],[]));
 let backup=backupFields();
 assert.equal(backup['Age of protected boundary'],'3 hours old');
 assert.equal(backup['Verified files'],(1234).toLocaleString());
 assert.equal(backup['Verified data'],'2 GiB');
 assert.equal(backup['Physical recovery test'],'Deferred; no physical recovery test recorded');
 assert.equal(backup['Source recordings'],'Unchanged by backup');
 assert.match(backup['Recovery checks'],/Restored files, databases, enriched recordings and replay positions checked/);
 assert(!/private|sha256|snapshot.id|enriched.samples|rows.decoded|repository/.test(nodes['backup-status'].children.map(node=>node.textContent).join(' ')),'Normal backup summary must not expose implementation details');
 state.backup={state:'verified',snapshot_boundary_utc:new Date(Date.now()-2*86400000).toISOString()};
 await context.refreshStatus();backup=backupFields();
 assert.equal(backup['Age of protected boundary'],'2 days old');
 assert.equal(backup['Recovery checks'],'Not recorded');assert.equal(backup['Source recordings'],'Not recorded');
 state.backup={state:'unknown',message:'Private internal detail /synthetic/private/unavailable'};
 await context.refreshStatus();
 assert.equal(nodes['backup-notice'].textContent,'No verified backup status available.');assert.equal(nodes['backup-status'].children.length,0);
 state.backup={state:'verified',snapshot_boundary_utc:'invalid'};await context.refreshStatus();
 assert.match(nodes['backup-notice'].textContent,/boundary is unavailable.*coverage is unknown/);assert.equal(backupFields()['Age of protected boundary'],'Not recorded');
 state.backup={state:'verified',snapshot_boundary_utc:new Date(Date.now()+86400000).toISOString()};await context.refreshStatus();
 assert.match(backupFields()['Age of protected boundary'],/future/);assert.match(nodes['backup-notice'].textContent,/coverage needs checking/);
 assert.equal(nodes['view-overview'].hidden,false);assert.equal(nodes['view-history'].hidden,true);
 assert(!requests.some(r=>r.url.startsWith('/api/history')),'Overview does not load hidden history');
 nodes['tab-history'].onclick();await settle();assert.equal(nodes['view-history'].hidden,false);assert.equal(nodes['view-overview'].hidden,true);
 assert(requests.some(r=>r.url.startsWith('/api/history?')));
 const dayToggle=nodes['days-toggle'],daysForm=nodes['history-days'],dayCount=nodes['history-day-count'];
 const historySpan=()=>{const query=new URL(requests.filter(r=>r.url.startsWith('/api/history?')).at(-1).url,'http://test').searchParams;return Number(query.get('end'))-Number(query.get('start'));};
 const submit={preventDefault(){}};
 assert.equal(daysForm.hidden,true);
 dayToggle.onclick();assert.equal(daysForm.hidden,false);assert(dayCount.focused);
 assert.equal(dayToggle.attributes['aria-expanded'],'true');
 nodes['custom-toggle'].onclick();assert.equal(daysForm.hidden,true);assert.equal(nodes['history-custom'].hidden,false);
 dayToggle.onclick();assert.equal(nodes['history-custom'].hidden,true);
 for(const invalid of [NaN,0,1.5,367]){
  const beforeInvalid=requests.length;
  dayCount.valueAsNumber=invalid;daysForm.onsubmit(submit);
  assert.equal(requests.length,beforeInvalid,'Invalid day counts do not load history');
 }
 dayCount.valueAsNumber=1;daysForm.onsubmit(submit);await settle();
 assert.equal(daysForm.hidden,true);assert.equal(dayToggle.attributes['aria-expanded'],'false');
 assert.equal(dayToggle.attributes['data-selected'],'true');
 assert.equal(ranges.find(button=>button.dataset.range==='86400').attributes['aria-pressed'],'false');
 assert.match(nodes['history-live'].textContent,/last 1 day$/);assert.equal(historySpan(),86400);
 dayToggle.onclick();dayCount.valueAsNumber=366;daysForm.onsubmit(submit);await settle();
 assert.match(nodes['history-live'].textContent,/last 366 days$/);assert.equal(historySpan(),366*86400);
 nodes['zoom-in'].onclick();await settle();assert.equal(historySpan(),183*86400);
 nodes['return-live'].onclick();await settle();assert.equal(historySpan(),366*86400);
 ranges[0].listeners.click();await settle();assert.equal(historySpan(),900);
 assert.equal(dayToggle.attributes['data-selected'],'false');
 delete state.display.motion;await context.refreshStatus();
 const requestCount=requests.length;
 nodes['tab-cycle'].onclick();await settle();assert.equal(nodes['cycle-state'].textContent,'Waiting for 15 fresh calibrated periods (0/15).');assert.equal(nodes['cycle-plots'].hidden,true);
 assert.equal(requests.length,requestCount,'Cycle tab uses existing status snapshot without an additional read');
 const before=requests.filter(r=>r.url.startsWith('/api/history?')).length;
 intervals.find(fn=>String(fn).includes('view-history'))();await settle();
 assert.equal(requests.filter(r=>r.url.startsWith('/api/history?')).length,before,'Hidden history has no recurring reads');
 assert(!requests.some(r=>r.url==='/api/health/services'),'Service inventory only loads on the Health tab');
 nodes['tab-cycle'].onkeydown({key:'End',preventDefault(){}});assert.equal(nodes['view-health'].hidden,false);assert(nodes['tab-health'].focused);
 await settle();
 assert.equal(nodes['service-inventory-table'].hidden,false);
 assert.equal(nodes['service-inventory-sampled'].textContent,'Checked 2026-11-10 12:00:00 UTC');
 const serviceField=(row,column)=>nodes['service-inventory-rows'].children[row].children[column].children[1].children;
 assert.equal(nodes['service-inventory-rows'].children[0].children[0].attributes.scope,'row');
 assert.equal(serviceField(0,1)[0].textContent,'Running');
 assert.equal(serviceField(0,2)[0].textContent,revision.slice(0,12));
 assert.equal(serviceField(0,2)[0].title,revision);
 assert.equal(serviceField(0,3)[0].textContent,'1 h 2 min');
 assert.equal(serviceField(0,4)[0].textContent,'0');
 assert.equal(serviceField(0,5)[0].textContent,'2026-11-10 11:59:59 UTC');
 assert.equal(serviceField(0,5)[1].textContent,'Nano data committed');
 assert.equal(serviceField(0,6)[0].textContent,'0 events');
 assert.equal(serviceField(1,1)[0].textContent,'Scheduled');
 assert.equal(serviceField(1,2)[0].textContent,revision.slice(0,12));
 assert.match(nodes['service-deployment-latest'].textContent,/11:55:00 UTC · Rolled back · ThingSpeak upload/);
 assert.match(nodes['service-deployment-events'].children[1].textContent,/Activated · Full release · candidate 0123456789ab/);
 assert.equal(serviceField(1,1)[1].textContent,'Next run 2026-11-10 12:30:00 UTC');
 assert.equal(serviceField(1,6)[0].textContent,'—');
 assert.equal(serviceField(2,6)[0].textContent,`${(1.4).toLocaleString()} seconds`);
 assert.equal(serviceField(3,1)[0].textContent,'Failed');
 assert.equal(serviceField(4,1)[0].textContent,'Running');
 assert.equal(serviceField(4,1)[1].textContent,'Restore failed · bus blocked · restore pending · 2 of 2 attempts');
 assert.equal(serviceField(4,5)[1].textContent,'Last watchdog heartbeat');
 assert.equal(serviceField(5,2)[1].textContent,'Next run');
 assert.equal(serviceField(6,2)[1].textContent,'Running process');
 const observedBus={mode:'monitor',state:'retrying',faults:6,persistent:2,attempts:0,releases:0,failures:0,resumed:1,
  last_event:'fault',last_event_utc:'2026-11-10T11:59:58Z'};
 inventory.services[4].recovery_buses={'0':observedBus,'1':{...observedBus,mode:'automatic',state:'restore_failed',
  attempts:3,releases:1,failures:2,last_event:null,last_event_utc:null}};
 await nodes['refresh-service-inventory'].onclick();
 const busNotes=serviceField(4,1).slice(1).map(note=>note.textContent);
 assert.match(busNotes[0],/I²C-0 · monitor only · retrying · since boot: faults 6 \(2 persistent\).*resumptions 1.*fault at 2026-11-10 11:59:58 UTC/);
 assert.match(busNotes[1],/I²C-1 · automatic recovery · restore failed.*attempts 3, releases 1, failures 2/);
 assert(!busNotes[1].includes('last event'));
 assert.match(busNotes[2],/I²C-1 recovery · Restore failed · bus blocked.*2 of 2 attempts/);
 delete inventory.services[4].recovery_buses['0'];
 await nodes['refresh-service-inventory'].onclick();
 assert.equal(serviceField(4,1)[1].textContent,'I²C-0 · monitor unavailable');
 delete inventory.services[4].recovery_buses;
 delete inventory.services[4].recovery;
 const inventoryPoll=intervals.find(fn=>fn===context.refreshServiceInventory);
 inventoryFailure=true;await inventoryPoll();
 assert.match(nodes['service-inventory-notice'].textContent,/Showing the last available/);
 assert.equal(nodes['service-inventory-table'].hidden,false);
 delete inventory.deployments;
 inventoryFailure=false;await nodes['refresh-service-inventory'].onclick();
 assert.equal(nodes['service-deployment-empty'].hidden,false);
 assert.equal(nodes['service-deployment-events'].children.length,0);
 assert.equal(nodes['service-inventory-notice'].textContent,'');
 assert.equal(serviceField(4,1)[1].textContent,'Recovery state unknown');
 nodes['tab-health'].onkeydown({key:'Home',preventDefault(){}});assert.equal(nodes['view-overview'].hidden,false);
 const inventoryReads=requests.filter(r=>r.url==='/api/health/services').length;
 await inventoryPoll();
 assert.equal(requests.filter(r=>r.url==='/api/health/services').length,inventoryReads,'Hidden Health has no recurring service reads');
 assert(!requests.some(r=>r.url==='/api/commands'),'Status refresh and page loads never submit Nano reads from the browser');
 nodes['tab-configuration'].onclick();await settle();
 nodes['token'].value='local-test-token';
 const editable=Object.fromEntries(nodes.settings.querySelectorAll('input').map(input=>[input.name,input]));
 const geometry=Object.fromEntries(nodes['geometry-settings'].querySelectorAll('input').map(input=>[input.name,input]));
 assert(!editable.replay_retention_days);
 assert(!nodes.hardware.children.some(term=>['sensor bus','baudrate','replay retention days'].includes(term.textContent)));
 assert(!editable.optical_path_mm);
 assert.equal(geometry.optical_path_mm.value,'');
 geometry.optical_path_mm.value='5.2';
 await nodes['geometry-form'].listeners.submit({preventDefault(){},submitter:{disabled:false}});
 const saved=requests.find(r=>r.url==='/api/config'&&r.options.method==='POST');
 assert.deepEqual(JSON.parse(saved.options.body),{optical_path_mm:5.2});
 assert.equal(vm.runInContext('configuredTarget',context),2);
 await nodes['geometry-form'].listeners.submit({preventDefault(){},submitter:{disabled:false}});
 assert.equal(requests.filter(r=>r.url==='/api/config'&&r.options.method==='POST').length,1);
 geometry.optical_path_mm.value='';
 await nodes['geometry-form'].listeners.submit({preventDefault(){},submitter:{disabled:false}});
 assert.deepEqual(JSON.parse(requests.filter(r=>r.url==='/api/config'&&r.options.method==='POST').at(-1).options.body),{optical_path_mm:null});
 await nodes['command-form'].listeners.submit({preventDefault(){},submitter:{disabled:false}});
 const command=requests.find(r=>r.url==='/api/commands');assert.equal(command.options.headers.Authorization,undefined,'Nano reads need no token');assert.equal(JSON.parse(command.options.body).command,'get ppsFastShift');assert.match(nodes['command-result'].textContent,/ok: get ppsFastShift/);
 nodes['action'].value='set';nodes['value'].value='4';
 await nodes['command-form'].listeners.submit({preventDefault(){},submitter:{disabled:false}});
 const write=requests.filter(r=>r.url==='/api/commands').at(-1);assert.equal(write.options.headers.Authorization,'Bearer local-test-token');assert.equal(JSON.parse(write.options.body).command,'set ppsFastShift 4');
 state.nano_tunables={fresh:true,complete:true,values:{ppsFastShift:4},errors:{},
  commissioning:{opticalBlockedHigh:{label:'Optical beam polarity',display:'Low when blocked'}}};await context.refreshStatus();
 assert.match(nodes['nano-settings-state'].textContent,/1\/1 current Nano values read/);assert.equal(nodes['nano-settings'].children[0].children[1].textContent,'4');
 assert.equal(nodes['nano-commissioning-values'].children[1].textContent,'Low when blocked');
 state.service_stale=true;await context.refreshStatus();assert.equal(nodes['nano-settings'].children[0].children[1].textContent,'Waiting','Stale acquisition cannot claim current tunables');state.service_stale=false;
 assert.equal(nodes['nano-commissioning-values'].children.length,0);
 await context.refreshStatus();statusFailure=true;await context.refreshStatus();assert.equal(nodes['nano-settings'].children[0].children[1].textContent,'Waiting','Disconnected dashboard must hide cached current values');nodes['value'].value='99';context.nanoInputSelection();assert.equal(nodes['value'].value,'99','Stale values cannot seed Nano changes');statusFailure=false;
 state.nano_tunables={fresh:false,complete:false,state:'partial',values:{},errors:{ppsFastShift:'Synthetic read failure'}};await context.refreshStatus();assert.match(nodes['nano-settings-state'].textContent,/0\/1 Nano values read.*could not be read.*Get parameter/);
 state.nano_tunables.automatic_stopped=true;await context.refreshStatus();assert.match(nodes['nano-settings-state'].textContent,/Automatic reading paused.*protect capture.*Get parameter/);
 state.nano_tunables={fresh:false,state:'waiting',values:{}};await context.refreshStatus();assert.match(nodes['nano-settings-state'].textContent,/Waiting for fresh period and PPS captures/);
 nodes.action.value='get';nodes.action.onchange();
 const retired='ppsMetrologyGraceMs';
 assert(!nodes.parameter.children.some(option=>option.value===retired));
 assert(!nodes['nano-settings'].children.some(row=>row.children[0].children[0].textContent.includes(retired)));
 nodes.parameter.value=retired;
 nodes.action.value='set';nodes.action.onchange();
 assert(!nodes.parameter.children.some(option=>option.value===retired));
 assert.equal(nodes.parameter.value,'','Never redirect a retired setting to a different write');
 nodes['tab-data'].onclick();await settle();
 const file=nodes['files'].children[0];assert.equal(file.children[0].children[0].textContent,'Pendulum periods');assert.equal(file.children[0].children[1].textContent,'PCSW.CSV');assert.match(file.children[1].textContent,/2026-11-10 12:00:00 UTC.*2026-11-10 13:00:00 UTC.*Enclosing recording segment/);
 assert.equal(context.recordedCoverage({modified:1}),'Coverage not recorded','Modification time is never recording coverage');
 assert(!requests.some(r=>/earthquake|phase|temperature|environment/.test(r.url.split('?')[0])));
 console.log('PASS: six tabs, lazy reads, keyboard navigation, rolling day ranges, status-driven cycle and authorized Nano changes.');
})().catch(error=>{console.error(error);throw error;});
