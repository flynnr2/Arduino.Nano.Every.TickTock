"use strict";
class PendulumMotion {
 constructor(){this.el=id=>document.getElementById(id);}
 update(motion,stale,timebase){
  const invalid=Boolean(stale || motion?.stale),ready=Boolean(motion?.available&&!invalid);
  this.el('motion-state').textContent=invalid?'Stale':!ready?'Waiting':`${timebase==='HOLDOVER'?'PPS holdover':'PPS calibrated'} · estimated`;
  for(const side of ['tick','tock'])for(const [metric,key,digits,unit] of [['velocity','velocity_mm_s',1,' mm/s'],['amplitude','amplitude_deg',2,'°']]){
   for(const [prefix,source] of [['',motion?.latest],['mean-',motion?.mean]]){
    const value=ready?source?.[`${side}_${key}`]:null;
    this.el(`motion-${side}-${prefix}${metric}`).textContent=invalid?'Stale':Number.isFinite(value)?value.toFixed(digits)+unit:'—';
   }
  }
  this.el('motion-mean-note').textContent=ready?`300-period means · ${motion.count}/300 fresh periods${motion.learning?' · filling window':''}.`:'Waiting for fresh calibrated crossings.';
 }
}
