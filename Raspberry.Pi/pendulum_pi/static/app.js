'use strict';
const byId = id => document.getElementById(id);
let filePath = '', nextCursor = null, catalogueCursor = null, busyStatus = false, latestState = null;
let configuredTarget = null, nanoParameters = {}, savedSettings = {};
let loadingSettings = false;
const settingsGroups = {
 'Period & timing': {
  target_period_s:['Target full period (seconds)','Leave blank to omit gain/loss.',{min:0.1,max:120}],
  pps_holdover_seconds:['PPS holdover limit (seconds)','Reuse the last qualified calibration for up to this long if PPS is interrupted.'],
  forecast_cycle_length:['Forecast cycle length (periods)','API diagnostic. Use 0 to disable, 1 for a uniform period, or the length of a measured repeating pattern.',{min:0,max:120,step:1}],
 },
 'Optical geometry': {
  optical_path_mm:['Effective blocked travel (mm)','Enter the travel from beam interruption to beam clearance. Estimate it from the rod or flag width plus the effective slit width.',{min:0.001,max:100000}],
  pivot_to_beam_mm:['Pivot-to-beam distance (mm)','Measure from the pivot to the crossing point. The dashboard uses this distance to estimate the angle.',{min:0.001,max:100000}],
 },
 'Recording': {
  logging_enabled:['Record measurements','Start or stop recording while monitoring continues.'],
  flush_seconds:['Flush interval (seconds)','Time between log flushes.'],
  segment_bytes:['Combined set limit (bytes)','Rotate the whole set at this combined size.'],
  file_bytes:['Individual file limit (bytes)','Rotate the whole set when any file reaches this size.'],
  segment_seconds:['Maximum set age (seconds)','Rotate the whole set after this recording duration.'],
  min_free_mb:['Minimum free space (MiB)','Stop recording before storage is exhausted.'],
 },
 'Retention & downloads': {
  storage_budget_mb:['Local storage budget (MiB)','Delete eligible archived data before this budget is exhausted.'],
  measurement_retention_days:['Local measurement retention (days)','Target retention, subject to the storage budget.'],
  diagnostic_retention_days:['Local diagnostic retention (days)','Verified archived diagnostics may expire sooner.'],
  summary_retention_days:['Local summary retention (days)','Keep one-minute summaries for long-term trends.'],
  replay_retention_days:['Replay archive retention (days)','Keep exact replay inputs for at least this long after a segment closes.'],
  history_retention_days:['Display history retention (days)','Retention for the sampled dashboard history.'],
  history_max_mb:['Display history budget (MiB)','Storage limit for the sampled dashboard history.'],
  compression_enabled:['Compress closed sets','Verify compressed files before removing originals.'],
  storage_interval_seconds:['Storage maintenance interval (seconds)','How often completed sets are processed.'],
  export_max_mb:['Maximum download (MiB)','Larger packages require a narrower range or summaries.'],
 },
};
const optionalSettings = new Set(['target_period_s','optical_path_mm','pivot_to_beam_mm']);
const peripheralSettings = {
 sensors_enabled:['sensor_interval_seconds','sensor_stale_seconds','sensor_bus','bmp280_address','sht4x_address'],
 motion_enabled:['motion_bus','motion_address'],
 oled_enabled:['oled_bus','oled_address','oled_contrast'],
};
function backupView(backup, now=Date.now()){
 if(backup.state!=='verified')return {notice:'No verified backup status available.',details:{}};
 const timestamp=value=>typeof value==='string' ? Date.parse(value) : NaN;
 const date=value=>Number.isFinite(timestamp(value)) ? new Date(timestamp(value)).toLocaleString() : 'Not recorded';
 const boundary=timestamp(backup.snapshot_boundary_utc),age=now-boundary;
 let boundaryAge='Not recorded';
 if(Number.isFinite(age)){
  if(age<0)boundaryAge='Timestamp is in the future; check the backup record';
  else{
   const [count,unit]=age>=86400000 ? [Math.floor(age/86400000),'day'] : age>=3600000 ? [Math.floor(age/3600000),'hour'] : [Math.floor(age/60000),'minute'];
   boundaryAge=count ? `${count} ${unit}${count===1?'':'s'} old` : 'Less than a minute old';
  }
 }
 const bytes=backup.verified_bytes;
 let size='Not recorded';
 if(Number.isFinite(bytes)&&bytes>=0){const unit=bytes>=1024**3 ? 3 : bytes>=1024**2 ? 2 : bytes>=1024 ? 1 : 0;size=`${(bytes/1024**unit).toLocaleString(undefined,{maximumFractionDigits:2})} ${['B','KiB','MiB','GiB'][unit]}`;}
 return {
  notice:Number.isFinite(age)&&age<0 ? 'Backup record has a future protected boundary; recording coverage needs checking.' : Number.isFinite(boundary) ? `Backup verification recorded. Recordings are protected through ${date(backup.snapshot_boundary_utc)}. Later recordings are not covered by this backup.` : 'Backup verification recorded, but its protected recording boundary is unavailable. Later recording coverage is unknown.',
  details:{
   'Last verification':date(backup.verified_utc),
   'Recordings protected through':date(backup.snapshot_boundary_utc),
   'Age of protected boundary':boundaryAge,
   'Verified files':Number.isSafeInteger(backup.verified_files)&&backup.verified_files>=0 ? backup.verified_files.toLocaleString() : 'Not recorded',
   'Verified data':size,
   'Recovery checks':backup.recovery_check==='hashes+sqlite+enriched-records+analysis-offsets' ? 'Restored files, databases, enriched recordings and replay positions checked' : 'Not recorded',
   'Physical recovery test':backup.physical_restore==='deferred' ? 'Deferred; no physical recovery test recorded' : 'Not recorded',
   'Source recordings':backup.original_evidence_modified===false ? 'Unchanged by backup' : backup.original_evidence_modified===true ? 'Receipt reports changes; investigate' : 'Not recorded',
  }
 };
}
const fieldLabels = {
 block_delta_us: 'tick-block minus tock-block duration (µs)',
 beats_per_minute: 'beats/min', bpm: 'oscillations/min (legacy)',
 drop_swing: 'dropped completed period records', swing_missing: 'missing period records',
 last_swing_received_monotonic: 'last period record received (monotonic)',
};
function pretty(key) {return Object.hasOwn(fieldLabels,key) ? fieldLabels[key] : key.replaceAll('_',' ');}
function valueText(value) {if(value === null || value === undefined) return '—'; if(typeof value === 'object') return JSON.stringify(value); if(typeof value === 'number' && !Number.isInteger(value)) return Number(value.toFixed(6)).toString(); return String(value);}
function number(value, digits, suffix='') {return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) + suffix : '—';}
function flatten(value,prefix='',result={}) {for(const [key,item] of Object.entries(value || {})){const name=prefix ? `${prefix} · ${pretty(key)}` : pretty(key); if(item && typeof item === 'object' && !Array.isArray(item)) flatten(item,name,result); else result[name]=item;}return result;}
function showDefinitions(node, data) {node.replaceChildren();for(const [key,value] of Object.entries(data)){const term=document.createElement('dt'),definition=document.createElement('dd');term.textContent=key;definition.textContent=valueText(value);node.append(term,definition);}}
async function api(path, options={}) {const response=await fetch(path,{...options,cache:'no-store',signal:options.signal || AbortSignal.timeout(7000)});const data=await response.json();if(!response.ok) throw new Error(data.error || `Request failed (${response.status})`);return data;}
let serviceInventoryBusy = false;
function serviceTimestamp(value) {
 const timestamp = typeof value === 'string' ? Date.parse(value) : NaN;
 if (!Number.isFinite(timestamp)) return null;
 return new Date(timestamp).toISOString().slice(0,19).replace('T',' ') + ' UTC';
}
function serviceUptime(seconds) {
 if (!Number.isFinite(seconds) || seconds < 0) return '—';
 const scale = [[86400,'d'],[3600,'h'],[60,'min'],[1,'s']];
 const index = scale.findIndex(([size]) => seconds >= size);
 if (index === -1) return '0 s';
 return scale.slice(index,index+2).map(([size,unit]) => {
  const count = Math.floor(seconds/size);
  seconds %= size;
  return count ? `${count.toLocaleString()} ${unit}` : '';
 }).filter(Boolean).join(' ');
}
function serviceCell(label,value,{note=null,className='',title=null}={}) {
 const cell = document.createElement('td');
 cell.setAttribute('role','cell');
 const mobileLabel = document.createElement('span');
 mobileLabel.className = 'service-field-label';
 mobileLabel.setAttribute('aria-hidden','true');
 mobileLabel.textContent = label;
 const field = document.createElement('span');
 field.className = 'service-field';
 const display = document.createElement('span');
 display.textContent = value;
 if (className) display.className = className;
 if (title) display.title = title;
 field.append(display);
 for (const text of Array.isArray(note) ? note : note ? [note] : []) {
  const detail = document.createElement('span');
  detail.className = 'service-field-note';
  detail.textContent = text;
  field.append(detail);
 }
 cell.append(mobileLabel,field);
 return cell;
}
function recoveryNote(recovery) {
 const states = {idle:'Idle', waiting:'Waiting to retry', verifying:'Verifying bus release',
  recovering:'Recovery in progress', quiescing:'Waiting for devices to close', exhausted:'Attempt budget exhausted',
  restore_failed:'Restore failed', unavailable:'Recovery unavailable'};
 if (!recovery || !Object.hasOwn(states,recovery.state)) return 'Recovery state unknown';
 const details = [states[recovery.state]];
 if (recovery.blocked) details.push('bus blocked');
 if (recovery.pending_restore) details.push('restore pending');
 details.push(`${recovery.attempts} of 2 attempts`);
 return details.join(' · ');
}
function recoveryBusNotes(buses, recovery) {
 if (!buses) return recoveryNote(recovery);
 const modes = {monitor:'monitor only',automatic:'automatic recovery',unavailable:'unavailable'};
 const notes = [];
 for (const number of ['0','1']) {
  const bus = buses[number];
  if (!bus) {
   notes.push(`I²C-${number} · monitor unavailable`);
   continue;
  }
  const details = [`I²C-${number} · ${modes[bus.mode]}`, bus.state.replaceAll('_',' ')];
  const totals = [`faults ${bus.faults} (${bus.persistent} persistent)`, `attempts ${bus.attempts}`,
   `releases ${bus.releases}`, `failures ${bus.failures}`, `resumptions ${bus.resumed}`];
  details.push('since boot: ' + totals.join(', '));
  const eventTime = serviceTimestamp(bus.last_event_utc);
  if (bus.last_event && eventTime) details.push(`last event: ${bus.last_event} at ${eventTime}`);
  notes.push(details.join(' · '));
 }
 if (recovery) notes.push('I²C-1 recovery · ' + recoveryNote(recovery));
 return notes;
}
function serviceRow(service) {
 const row = document.createElement('tr');
 row.setAttribute('role','row');
 const name = document.createElement('th');
 name.setAttribute('role','rowheader');
 name.setAttribute('scope','row');
 name.textContent = service.label || service.unit;
 const unitName = document.createElement('span');
 unitName.className = 'service-unit';
 unitName.textContent = service.unit;
 name.append(unitName);

 const next = serviceTimestamp(service.next_run_utc);
 const states = {
  active: [service.sub_state==='running' ? 'Running' : 'Active','running'],
  activating: ['Starting','scheduled'],
  deactivating: ['Stopping','scheduled'],
  reloading: ['Reloading','scheduled'],
  inactive: next ? ['Scheduled','scheduled'] : ['Inactive',''],
  failed: ['Failed','attention'],
 };
 const [state,color] = Object.hasOwn(states,service.active_state) ? states[service.active_state] : ['Unknown',''];
 const note = service.unit === 'pendulum-i2c-recovery.service' ? recoveryBusNotes(service.recovery_buses,service.recovery)
  : next ? `Next run ${next}` : null;
 const revision = /^[0-9a-f]{40}$/i.test(service.revision || '') ? service.revision : null;
 const revisionNote = {running:'Running process',next_run:'Next run'}[service.revision_scope];
 const restarts = Number.isSafeInteger(service.restart_count) && service.restart_count >= 0
  ? service.restart_count.toLocaleString() : '—';
 const success = serviceTimestamp(service.last_success_utc);
 const backlog = service.backlog;
 const queued = Number.isFinite(backlog?.count) && backlog.count >= 0 && typeof backlog.unit === 'string'
  ? `${backlog.count.toLocaleString(undefined,{maximumFractionDigits:1})} ${backlog.unit}` : '—';
 row.append(
  name,
  serviceCell('State',state,{note,className:`service-state ${color}`}),
  serviceCell('Installed revision',revision?.slice(0,12) || '—',
   {className:'service-revision',title:revision,note:revision && revisionNote}),
  serviceCell('Uptime',serviceUptime(service.uptime_seconds)),
  serviceCell('Restarts',restarts),
  serviceCell('Last successful operation',success || '—',{note:success ? service.last_success_label : null}),
  serviceCell('Backlog',queued),
 );
 return row;
}
function renderDeployments(data) {
 const labels = new Map(data.services.map(service=>[service.unit, service.label]));
 const outcomes = {activated:'Activated', rolled_back:'Rolled back', failed:'Failed'};
 const items = [];
 for (const event of data.deployments || []) {
  const when = serviceTimestamp(event.utc);
  const outcome = outcomes[event.result];
  if (!when || !outcome || !Array.isArray(event.targets)) continue;
  const targets = event.targets.map(name=>labels.get(`pendulum-${name}.service`) || name);
  const scope = event.full ? 'Full release' : targets.join(', ');
  const item = document.createElement('li');
  item.textContent = [when, outcome, scope, `candidate ${event.revision.slice(0,12)}`].filter(Boolean).join(' · ');
  item.title = event.revision;
  items.push(item);
 }
 byId('service-deployment-latest').textContent = items.length ? `— ${items[0].textContent}` : '';
 byId('service-deployment-empty').hidden = items.length > 0;
 byId('service-deployment-events').replaceChildren(...items);
}
async function refreshServiceInventory(attempt=0) {
 if (serviceInventoryBusy || byId('view-health').hidden) return;
 serviceInventoryBusy = true;
 const table = byId('service-inventory-table');
 const note = byId('service-inventory-notice');
 const sampled = byId('service-inventory-sampled');
 try {
  const data = await api('/api/health/services');
  if (!Array.isArray(data.services) || !data.services.length) throw new Error('Service status unavailable');
  const snapshot = serviceTimestamp(data.sampled_utc);
  if (data.refreshing && attempt < 3) {
   note.textContent = 'Checking services…';
   setTimeout(()=>refreshServiceInventory(attempt+1),1000);
   if (!snapshot) return;
  }
  byId('service-inventory-rows').replaceChildren(...data.services.map(serviceRow));
  renderDeployments(data);
  sampled.textContent = snapshot ? `Checked ${snapshot}` : '';
  note.textContent = data.refreshing ? 'Checking services…'
   : snapshot && data.services.some(service=>service.active_state) ? '' : 'Service manager status is unavailable.';
  table.hidden = false;
  byId('service-inventory-note').hidden = false;
 } catch {
  note.textContent = table.hidden ? 'Service status is unavailable.' : 'Refresh failed. Showing the last available service status.';
 } finally {
  serviceInventoryBusy = false;
 }
}
byId('refresh-service-inventory').onclick = ()=>refreshServiceInventory();

