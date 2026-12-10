'use strict';
// The overview renders existing prepared motion estimates without cycle analysis.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const directory=path.resolve(__dirname,'../../Raspberry.Pi/pendulum_pi/static');
const html=fs.readFileSync(path.join(directory,'index.html'),'utf8'),elements={};
const context=vm.createContext({document:{getElementById:id=>{assert(html.includes(`id="${id}"`));return elements[id]||={textContent:''};}}});
vm.runInContext(fs.readFileSync(path.join(directory,'motion.js'),'utf8')+'\nglobalThis.Motion=PendulumMotion;',context);
const motion=new context.Motion(),data={available:true,count:300,learning:false,latest:{tick_velocity_mm_s:160,tock_velocity_mm_s:161,tick_amplitude_deg:2.35,tock_amplitude_deg:2.37},mean:{tick_velocity_mm_s:162,tock_velocity_mm_s:163,tick_amplitude_deg:2.38,tock_amplitude_deg:2.39}};
motion.update(data,false,'PPS');
assert.equal(elements['motion-tick-velocity'].textContent,'160.0 mm/s');
assert.equal(elements['motion-tock-mean-amplitude'].textContent,'2.39°');
assert.match(elements['motion-mean-note'].textContent,/300\/300 fresh periods/);
motion.update(data,false,'HOLDOVER');assert.match(elements['motion-state'].textContent,/PPS holdover/);
motion.update({...data,stale:true},false,'PPS');assert.equal(elements['motion-tick-velocity'].textContent,'Stale');
motion.update(undefined,false,'WAIT');assert.equal(elements['motion-tick-velocity'].textContent,'—');
motion.update({...data,count:1,learning:true},false,'PPS');assert.match(elements['motion-mean-note'].textContent,/1\/300.*filling window/);
assert(!html.includes('motion-cycle-chart'));
console.log('PASS: motion means, latest values, filling, holdover and staleness.');
