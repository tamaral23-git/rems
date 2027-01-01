// E5.2a: read-only historical conditional-response evidence, independent of
// the selected scientific history period (one rolling 28-day model).
const $=id=>document.getElementById(id);
const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n};
const number=x=>typeof x==='number'&&Number.isFinite(x);
const fmt=(x,n=2)=>number(x)?x.toFixed(n):'—';
const label=x=>({incremental_evidence:'Added skill',no_incremental_evidence:'No added skill',insufficient_evidence:'Insufficient'})[x]||'—';
const stateLabel=x=>({ready:'Latest model',starting:'Starting',training:'Model fitting',pending:'Awaiting current model',deferred:'Scientific processing busy',disabled:'Disabled',attention:'Model unavailable',stale:'Model stale',not_started:'Awaiting model',stopped:'Stopped'})[x]||'Unavailable';
const rooms=[['living_room','Living room','lv'],['bedroom','Bedroom','br']];
const time=x=>number(x)?new Date(x).toLocaleString('en-US',{timeZone:'Pacific/Saipan',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false})+' ChST':'—';
let status=null,loading=false,lastFetch=0,failed=false,trigger=null;
function note(p,text){p.append(el('p',text,'panel-note'))}
function metric(p,k,v){const row=el('div',undefined,'metric');row.append(el('span',k),el('span',String(v??'—')));p.append(row)}
function section(p,title){const d=el('section',undefined,'card forecast-detail');d.append(el('h3',title,'science-section-title'));p.append(d);return d}
function table(p,heads,rows){
 const wrap=el('div',undefined,'science-table-wrap');wrap.tabIndex=0;wrap.setAttribute('aria-label','Scrollable response model table');
 const t=el('table',undefined,'science-table'),head=el('thead'),tr=el('tr');
 for(const h of heads){const th=el('th',h);th.scope='col';tr.append(th)}head.append(tr);t.append(head);
 const body=el('tbody');for(const row of rows){const r=el('tr');for(const v of row)r.append(el('td',String(v??'—')));body.append(r)}t.append(body);wrap.append(t);p.append(wrap);
}
function render(){
 const report=status?.report;
 $('response-model-summary').textContent=(failed?'Model unavailable':stateLabel(status?.state))+(report?' · 1 h conditional · '+report.hours/24+' days · rev '+(report.objective_revision?.number??'—'):'');
 for(const [role,_,id] of rooms){
  const r=report?.rooms?.[role];
  $('response-model-'+id).textContent=r?String(r.matched_validation)+' / '+r.validation_windows:'—';
  $('response-model-'+id+'-status').textContent=label(r?.status);
 }
 if(!$('response-model-tip').hidden)renderTip();
}
export async function loadResponseModel({automatic=false,force=false}={}){
 if($('tab-analysis').hidden||document.hidden||loading)return;
 if(automatic&&!force&&Date.now()-lastFetch<55000)return;
 loading=true;lastFetch=Date.now();
 try{
  const res=await fetch('/api/response-model',{cache:'no-store'});
  if(!res.ok)throw Error('Response model unavailable');
  const next=await res.json();
  if(next.authority!=='observation_only'||typeof next.state!=='string')throw Error('Unexpected response model');
  status=next;failed=false;
 }catch(e){status=null;failed=true}
 finally{loading=false;render()}
}
function renderTip(){
 const t=$('response-model-tip');t.replaceChildren(el('strong','Conditional response evidence'));
 const r=status?.report;
 if(!r){note(t,failed?'Model unavailable':stateLabel(status?.state));return}
 note(t,'Historical 1 h tests · objective revision '+(r.objective_revision?.number??'—'));
 for(const [role,name] of rooms){const x=r.rooms[role];metric(t,name+' · eligible training',x.train_windows);metric(t,'Matched holdout',x.matched_validation+' / '+x.validation_windows);metric(t,'Temperature MAE',fmt(x.metrics.temperature_c.mae.equipment)+' °C');metric(t,'Moisture MAE',fmt(x.metrics.absolute_humidity_g_m3.mae.equipment)+' g/m³')}
 note(t,'Given measured equipment exposure; not a prospective forecast.');
}
function hideTip(){$('response-model-tip').hidden=true}
function showTip(e){const t=$('response-model-tip'),head=$('response-model-open');if($('response-model-drawer').open||!t.hidden)return;renderTip();t.hidden=false;const r=head.getBoundingClientRect();t.style.left=Math.max(8,Math.min((e?.clientX??r.right)+14,innerWidth-t.offsetWidth-8))+'px';t.style.top=Math.max(8,Math.min((e?.clientY??r.bottom)+14,innerHeight-t.offsetHeight-8))+'px'}
function disclosure(p,title){const d=el('details',undefined,'science-detail');d.append(el('summary',title));p.append(d);return d}
function open(){
 hideTip();const drawer=$('response-model-drawer');if(drawer.open)return;trigger=$('response-model-open');const p=$('response-model-body');p.replaceChildren();
 const r=status?.report;
 $('response-model-period').textContent=r?'1 h response · '+time(r.start_ms)+' – '+time(r.cutoff_ms)+' · Objective revision '+(r.objective_revision?.number??'—'):(failed?'Model unavailable':stateLabel(status?.state));
 if(!r){note(p,'No current response-model evidence. The existing forecast and device operations continue independently.')}
 else{
  note(p,'Retrospective tests given the equipment operation actually measured in the interval. These are not issued forecasts, causal effects, or operating recommendations.');
  for(const [role,name] of rooms){
   const q=r.rooms[role],s=section(p,name+' · '+label(q.status));
   metric(s,'Qualified training windows',q.train_windows);
   metric(s,'Matched calibration windows',q.matched_calibration+' / '+q.calibration_windows);
   metric(s,'Matched chronological holdout',q.matched_validation+' / '+q.validation_windows);
   metric(s,'Observed endpoints in objective / estimated',number(q.actual_in_objective_pct)&&number(q.estimated_in_objective_pct)?fmt(q.actual_in_objective_pct,1)+' % / '+fmt(q.estimated_in_objective_pct,1)+' %':'—');
   table(s,['Metric','Persistence MAE','Context MAE','Equipment MAE','Added skill vs context','80% band radius','Observed coverage'],
      [['Temperature (°C)',q.metrics.temperature_c],['Moisture (g/m³)',q.metrics.absolute_humidity_g_m3]].map(([name,x])=>[name,fmt(x.mae.persistence),fmt(x.mae.context),fmt(x.mae.equipment),number(x.skill_vs_context)?fmt(x.skill_vs_context*100,1)+' %':'—',fmt(x.interval_radius),number(x.empirical_coverage_pct)?fmt(x.empirical_coverage_pct,1)+' %':'—']));
   if(q.status==='insufficient_evidence')note(s,'Not enough qualified, comparable historical operation. No response estimate is promoted.');
   else if(q.status==='no_incremental_evidence')note(s,'The equipment-aware model has not met the minimum improvement over both comparison models for both quantities.');
   else note(s,'Historical incremental evidence present; prospective candidate assessment and safety gates are still required.');
   const bins=disclosure(s,'Observed operating regimes');
   note(bins,'Duty bins: LV fan / BR fan / compressor. Medians describe observed change, not causal effect. Energy is estimated by integrating power across observed meter intervals; room records may overlap.');
   table(bins,['Duty regime','Training windows','Days','Median ΔT/h (°C/h)','Median ΔAH/h (g/m³/h)','Power-integrated kWh','Est. cost','LV W / duty %','BR W / duty %','Frigidaire W / duty %'],q.regimes.map(x=>[x.operation_bin,x.windows,x.distinct_utc_days,fmt(x.median_observed_rates?.[0]),fmt(x.median_observed_rates?.[1]),fmt(x.mean_observed_kwh,3),number(x.estimated_cost_usd)?'$'+fmt(x.estimated_cost_usd):'—',x.mean_exposure.slice(0,2).map(y=>fmt(y,1)).join(' / '),x.mean_exposure.slice(2,4).map(y=>fmt(y,1)).join(' / '),x.mean_exposure.slice(4,6).map(y=>fmt(y,1)).join(' / ')]));
   const quality=disclosure(s,'Evidence coverage');
   table(quality,['Partition','Windows','Qualified','Rejected'],q.partitions.map((x,i)=>[['Training','Calibration','Holdout'][i],x.clock_windows,x.qualified,Object.entries(x.rejected).map(([k,v])=>k.replaceAll('_',' ')+': '+v).join('; ')]));
  }
  const method=disclosure(p,'Model details and limitations');metric(method,'Model trained',time(r.trained_ms));metric(method,'Source rows',r.source_rows);metric(method,'Fit duration',fmt(r.elapsed_seconds)+' s');metric(method,'Minimum analogs / days',r.policy.min_analogs+' / '+r.policy.min_distinct_utc_days);
  for(const t of r.limitations)note(method,t);
 }
 drawer.showModal();drawer.scrollTop=0;
}
export function bindResponseModel(){
 const card=$('response-model-card'),head=$('response-model-open'),drawer=$('response-model-drawer');
 card.addEventListener('mousemove',showTip);card.addEventListener('mouseleave',hideTip);card.addEventListener('click',open);
 head.addEventListener('focus',()=>showTip(null));head.addEventListener('blur',hideTip);
 $('response-model-close').addEventListener('click',()=>drawer.close());
 drawer.addEventListener('close',()=>{trigger?.focus({preventScroll:true});trigger=null;hideTip()});
 drawer.addEventListener('click',e=>{if(e.target===drawer){const r=drawer.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right)drawer.close()}});
 for(const b of document.querySelectorAll('[data-tab]'))if(b.dataset.tab!=='analysis')b.addEventListener('click',()=>{if(drawer.open)drawer.close();hideTip()});
}