function mutation(body) {return {method:'POST',headers:{'Content-Type':'application/json','Authorization':`Bearer ${byId('token').value}`},body:JSON.stringify(body)};}
async function refreshStatus() {
 if(busyStatus) return;busyStatus=true;
 try {const state=await api('/api/status'); const stale=state.service_stale;
 const logging=state.logging || {},display=state.display || {},environment=state.environment || {};
 const backlog=state.capture_state==='processing_backlog' && !state.stopped && !state.config_error
   && !logging.error && (!logging.enabled || logging.active);
 byId('health').textContent=backlog ? 'Acquisition processing delayed' : stale ? 'Acquisition unavailable' : state.healthy ? 'Acquisition healthy' : 'Needs attention';
 byId('health').className=`badge ${state.healthy && !backlog ? 'good':'bad'}`;
 const source=state.source || 'unknown',sourceName=source==='serial' ? 'Nano' : source==='demo' ? 'Demo generator' : source==='replay' ? 'Replay source' : 'Acquisition source';
 byId('source-notice').hidden=source==='serial';
 byId('source-notice').textContent=source==='demo' ? 'DEMONSTRATION — generated measurements and simulated environmental readings. No live Nano or sensors are being monitored.' : source==='replay' ? 'REPLAY — previously recorded serial data. This is not a live Nano acquisition.' : 'The acquisition source has not yet been identified.';
 const analysis=state.analysis||{};
 const backlogNotice=stale
   ? 'The reader is receiving recent capture candidates. Acquisition status is stale, and saved readings may be delayed.'
   : `Recent capture candidates are queued. Acquisition processing is ${number(state.capture_processing_lag_seconds,1,' seconds behind')}; saved readings may be delayed.`;
 byId('notice').textContent=backlog ? backlogNotice
   : stale ? 'Acquisition status is stale. Readings below are the last received values.'
   : state.stopped ? 'The acquisition service has stopped.'
   : state.config_error ? `Configuration fault: ${state.config_error}`
   : logging.error ? `Recording fault: ${logging.error}`
   : !state.connected ? `Waiting for ${sourceName.toLowerCase()} connection.`
   : !state.ready ? `${sourceName} connected; waiting for validated metadata.`
   : logging.enabled && !logging.active ? 'Recording is enabled but no log is active. Check acquisition health.'
   : state.capture_stale ? 'No recent capture records. Check the acquisition source; displayed measurements may be stale.'
   : analysis.error ? `Capturing; analysis needs attention: ${analysis.error}`
   : analysis.service_stale ? 'Capturing; waiting for the analysis service.'
   : Number.isFinite(analysis.processing_lag_seconds)&&analysis.processing_lag_seconds>3
     ? `Capturing; analysis ${number(analysis.processing_lag_seconds,1,' seconds behind')}. Saved history will catch up.`
     : `${sourceName} connected. Saved measurements refresh independently of capture health.`;
 latestState=state; renderLive(state); renderNanoSettings(state);
 const storage=state.storage || {};showDefinitions(byId('storage-status'),{'Local recordings':typeof storage.usage_bytes==='number' ? sizeText(storage.usage_bytes) : '—','Storage budget':typeof storage.budget_bytes==='number' ? sizeText(storage.budget_bytes) : '—','Free space':typeof storage.free_bytes==='number' ? sizeText(storage.free_bytes) : '—','Free-space reserve':typeof storage.reserve_bytes==='number' ? sizeText(storage.reserve_bytes) : '—','Sets awaiting archive':storage.unarchived_segments,'Sets awaiting maintenance':storage.pending_segments,'Oldest unarchived set':storage.oldest_unarchived_utc,'Estimated time until full':typeof storage.seconds_until_full_estimate==='number' ? `${(storage.seconds_until_full_estimate/86400).toFixed(1)} days` : 'Not enough data yet','Last maintenance':storage.updated_utc});byId('archive-notice').textContent=storage.stale ? 'Storage status is stale or unavailable. Check the storage service; archive progress is unknown.' : !storage.archive_configured ? 'Archive setup required: configure an archive destination on the Pi. Unarchived recordings are preserved; recording will stop if storage fills.' : storage.errors?.length ? `Storage maintenance needs attention: ${storage.errors.join('; ')}` : !storage.archive_available ? 'Archive destination is unavailable; completed recordings are waiting locally.' : 'Archive destination configured. Verification and backlog details appear below.';
 const backup=backupView(state.backup || {});byId('backup-notice').textContent=backup.notice;showDefinitions(byId('backup-status'),backup.details);
 showDefinitions(byId('counters'),flatten({analysis:state.analysis,thingspeak:state.thingspeak,receiver:state.receiver,source:state.source,connected:state.connected,metadata_ready:state.ready,capture_state:state.capture_state,capture_stale:state.capture_stale,last_capture_age_seconds:state.last_capture_age_seconds,capture_processing_lag_seconds:state.capture_processing_lag_seconds,last_enqueued_capture_age_seconds:state.last_enqueued_capture_age_seconds,snapshot_age_seconds:state.snapshot_age_seconds,config_error:state.config_error,logging,transport:state.transport,...(state.counters || {})}));showDefinitions(byId('environment'),flatten({...environment,oled:state.oled}));
 byId('latest').replaceChildren();for(const [name,item] of Object.entries({...state.latest,display})){const heading=document.createElement('h3'),data=document.createElement('dl');heading.textContent=name;showDefinitions(data,flatten(item));byId('latest').append(heading,data);}
 }catch(error){byId('health').textContent='Dashboard disconnected';byId('health').className='badge bad';byId('notice').textContent=`Unable to refresh: ${error.message}. Displayed values may be stale.`;byId('recording').textContent='Unknown';if(latestState){latestState={...latestState,service_stale:true};renderLive(latestState);renderNanoSettings(latestState);}}finally{busyStatus=false;}
}

