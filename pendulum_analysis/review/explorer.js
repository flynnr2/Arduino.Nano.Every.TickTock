/* Offline observation explorer. Chunk scripts are loaded only when requested. */
(() => {
  'use strict';
  const $ = (s, root = document) => root.querySelector(s);
  const esc = v => String(v ?? '—').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const arr = v => Array.isArray(v) ? v : [];
  const num = v => v !== null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null;
  const fmt = (v, d = 3) => num(v) === null ? '—' : Number(v).toLocaleString('en-GB', {maximumFractionDigits:d});
  const millis = v => v == null || v === '' ? NaN : typeof v === 'number' || /^-?\d+(\.\d+)?$/.test(String(v)) ? (Math.abs(Number(v))<1e11?Number(v)*1000:Number(v)) : Date.parse(v);
  const time = v => { const d = new Date(millis(v)); return Number.isFinite(+d) ? d.toISOString().replace('T',' ').replace('.000Z',' UTC') : String(v ?? '—'); };
  const stamp = r => millis(r.utc ?? r.timestamp ?? r.selection_epoch ?? r.host_receipt_epoch);
  const overview = p => Array.isArray(p.overview) ? p.overview : arr(p.overviewRows).map(row=>Object.fromEntries(arr(p.overviewFields).map((key,i)=>[key,row[i]])));
  const phaseParts = () => arr(data().phase_history?.parts).filter(p => state.scope === 'all' || p.id === state.scope);
  const decodedPhasePoints=new WeakMap();
  function phasePoints(part, weekly=false) {
    if(!decodedPhasePoints.has(part))decodedPhasePoints.set(part,{});
    const cache=decodedPhasePoints.get(part), key=weekly?'weekly_points':'points';
    const fields=weekly?data().phase_history.weekly?.columns:data().phase_history.columns;
    return cache[key]??=arr(part[key]).map(row=>({...(Array.isArray(row)?Object.fromEntries(fields.map((field,i)=>[field,row[i]])):row),part_id:part.id}));
  }
  const phaseMatches = row => state.phase === '' || (num(row.phase)!==null && row.impulse_aligned!==false && Number(row.phase) === Number(state.phase));
  const eventType = type => ({half_excursion:'Automatic half-period flag',full_excursion:'Automatic full-period flag',excluded:'Excluded measurement'}[type] || type.replace(/_/g,' '));
  const metrics = [
    ['half_overlay','Period / tick swing / tock swing timing overlay','µs'], ['residual_overlay','Swing-duration residuals and their sum','µs'], ['blocked_overlay','Tick / tock blocked time','ms'], ['open_overlay','Tick / tock open time','ms'],
    ['tick_blocked_ms','Tick blocked time','ms'], ['tock_blocked_ms','Tock blocked time','ms'], ['tick_open_ms','Tick open time','ms'], ['tock_open_ms','Tock open time','ms'],
    ['period_error_us','Period error','µs'], ['tick_half_error_us','Tick half-period error','µs'],
    ['tock_half_error_us','Tock half-period error','µs'], ['tick_residual_us','Tick optical residual','µs'],
    ['tock_residual_us','Tock optical residual','µs'], ['full_residual_us','Full-period optical residual','µs'],
    ['tick_speed_mm_s','Tick speed','mm/s'], ['tock_speed_mm_s','Tock speed','mm/s'],
    ['tick_amplitude_deg','Tick semi-amplitude','°'], ['tock_amplitude_deg','Tock semi-amplitude','°'],
    ['temperature_C','Temperature','°C'], ['humidity_pct','Relative humidity','%'], ['pressure_hPa','Pressure','hPa']
  ];
  let state, generation = 0;
  const cache = new Map(), loading = new Map();
  const data = () => window.REVIEW.observations;
  const label = id => window.REVIEW.labels?.[id] || id;
  const selectedParts = () => arr(data().parts).filter(p => state.scope === 'all' || p.id === state.scope);
  const partById = id => arr(data().parts).find(p => p.id === id);
  const sideMetric = key => /^(tick|tock)_(half_error_us|residual_us|blocked_ms|open_ms|speed_mm_s|amplitude_deg)$/.exec(key);
  const alignedSource = (row,side) => {
    if(row.impulse_aligned!==true)return null;
    const phases=['tick','tock'].map(recorded=>num(row[recorded+'_phase30']));
    if(phases.some(phase=>phase===null||!Number.isInteger(phase)||phase<0||phase>=30)||phases[0]%2===phases[1]%2)return null;
    return ['tick','tock'][phases.findIndex(phase=>phase%2===(side==='tick'?0:1))];
  };
  const plottedValue = (row,key) => {
    const match=sideMetric(key);
    return match&&state.displaySideMode==='aligned'?alignedValue(row,match):num(row[key]);
  };
  const alignedValue = (row,match) => {
    const recorded=alignedSource(row,match[1]);
    return recorded?num(row[recorded+'_'+match[2]]):null;
  };
  const eventSideLabels = e => ['tick','tock'].includes(e.side) ? `Recorded ${e.side} · ${['tick','tock'].includes(e.aligned_side)?'aligned '+e.aligned_side:'aligned unavailable'}` : '';
  const rowLabel = r => `${label(r.part_id)} · source row ${r.source_row ?? '—'} · sequence ${r.seq ?? '—'}`;
  function assessmentContent(value) {
    if (value == null) return '';
    if (typeof value !== 'object') return `<p>${esc(value)}</p>`;
    if (Array.isArray(value)) return `<ul>${value.map(v => `<li>${typeof v === 'object' ? assessmentContent(v) : esc(v)}</li>`).join('')}</ul>`;
    return Object.entries(value).map(([k,v]) => `<div class="ob-finding"><strong>${esc(k.replace(/_/g,' '))}</strong>${assessmentContent(v)}</div>`).join('');
  }
  function renderAssessment() {
    const d = data(), sessions=selectedParts().map(p=>p.session), scoped = Array.isArray(d.assessments) ? d.assessments.filter(a=>state.scope==='all'||(a.scope==='session'&&sessions.includes(a.id))) : d.assessments?.[state.scope] ?? d.assessments?.scopes?.[state.scope];
    const box = $('#assessment-content');
    const count = selectedParts().reduce((s,p) => s + Number(p.rows || 0), 0);
    const table=Array.isArray(scoped)&&scoped.length ? `<div class="ob-table-scroll"><table><thead><tr><th>Scope</th><th>Usable / recorded periods</th><th>Mean rate (s/day)</th><th>Cycle scatter (µs)</th><th>Screened events</th><th>Assessment</th></tr></thead><tbody>${scoped.map(a=>`<tr><td>${esc(a.label||label(a.id))}<br><small>${esc(a.group||a.scope)}</small></td><td>${fmt(a.valid_rows,0)} / ${fmt(a.rows,0)}<br><small>${fmt(a.excluded_rows,0)} excluded · ${fmt(a.exposure_hours,2)} h</small></td><td>${fmt(a.rate_s_day,4)}</td><td>${fmt(a.cycle_sd_us,2)}</td><td>${fmt(a.screened_events,0)}<br><small>${num(a.event_fraction)===null?'—':fmt(100*Number(a.event_fraction),3)}% of rows</small></td><td>${esc(a.status)}</td></tr>`).join('')}</tbody></table></div>` : scoped ? assessmentContent(scoped) : '<p>Use the event register and the continuous traces below to inspect changes in this scope. Individual unusual periods are candidates for inspection, not a diagnosis of clock performance.</p>';
    const allFlags=scopeEvents().filter(e=>e.type==='half_excursion'||e.type==='full_excursion');
    const held=allFlags.filter(e=>e.after_reference ?? (e.in_reference===false || (e.in_reference==null && stamp(e)>=millis(d.reference?.end_utc)))), ev=held.filter(e=>e.type==='half_excursion'),full=held.filter(e=>e.type==='full_excursion');
    const unique=[...new Map(ev.map(e=>[e.record_id||`${e.part_id}:${e.source_row}`,e])).values()].sort((a,b)=>a.part_id.localeCompare(b.part_id)||Number(a.seq)-Number(b.seq));
    let episodes=0,prev;for(const e of unique){if(!prev||e.part_id!==prev.part_id||e.epoch!==prev.epoch||e.regime!==prev.regime||Number(e.seq)!==Number(prev.seq)+1)episodes++;prev=e;}
    const sessionStats=arr(d.assessments).filter(a=>a.scope==='session'&&sessions.includes(a.id));
    const halfSessions=new Set(sessionStats.filter(a=>Number(a.held_out_rows)>0).map(a=>a.id)),fullSessions=new Set(sessionStats.filter(a=>Number(a.full_held_out_rows)>0).map(a=>a.id));
    const halfRows=sessionStats.reduce((n,a)=>n+Number(a.held_out_rows||0),0),fullRows=sessionStats.reduce((n,a)=>n+Number(a.full_held_out_rows||0),0);
    const halfRecur=new Set(ev.map(e=>e.session)).size,fullRecur=new Set(full.map(e=>e.session)).size;
    const cancelled=unique.filter(e=>num(e.cancellation_fraction)!==null&&Number(e.cancellation_fraction)>=.8).length;
    const followed=unique.filter(e=>num(e.follow_through_us)!==null),follow=followed.filter(e=>e.follow_through_screened===true).length;
    const valid=selectedParts().reduce((n,p)=>n+Number(p.valid_rows||0),0),referenceFlags=allFlags.filter(e=>e.in_reference===true).length;
    const bySession = new Map();
    for (const event of full) bySession.set(event.part_id,(bySession.get(event.part_id)||0)+1);
    const most = [...bySession].sort((a,b)=>b[1]-a[1])[0];
    const patterns=new Map();
    for(const event of full){if(num(event.phase)===null||Number(event.phase)<0)continue;const key=event.part_id+'|'+event.group+'|'+event.phase;if(!patterns.has(key))patterns.set(key,[]);patterns.get(key).push(event);}
    const repeated=[...patterns.values()].sort((a,b)=>b.length-a.length)[0];
    state.representative = repeated?.[Math.floor(repeated.length/2)] || (most ? full.find(e=>e.part_id===most[0]) : ev[0]);
    state.opposing = ev.filter(e=>Number(e.cancellation_fraction)>=.8).sort((a,b)=>b.cancellation_fraction-a.cancellation_fraction)[0];
    const concentration = most && state.scope==='all' ? ' '+esc(label(most[0]))+' contains '+fmt(most[1],0)+' of them.' : '';
    const example = state.opposing ? '<button id="ob-opposing">Inspect opposing halves</button>' : '';
    const position=repeated?.[0],aligned=position&&arr(d.groups).some(g=>g.id===position.group&&g.profile==='synchronome'&&g.phase==='impulse-aligned');
    const direction=repeated?.every(e=>Number(e.residual_us)>0)?'longer':repeated?.every(e=>Number(e.residual_us)<0)?'shorter':'different';
    const pattern=position?`<p><strong>The most repeated change is at period position ${esc(position.phase)} in ${esc(label(position.part_id).split(' · ')[0])}.</strong> ${fmt(repeated.length,0)} flags occur there, with ${direction} periods than the earlier reference.${aligned?' This position comprises swing positions '+(2*Number(position.phase))+' and '+(2*Number(position.phase)+1)+'.':''} Repeated flags at one position can describe a continuing change in the cycle pattern.</p>`:'';
    const fullSummary=fullRows?`<p><strong>${fmt(full.length,0)} of ${fmt(fullRows,0)} checked periods (${fmt(100*full.length/fullRows,2)}%) crossed the reference threshold.</strong>${concentration} ${full.length?'<button id="ob-inspect-representative">Inspect a flagged period</button>':''}</p>`:'<p>This selection has no periods with a supported earlier reference.</p>';
    const halfSummary=unique.length?`<p><strong>${fmt(unique.length,0)} periods contained an unusual tick or tock swing.</strong> These produced ${fmt(ev.length,0)} flags because either or both halves can be flagged. In ${fmt(cancelled,0)} of those periods, opposing tick and tock changes cancelled at least 80% when added into the full period. ${example}</p>`:'<p>No later half-periods crossed the available half-period thresholds.</p>';
    const findings=d.reference?.enabled===false
      ? '<p>Rate and stability describe the clock’s timekeeping. The individual periods, swing-duration patterns and motion charts show how that behaviour develops within the impulse cycle. Use “Compare with earlier window” when you want to investigate a historical change.</p>'
      : `<h3>Changes from the earlier reference</h3><p>These checks compare a period with earlier readings at the same position in the cycle. Flagged measurements remain in the analysis.</p>${pattern}${fullSummary}${halfSummary}<p>Use the complete-cycle hourly rate below to assess sustained gain or loss. The operating log records when the case was opened or the rating weights were changed.</p>`;
    const methods=d.reference?.enabled===false?'':`<details><summary>Flag counts and calculation details</summary><p>Full-period flags occur in ${fullRecur} of ${fullSessions.size} comparable recordings after the reference. Half-period checks cover ${fmt(halfRows,0)} periods in ${halfSessions.size} recordings, with flags in ${halfRecur}. The ${fmt(unique.length,0)} affected periods form ${fmt(episodes,0)} clusters of consecutive flagged periods. A single intervention can produce several clusters.</p><p>Each reference is a frozen median at the same mechanical phase or acquisition direction. Its threshold is the larger of the 99.9th percentile of absolute reference differences and six scaled MAD. Scaled MAD is 1.4826 times the median absolute difference. Each phase needs at least 30 reference readings. Full-period and half-period thresholds are calculated separately.</p><p>The additional follow-up check averages the next three periods and compares that average with the sum of the two half-period thresholds. It crossed this broad threshold after ${fmt(follow,0)} of ${fmt(followed.length,0)} affected periods with follow-up data. This short check has limited sensitivity to smaller sustained changes.</p><p>${fmt(referenceFlags,0)} additional full/half flags lie inside the reference window and are included only in the full register.</p>${table}</details>`;
    box.innerHTML=`<p class="ob-context">${fmt(valid,0)} of ${fmt(count,0)} recorded periods eligible.</p>${findings}${methods}<details><summary>Reading the time history</summary><p>The phase history includes every eligible aligned full period. Its five-minute summaries retain the measured extremes. The raw overview samples source rows and can miss brief changes. Inspect individual period records to see their order.</p></details>`;
  }
  function setPhase(phase) {
    state.phase=phase;
    const url=new URL(location.href);
    if(phase==='')url.searchParams.delete('phase');else url.searchParams.set('phase',phase);
    try{history.replaceState(null,'',url);}catch{}
  }
  function mechanicalPhase(row) {
    const phase=num(row.phase);
    return row.impulse_aligned!==false&&Number.isInteger(phase)&&phase>=0&&phase<15?phase:null;
  }
  const phaseChoices = rows => [...new Set(rows.map(mechanicalPhase))].filter(phase=>phase!==null).sort((a,b)=>a-b);
  function updatePhasePicker(phases, canFilter=phases.length>1) {
    const selector=$('#ob-phase');
    const options=`<option value="">All ${phases.length===15?'15 ':''}phases</option>`+phases.map(p=>`<option value="${p}">Phase ${p}</option>`).join('');
    if(selector.innerHTML!==options)selector.innerHTML=options;
    if(state.phase!==''&&(!canFilter||!phases.includes(Number(state.phase))))setPhase('');
    selector.value=state.phase;
    $('#ob-phase-control').hidden=!canFilter;
    $('#ob-clear-phase').hidden=state.phase==='';
  }
  function renderGeneral() {
    const events = scopeEvents();
    const parts = selectedParts();
    const availableMetrics = metrics.filter(([key]) => data().reference?.enabled !== false || !key.includes('residual'));
    $('#general-content').innerHTML = `<div class="ob-explorer">
      <h3>Time history</h3><p>Explore the selected time span, then choose a point or use “View period” in the event register to open a focused two-minute window and its source evidence.</p>
      <div class="ob-controls"><label id="ob-metric-control">Measurement<select id="ob-metric">${availableMetrics.map(([k,l,u])=>`<option value="${k}">${esc(l)} (${u})</option>`).join('')}</select></label><label>Time-series detail<select id="ob-mode">${state.hasPhase?'<option value="phase">Mechanical phase history · all eligible full periods</option>':''}<option value="overview">Raw measurements · evenly sampled overview</option><option value="individual">Time history · every row in window</option></select></label><label id="ob-side-control">Swing direction labels<select id="ob-side-mode"><option value="aligned">Aligned tick / tock · mechanical phase</option><option value="recorded">Recorded tick / tock · acquisition order</option></select></label><button id="ob-reset" class="ob-full-span">Full span · ${state.scope==='all'?'all recordings':esc(label(state.scope))}</button></div>
      <div id="ob-phase-controls" class="ob-controls ob-phase-controls"><label id="ob-phase-control">Mechanical period position<select id="ob-phase"></select></label><button id="ob-clear-phase">Restore all phases</button><label id="ob-phase-layout-control">Phase layout<select id="ob-phase-layout"><option value="overlay">Overlay</option><option value="facets">Side by side</option></select></label><label id="ob-phase-resolution-control">Phase resolution<select id="ob-phase-resolution"><option value="five">Five minutes</option><option value="weekly" title="Requires measurements in at least two UTC weeks in this window">Weekly</option></select></label><label id="ob-phase-scale-control">Vertical scale<select id="ob-phase-scale"><option value="central">Central 99%</option><option value="full">Full measured range</option></select></label></div><p id="ob-phase-context" class="ob-hint"></p><p id="ob-side-context" class="ob-hint"></p><div class="ob-controls"><label>From (UTC)<input id="ob-from" type="datetime-local" step="1"></label><label>To (UTC)<input id="ob-to" type="datetime-local" step="1"></label><button id="ob-window">Apply window</button><button id="ob-zoom-in">Zoom in ×2</button><button id="ob-zoom-out">Zoom out ×2</button><button id="ob-load-focused">Load every row around selected period</button></div>
      <p id="ob-plot-status" role="status" aria-live="polite"></p><canvas id="ob-plot" height="350" tabindex="0" aria-label="Continuous time series. Select points with the pointer, or choose source rows with the record controls below."></canvas><div id="ob-phase-facets" hidden></div><p class="ob-hint">Hover for a value or click to inspect its source record. Missing or invalid values interrupt the trace. Single measurements use recording colours from the key; raw overlays label each component on the plot.</p><div id="ob-tooltip" class="ob-tooltip" role="status"></div>${window.REVIEW.scopes?.[state.scope]?.historyExports||''}<details class="ob-sampling"><summary>Raw overview sample counts by session</summary><ul>${selectedParts().map(p=>`<li>${esc(label(p.id))}: ${fmt(overview(p).length,0)} sampled of ${fmt(p.rows,0)} recorded source rows</li>`).join('')}</ul></details>
      <div class="ob-controls"><label id="ob-part-control"${parts.length===1?' hidden':''}>Recording<select id="ob-part">${parts.map(p=>`<option value="${esc(p.id)}">${esc(label(p.id))}</option>`).join('')}</select></label><label>Source row<input id="ob-row" type="number" min="1" step="1" placeholder="Any recorded source row"></label><button id="ob-go">Inspect row</button><button id="ob-prev">← Previous period</button><button id="ob-next">Next period →</button></div>
      <p id="ob-selection-status" role="status" aria-live="polite">No focused period selected. The time history shows the full selected span.</p><div id="ob-record" tabindex="-1" aria-live="polite"><p class="ob-empty">Choose any source row, plotted point or event. Source records load on demand from the local report folder.</p></div>
      <h3>Event register</h3><p id="ob-event-count">${fmt(events.length,0)} events in this scope.</p><p class="ob-hint">Automatic timing flags come from the fixed-reference screening rules. Operating-log entries are human observations, shown separately in the log. Excluded measurements failed eligibility checks and are hidden here by default; enable the audit view to inspect them. Repeated flags are retained. The register does not claim to detect every disturbance.</p><div class="ob-controls"><label id="ob-event-type-control">Event type<select id="ob-event-type"></select></label><label class="ob-audit"><input id="ob-event-audit" type="checkbox"> Include excluded measurements (audit)</label><label>Search events<input id="ob-event-search" type="search" placeholder="Label, detail, session, sequence…"></label></div><div id="ob-events"></div><div class="ob-controls"><button id="ob-event-prev">← Previous events</button><span id="ob-event-page"></span><button id="ob-event-next">Next events →</button></div>
    </div>`;
    $('#ob-metric').value = state.metric;
    $('#ob-mode').value = state.mode;
    const changePhase = phase => { setPhase(phase); updateWindow(); };
    $('#ob-phase').onchange=e=>changePhase(e.target.value);
    $('#ob-clear-phase').onclick=()=>changePhase('');
    $('#ob-phase-scale').value=state.phaseScale;
    $('#ob-phase-scale').onchange=e=>{state.phaseScale=e.target.value;draw();};
    $('#ob-phase-layout').value=state.phaseLayout;
    $('#ob-phase-layout').onchange=e=>{state.phaseLayout=e.target.value;draw();};
    $('#ob-phase-resolution').value=state.phaseResolution;
    $('#ob-phase-resolution').onchange=e=>{state.phaseResolution=e.target.value;draw();};
    $('#ob-side-mode').value=state.sideMode;
    $('#ob-side-mode').onchange=e=>{state.sideMode=e.target.value;draw();};
    $('#ob-part').value = state.part;
    $('#ob-metric').onchange = e => { state.metric = e.target.value; draw(); };
    $('#ob-mode').onchange = e => { state.mode = e.target.value; updateWindow(); };
    $('#ob-window').onclick = () => { const a=Date.parse($('#ob-from').value+'Z'), b=Date.parse($('#ob-to').value+'Z'); if(!Number.isFinite(a)||!Number.isFinite(b)||a>=b){ $('#ob-plot-status').textContent='Choose a valid UTC start earlier than the end.'; return; } state.start=a; state.end=b; updateWindow(); };
    $('#ob-reset').onclick = () => { state.inspectToken++;state.record=null;state.focusEvent=null;$('#ob-selection-status').textContent='No focused period selected. The time history shows the full selected span.';$('#ob-record').innerHTML='<p class="ob-empty">Choose a source row, plotted point or event to inspect a focused period.</p>';$('#ob-row').value='';$('#ob-tooltip').textContent='';renderEvents();state.start=state.min; state.end=state.max; state.mode=state.hasPhase?'phase':'overview'; $('#ob-mode').value=state.mode; updateWindow(); };
    $('#ob-zoom-in').onclick = () => zoom(.5);
    $('#ob-zoom-out').onclick = () => zoom(2);
    $('#ob-load-focused').onclick = () => { const center=state.record ? stamp(state.record) : (state.start+state.end)/2; state.start=Math.max(state.min,center-60000);state.end=Math.min(state.max,center+60000);state.mode='individual';$('#ob-mode').value=state.mode;updateWindow(); };
    $('#ob-go').onclick = () => inspect($('#ob-part').value, Number($('#ob-row').value));
    $('#ob-row').onkeydown = e => { if(e.key==='Enter') $('#ob-go').click(); };
    $('#ob-prev').onclick = () => adjacent(-1);
    $('#ob-next').onclick = () => adjacent(1);
    $('#ob-event-audit').onchange = $('#ob-event-type').onchange = $('#ob-event-search').oninput = () => { state.eventPage=0; renderEvents(); };
    $('#ob-event-prev').onclick = () => {state.eventPage--; renderEvents();};
    $('#ob-event-next').onclick = () => {state.eventPage++; renderEvents();};
    $('#ob-plot').onmousemove = e => pointAt(e,false);
    $('#ob-plot').onclick = e => pointAt(e,true);
    renderEvents(); updateWindow();
    if($('#ob-inspect-representative'))$('#ob-inspect-representative').onclick=()=>viewEvent(state.representative);
    if($('#ob-opposing'))$('#ob-opposing').onclick=()=>{state.metric='residual_overlay';$('#ob-metric').value=state.metric;viewEvent(state.opposing);};
  }
  function scopeEvents() { return arr(data().events).filter(e=>state.scope==='all'||e.part_id===state.scope).slice().sort((a,b)=>stamp(a)-stamp(b)); }
  function renderEvents() {
    const query=$('#ob-event-search').value.toLowerCase(), audit=$('#ob-event-audit').checked, selector=$('#ob-event-type');
    const type=!audit&&selector.value==='excluded'?'':selector.value;
    const all=scopeEvents();
    const types=[...new Set(all.map(e=>e.type))].filter(v=>audit||v!=='excluded').sort();
    $('#ob-event-type-control').hidden=types.length<2;
    selector.innerHTML='<option value="">All event types</option>'+types.map(v=>`<option value="${esc(v)}">${esc(eventType(v))}</option>`).join('');
    selector.value=types.length>=2&&types.includes(type)?type:'';
    const rows=all.filter(e=>(audit||e.type!=='excluded')&&(!selector.value||e.type===selector.value)&&(!query||JSON.stringify(e).toLowerCase().includes(query)));
    const size=10, pages=Math.max(1,Math.ceil(rows.length/size)); state.eventPage=Math.max(0,Math.min(pages-1,state.eventPage));
    $('#ob-event-count').textContent=`${fmt(all.length,0)} total events in this scope; ${fmt(rows.length,0)} match the current filters (${audit?'audit includes excluded measurements':'excluded measurements hidden'}).`;
    $('#ob-events').innerHTML=rows.length ? `<div class="ob-table-scroll"><table><thead><tr><th>UTC</th><th>Recording / row</th><th>Type</th><th>Observation</th><th>Inspect</th></tr></thead><tbody>${rows.slice(state.eventPage*size,(state.eventPage+1)*size).map((e,i)=>`<tr class="${state.focusEvent===e.id?'ob-event-selected':''}"><td>${esc(time(e.utc))}</td><td>${esc(label(e.part_id))}<br>row ${esc(e.source_row)} · seq ${esc(e.seq)}</td><td>${esc(eventType(e.type))}<br><small>${esc(e.severity)}</small></td><td><strong>${esc(e.label)}</strong>${eventSideLabels(e)?`<br><small>${esc(eventSideLabels(e))}</small>`:''}</td><td><button data-event="${state.eventPage*size+i}" aria-pressed="${state.focusEvent===e.id}" aria-label="View source row ${esc(e.source_row)} in ${esc(label(e.part_id))}">${state.focusEvent===e.id?'Viewing period ↑':'View period ↑'}</button></td></tr>`).join('')}</tbody></table></div>` : '<p>No events match these filters.</p>';
    $('#ob-events').querySelectorAll('[data-event]').forEach(b=>b.onclick=()=>viewEvent(rows[Number(b.dataset.event)]));
    $('#ob-event-page').textContent=`Page ${state.eventPage+1} of ${pages}`;
    $('#ob-event-prev').disabled=state.eventPage===0; $('#ob-event-next').disabled=state.eventPage>=pages-1;
  }
  function viewEvent(e) { if(!e)return; setPhase('');state.focusEvent=e.id;renderEvents();inspect(e.part_id,e.source_row,true);if(Number.isFinite(stamp(e))){state.start=stamp(e)-60000;state.end=stamp(e)+60000;state.mode='individual';$('#ob-mode').value=state.mode;updateWindow();} }
  function zoom(f) { const mid=(state.start+state.end)/2, half=(state.end-state.start)*f/2;state.start=Math.max(state.min,mid-half);state.end=Math.min(state.max,mid+half);updateWindow(); }
  const inputTime = ms => new Date(ms).toISOString().slice(0,19);
  async function updateWindow() {
    const active=state;
    const token=++state.windowToken;
    $('#ob-from').value=inputTime(state.start); $('#ob-to').value=inputTime(state.end);
    state.displayMode=state.mode;

    const phaseMode=state.mode==='phase';
    $('#ob-metric-control').hidden=phaseMode;
    $('#ob-side-control').hidden=true;
    $('#ob-side-context').textContent='';
    $('#ob-phase-context').textContent=phaseMode?'Phase history uses the median and measured range of eligible aligned full periods in each bin.':state.hasPhase?'':'No eligible mechanically aligned full periods in this scope. Raw measurements are available.';
    $('#ob-phase-context').hidden=!$('#ob-phase-context').textContent;
    if(!phaseMode){
      for(const control of ['layout','resolution','scale'])$('#ob-phase-'+control+'-control').hidden=true;
    }
    if(state.mode==='phase'){state.plotRows=[];draw();return;}
    if(state.mode==='individual') {
      const chunks=selectedParts().flatMap(p=>arr(p.chunks).filter(c=>millis(c.end_utc)>=state.start && millis(c.start_utc)<=state.end).map(c=>[p,c]));
      if(chunks.length>24){state.plotRows=selectedParts().flatMap(p=>overview(p).map(r=>({...r,part_id:p.id}))).filter(r=>stamp(r)>=state.start&&stamp(r)<=state.end);state.displayMode='overview';draw(true);$('#ob-plot-status').textContent=`Overview shown for this wide window (${fmt(state.plotRows.length,0)} evenly sampled rows). Loading every row would exceed the window limit. Zoom in, narrow the UTC dates, or use “Load every row around selected period” to inspect a two-minute window.`;return;}
      state.plotRows=[];
      draw(true);
      $('#ob-plot-status').textContent=`Loading ${chunks.length} local source chunk(s)…`;
      try { const loaded=await Promise.all(chunks.map(([p,c])=>loadChunk(p,c))); if(state!==active||token!==state.windowToken)return;state.plotRows=loaded.flat().filter(r=>stamp(r)>=state.start&&stamp(r)<=state.end);draw(); }
      catch(err){if(state===active&&token===state.windowToken)$('#ob-plot-status').textContent=`Source window could not be loaded: ${err.message}. Keep the companion source folder beside this report.`;}
    } else {state.plotRows=selectedParts().flatMap(p=>overview(p).map(r=>({...r,part_id:p.id}))).filter(r=>stamp(r)>=state.start&&stamp(r)<=state.end);draw();}
  }
  async function loadChunk(p,c) {
    const key=c.id || c.url;
    if(cache.has(key))return cache.get(key);
    if(loading.has(key))return loading.get(key);
    const promise=(async()=>{
      let payload=c.data || (c.rows && Array.isArray(c.rows) ? c : null);
      if(!payload && c.script_id)payload=JSON.parse(document.getElementById(c.script_id).textContent);
      if(!payload){
        if(!c.url)throw new Error('Chunk has no local source URL');
        await new Promise((resolve,reject)=>{const s=document.createElement('script');s.src=c.url;s.onload=()=>{s.remove?.();resolve();};s.onerror=()=>{s.remove?.();reject(new Error(`Missing source chunk ${c.url}`));};document.head.appendChild(s);});
        payload=window.POOLED_CHUNKS?.[key] || window.POOLED_CHUNKS?.[c.url];
      }
      if(!payload)throw new Error(`Source chunk ${key} did not register`);
      const rows=arr(payload.rows).map(r=>({... (Array.isArray(r) ? Object.fromEntries(payload.columns.map((k,i)=>[k,r[i]])) : r),part_id:p.id}));
      rows.sort((a,b)=>Number(a.source_row)-Number(b.source_row));
      if(window.POOLED_CHUNKS)delete window.POOLED_CHUNKS[key];
      cache.set(key,rows);
      if(cache.size>8)cache.delete(cache.keys().next().value);
      return rows;
    })(); loading.set(key,promise);try{return await promise;}finally{loading.delete(key);}
  }
  async function inspect(partId, sourceRow, focus=false) {
    const active=state;
    const p=partById(partId); if(!p)return;
    $('#ob-record').innerHTML='<p role="status">Loading original source record…</p>';
    const token=++state.inspectToken;
    try {
      let chunks=arr(p.chunks).filter(c=>Number(c.first_source_row ?? c.start_row)<=sourceRow&&Number(c.last_source_row ?? c.end_row)>=sourceRow);
      if(!chunks.length && arr(p.chunks).some(c=>c.first_source_row==null))chunks=arr(p.chunks); // Compatibility with metadata lacking row bounds.
      let found;
      for(const c of chunks){const rows=await loadChunk(p,c); found=rows.find(r=>Number(r.source_row)===Number(sourceRow));if(found)break;}
      if(state!==active||token!==state.inspectToken)return;
      if(!found){$('#ob-record').innerHTML=`<p>No recorded period has source row ${esc(sourceRow)} in ${esc(label(partId))}. Check the row number and session.</p>`;return;}
      state.record=found;$('#ob-selection-status').textContent=`Focused period: ${rowLabel(found)} · ${time(found.utc)}. The dashed marker locates it in the time history; the source evidence appears below.`;$('#ob-part').value=partId;$('#ob-row').value=sourceRow;
      const related=scopeEvents().filter(e=>e.part_id===partId&&Number(e.source_row)===Number(sourceRow));
      const prefer=['utc','source_row','seq','valid','epoch','phase','period_error_us','tick_half_error_us','tock_half_error_us','tick_residual_us','tock_residual_us','full_residual_us','tick_speed_mm_s','tock_speed_mm_s'];
      const keys=[...prefer.filter(k=>k in found),...Object.keys(found).filter(k=>!prefer.includes(k)&&k!=='part_id')];
      const halfDetails=`<h4>Chronological source swings</h4><p class="ob-hint">Swing UTC values associate source receipt records; they are not optical-edge UTC. Timing reference: <strong>${esc(found.timing_reference || 'exit')}</strong>. Full period: ${fmt(found.full_period_ms)} ms; full error: ${fmt(found.period_error_us)} µs.</p><div class="ob-table-scroll"><table><thead><tr><th>Recorded swing / aligned swing / mechanical phase / receipt UTC</th><th>Source row / sequence</th><th>Open (ms)</th><th>Blocked (ms)</th><th>Swing error (µs)</th><th>Phase residual (µs)</th></tr></thead><tbody>${['tick','tock'].sort((a,b)=>Number(found[a+'_source_sequence'])-Number(found[b+'_source_sequence'])||Number(found[a+'_source_row'])-Number(found[b+'_source_row'])).map(side=>`<tr><td>Recorded ${side} · ${alignedSource(found,'tick')?'aligned '+(alignedSource(found,'tick')===side?'tick':'tock'):'aligned unavailable'} · ${found.impulse_aligned===true ? 'phase '+esc(found[side+'_phase30']) : 'phase unavailable'}<br>${esc(time(found[side+'_utc']))}</td><td>${esc(found[side+'_source_row'])} / ${esc(found[side+'_source_sequence'])}</td><td>${fmt(found[side+'_open_ms'])}</td><td>${fmt(found[side+'_blocked_ms'])}</td><td>${fmt(found[side+'_half_error_us'])}</td><td>${fmt(found[side+'_residual_us'])}</td></tr>`).join('')}</tbody></table></div>`;
      const eventDetails=related.length?`<div class="ob-table-scroll"><table><thead><tr><th>Flag</th><th>Screen residual / threshold (µs)</th><th>Full residual (µs)</th><th>Cancellation</th><th>Next three periods (µs)</th><th>Balanced cycle residual (µs)</th></tr></thead><tbody>${related.map(e=>`<tr><td>${esc(e.label)}${eventSideLabels(e)?`<br>${esc(eventSideLabels(e))}`:''}<br><small>${esc(e.detail)}</small></td><td>${fmt(e.residual_us)} / ${fmt(e.threshold_us)}</td><td>${fmt(e.full_residual_us)}</td><td>${num(e.cancellation_fraction)===null?'—':fmt(100*Number(e.cancellation_fraction),1)+'%'}</td><td>${fmt(e.follow_through_us)}</td><td>${fmt(e.cycle_residual_us)}</td></tr>`).join('')}</tbody></table></div>`:'';
      $('#ob-record').innerHTML=`<h3>Focused period · source record · ${esc(rowLabel(found))}</h3><p>${esc(time(found.utc))}. ${found.valid===false || found.valid===0 ? '<strong>Flagged invalid: do not treat derived values as validated measurements.</strong>' : 'Validity and provenance are shown with the complete record below.'}</p>${eventDetails}${halfDetails}<p>Full period comparison: midpoint ${fmt(found.midpoint_full_ms,6)} ms; exit ${fmt(found.exit_full_ms,6)} ms. The complete fields retain both raw and PPS-calibrated intervals.</p>${found.acquisition_pair_valid===true?`<p>Acquisition-order pair on source row ${esc(found.source_row)}: tick ${fmt(found.acquisition_tick_half_ms,5)} ms, tock ${fmt(found.acquisition_tock_half_ms,5)} ms, full ${fmt(found.acquisition_full_ms,5)} ms.</p>`:''}<details><summary>Complete recorded and derived fields (${keys.length})</summary><dl class="ob-fields">${keys.map(k=>`<div><dt>${esc(k)}</dt><dd>${esc(found[k]===null?'unavailable':typeof found[k]==='object'?JSON.stringify(found[k]):found[k])}</dd></div>`).join('')}</dl></details>`;
      draw();if(focus){$('#ob-record').focus?.({preventScroll:true});$('#ob-record').scrollIntoView?.({behavior:'smooth',block:'start'});}
    }catch(err){if(state===active&&token===state.inspectToken)$('#ob-record').innerHTML=`<p>Could not read this record: ${esc(err.message)}. Keep the report and its companion files together.</p>`;}
  }
  async function adjacent(direction) {
    const r=state.record;if(!r){$('#ob-record').innerHTML='<p>Select a source row first, then navigate to adjacent recorded periods.</p>';return;}
    const p=partById(r.part_id), chunks=arr(p.chunks);let ci=chunks.findIndex(c=>Number(c.first_source_row??c.start_row)<=Number(r.source_row)&&Number(c.last_source_row??c.end_row)>=Number(r.source_row));
    if(ci<0)ci=chunks.findIndex(c=>arr(cache.get(c.id||c.url)).some(x=>Number(x.source_row)===Number(r.source_row)));
    if(ci<0)return;
    const active=state,audit=$('#ob-event-audit').checked;
    try {
      let rows=await loadChunk(p,chunks[ci]), ri=rows.findIndex(x=>Number(x.source_row)===Number(r.source_row))+direction;
      while(ci>=0&&ci<chunks.length){
        while(ri>=0&&ri<rows.length){const next=rows[ri];if(audit||next.valid===true||next.valid===1){if(state===active)return inspect(p.id,next.source_row);return;}ri+=direction;}
        ci+=direction;if(ci<0||ci>=chunks.length)break;
        rows=await loadChunk(p,chunks[ci]);if(state!==active)return;ri=direction>0?0:rows.length-1;
      }
      if(state===active)$('#ob-record').insertAdjacentHTML('beforeend',`<p role="status">Reached the boundary of this session${audit?'':' with no further eligible periods'}. Choose another session to continue.</p>`);
    }catch(err){if(state===active)$('#ob-record').insertAdjacentHTML('beforeend',`<p>${esc(err.message)}</p>`);}
  }
  const colours=['#197b7c','#b45a20','#6d58a5','#b84568','#4c7742','#477baf','#8a6c21'];
  function plotMetrics() {
    const overlay={residual_overlay:['full_residual_us','tick_residual_us','tock_residual_us'],half_overlay:['period_error_us','tick_half_error_us','tock_half_error_us'],blocked_overlay:['tick_blocked_ms','tock_blocked_ms'],open_overlay:['tick_open_ms','tock_open_ms']};
    return overlay[state.metric] || [state.metric];
  }
  const seriesLabel = k => {const text=metrics.find(m=>m[0]===k)?.[1] || k.replace(/_/g,' ');return sideMetric(k)?`${state.displaySideMode==='aligned'?'Aligned':'Recorded'} ${text[0].toLowerCase()+text.slice(1)}`:text;};
  function draw(keepStatus=false) {
    if(state.displayMode==='phase'){drawPhaseHistory();return;}
    const canvas=$('#ob-plot');if(!canvas)return;
    canvas.hidden=false;
    $('#ob-phase-facets').hidden=true;
    for(const row of state.plotRows)state.rawPhases.add(mechanicalPhase(row));
    const rawPhases=[...state.rawPhases].filter(phase=>phase!==null).sort((a,b)=>a-b);
    const canFilter=rawPhases.length>0&&state.rawPhases.size>1;
    updatePhasePicker(rawPhases,canFilter);
    $('#ob-phase-controls').hidden=!canFilter;
    canvas.onmousemove=e=>pointAt(e,false);
    canvas.onclick=e=>pointAt(e,true);
    const rect=canvas.getBoundingClientRect(), width=Math.max(320,rect.width),height=350,dpr=window.devicePixelRatio||1;
    canvas.width=width*dpr;canvas.height=height*dpr;const ctx=canvas.getContext('2d');ctx.scale(dpr,dpr);
    const metric=metrics.find(m=>m[0]===state.metric),rows=arr(state.plotRows).filter(phaseMatches).slice().sort((a,b)=>stamp(a)-stamp(b));
    const series=plotMetrics(), sides=series.map(sideMetric).filter(Boolean);
    const eligible=rows.filter(r=>r.valid!==false&&r.valid!==0&&Number.isFinite(stamp(r)));
    const canAlign=sides.length>0&&eligible.some(row=>sides.some(side=>alignedValue(row,side)!==null));
    state.displaySideMode=canAlign?(state.sideMode||'aligned'):'recorded';
    $('#ob-side-control').hidden=!canAlign;
    $('#ob-side-mode').value=state.displaySideMode;
    const valid=eligible.filter(r=>series.some(k=>plottedValue(r,k)!==null));
    const l=76,r=20,t=25,b=55,pw=width-l-r,ph=height-t-b;
    let low=Infinity,high=-Infinity;for(const row of valid)for(const key of series){const v=plottedValue(row,key);if(v!==null){low=Math.min(low,v);high=Math.max(high,v);}}if(!valid.length){low=-1;high=1;}const pad=(high-low)*.08||1;low-=pad;high+=pad;
    const x=ms=>l+(ms-state.start)/(state.end-state.start)*pw,y=v=>t+(high-v)/(high-low)*ph;
    ctx.fillStyle='#fff';ctx.fillRect(0,0,width,height);ctx.font='12px system-ui';ctx.textAlign='right';
    for(let i=0;i<=4;i++){const v=low+(high-low)*i/4,yy=y(v);ctx.strokeStyle='#e4e9e9';ctx.beginPath();ctx.moveTo(l,yy);ctx.lineTo(width-r,yy);ctx.stroke();ctx.fillStyle='#526465';ctx.fillText(fmt(v,2),l-9,yy+4);}
    ctx.textAlign='center';for(let i=0;i<=4;i++){const ms=state.start+(state.end-state.start)*i/4,xx=x(ms);ctx.fillStyle='#526465';const d=new Date(ms);ctx.fillText(d.toISOString().slice(5,10),xx,height-30);ctx.fillText(d.toISOString().slice(11,19),xx,height-14);}
    ctx.textAlign='left';ctx.fillStyle='#263d3e';ctx.fillText(`${series.length===1?seriesLabel(state.metric):metric?.[1]} (${metric?.[2]}) · UTC`,l,15);
    state.drawPoints=[];
    for(const p of selectedParts())for(const [si,key] of series.entries()){
      const colour=series.length>1?colours[si]:(window.REVIEW.sessionColours?.[p.id] || window.REVIEW.sessionColours?.[p.session] || colours[arr(data().parts).findIndex(q=>q.id===p.id)%colours.length]), pr=rows.filter(r=>r.part_id===p.id);ctx.strokeStyle=colour;ctx.fillStyle=colour;ctx.lineWidth=1.2;ctx.beginPath();let prev=null;
      const points=[];
      for(const row of pr){const value=plottedValue(row,key),ts=stamp(row);if(value===null||row.valid===false||row.valid===0||!Number.isFinite(ts)){prev=null;continue;}const xx=x(ts),yy=y(value);if(state.displayMode==='individual'&&prev&&Number(row.seq)===Number(prev.row.seq)+1&&row.epoch===prev.row.epoch&&!row.continuity_boundary&&row.regime===prev.row.regime&&ts>=prev.ts&&ts-prev.ts<10000)ctx.lineTo(xx,yy);else ctx.moveTo(xx,yy);prev={ts,row};const point={x:xx,y:yy,row,key,value};points.push(point);state.drawPoints.push(point);}ctx.stroke();
      for(const point of points){ctx.beginPath();ctx.arc(point.x,point.y,state.displayMode==='overview'?1.5:2,0,Math.PI*2);ctx.fill();}
    }
    if(series.length>1){ctx.textAlign='left';let xx=l;for(const [si,key]of series.entries()){ctx.fillStyle=colours[si];ctx.fillRect(xx,t+2,9,9);ctx.fillText(seriesLabel(key),xx+14,t+11);xx+=series.length===3?pw/3:pw/2;}}
    if(state.record){const xx=x(stamp(state.record));if(xx>=l&&xx<=width-r){ctx.strokeStyle='#152f30';ctx.setLineDash([4,4]);ctx.beginPath();ctx.moveTo(xx,t);ctx.lineTo(xx,height-b);ctx.stroke();ctx.setLineDash([]);}}
    const sideContext=$('#ob-side-context');
    sideContext.textContent=!sides.length?'':state.displaySideMode==='aligned'?'Aligned tick / tock follows saved mechanical phase: even = tick, odd = tock. Unanchored swing measurements are omitted.':canAlign?'Recorded tick / tock preserves acquisition order, which may swap relative to mechanical phase after a restart.':'No aligned swing values are available in this view. Tick / tock follows recorded acquisition order.';
    sideContext.hidden=!sideContext.textContent;
    if(!keepStatus)$('#ob-plot-status').textContent=`${state.displayMode==='overview'?'Evenly sampled time history':'Every-row time history'} · ${fmt(rows.length,0)} rows in window, ${fmt(valid.length,0)} rows with usable values. ${state.displayMode==='overview'?'Up to 2,500 evenly spaced source rows per recording, including endpoints: raw measurements, no averages. This window filters the fixed selection; brief changes may fall between points. Load every row for detail.':'Every row from the selected window is loaded; lines only join consecutive sequences in the same epoch and regime.'} ${series.length>1?'Overlay colours identify components, while separate session traces remain unjoined. Overlay uses the same source-record UTC association for each component; half timestamps are not measured optical-edge UTC.':''}`;
  }
  const countPeriods = points => points.reduce((n,q)=>n+q.count,0);
  function canUseCentralScale(samples,count) {
    const first=samples[0]?.min_us;
    return count>=200&&samples.some(bin=>bin.min_us!==first||bin.max_us!==first)&&samples.reduce((n,bin)=>n+(bin.values_us?.length||0),0)===count;
  }
  function phaseHistoryScale(points, samples, count) {
    let low=Infinity, high=-Infinity;
    for(const bin of points){
      low=Math.min(low,bin.min_us);
      high=Math.max(high,bin.max_us);
    }
    if(!count)return {low:-1,high:1};
    if(state.phaseScale==='central'&&canUseCentralScale(samples,count)){
      const values=new Float64Array(count);
      let offset=0;
      for(const bin of samples){values.set(bin.values_us,offset);offset+=bin.count;}
      values.sort();
      const quantile=p=>{
        const index=(count-1)*p, left=Math.floor(index);
        return values[left]+(values[left+1]-values[left])*(index-left);
      };
      const centralLow=quantile(.005), centralHigh=quantile(.995);
      if(centralLow<centralHigh){
        const first=values.findIndex(value=>value>=centralLow);
        const last=values.findLastIndex(value=>value<=centralHigh);
        return {low:centralLow,high:centralHigh,below:first,above:count-1-last,central:true};
      }
    }
    const pad=(high-low)*.08||1;
    return {low:low-pad,high:high+pad};
  }
  function drawPhaseHistory() {
    const canvas=$('#ob-plot');if(!canvas)return;
    const history=data().phase_history, parts=phaseParts(), fiveSeconds=history.bin_seconds||300;
    const intersects=(q, seconds)=>q.bin_utc*1000<=state.end&&(q.bin_utc+seconds)*1000>state.start;
    const scopePoints=parts.flatMap(p=>phasePoints(p));
    const scopePhases=phaseChoices(scopePoints);
    updatePhasePicker(scopePhases);
    const five=scopePoints.filter(phaseMatches);
    const weekly=history.weekly;
    const weeks=weekly?parts.flatMap(p=>phasePoints(p,true).filter(q=>phaseMatches(q)&&intersects(q,weekly.bin_seconds))):[];
    const weekStarts=new Set(weeks.map(q=>q.bin_utc));
    const canUseWeek=weekStarts.size>=2;
    const resolution=$('#ob-phase-resolution');
    $('#ob-phase-resolution-control').hidden=!canUseWeek;
    if(!canUseWeek)state.phaseResolution='five';
    resolution.value=state.phaseResolution;
    const useWeek=state.phaseResolution==='weekly';
    const binSeconds=useWeek?weekly.bin_seconds:fiveSeconds;
    const points=useWeek?weeks:five.filter(q=>intersects(q,fiveSeconds));
    // The five-minute values partition the same Monday UTC bins. Reuse them for
    // the weekly scale without a second copy of all the individual values.
    const samples=useWeek?five.filter(q=>weekStarts.has(Math.floor((q.bin_utc-weekly.origin)/binSeconds)*binSeconds+weekly.origin)):points;
    const phases=phaseChoices(points);
    const hasLayoutChoice=phases.length>1;
    $('#ob-phase-layout-control').hidden=!hasLayoutChoice;
    const facets=$('#ob-phase-facets'), sideBySide=hasLayoutChoice&&state.phaseLayout==='facets';
    canvas.hidden=sideBySide;
    facets.hidden=!sideBySide;
    const count=countPeriods(points);
    const hasScaleChoice=sideBySide?phases.some(phase=>canUseCentralScale(samples.filter(q=>q.phase===phase),countPeriods(points.filter(q=>q.phase===phase)))):canUseCentralScale(samples,count);
    $('#ob-phase-scale-control').hidden=!hasScaleChoice;
    $('#ob-phase-controls').hidden=scopePhases.length<2&&!canUseWeek&&!hasLayoutChoice&&!hasScaleChoice;
    let scales;
    if(sideBySide){
      facets.innerHTML=phases.map(phase=>`<canvas class="ob-phase-facet" data-phase="${phase}" aria-label="Mechanical phase ${phase} full-period error in microseconds. Click points to inspect source records."></canvas>`).join('');
      scales=[...facets.querySelectorAll('canvas')].map((panel,i)=>{
        const phase=phases[i];
        return drawPhasePanel(panel,parts,points.filter(q=>q.phase===phase),samples.filter(q=>q.phase===phase),binSeconds,phase,true);
      });
    }else{
      scales=[drawPhasePanel(canvas,parts,points,samples,binSeconds,state.phase===''?null:Number(state.phase),false)];
    }
    const covered=new Set(parts.filter(p=>p.points?.length).map(p=>p.id)),missing=selectedParts().filter(p=>!covered.has(p.id));
    const coverage=missing.length?' '+missing.map(p=>label(p.id)).join(', ')+' has no eligible aligned phase history; use a raw mode to inspect its measurements.':'';
    const clipped=scales.filter(scale=>scale.central);
    const below=clipped.reduce((n,scale)=>n+scale.below,0),above=clipped.reduce((n,scale)=>n+scale.above,0);
    const scale=clipped.length?`${sideBySide?'Central 99% within each supported phase.':'Central 99% of eligible periods in those bins.'} ${fmt(below,0)} below and ${fmt(above,0)} above. Triangles open the furthest off-scale source row on each side of a bin.`:'Full measured range.';
    $('#ob-side-context').hidden=false;
    $('#ob-side-context').textContent=`${sideBySide?'Each phase has its own vertical scale and shares the time axis. ':''}${state.scope==='all'?'Pooled traces use recording colours from the report key.':'Each mechanical phase has its own colour.'} Lines join adjacent bins within a continuous run.${useWeek?' Weekly bins start on Monday at 00:00 UTC.':''}`;
    const phaseLabel=state.phase!==''?'phase '+state.phase:scopePhases.length===1?'phase '+scopePhases[0]:scopePhases.length===15?'all 15 phases':'all available phases';
    $('#ob-plot-status').textContent=`Mechanical phase history · ${fmt(count,0)} eligible full periods in ${fmt(points.length,0)} complete bins touching the window · ${phaseLabel} · ${useWeek?'weekly':'five-minute'} bins. ${scale}${coverage}`;
  }
  function drawPhasePanel(canvas,parts,points,samples,binSeconds,phase,facet) {
    const width=canvas.getBoundingClientRect().width||320,height=facet?215:350,dpr=window.devicePixelRatio||1;
    canvas.width=width*dpr;canvas.height=height*dpr;const ctx=canvas.getContext('2d');ctx.scale(dpr,dpr);
    const l=facet?62:76,r=facet?28:34,t=facet?27:40,b=facet?48:55,pw=width-l-r,ph=height-t-b;
    const count=countPeriods(points);
    const scale=phaseHistoryScale(points,samples,count), {low,high}=scale;
    const x=ms=>l+(ms-state.start)/(state.end-state.start)*pw,y=v=>t+(high-v)/(high-low)*ph;
    const visibleY=value=>y(Math.max(low,Math.min(high,value)));
    ctx.fillStyle='#fff';ctx.fillRect(0,0,width,height);ctx.font='12px system-ui';ctx.textAlign='right';
    for(let i=0;i<=4;i++){const v=low+(high-low)*i/4,yy=y(v);ctx.strokeStyle='#e4e9e9';ctx.beginPath();ctx.moveTo(l,yy);ctx.lineTo(width-r,yy);ctx.stroke();ctx.fillStyle='#526465';ctx.fillText(fmt(v,2),l-9,yy+4);}
    const ticks=facet?2:4;
    ctx.textAlign='center';for(let i=0;i<=ticks;i++){const ms=state.start+(state.end-state.start)*i/ticks,xx=x(ms),d=new Date(ms);ctx.fillStyle='#526465';ctx.fillText(d.toISOString().slice(5,10),xx,height-28);ctx.fillText(d.toISOString().slice(11,19),xx,height-12);}
    ctx.textAlign='left';ctx.fillStyle='#263d3e';ctx.fillText(facet?`Phase ${phase} · µs`: `Period error (µs) · ${phase===null?'all mechanical phases':'mechanical phase '+phase} · UTC`,l,15);
    if(!facet){
      if(state.scope!=='all'&&phase===null){for(let p=0;p<15;p++){ctx.fillStyle=`hsl(${p*24},65%,${p%2?38:46}%)`;ctx.fillText(String(p),l+p*pw/15,31);}}else ctx.fillText('Bin median and measured range',l,31);
    }
    if(!count){ctx.textAlign='center';ctx.fillText('No measurements in this window',l+pw/2,t+ph/2);}
    const drawPoints=[];
    const bySeries=new Map();
    for(const q of points){
      const key=`${q.part_id}:${q.phase}:${q.epoch}:${q.run}`;
      if(!bySeries.has(key))bySeries.set(key,[]);
      bySeries.get(key).push(q);
    }
    const flagPoints=[];
    ctx.save();ctx.beginPath();ctx.rect(l,t,pw,ph);ctx.clip();
    for(const series of bySeries.values()){
      const part=parts.find(p=>p.id===series[0].part_id), phase=series[0].phase;
      series.sort((a,b)=>a.bin_utc-b.bin_utc);
      const colour=state.scope==='all'?(window.REVIEW.sessionColours?.[part.id]||window.REVIEW.sessionColours?.[part.session]||colours[parts.indexOf(part)%colours.length]):`hsl(${phase*24},65%,${phase%2?38:46}%)`;ctx.strokeStyle=colour;ctx.fillStyle=colour;ctx.lineWidth=1.3;let prev;
      ctx.beginPath();for(const q of series){const xx=x(millis(q.median_utc)),yy=y(Number(q.median_us));if(prev&&q.bin_utc-prev.bin_utc===binSeconds)ctx.lineTo(xx,yy);else ctx.moveTo(xx,yy);prev=q;}ctx.stroke();
      for(const q of series){
        const xx=x(millis(q.median_utc));
        if(q.max_us>=low&&q.min_us<=high){
          ctx.globalAlpha=.23;ctx.beginPath();ctx.moveTo(xx,visibleY(q.min_us));ctx.lineTo(xx,visibleY(q.max_us));ctx.stroke();ctx.globalAlpha=1;
        }
        for(const kind of ['min','max','median']){
          const value=q[kind+'_us'];
          const outside=value<low?'below':value>high?'above':'';
          if(outside&&kind==='median')continue;
          const row={part_id:q.part_id,source_row:q[kind+'_source_row'],seq:q[kind+'_seq'],utc:q[kind+'_utc']};
          const px=x(millis(row.utc));
          if(!outside&&(px<l||px>width-r))continue;
          const point={x:px,y:y(value),row,key:'period_error_us',value,summary:()=>{
            const prefix=outside?`Off-scale ${outside} · `:kind==='median'&&num(q.median_observed_us)!==null&&q.median_observed_us!==value?`Interpolated median; supporting observed value ${fmt(q.median_observed_us)} µs · `:'';
            return `${prefix}${label(q.part_id)} · phase ${q.phase} · ${kind} ${fmt(value)} µs · ${time(row.utc)} · source row ${row.source_row} · bin contains ${fmt(q.count,0)} eligible full periods (min ${fmt(q.min_us)}, median ${fmt(q.median_us)}, max ${fmt(q.max_us)} µs)`;
          }};
          if(outside){
            // Only the furthest actual observation at each end of a bin gets a marker.
            if((outside==='above'&&kind==='max')||(outside==='below'&&kind==='min')){
              point.x=Math.max(l+5,Math.min(width-r-5,px));
              point.y=outside==='above'?t+5:t+ph-5;
              point.offScale=true;
              flagPoints.push({point,direction:outside==='above'?-1:1});
            }
          }else{
            ctx.beginPath();ctx.arc(px,point.y,kind==='median'?2.5:1.4,0,Math.PI*2);ctx.fill();drawPoints.push(point);
          }
        }
      }
    }
    ctx.restore();
    ctx.fillStyle='#8b3525';
    for(const {point,direction} of flagPoints){
      ctx.beginPath();ctx.moveTo(point.x,point.y+direction*4);
      ctx.lineTo(point.x-4,point.y-direction*3);ctx.lineTo(point.x+4,point.y-direction*3);ctx.closePath();ctx.fill();
      drawPoints.push(point);
    }
    if(state.record){const xx=x(stamp(state.record));if(xx>=l&&xx<=width-r){ctx.strokeStyle='#152f30';ctx.setLineDash([4,4]);ctx.beginPath();ctx.moveTo(xx,t);ctx.lineTo(xx,height-b);ctx.stroke();ctx.setLineDash([]);}}
    canvas.onmousemove=e=>pointAt(e,false,drawPoints);
    canvas.onclick=e=>pointAt(e,true,drawPoints);
    return scale;
  }
  function pointAt(e,select,points=state.drawPoints) {const rect=e.currentTarget.getBoundingClientRect(),xx=e.clientX-rect.left,yy=e.clientY-rect.top;let best=null,dist=Infinity;for(const p of arr(points)){const distance=(p.x-xx)**2+(p.y-yy)**2,d=p.offScale&&distance<=25?distance-25:distance;if(d<dist){dist=d;best=p;}}if(!best||dist>225){$('#ob-tooltip').textContent='';return;}if(best.summary){$('#ob-tooltip').textContent=best.summary();if(select)inspect(best.row.part_id,best.row.source_row);return;}const m=metrics.find(m=>m[0]===state.metric);$('#ob-tooltip').textContent=`${time(best.row.utc)} · ${rowLabel(best.row)} · ${seriesLabel(best.key)} ${fmt(best.value)} ${m[2]}`;if(select)inspect(best.row.part_id,best.row.source_row);}
  window.showObservations = function(scope='all', options={}) {
    if(!window.REVIEW?.observations || !$('#assessment-content') || !$('#general-content'))return;
    generation++;
    const parts=arr(data().parts).filter(p=>scope==='all'||p.id===scope), times=parts.flatMap(p=>[millis(p.start_utc),millis(p.end_utc),...overview(p).map(stamp),...arr(p.chunks).flatMap(c=>[millis(c.start_utc),millis(c.end_utc)])]).filter(Number.isFinite);
    const min=times.length?times.reduce((a,b)=>Math.min(a,b),Infinity):Date.now(),max=times.length?times.reduce((a,b)=>Math.max(a,b),-Infinity):min+1000;
    const rawPhases=new Set(parts.flatMap(overview).map(mechanicalPhase));
    const historyParts=arr(data().phase_history?.parts).filter(p=>scope==='all'||p.id===scope),hasPhase=historyParts.some(p=>p.points?.length);
    const phaseParam=String(options.phase ?? new URL(location.href).searchParams.get('phase') ?? ''),phase=/^(?:[0-9]|1[0-4])$/.test(phaseParam)?phaseParam:'';
    const modes=hasPhase?['phase','overview','individual']:['overview','individual'];
    const mode=modes.includes(options.mode)?options.mode:modes[0];
    state={phase,scope,hasPhase,rawPhases,phaseScale:'central',phaseLayout:'overlay',phaseResolution:'five',sideMode:null,part:parts[0]?.id,metric:'period_error_us',mode,start:min,end:Math.max(max,min+1000),min,max:Math.max(max,min+1000),eventPage:0,windowToken:0,inspectToken:0,plotRows:[],generation};
    if(!parts.length){$('#assessment-content').innerHTML='<p>No period measurements are available in this scope. Its PPS and recording-quality evidence is shown in the corresponding sections.</p>';$('#general-content').innerHTML='<p>Individual period and swing exploration is unavailable for this PPS-only scope.</p>';return;}
    renderAssessment();renderGeneral();
  };
  window.resetObservationCache = function() { state=null; generation++;cache.clear();loading.clear(); };
  window.addEventListener('resize',()=>{if(state)draw();});
})();
