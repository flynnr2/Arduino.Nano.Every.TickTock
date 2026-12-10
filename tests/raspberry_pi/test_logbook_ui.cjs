'use strict';
// Real browser entry/settings logic with a small DOM and API double; no packages needed.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const {webcrypto}=require('node:crypto');
class Element {
 constructor(tag='div',id=''){this.tagName=tag.toUpperCase();this.id=id;this.value='';this.initialValue='';this.hidden=false;this.disabled=false;this.dataset={};this.children=[];this.textContent='';this.open=false;this.listeners={};}
 append(...children){this.children.push(...children);}
 replaceChildren(...children){this.children=children;}
 setAttribute(name,value){this[name]=value;}
 addEventListener(name,handler){this.listeners[name]=handler;}
 focus(){} scrollIntoView(){} click(){this.onclick?.();}
 querySelectorAll(selector){return Object.values(elements).filter(e=>selector==='[data-lb-task]'?e.dataset.lbTask:selector==='[data-lb-default]'?e.dataset.lbDefault:false);}
 reset(){for(const el of Object.values(elements))if(el.entryControl)el.value=el.initialValue;}
 set innerHTML(html){
  this.html=html;const formStart=html.indexOf('<form id="lb-form"'),formEnd=html.indexOf('</form>',formStart);
  for(const match of html.matchAll(/<(input|select|textarea|button|form|section|details|span|small|p|dl|label|div|fieldset|strong|h3)\b([^>]*)>/g)){
   const attrs=match[2],id=attrs.match(/\bid="([^"]+)"/)?.[1];if(!id)continue;
   const e=elements[id]=new Element(match[1],id);e.hidden=/\bhidden\b/.test(attrs);e.entryControl=match.index>formStart&&match.index<formEnd;
   const task=attrs.match(/data-lb-task="([^"]+)"/)?.[1],def=attrs.match(/data-lb-default="([^"]+)"/)?.[1];if(task)e.dataset.lbTask=task;if(def)e.dataset.lbDefault=def;
   if(match[1]==='select'){const rest=html.slice(match.index,html.indexOf('</select>',match.index));e.value=rest.match(/<option value="([^"]*)"/)?.[1]??rest.match(/<option[^>]*>([^<]*)/)?.[1]??'';e.initialValue=e.value;}
  }
 }
}
const elements={'operator-logbook':new Element('details','operator-logbook'),'tab-history':new Element(),'chart-axis':new Element(),'history-charts':new Element()};
const store=new Map(),calls=[],events=[],intervals=[],listeners={};let failNext=false;let geoCalls=0;let id=0;
const window={isSecureContext:true,crypto:webcrypto,addEventListener:(name,fn)=>listeners[name]=fn,observatoryHistory:{render(){},zoom(...range){window.lastZoom=range;},points:[],data:{}}};
const context=vm.createContext({window,document:{getElementById:id=>elements[id],createElement:tag=>new Element(tag)},localStorage:{getItem:key=>store.get(key)??null,setItem:(key,value)=>store.set(key,value)},navigator:{geolocation:{getCurrentPosition(ok){geoCalls++;ok({coords:{latitude:51.5,longitude:-.1,accuracy:12},timestamp:Date.parse('2026-11-10T12:00:00Z')});}}},fetch:async(url,options)=>{
 const body=options.body?JSON.parse(options.body):null;calls.push({url,options,body});
 if(url==='/api/logbook/context')return {ok:true,json:async()=>({defaults:{station:'Test browser',operator:'',ip:'192.0.2.5',browser:'Synthetic browser',location:null},observed:{ip:'192.0.2.5',browser:'Synthetic browser'}})};
 if(!body)return {ok:true,json:async()=>({events:[...events],state:{case:{value:'closed'}},intervals})};
 if(failNext){failNext=false;throw Error('Connection interrupted');}
 const event={id:options.method==='PATCH'?url.split('/').at(-1):`event-${++id}`,source:'manual',recorded_at:'2026-11-10T12:00:00Z',...body,occurred_at:body.occurred_at==='now'?'2026-11-10T12:00:00Z':body.occurred_at,revision:options.method==='PATCH'?body.revision+1:1};events.unshift(event);return {ok:true,json:async()=>({event})};
},Intl,Date,URLSearchParams,TextEncoder,Uint32Array,console});
vm.runInContext(fs.readFileSync(path.resolve(__dirname,'../../Raspberry.Pi/pendulum_pi/static/logbook.js'),'utf8'),context);
const el=id=>elements[`lb-${id}`],flush=()=>new Promise(resolve=>setImmediate(resolve)),submit=()=>el('form').onsubmit({preventDefault(){}});
(async()=>{
 await flush();assert.equal(geoCalls,0,'Location never requested on load');assert.equal(el('type').value,'note');assert.equal(el('when').value,'now');assert.equal(el('form').hidden,false);
 assert.match(el('summary').textContent,/Case closed/);assert.doesNotMatch(el('summary').textContent,/object Object/);
 el('setting-operator').value='Operator A';el('settings-form').onsubmit({preventDefault(){}});
 el('note').value='Synthetic observation';await submit();
 let post=calls.find(c=>c.options.method==='POST');assert.equal(post.body.attribution.operator,'Operator A');assert.ok(post.body.client_id);assert.equal(el('type').value,'note');assert.equal(el('note').value,'');assert.equal(el('form').hidden,false);
 el('note').value='Retry observation';failNext=true;await submit();let failed=calls.at(-1);assert.match(el('result').textContent,/Not saved/);assert.equal(el('note').value,'Retry observation');await submit();let retried=calls.filter(c=>c.options.method==='POST').at(-1);assert.equal(failed.body.client_id,retried.body.client_id,'Network retries retain idempotency key');
 el('locate').onclick();assert.equal(geoCalls,1);el('settings-form').onsubmit({preventDefault(){}});el('note').value='Located';await submit();post=calls.filter(c=>c.options.method==='POST').at(-1);assert.equal(post.body.attribution.location.accuracy,12);
 el('latitude').value='52';el('latitude').oninput();el('settings-form').onsubmit({preventDefault(){}});el('note').value='Manual';await submit();post=calls.filter(c=>c.options.method==='POST').at(-1);assert.equal(post.body.attribution.location.source,'manual');assert.equal(post.body.attribution.location.accuracy,undefined);
 el('clear-location').onclick();el('settings-form').onsubmit({preventDefault(){}});el('type').value='rating';el('type').onchange();el('change').value='Quarter turn upwards';el('when').value='other';el('date').value='2026-07-10T12:00:00';await submit();post=calls.filter(c=>c.options.method==='POST').at(-1);assert.equal(post.body.occurred_at,'2026-07-10T11:00:00.000Z','London summer time independent of machine timezone');assert.equal(post.body.attribution.location,null);assert.equal(post.body.details.change,'Quarter turn upwards');
 el('when').value='other';el('date').value='2026-03-29T01:30:00';el('note').value='Impossible local time';await submit();assert.match(el('result').textContent,/does not exist/);assert.equal(el('save').disabled,false);el('cancel').onclick();assert.equal(el('when').value,'now');assert.equal(el('setting-operator').value,'Operator A');
 el('type').value='coa';el('type').onchange();el('service-reason').value='Scheduled inspection';el('task-oil').value='Deferred';el('task-oil').onchange();assert.equal(el('deferred').required,true);el('deferred').value='Await correct oil; inspect next week';await submit();post=calls.filter(c=>c.options.method==='POST').at(-1);assert.equal(post.body.details.checklist.oil,'Deferred');assert.match(post.body.details.deferred,/correct oil/);
 el('edit').onclick();assert.equal(el('correction-reason').required,true);el('correction-reason').value='Correct service description';await submit();const patch=calls.find(c=>c.options.method==='PATCH');assert.equal(patch.body.attribution,undefined);assert.equal(patch.body.client_id,undefined);assert.equal(patch.body.editor.operator,'Operator A');assert.ok(patch.body.revision);assert.equal(patch.body.correction_reason,'Correct service description');
 el('type').value='disruption';el('end').value='2026-11-10T13:00:00';el('type').value='note';el('note').value='No stale end';await submit();post=calls.filter(c=>c.options.method==='POST').at(-1);assert.equal(post.body.end_at,null);
 el('note').value='Preserve draft';el('form').oninput();assert.equal(el('edit').disabled,true,'Cannot discard unsaved draft by correcting another event');el('cancel').onclick();assert.equal(el('edit').disabled,false);
 el('certainty').value='Bounded';el('certainty').onchange();el('bound-lower').value='2026-11-10T11:00:00';el('bound-upper').value='2026-11-10T12:00:00';el('bound-upper').onchange();el('note').value='Bounded observation';await submit();post=calls.filter(c=>c.options.method==='POST').at(-1);assert.equal(post.body.occurred_at,'2026-11-10T11:30:00.000Z');assert.equal(post.body.details.time_bounds.lower,'2026-11-10T11:00:00.000Z');
 events.unshift({id:'automatic-event',type:'capture-gap',source:'automatic',source_key:'acquisition:test',occurred_at:'2026-11-10T10:00:00Z',recorded_at:'2026-11-10T10:00:00Z',title:'Recording interrupted',time_certainty:'observed',notes:'Detection facts',details:{capture_stale:true},revision:1});await window.observatoryLogbook.refresh();el('events').children[0].onclick();el('edit').onclick();assert.equal(el('facts').hidden,true);assert.equal(el('facts').disabled,true);el('note').value='Operator annotation';el('correction-reason').value='Reviewed acquisition gap';el('assessment-status').value='Uncertain';await submit();const review=calls.filter(c=>c.options.method==='PATCH').at(-1);assert.deepEqual(Object.keys(review.body).sort(),['assessment','correction_reason','editor','notes','related_ids','revision'].sort());assert.equal(review.body.notes,'Operator annotation');
 intervals.push({event_id:post.body.client_id,start:'2026-11-10T10:00:00Z',end:null});await window.observatoryLogbook.refresh();let fills=0,dots=0,diamonds=0;window.observatoryLogbook.draw({save(){},restore(){},fillRect(){fills++;},setLineDash(){},beginPath(){},moveTo(){},lineTo(){},stroke(){},arc(){dots++;},closePath(){diamonds++;},fill(){}},{domain:[Date.parse('2026-11-10T09:00:00Z')/1000,Date.parse('2026-11-10T13:00:00Z')/1000],x:v=>v,top:10,bottom:20,height:200});assert.ok(fills>=2,'Intervals and bounded uncertainty are shaded');assert.ok(dots>0);assert.ok(diamonds>0,'Automatic source uses a distinct marker shape');
 el('cancel').onclick();el('related-choice').value='automatic-event';el('related-add').onclick();assert.equal(el('related').value,'automatic-event');assert.match(el('related-draft').children[0].children[0].textContent,/Recording interrupted/);el('note').value='Linked observation';await submit();post=calls.filter(c=>c.options.method==='POST').at(-1);assert.deepEqual(post.body.related_ids,['automatic-event']);assert.match(el('selected-related').children[1].textContent,/Recording interrupted/);el('selected-related').children[1].onclick();await flush();assert.equal(el('selected-title').textContent,'Recording interrupted');
 console.log('Logbook UI: settings, location provenance, Save/Cancel, retry, London time, rating, COA and correction checks passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