function renderSymmetry(name, horizon, available, stale) {
 const fields = {
  tick:['tick_open_us',false,2], tock:['tock_open_us',false,2],
  'tick-block':['tick_block_us',false,2], 'tock-block':['tock_block_us',false,2],
  'tick-delta':['tick_delta_us',true,2], 'block-delta':['block_delta_us',true,2],
  'half-delta':['half_delta_us',true,2,' µs'],
  'open-imbalance':['open_imbalance_pct',true,4,' %'],
  'block-imbalance':['block_imbalance_pct',true,4,' %'],
 };
 for(const [id,[key,signed,digits,suffix='']] of Object.entries(fields)) {
  const value=available && Number.isFinite(horizon[key]) ? horizon[key] : null;
  // Suppress a negative zero after rounding small signed differences.
  const rounded=value===null ? null : Number(value.toFixed(digits));
  byId(`${name}-${id}`).textContent=stale ? 'Stale' : `${signed && rounded > 0 ? '+' : ''}${number(rounded,digits,suffix)}`;
 }
 const ready=available && ['tick_open_us','tock_open_us','tick_block_us','tock_block_us'].every(key=>Number.isFinite(horizon[key]));
 byId(name+'-symmetry-state').textContent=stale ? 'Stale — waiting for fresh measurements' : !ready ? 'Waiting for interval estimates' : `${horizon.learning ? 'Filling window' : 'Tracking'} · 300-period mean`;
}
function renderLive(state) {
 const display=state.display || {}, env=state.environment || {}, logging=state.logging || {};
 const backlog=state.capture_state==='processing_backlog';
 const captureStale=Boolean(state.service_stale || state.stopped || state.capture_stale || backlog || state.connected===false || state.ready===false);
 const captureFresh=!captureStale && state.connected===true && state.ready===true && state.capture_stale===false;
 const stale=Boolean(captureStale || display.stale);
 const target=Object.hasOwn(display,'target_period_s') ? display.target_period_s : configuredTarget;
 const hourly=byId('rate-unit').value==='hour', unit=hourly ? 's/hour' : 's/day';
 byId('target-note').textContent=target > 0 ? `Target full period: ${number(target,6,' s')} · rate uses this explicitly chosen target.` : 'No target chosen. Set a target full period in configuration to show gain or loss.';
 const horizon=display.window || {}, period=Number.isFinite(horizon.period_us) ? horizon.period_us/1e6 : null;
 const available=display.available && period > 0 && !stale;
 renderSymmetry('window',horizon,available,stale);
 byId('window-period').textContent=stale ? 'Stale' : number(available ? period : null,6,' s');
 byId('window-bpm').textContent=stale ? 'Stale' : number(available ? horizon.beats_per_minute : null,6,' BPM');
 byId('window-learning').textContent=stale ? 'Stale' : !available ? 'Waiting for measurements' : horizon.priming?.active ? 'Restored / provisional' : horizon.learning ? 'Filling window' : 'Tracking';
 const rate=available ? horizon.gain_seconds_per_day : null;
 byId('window-rate').textContent=!available ? 'Unavailable' : !Number.isFinite(rate) ? 'Choose a target for rate' : `${horizon.learning ? 'Filling window · ' : ''}${rate > 0 ? 'Gaining' : rate < 0 ? 'Losing' : 'Zero rate'} ${number(Math.abs(rate)/(hourly ? 24:1),3,` ${unit}`)}`;
 byId('window-period-note').textContent=`300-period mean · ${horizon.count ?? 0}/300 periods · ${number(horizon.window_seconds,3,' s measured')} · dual-EWMA PPS calibration${horizon.priming?.active ? ` · restored checkpoint ${number(horizon.priming.checkpoint_age_seconds,0,' s old')} · ${number(horizon.priming.fresh_periods,0,' / 300 fresh periods')}` : ''} · ${display.timebase==='PPS' ? 'PPS-corrected timebase' : display.timebase==='HOLDOVER' ? 'PPS holdover' : display.timebase || 'Waiting for timebase'}`;
 window.observatoryMotion?.update(display.motion,stale,display.timebase);
 window.observatoryCycle?.update(display.motion,stale,display.timebase,display.available);
 byId('recording').textContent=state.service_stale ? 'Unknown' : logging.error ? 'Fault' : logging.active ? 'Recording' : logging.enabled ? 'Not recording' : 'Paused';
 byId('session').textContent=logging.session || 'No recording session';
 byId('freshness').textContent=backlog ? 'Capture processing delayed' : captureStale ? 'Stale / unavailable' : captureFresh ? 'Recent captures' : 'Waiting for capture status';
 byId('overview-freshness').textContent=backlog ? 'Capture processing delayed · check Health' : stale ? 'Readings stale · check Health' : `Capture ${number(state.last_capture_age_seconds,1,' s ago')} · ${logging.active?'Recording':logging.enabled?'Recording unavailable':'Recording paused'} · ${display.timebase || 'Waiting for calibration'}`;
 byId('capture-age').textContent=backlog
   ? `Latest queued capture candidate: ${number(state.last_enqueued_capture_age_seconds,1,' s ago')}`
   : state.service_stale ? 'Acquisition service unavailable' : `Last capture: ${number(state.last_capture_age_seconds,1,' s ago')}`;
 const analysis=state.analysis||{};
 if(analysis.data_through_utc)byId('capture-age').textContent+=` · Saved results through ${new Date(analysis.data_through_utc).toLocaleTimeString()}${Number.isFinite(analysis.processing_lag_seconds)&&analysis.processing_lag_seconds>3?` · Analysis ${number(analysis.processing_lag_seconds,1,' s behind')}`:''}`;
 byId('timebase').textContent=stale ? 'Unavailable' : display.timebase==='PPS' ? 'PPS corrected' : display.timebase==='HOLDOVER' ? 'PPS holdover' : display.timebase==='NOMINAL' ? 'Nominal ticks' : 'Waiting';
 byId('timebase-note').textContent=display.timebase==='NOMINAL' ? 'PPS correction unavailable' : `PPS calibration: ${display.pps?.status || 'unknown'} · ${number(display.pps?.calibration_age_seconds,1,' s old')}`;
 const envStale=state.service_stale || env.stale;
 byId('temperature').textContent=envStale ? 'Stale' : number(env.temperature_C,2,' °C');
 byId('pressure').textContent=envStale ? 'Stale' : number(env.pressure_hPa,2,' hPa');
 byId('density').textContent=envStale ? 'Stale' : number(env.density_kg_m3,6,' kg/m³');
 byId('density-note').textContent=Number.isFinite(env.density_kg_m3)
   ? `CIPM-2007${env.density_extrapolated ? ' extrapolated' : ''} · CO₂ assumed 400 ppm · previous ${number(env.density_legacy_kg_m3,6)} kg/m³`
   : 'Needs fresh readings within 0–40 °C, 600–1100 hPa and 0–100% RH.';
 byId('humidity').textContent=envStale ? 'Stale' : number(env.humidity_pct,1,' %');
 byId('environment-note').textContent=envStale ? 'Environmental data is stale' : 'Latest available sensor reading';
 byId('rate').textContent=stale || display.pps?.expired || !display.pps?.initialized ? 'Unavailable' : number(display.pps?.blended_hz,1,' Hz');
 byId('pps-note').textContent=`${display.pps?.status || 'Unknown'} · blended Nano tick frequency; independent of Pi UTC synchronisation.`;
 byId('pps-window-mean').textContent=`600-second PPS mean: ${stale || display.pps?.expired || !display.pps?.mean_samples ? 'Unavailable' : number(display.pps?.mean_hz,1,' Hz')} · ${display.pps?.mean_learning ? `filling (${display.pps?.mean_samples ?? 0}/600 accepted intervals)` : 'full window'}`;
 const time=state.time_health;
 const utcKnown=time && !state.service_stale && time.fresh !== false;
 byId('utc-summary').textContent=!utcKnown || time.status==='unavailable' ? 'Unknown — no verified UTC source' : time.status==='synchronized' ? `Synchronised · ${time.source || 'unknown source'}` : 'Not synchronised to an external reference';
 const utcDetails={'Selected source':utcKnown && time.selected_source ? time.selected_source : 'Unknown'};
 if(utcKnown && Number.isFinite(time.sample_age_seconds))utcDetails['Reference check']=number(time.sample_age_seconds,1,' seconds ago');
 if(utcKnown && Number.isFinite(time.reference_age_seconds))utcDetails['Last external synchronisation']=number(time.reference_age_seconds,1,' seconds ago');
 if(utcKnown && Number.isFinite(time.last_offset_seconds))utcDetails['Local offset at last update']=number(time.last_offset_seconds*1e6,2,' µs (positive = ahead)');
 if(utcKnown && Number.isFinite(time.estimated_error_seconds))utcDetails['Estimated uncertainty at check']=number(time.estimated_error_seconds*1e6,2,' µs; assumes the upstream clock is correct');
 if(state.service_stale)utcDetails['Status']='Acquisition status is stale';
 else if(time?.error)utcDetails['Reference check information']=time.error;
 else if(!time)utcDetails['Reference check information']='No time-reference status available';
 showDefinitions(byId('time-health'),utcDetails);
 const gps=state.gps_health || {},gpsKnown=!state.service_stale && gps.fresh && gps.status==='available';
 const fixNames={0:'Unknown',1:'No fix',2:'2D fix',3:'3D fix'};
 const statusNames={2:'Differential GPS',3:'RTK fixed',4:'RTK floating',5:'Dead reckoning',6:'GNSS dead reckoning',7:'Time (surveyed)',8:'Simulated',9:'P(Y)'};
 byId('gps-summary').textContent=state.service_stale ? 'Acquisition status is stale' : gps.status==='stale' ? 'Receiver report is stale' : gpsKnown ? (fixNames[gps.fix_mode] || 'Fix state unknown') : 'GPS receiver status unavailable';
 const gpsDetails={
  'Fix type':gpsKnown ? (fixNames[gps.fix_mode] || 'Not reported') : 'Unknown',
  'Fix status':gpsKnown ? (Number.isInteger(gps.fix_status) ? (statusNames[gps.fix_status] || `Code ${gps.fix_status}`) : 'Not reported') : 'Unknown',
  'Satellite diagnostics':state.service_stale ? 'Unknown' : gps.gnss_diag===false ? 'Disabled in firmware' : gps.gnss_diag===true ? 'Enabled in firmware' : 'Firmware setting unknown',
 };
 if(state.service_stale || gps.gnss_diag!==false){
  gpsDetails['Satellites used']=gpsKnown && Number.isInteger(gps.satellites_used) ? gps.satellites_used : 'Unknown';
  gpsDetails['Satellites in view']=gpsKnown && Number.isInteger(gps.satellites_visible) ? gps.satellites_visible : 'Unknown';
 }
 if(gpsKnown && Number.isFinite(gps.hdop))gpsDetails['Horizontal dilution (HDOP)']=number(gps.hdop,2);
 if(!state.service_stale && gps.fresh && Number.isFinite(gps.report_age_seconds))gpsDetails['Receiver report age']=number(gps.report_age_seconds,1,' seconds');
 if(!state.service_stale && gps.fresh && Number.isFinite(gps.sky_age_seconds))gpsDetails['Satellite report age']=number(gps.sky_age_seconds,1,' seconds');
 else if(gpsKnown && Number.isInteger(gps.satellites_visible))gpsDetails['Satellite report age']='Not supplied by gpsd; counts came from a recent SKY report';
 if(gps?.error)gpsDetails['GPS check information']=gps.error;
 showDefinitions(byId('gps-health'),gpsDetails);
 showDefinitions(byId('time-reference-details'),flatten({time_reference:time,gps_receiver:gps,nano_pps:display.pps,latest_pps:state.latest?.CPS}));
 showDefinitions(byId('history-health'),state.history ? flatten(state.history) : {'History service':'Unknown'});
}
byId('rate-unit').addEventListener('change',()=>{byId('history-rate-unit').value=byId('rate-unit').value;if(latestState)renderLive(latestState);if(window.observatoryHistory)window.observatoryHistory.render();});

