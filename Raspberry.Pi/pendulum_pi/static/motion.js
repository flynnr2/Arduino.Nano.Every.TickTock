"use strict";
class PendulumMotion {
 constructor(){this.el=id=>document.getElementById(id);}
 update(motion,stale,timebase){
  const invalid=Boolean(stale || motion?.stale),ready=Boolean(motion?.available&&!invalid);
  let geometry='';
  if(motion?.model){
   const path=motion.effective_path_mm, radius=motion.pivot_to_beam_mm;
   const legacy=motion.model==='optical_motion_3.79mm_1242mm_v1';
   const length=value=>value.toLocaleString(undefined,{maximumFractionDigits:3})+' mm';
   if(motion.model==='optical_motion_geometry_unavailable')geometry='Optical calibration history is unavailable.';
   else geometry=Number.isFinite(path)?`${legacy?'Legacy provisional geometry · ':''}Blocked travel ${length(path)} · ${Number.isFinite(radius)?`pivot to beam ${length(radius)}`:'set the pivot-to-beam distance for angle estimates'}.`
    :'Set effective blocked travel under Configuration → Optical geometry to estimate speed.';
  }
  this.el('motion-geometry').textContent=geometry;
  this.el('cycle-geometry').textContent=geometry;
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
