(()=>{
  const data=JSON.parse(document.getElementById('plot-data').textContent);
  const el=id=>document.getElementById(id), section=el('section'), view=el('view'), basis=el('basis');
  const interval=el('interval'), compare=el('compare'), focus=el('focus'), shape=el('shape'), chart=el('chart');
  const colors=['#307c94','#bd6a34'], width=1100, height=690;
  const names={pair_speed_mm_s:'Pair average (mm/s)',speed_difference_mm_s:'Tick − tock (mm/s)',
    pair_speed_pct:'Pair average − cycle mean (%)',speed_difference_pct:'(Tick − tock) / cycle mean (%)',
    pair_speed_residual_pct:'Pair average residual (percentage points)',speed_difference_residual_pct:'Difference residual (percentage points)'};
  const option=(value,label)=>{const o=document.createElement('option');o.value=value;o.textContent=label;return o;};
  data.runs.forEach(r=>section.append(option(r.pair_run,`Section ${r.pair_run} · ${r.cycles.toLocaleString()} cycles · days ${(r.start_s/86400).toFixed(3)}–${(r.end_s/86400).toFixed(3)}`)));
  section.value=data.default_run;
  if(data.tail) basis.append(option('residual',`Residual to pairs ${data.tail[0]}–${data.tail[1]}`));
  if(data.distributions) view.append(option('distribution','Split box / violin distributions'));
  for(let p=0;p<15;p++) focus.append(option(p,`Pair ${p} across elapsed intervals`));
  const rows=name=>(data[name]||[]).filter(r=>r.pair_run===Number(section.value));
  const metrics=()=>basis.value==='absolute'?['pair_speed_mm_s','speed_difference_mm_s']:
    basis.value==='residual'?['pair_speed_residual_pct','speed_difference_residual_pct']:['pair_speed_pct','speed_difference_pct'];
  const fmt=v=>Number(v).toLocaleString(undefined,{maximumSignificantDigits:5});
  const valid=v=>v!==null&&Number.isFinite(v);
  let svg='';
  const line=(x1,y1,x2,y2,c='#c5cdd2',w=1)=>{svg+=`<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${c}" stroke-width="${w}"/>`;};
  const text=(x,y,t,size=12,anchor='start')=>{svg+=`<text x="${x}" y="${y}" font-size="${size}" text-anchor="${anchor}" fill="#334650">${t}</text>`;};
  const title=t=>`<title>${t}</title>`;
  function range(values){
    const a=values.filter(valid);if(!a.length)return [-1,1];
    let lo=Math.min(...a),hi=Math.max(...a),pad=(hi-lo)*.08||Math.max(Math.abs(lo)*.01,1e-6);
    return [lo-pad,hi+pad];
  }
  function panel(index,label,domain,xdomain,xlabel,ticks){
    const left=105,right=width-40,top=45+index*320,bottom=top+245;
    const x=v=>left+(v-xdomain[0])/(xdomain[1]-xdomain[0])*(right-left);
    const y=v=>bottom-(v-domain[0])/(domain[1]-domain[0])*(bottom-top);
    text(left,top-15,label,15);
    for(let j=0;j<=4;j++){const v=domain[0]+j*(domain[1]-domain[0])/4;line(left,y(v),right,y(v),'#e4e8eb');text(left-9,y(v)+4,fmt(v),11,'end');}
    line(left,top,left,bottom);line(left,bottom,right,bottom);
    const xticks=ticks||Array.from({length:6},(_,i)=>[xdomain[0]+i*(xdomain[1]-xdomain[0])/5,null]);
    xticks.forEach(([v,label])=>text(x(v),bottom+20,label===null?fmt(v):label,11,'middle'));
    text((left+right)/2,bottom+43,xlabel,12,'middle');
    return {x,y,left,right,top,bottom};
  }
  function path(points,color,dash=''){
    const good=points.filter(p=>p.every(valid));if(!good.length)return;
    svg+=`<polyline fill="none" stroke="${color}" stroke-width="1.8" stroke-dasharray="${dash}" points="${good.map(p=>p.join(',')).join(' ')}"/>`;
  }
  function profile(){
    const selected=interval.value==='all'?rows('phase'):rows('evolution').filter(r=>r.time_bin===Number(interval.value));
    const overlay=compare.value==='none'?[]:compare.value==='all'?rows('phase'):rows('evolution').filter(r=>r.time_bin===Number(compare.value));
    metrics().forEach((metric,i)=>{
      const g=selected.filter(r=>r.metric===metric).sort((a,b)=>a.phase-b.phase);
      const other=overlay.filter(r=>r.metric===metric).sort((a,b)=>a.phase-b.phase);
      const p=panel(i,names[metric],range(g.concat(other).flatMap(r=>[r.p05,r.p95])),[-.5,14.5],'Adjacent pair phase',Array.from({length:15},(_,j)=>[j,j]));
      path(other.map(r=>[p.x(r.phase),p.y(r.mean)]),'#697982','6 4');
      if(other.length) text(p.right,p.top-15,'Dashed grey: comparison mean',11,'end');
      path(g.map(r=>[p.x(r.phase),p.y(r.mean)]),colors[i]);
      g.forEach(r=>{
        svg+=`<g>${title(`Pair ${r.phase}; n=${r.count}; mean=${fmt(r.mean)}; median=${fmt(r.median)}; observed p05–p95=${fmt(r.p05)}–${fmt(r.p95)}`)}`;
        line(p.x(r.phase),p.y(r.p05),p.x(r.phase),p.y(r.p95),colors[i],3);
        svg+=`<circle cx="${p.x(r.phase)}" cy="${p.y(r.mean)}" r="3.5" fill="${colors[i]}"/>`;
        line(p.x(r.phase)-6,p.y(r.median),p.x(r.phase)+6,p.y(r.median),'#202a32',2);svg+='</g>';
      });
    });
  }
  function evolution(){
    metrics().forEach((metric,i)=>{
      const g=rows('evolution').filter(r=>r.metric===metric), bins=g.map(r=>r.time_bin), lo=Math.min(...bins),hi=Math.max(...bins);
      const seconds=g[0].bin_seconds,limit=Math.max(...g.map(r=>Math.abs(r.mean)),1e-9);
      const p=panel(i,names[metric]+` · colour −${fmt(limit)} to +${fmt(limit)}`,[-.5,14.5],
        [lo*seconds/86400,(hi+1)*seconds/86400],'Observed elapsed days');
      g.forEach(r=>{
        const intensity=Math.min(1,Math.abs(r.mean)/limit),base=r.mean>=0?[180,44,48]:[42,91,155];
        const color=base.map(v=>Math.round(255+(v-255)*intensity));
        const x=p.x(r.bin_start_s/86400),x2=p.x(r.bin_end_s/86400),y=p.y(r.phase+.5),y2=p.y(r.phase-.5);
        svg+=`<rect x="${x}" y="${y}" width="${x2-x}" height="${y2-y}" fill="rgb(${color.join(',')})">${title(`Pair ${r.phase}; n=${r.count}; mean=${fmt(r.mean)}`)}</rect>`;
      });
    });
  }
  function asymmetry(){
    const g=rows('timeline'), xdomain=range(g.map(r=>r.time_s/86400));
    [['blocked_difference_s',1e6,'Tick − tock blocked (µs)'],['blocked_difference_fraction',100,'Difference / mean blocked (%)']].forEach(([metric,scale,label],i)=>{
      const p=panel(i,label,range(g.map(r=>r[metric]*scale)),xdomain,'Observed elapsed days');
      path(g.map(r=>[p.x(r.time_s/86400),p.y(r[metric]*scale)]),colors[i]);
      g.forEach(r=>{svg+=`<circle cx="${p.x(r.time_s/86400)}" cy="${p.y(r[metric]*scale)}" r="4" fill="${colors[i]}">${title(`${r.cycles} cycles; mean blocked=${fmt(r.blocked_mean_s*1000)} ms; difference=${fmt(r.blocked_difference_s*1e6)} µs; fractional=${fmt(r.blocked_difference_fraction*100)}%`)}</circle>`;});
    });
  }
  function distribution(){
    const all=rows('distributions'), compare=focus.value!=='all', phase=Number(focus.value);
    metrics().forEach((metric,i)=>{
      const population=all.filter(r=>r.metric===metric&&(!compare||r.phase===phase));
      const g=population.filter(r=>compare?r.split_bin>=0:r.split_bin===Number(interval.value)).sort((a,b)=>compare?a.split_bin-b.split_bin:a.phase-b.phase);
      const xs=g.map((r,j)=>compare?j:r.phase), n=compare?g.length:15;
      const domain=range(population.flatMap(r=>{const grid=JSON.parse(r.density_grid);return [r.minimum,r.maximum,...(grid.length?[grid[0],grid[grid.length-1]]:[])];}));
      const p=panel(i,names[metric],domain,[-.5,Math.max(.5,n-.5)],compare?'Elapsed interval (hover for exposure)':'Adjacent pair phase',
        g.filter((_,j)=>n<=24||j%Math.ceil(n/24)===0).map((r,j)=>[compare?g.indexOf(r):r.phase,compare?r.split_bin:r.phase]));
      g.forEach((r,j)=>{
        const cx=p.x(xs[j]),step=(p.right-p.left)/n,bw=Math.min(22,step*.28);
        svg+=`<g>${title(`Pair ${r.phase}; interval ${r.split_bin}; n=${r.count}; outliers=${r.outliers}; median=${fmt(r.median)}; h=${fmt(r.bandwidth)}; density ${r.density_status}`)}`;
        const grid=JSON.parse(r.density_grid),density=JSON.parse(r.density),max=Math.max(...density);
        if(shape.value==='violin'&&density.length&&max>0){
          const pts=grid.map((v,k)=>[cx+bw*density[k]/max,p.y(v)]).concat(grid.map((v,k)=>[cx-bw*density[k]/max,p.y(v)]).reverse());
          svg+=`<polygon points="${pts.map(v=>v.join(',')).join(' ')}" fill="${colors[i]}" fill-opacity=".25"/>`;
        }
        const boxWidth=shape.value==='violin'?bw*.4:bw;
        line(cx,p.y(r.whisker_low),cx,p.y(r.whisker_high),colors[i]);
        [r.whisker_low,r.whisker_high].forEach(v=>line(cx-boxWidth/2,p.y(v),cx+boxWidth/2,p.y(v),colors[i]));
        svg+=`<rect x="${cx-boxWidth/2}" y="${p.y(r.q3)}" width="${boxWidth}" height="${Math.max(.8,p.y(r.q1)-p.y(r.q3))}" fill="${colors[i]}" fill-opacity=".35" stroke="${colors[i]}"/>`;
        line(cx-boxWidth/2,p.y(r.median),cx+boxWidth/2,p.y(r.median),'#202a32',2);svg+='</g>';
      });
    });
  }
  function updateIntervals(){
    const previous=interval.value,previousCompare=compare.value;interval.replaceChildren();compare.replaceChildren(option('none','No overlay'),option('all','Whole section'));
    const distributions=view.value==='distribution';
    interval.append(option(distributions?-1:'all','Whole section'));
    const bins=distributions?rows('splits'):rows('evolution').filter(r=>r.metric==='pair_speed_pct'&&r.phase===0);
    bins.forEach(r=>interval.append(option(distributions?r.split_bin:r.time_bin,
      `Interval ${distributions?r.split_bin:r.time_bin} · days ${((distributions?r.start_s:r.bin_start_s)/86400).toFixed(3)}–${((distributions?r.end_s:r.bin_end_s)/86400).toFixed(3)} · ${distributions?r.cycles:r.count} cycles`)));
    if(!distributions) bins.forEach(r=>compare.append(option(r.time_bin,`Interval ${r.time_bin} · days ${(r.bin_start_s/86400).toFixed(3)}–${(r.bin_end_s/86400).toFixed(3)} · ${r.count} cycles`)));
    if([...interval.options].some(o=>o.value===previous)) interval.value=previous;
    if([...compare.options].some(o=>o.value===previousCompare)) compare.value=previousCompare;
  }
  function draw(){
    const distributions=view.value==='distribution',asym=view.value==='asymmetry';
    el('shape-label').hidden=!distributions;el('phase-label').hidden=!distributions;
    el('compare-label').hidden=view.value!=='profile';
    el('interval-label').hidden=!['profile','distribution'].includes(view.value)||(distributions&&focus.value!=='all');
    basis.disabled=asym;
    svg=`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="Selected adjacent-pair diagnostic">`;
    ({profile,evolution,asymmetry,distribution}[view.value])();
    chart.innerHTML=svg+'</svg>';
    const run=rows('runs')[0];
    el('status').textContent=`Section ${run.pair_run}: ${run.cycles.toLocaleString()} complete cycles. `+
      (run.impulse_aligned?'Accepted impulse alignment; exact contact time unmeasured.':'Sequence-based phase; mechanical impulse position unassigned.')+
      (basis.value==='residual'&&!asym?` Per-cycle line removed on user-selected pairs ${data.tail[0]}–${data.tail[1]}.`:'');
  }
  section.addEventListener('change',()=>{updateIntervals();draw();});
  view.addEventListener('change',()=>{updateIntervals();draw();});
  [basis,interval,compare,focus,shape].forEach(control=>control.addEventListener('change',draw));
  updateIntervals();draw();
})()