byId('history-rate-unit').addEventListener('change',()=>{byId('rate-unit').value=byId('history-rate-unit').value;if(latestState)renderLive(latestState);window.observatoryHistory?.render();});

function renderNanoSettings(state=latestState || {}) {
 const snapshot=state.nano_tunables || {},values=snapshot.values || {},errors=snapshot.errors || {};
 const connected=Boolean(state.source==='serial'&&!state.service_stale&&!state.stopped&&state.connected&&state.ready),live=connected&&snapshot.fresh;
 const keys=Object.keys(nanoParameters),count=keys.filter(key=>Object.hasOwn(values,key)).length;
 const errorCount=keys.filter(key=>Object.hasOwn(errors,key)).length;
 const commissioning=connected?Object.values(snapshot.commissioning || {}):[];
 byId('nano-commissioning-state').hidden=commissioning.length>0;
 showDefinitions(byId('nano-commissioning-values'),Object.fromEntries(commissioning.map(field=>[field.label,field.display])));
 let message;
 if(state.source&&state.source!=='serial')message='Nano tunables are unavailable for demo or replay data.';
 else if(!connected)message='Waiting for current Nano values from a validated connection.';
 else if(snapshot.state==='blocked')message='Nano readback stopped after a missing response. Commands are paused until a new validated Nano connection.';
 else if(snapshot.complete)message=`${count}/${keys.length} current Nano values read. Reading needs no token; changes require the administrator token.`;
 else if(snapshot.automatic_stopped)message=`${count}/${keys.length} Nano values read. Automatic reading paused after a failed read to protect capture; use Get parameter for individual reads.`;
 else if(snapshot.state==='waiting')message='Waiting for fresh period and PPS captures before reading Nano values.';
 else message=`${count}/${keys.length} Nano values read${errorCount ? ` · ${errorCount} could not be read. Use Get parameter to try again.` : ' · reading remaining parameters.'}`;
 byId('nano-settings-state').textContent=message;
 const rows=byId('nano-settings');rows.replaceChildren();
 for(const [key,meta] of Object.entries(nanoParameters)){
  const row=document.createElement('tr'),name=document.createElement('td'),value=document.createElement('td'),range=document.createElement('td'),title=document.createElement('strong'),detail=document.createElement('small');
  title.textContent=`${meta.label || key} (${key})`;detail.textContent=meta.description || '';name.append(title,detail);
  value.textContent=live&&Object.hasOwn(values,key) ? String(values[key]) : errors[key] ? 'Read unavailable' : 'Waiting';
  range.textContent=meta.mutable===false ? 'Read-only' : `${meta.min}–${meta.max}`;row.append(name,value,range);rows.append(row);
 }
}
function nanoParameterOptions(){
 const select=byId('parameter'),selected=select.value,writing=byId('action').value==='set';
 select.replaceChildren();
 select.add(new Option('Choose a parameter',''));
 for(const [key,meta] of Object.entries(nanoParameters)){
  if(writing&&meta.mutable===false)continue;
  select.add(new Option(meta.mutable===false ? key+' (read-only)' : key,key));
 }
 // Never switch a pending write silently to the first editable parameter.
 select.value=nanoParameters[selected]&&!(writing&&nanoParameters[selected].mutable===false) ? selected : '';
 select.required=['get','set'].includes(byId('action').value);
 if(!select.value)byId('value').value='';
}
function nanoInputSelection(){
 const key=byId('parameter').value,meta=nanoParameters[key],input=byId('value');
 input.required=byId('action').value==='set';
 if(meta){input.min=String(meta.min);input.max=String(meta.max);input.step='1';}
 if(byId('action').value==='set'&&!latestState?.service_stale&&!latestState?.stopped&&latestState?.connected&&latestState?.ready&&latestState?.nano_tunables?.fresh&&Object.hasOwn(latestState.nano_tunables.values || {},key))input.value=String(latestState.nano_tunables.values[key]);
}
function settingInput(key, value, [title, description, constraints={}]) {
 const label=document.createElement('label'),input=document.createElement('input'),hint=document.createElement('small');
 label.textContent=title;
 input.name=key;
 if(typeof value==='boolean'){
  input.type='checkbox';
  input.checked=value;
 }else{
  input.type='number';
  input.value=value ?? '';
  input.step=String(constraints.step ?? 'any');
  input.required=!optionalSettings.has(key);
  if(!input.required)input.placeholder='Not set';
  if(constraints.min!==undefined)input.min=String(constraints.min);
  if(constraints.max!==undefined)input.max=String(constraints.max);
 }
 hint.textContent=description;
 label.append(input,hint);
 if(key==='target_period_s'){
  const preset=document.createElement('button');
  preset.type='button';
  preset.textContent='Use 2-second preset';
  preset.className='preset';
  preset.onclick=()=>{input.value='2';byId('settings-result').textContent='2-second target selected. Save live settings to apply it.';};
  label.append(preset);
 }
 return label;
}
async function loadSettings(){
 if(loadingSettings)return;
 loadingSettings=true;
 try{
  const config=await api('/api/config'),settings=config.settings,editable=new Set(config.editable);
  savedSettings={...settings};
  configuredTarget=settings.target_period_s ?? null;
  nanoParameters=Object.fromEntries(Object.entries(config.nano_parameters || {}).filter(([key])=>key!=='ppsMetrologyGraceMs'));
  nanoParameterOptions();
  renderNanoSettings();
  byId('admin-state').textContent=config.administration_enabled ? 'Enter the administrator token to save changes.' : 'Set an API token in the Pi configuration to enable changes.';
  byId('settings').replaceChildren();
  byId('geometry-settings').replaceChildren();
  if(!settings.replay_expiry_enabled||!settings.archive_dir)editable.delete('replay_retention_days');
  for(const [title,fields] of Object.entries(settingsGroups)){
   const inputs=Object.entries(fields).filter(([key])=>editable.has(key))
      .map(([key,spec])=>settingInput(key,settings[key],spec));
   if(!inputs.length)continue;
   const group=document.createElement('fieldset'),heading=document.createElement('legend'),grid=document.createElement('div');
   heading.textContent=title;
   grid.className='form-grid';
   grid.append(...inputs);
   group.append(heading,grid);
   if(title==='Optical geometry'){
    const hint=document.createElement('p');
    hint.className='muted';
    hint.textContent='Enter blocked travel for velocity and both measurements for angle. Leaving both blank keeps the legacy seconds-pendulum model.';
    group.append(hint);
   }
   byId(title==='Optical geometry'?'geometry-settings':'settings').append(group);
  }
  const hidden=new Set(['baudrate','replay_retention_days']);
  for(const [switchKey,fields] of Object.entries(peripheralSettings)){
   if(!settings[switchKey])for(const key of fields)hidden.add(key);
  }
  const hardware=Object.fromEntries(Object.entries(settings).filter(([key])=>!editable.has(key)&&!hidden.has(key))
     .map(([key,value])=>[pretty(key),value]));
  showDefinitions(byId('hardware'),hardware);
 }catch(error){byId('settings-result').textContent=error.message;}
 finally{loadingSettings=false;}
}
async function submitSettings(event, fields, result, message){
 event.preventDefault();
 const changes={};
 for(const input of byId(fields).querySelectorAll('input')){
  const value=input.type==='checkbox' ? input.checked : input.value==='' ? null : Number(input.value);
  if(value!==savedSettings[input.name])changes[input.name]=value;
 }
 if(!Object.keys(changes).length){byId(result).textContent='No changes to save.';return;}
 const button=event.submitter;
 button.disabled=true;
 try{
  await api('/api/config',mutation(changes));
  Object.assign(savedSettings,changes);
  configuredTarget=savedSettings.target_period_s ?? null;
  byId(result).textContent=message;
 }catch(error){byId(result).textContent=error.message;}
 finally{button.disabled=false;}
}
byId('geometry-form').addEventListener('submit',event=>submitSettings(
 event,'geometry-settings','geometry-result','Saved. New captures will use this geometry.'));
byId('settings-form').addEventListener('submit',event=>submitSettings(
 event,'settings','settings-result','Saved. Live settings apply as the services reload them.'));
function showFilePath(){byId('file-path').replaceChildren();const root=document.createElement('button');root.textContent='All sessions';root.type='button';root.onclick=()=>loadFiles('');byId('file-path').append(root);let prefix='';for(const part of filePath.split('/').filter(Boolean)){prefix=prefix ? `${prefix}/${part}`:part;const target=prefix,button=document.createElement('button');button.textContent=part;button.type='button';button.onclick=()=>loadFiles(target);byId('file-path').append(button);}}
function recordedCoverage(entry){
 const utc=value=>{const time=Date.parse(value);return Number.isFinite(time) ? new Date(time).toISOString().replace('T',' ').replace(/\.\d{3}Z$/,' UTC') : null;};
 const first=utc(entry.recording_start_utc),last=utc(entry.recording_end_utc);
 if(!first||!last)return 'Coverage not recorded';
 const scope=entry.coverage_scope==='catalogued_closed_segments' ? 'Catalogued closed segments' : 'Enclosing recording segment';
 return `${first} – ${last} · ${scope}${entry.recording_state==='active' ? ' · active; end not final' : ''}${entry.host_clock_warning ? ' · host clock changed; range may include gaps' : ''}`;
}
async function loadFiles(path=filePath,cursor=null){
 try{
  const data=await api(`/api/files?path=${encodeURIComponent(path)}&cursor=${cursor || 0}`);filePath=path;nextCursor=data.next_cursor;showFilePath();if(cursor===null)byId('files').replaceChildren();
  for(const entry of data.entries){
   const row=document.createElement('tr'),name=document.createElement('td'),coverage=document.createElement('td'),size=document.createElement('td'),modified=document.createElement('td'),action=document.createElement('td'),title=document.createElement('strong'),filename=document.createElement('small'),description=document.createElement('small');
   title.textContent=entry.label || entry.name;filename.textContent=entry.name;description.textContent=entry.description || '';name.append(title,filename,description);
   coverage.textContent=recordedCoverage(entry);size.textContent=entry.directory ? 'Folder':`${entry.bytes.toLocaleString()} B`;modified.textContent=new Date(entry.modified*1000).toLocaleString();
   if(entry.directory){const button=document.createElement('button');button.textContent='Open';button.onclick=()=>loadFiles(entry.path);action.append(button);}else{const link=document.createElement('a');link.href=`/api/download/${entry.path.split('/').map(encodeURIComponent).join('/')}`;link.textContent='Download';link.download=entry.name;action.append(link);}
   row.append(name,coverage,size,modified,action);byId('files').append(row);
  }
  byId('more-files').hidden=nextCursor===null;byId('files-error').textContent=byId('files').children.length ? '' : 'No recorded files yet.';
 }catch(error){byId('files-error').textContent=error.message;}
}
byId('refresh-files').onclick=()=>loadFiles();byId('more-files').onclick=()=>loadFiles(filePath,nextCursor);
byId('action').onchange=()=>{const action=byId('action').value;byId('parameter-label').hidden=(action.startsWith('emit') || action==='repair eeprom');byId('value-label').hidden=action!=='set';nanoParameterOptions();nanoInputSelection();};
byId('parameter').onchange=nanoInputSelection;
byId('command-form').addEventListener('submit',async event=>{event.preventDefault();const action=byId('action').value,parameter=byId('parameter').value.trim(),value=byId('value').value.trim();const command=(action.startsWith('emit') || action==='repair eeprom') ? action : `${action} ${parameter}${action==='set' ? ` ${value}`:''}`;const button=event.submitter;button.disabled=true;try{const queued=await api('/api/commands',action==='get' ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({command})} : mutation({command}));byId('command-result').textContent=`Queued: ${command}`;const deadline=Date.now()+35000;let result=queued;while(Date.now()<deadline){await new Promise(resolve=>setTimeout(resolve,700));result=await api(`/api/commands/${queued.id}`);byId('command-result').textContent=`${result.state}: ${result.command}${result.response ? ` — ${valueText(result.response)}`:''}`;if(['ok','error','timeout'].includes(result.state))break;}if(!['ok','error','timeout'].includes(result.state))byId('command-result').textContent='No final acknowledgement. Inspect the Nano state before retrying.';}catch(error){byId('command-result').textContent=`Command status: ${error.message}`;}finally{button.disabled=false;}});
function sizeText(bytes){return `${(bytes/1024/1024).toFixed(2)} MiB`;}
async function loadCatalogue(cursor=null){try{const data=await api(`/api/catalogue?cursor=${cursor || 0}`);catalogueCursor=data.next_cursor;if(cursor===null)byId('catalogue').replaceChildren();for(const segment of data.segments){const row=document.createElement('tr');const values=[segment.id || segment.path,`${segment.started_utc} – ${segment.closed_utc}`,sizeText(Object.values(segment.files || {}).reduce((total,file)=>total+(file.expired ? 0 : (file.bytes || 0)),0)),segment.archive?.verified ? 'Verified' : 'Awaiting verified archive'];for(const value of values){const cell=document.createElement('td');cell.textContent=value;row.append(cell);}byId('catalogue').append(row);}byId('more-catalogue').hidden=catalogueCursor===null;byId('catalogue-error').textContent=data.total ? `${data.total} closed ${data.total===1 ? 'set' : 'sets'} available in the catalogue.` : 'No closed sets yet. The active set appears after rotation.';}catch(error){byId('catalogue-error').textContent=error.message;}}
byId('refresh-catalogue').onclick=()=>loadCatalogue();byId('more-catalogue').onclick=()=>loadCatalogue(catalogueCursor);
const today=new Date();byId('export-end').value=new Date(Date.UTC(today.getUTCFullYear(),today.getUTCMonth(),today.getUTCDate()+1)).toISOString().slice(0,10);byId('export-start').value=new Date(today.getTime()-7*86400000).toISOString().slice(0,10);
byId('export-form').addEventListener('input',()=>{byId('export-download').hidden=true;byId('export-result').textContent='Estimate this selection before downloading.';});
byId('export-form').addEventListener('submit',async event=>{event.preventDefault();const query=new URLSearchParams({start:byId('export-start').value,end:byId('export-end').value,kind:byId('export-kind').value});const button=event.submitter;button.disabled=true;byId('export-download').hidden=true;try{const data=await api(`/api/export/estimate?${query}`);byId('export-result').textContent=`${data.segment_count} complete ${data.segment_count===1 ? 'set' : 'sets'}; ${sizeText(data.source_bytes)} retained contents. Download at most ${sizeText(data.maximum_download_bytes)} (limit ${sizeText(data.download_limit_bytes)}).${data.unavailable_file_count ? ` ${data.unavailable_file_count} files are unavailable or expired; package metadata identifies them.` : ''} The selection is checked again when download starts.`;byId('export-download').href=`/api/export?${query}`;byId('export-download').download='pendulum.tar.gz';byId('export-download').hidden=false;}catch(error){byId('export-result').textContent=error.message;}finally{button.disabled=false;}});
window.observatoryMotion = new PendulumMotion();
window.observatoryCycle = new PendulumCycle();
refreshStatus();setInterval(refreshStatus,1000);
window.observatoryHistory = new ObservatoryHistory(api);

const loadedViews=new Set();
function selectView(name,focus=false){
 const button=byId(`tab-${name}`);if(!button)return;
 for(const tab of document.querySelectorAll('[data-view]')){const selected=tab.dataset.view===name;tab.setAttribute('aria-selected',String(selected));tab.tabIndex=selected?0:-1;byId(`view-${tab.dataset.view}`).hidden=!selected;}
 if(focus)button.focus();
 if(name==='history'){window.observatoryHistory.load();window.observatoryHistory.render();}
 if(name==='cycle')window.observatoryCycle.draw();
 if(name==='health')refreshServiceInventory();
 if(name==='configuration'&&!loadedViews.has(name))loadSettings();
 if(name==='data'&&!loadedViews.has(name)){loadFiles();loadCatalogue();}
 loadedViews.add(name);
 history.replaceState(null,'',`#${name}`);
}
for(const tab of document.querySelectorAll('[data-view]')){
 tab.onclick=()=>selectView(tab.dataset.view);
 tab.onkeydown=event=>{const tabs=[...document.querySelectorAll('[data-view]')],index=tabs.indexOf(tab);let next;if(event.key==='ArrowRight')next=(index+1)%tabs.length;else if(event.key==='ArrowLeft')next=(index+tabs.length-1)%tabs.length;else if(event.key==='Home')next=0;else if(event.key==='End')next=tabs.length-1;else return;event.preventDefault();selectView(tabs[next].dataset.view,true);};
}
for(const button of document.querySelectorAll('[data-go]'))button.onclick=()=>selectView(button.dataset.go);
window.addEventListener?.('hashchange',()=>selectView(location.hash.slice(1)||'overview'));
selectView(location.hash.slice(1)||'overview');
setInterval(refreshServiceInventory,15000);
// Target fallback loads once; detailed configuration remains available on its tab.
loadSettings();
