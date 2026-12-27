import {el,localTime} from '../components/formatting.js';

const $=id=>document.getElementById(id);
const LABEL={living_room:'Living room',bedroom:'Bedroom',frigidaire:'Frigidaire',outdoor:'Outdoor PGSN',internal:'Frigidaire internal'};
const DEVICE={living_room:'Living room Vornado',bedroom:'Bedroom Vornado',frigidaire:'Frigidaire'};
const ROLES=['living_room','bedroom','frigidaire'];
const endpoints={joint:'/api/joint-analysis',frig:'/api/frigidaire-analysis'};
const titles={joint:'Joint analysis',frig:'Frigidaire analysis'};
const sourceState={joint:{},frig:{}};
const num=(v,d=1,u='')=>typeof v==='number'&&Number.isFinite(v)?v.toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d})+(u?' '+u:''):'—';
const pct=v=>num(v,1,'%'), hours=v=>num(v,1,'h'), kw=v=>num(v,3,'kWh'), wh=v=>num(v,2,'Wh'), cost=(v,d=2)=>typeof v==='number'&&Number.isFinite(v)?'$'+num(v,d):'—';
const signed=(v,u)=>typeof v==='number'&&Number.isFinite(v)?(v>0?'+':'')+num(v,2,u):'—';
const titleCase=v=>v==null?'Unknown':String(v).replaceAll('_',' ').replace(/^./,x=>x.toUpperCase());
const clean=(v)=>v==null?'—':String(v);
const arr=v=>Array.isArray(v)?v:[];
const finite=v=>typeof v==='number'&&Number.isFinite(v);
const time=v=>v?localTime(v):'—';
const band=(v,u)=>Array.isArray(v)&&v.length===2?num(v[0],1)+'–'+num(v[1],1,u):'—';
const point=(text,cls='panel-note')=>el('p',text,cls);
function metric(parent,label,value,tip){
 const row=el('div',undefined,'metric');row.append(el('span',label),el('span',value));if(tip)row.title=tip;parent.append(row);
}
function tile(parent,label,value,note,tip){
 const t=el('div',undefined,'summary-tile');t.append(el('div',value,'value'),el('div',label,'caption'));if(note)t.append(el('div',note,'note'));if(tip)t.title=tip;parent.append(t);
}
function grid(parent,cls='science-kpis'){const g=el('div',undefined,cls);parent.append(g);return g}
function heading(parent,text){parent.append(el('h3',text,'science-section-title'))}
function sub(parent,text){const d=el('details',undefined,'science-subpanel');d.append(el('summary',text));parent.append(d);return d}
function table(parent,headers,rows){
 if(!rows.length){parent.append(point('No qualifying observations in this view.'));return}
 const wrap=el('div',undefined,'science-table-wrap');wrap.tabIndex=0;wrap.setAttribute('aria-label','Scrollable comparison table');
 const t=el('table',undefined,'science-table'),h=el('thead'),tr=el('tr');
 for(const header of headers){const x=el('th',header);x.scope='col';tr.append(x)}h.append(tr);t.append(h);
 const body=el('tbody');for(const row of rows){const r=el('tr');for(const value of row){const cell=el('td');if(value instanceof Node)cell.append(value);else cell.textContent=value??'—';r.append(cell)}body.append(r)}
 t.append(body);wrap.append(t);parent.append(wrap);
}
function bar(parent,value,label){
 const b=el('div',undefined,'science-bar');b.setAttribute('role','img');b.setAttribute('aria-label',label+': '+pct(value));
 if(finite(value)){const s=el('span');s.style.width=Math.max(0,Math.min(100,value))+'%';b.append(s)}parent.append(b);
}
function data(source){const d=sourceState[source].report;return d?.status==='observed'?d:null}
function unavailable(parent,source){
 const st=sourceState[source],r=st.report;
 parent.append(point(st.error?'Could not load '+titles[source].toLowerCase()+': '+st.error:r?.status==='insufficient_data'?'Insufficient qualifying observations for this period.':r?.status==='disabled'?'Analysis is disabled in the backend configuration.':r?.status==='pending'?'Waiting for the scientific worker to publish this period.':r?'No usable report ('+titleCase(r.status)+').':'Waiting for cached report…'));
}
function fill(id,source,render){
 const parent=$(id);parent.replaceChildren();const d=data(source);if(d)render(parent,d);else unavailable(parent,source);
}
const BASELINE_KINDS=['temp','rh','ah','both'];
const LOCATIONS=['living_room','bedroom','outdoor'];
const MEAN_FIELDS={
 temp:{field:'mean_temperature_c',title:'Mean temperature',unit:'°C',digits:2},
 rh:{field:'mean_relative_humidity_pct',title:'Mean relative humidity',unit:'%',digits:1},
 ah:{field:'mean_absolute_humidity_g_m3',title:'Mean absolute humidity',unit:'g/m³',digits:2}
};
const validBand=v=>Array.isArray(v)&&v.length===2&&v.every(finite);
function baselineTip(kind,total,period){
 const tip=$('science-tip-'+kind);
 tip.replaceChildren();
 // RH is a reference, not an independently measured compliance series:
 // the engine evaluates the equivalent AH band at each observed temperature.
 const prop=kind==='temp'?'temperature_in_band_pct':kind==='both'?'in_baseline_pct':'absolute_humidity_in_band_pct';
 const label=kind==='temp'?'Temperature in band':kind==='both'?'Temperature and moisture in band':'Moisture in band';
 tip.append(el('h3',label),el('p',period+' · observed time','science-tip-note'));
 const row=(name,value,observed)=>{
  const r=el('div',undefined,'science-tip-row');r.append(el('span',name),el('strong',pct(value)));tip.append(r);
  bar(tip,value,name+' '+label);
  tip.append(el('p',hours(observed)+' qualified','science-tip-note'));
 };
 for(const role of ['living_room','bedroom']){
  const v=total.environment?.[role]||{};row(LABEL[role],v[prop],v.observed_hours);
 }
 if(kind==='both')row('Both rooms together',total.both_rooms_in_baseline_pct,total.both_rooms_observed_hours);
 if(kind==='rh'||kind==='ah')tip.append(el('p','Same moisture test: absolute humidity bounds vary with observed temperature.','science-tip-note'));
}
function periodLabel(h){return h===24?'24 hours':h===168?'7 days':h===672?'28 days':num(h,0,'h')}
function baseline(){
 const report=sourceState.joint.report,d=data('joint'),t=d?.combined?.total||{},b=report?.policy?.baseline||{};
 const set=(kind,value,note='')=>{$('science-base-value-'+kind).textContent=value;$('science-base-note-'+kind).textContent=note};
 set('temp',validBand(b.temperature_c)?band(b.temperature_c,'°C'):'—');
 set('rh',validBand(b.relative_humidity_pct)?band(b.relative_humidity_pct,'%'):'—','Temperature-adjusted moisture target');
 let ahValue='—',ahNote='';
 if(validBand(b.temperature_c)&&validBand(b.relative_humidity_pct)){
  const mid=(b.temperature_c[0]+b.temperature_c[1])/2;
  const ah=rh=>216.7*6.112*Math.exp(17.62*mid/(243.12+mid))*rh/100/(273.15+mid);
  ahValue=num(ah(b.relative_humidity_pct[0]),2)+'–'+num(ah(b.relative_humidity_pct[1]),2,'g/m³');
  ahNote='At '+num(mid,2,'°C')+' only';
 }
 set('ah',ahValue,ahNote);
 set('both',pct(t.both_rooms_in_baseline_pct),finite(t.both_rooms_observed_hours)?hours(t.both_rooms_observed_hours)+' with both rooms observed':d?'No qualifying paired observations':'');
 const origin=$('science-baseline-origin');
 origin.textContent=report?.policy?.baseline?(report.policy.baseline_origin==='configured'?'Configured baseline':'Proposed reference baseline')+' · Observation only; not a control command.':sourceState.joint.error?'Joint report unavailable':report?.status==='insufficient_data'?'Insufficient qualifying observations for this period.':'Waiting for the joint report';
 for(const kind of BASELINE_KINDS)baselineTip(kind,t,periodLabel(selectedHours));
 if($('science-baseline-drawer').open)renderBaselineDrawer();
}
function hideBaselineTips(){for(const kind of BASELINE_KINDS)$('science-tip-'+kind).hidden=true}
let baselineTrigger=null;
function baselineDrawerStatus(){
 const p=$('science-baseline-drawer-status'),st=sourceState.joint,d=st.report;
 const parts=[periodLabel(selectedHours)+' · observed means'];
 if(d?.start_ms&&d?.end_ms)parts.push(time(d.start_ms)+' – '+time(d.end_ms));
 if(st.error)parts.push('Request failed'+(data('joint')?' · last received snapshot':''));
 if(d?.stale)parts.push('Stale snapshot');
 if(d?.cache_status==='attention'||d?.last_error)parts.push('Worker attention');
 p.textContent=parts.join(' · ');p.className='panel-note'+(st.error||d?.stale||d?.cache_status==='attention'||d?.last_error?' warn':'');
}
function meanGraph(){
 const p=$('science-baseline-graph');p.replaceChildren();
 const d=data('joint');if(!d)return;
 const kind=$('science-mean-metric').value,spec=MEAN_FIELDS[kind]||MEAN_FIELDS.ah,e=d.combined?.total?.environment||{};
 const values=LOCATIONS.map(role=>e[role]?.[spec.field]);
 const valid=values.filter(finite);if(!valid.length){p.append(point('No qualifying mean observations for this metric.'));return}
 const lo=Math.min(0,...valid),upper=kind==='rh'?Math.max(100,...valid):Math.max(0,...valid),hi=upper===lo?lo+1:upper;
 const chart=el('div',undefined,'science-mean-chart');
 chart.append(el('strong',spec.title),point('Scale: '+num(lo,spec.digits)+'–'+num(hi,spec.digits,spec.unit)));
 const zero=100*(0-lo)/(hi-lo);
 for(let i=0;i<LOCATIONS.length;i++){
  const role=LOCATIONS[i],v=values[i],row=el('div',undefined,'science-mean-row'),header=el('div',undefined,'science-tip-row');
  header.append(el('span',LABEL[role]),el('strong',num(v,spec.digits,spec.unit)));row.append(header);
  const track=el('div',undefined,'science-mean-track');track.setAttribute('role','img');track.setAttribute('aria-label',LABEL[role]+': '+num(v,spec.digits,spec.unit));
  if(finite(v)){
   const x=100*(v-lo)/(hi-lo),part=el('span',undefined,'science-'+role);
   part.style.left=Math.min(zero,x)+'%';part.style.width=Math.abs(x-zero)+'%';track.append(part);
  }
  row.append(track);chart.append(row);
 }
 p.append(chart);
}
function renderBaselineDrawer(){
 baselineDrawerStatus();
 const p=$('science-baseline-means'),d=data('joint');p.replaceChildren();
 $('science-mean-controls').hidden=!d;
 if(!d){unavailable(p,'joint');$('science-baseline-graph').replaceChildren();return}
 const t=d.combined?.total||{},e=t.environment||{};
 table(p,['Location','Temp. (°C)','RH (%)','AH (g/m³)','Environment coverage'],LOCATIONS.map(role=>{
  const v=e[role]||{};
  return [LABEL[role],num(v.mean_temperature_c,2),num(v.mean_relative_humidity_pct,1),num(v.mean_absolute_humidity_g_m3,2),hours(v.observed_hours)+' · '+pct(v.coverage_pct)];
 }));
 p.append(point('Time-weighted means within common meter intervals. Each location uses its own qualified observations; outdoor is a station proxy, not an indoor target.'));
 meanGraph();
}
function openBaselineDrawer(kind,trigger){
 const drawer=$('science-baseline-drawer');
 closeDrawer(false);hideBaselineTips();baselineTrigger=trigger;
 $('science-mean-metric').value=kind==='both'?'ah':kind;
 if(!drawer.open)drawer.showModal();
 renderBaselineDrawer();drawer.scrollTop=0;$('science-baseline-close').focus();
}
function bindBaseline(){
 const drawer=$('science-baseline-drawer');
 for(const kind of BASELINE_KINDS){
  const trigger=$('science-baseline-'+kind),tip=$('science-tip-'+kind),wrap=trigger.parentElement;
  const show=()=>{if(!drawer.open){hideBaselineTips();tip.hidden=false}};
  wrap.addEventListener('mouseenter',show);
  wrap.addEventListener('mouseleave',()=>{if(document.activeElement!==trigger)tip.hidden=true});
  trigger.addEventListener('focus',show);
  trigger.addEventListener('blur',()=>{tip.hidden=true});
  trigger.addEventListener('click',()=>openBaselineDrawer(kind,trigger));
 }
 $('science-baseline-close').addEventListener('click',()=>drawer.close());
 $('science-mean-metric').addEventListener('change',meanGraph);
 drawer.addEventListener('close',()=>{if(baselineTrigger?.isConnected)baselineTrigger.focus();baselineTrigger=null;hideBaselineTips()});
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!drawer.open)hideBaselineTips()});
 for(const b of document.querySelectorAll('[data-tab]'))if(b.dataset.tab!=='analysis')b.addEventListener('click',()=>{hideBaselineTips();if(drawer.open)drawer.close()});
}
// Enumerate ChST calendar days in the requested window. Missing days get
// their own empty column, not a zero-energy observation or a compressed axis.
function calendarDays(d){
 const rows=arr(d.combined?.daily);
 if(!finite(d.start_ms)||!finite(d.end_ms)||d.end_ms<=d.start_ms)return rows;
 const dayKey=ms=>{
  const parts=new Intl.DateTimeFormat('en-US',{timeZone:'Pacific/Saipan',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date(ms));
  const value=type=>parts.find(p=>p.type===type)?.value;
  return value('year')+'-'+value('month')+'-'+value('day');
 };
 const first=Date.parse(dayKey(d.start_ms)+'T00:00:00Z'),last=Date.parse(dayKey(d.end_ms-1)+'T00:00:00Z');
 if(!finite(first)||!finite(last)||last-first>32*86400000)return rows;
 const map=new Map(rows.map(x=>[x.date,x])),out=[];
 for(let ms=first;ms<=last;ms+=86400000){const date=new Date(ms).toISOString().slice(0,10);out.push(map.get(date)||{date,missing:true})}
 return out;
}
function legend(parent){
 const k=el('div',undefined,'science-key');for(const role of ROLES){const x=el('span');x.append(el('i',undefined,'science-swatch science-'+role),document.createTextNode(DEVICE[role]));k.append(x)}parent.append(k);
}
function combined(){
 fill('science-combined-content','joint',(p,d)=>{
  const t=d.combined?.total||{},c=d.coverage||{},k=grid(p);
  tile(k,'Common observed energy',kw(t.energy_kwh),hours(t.observed_hours)+' with all three meters');
  tile(k,'Estimated cost',cost(t.cost_usd),'At '+cost(d.policy?.rate_usd_per_kwh,5)+'/kWh');
  tile(k,'Cost per 24 observed hours',cost(t.cost_per_24_observed_hours),kw(t.kwh_per_24_observed_hours)+' · normalized, not forecast');
  tile(k,'Common meter coverage',pct(c.coverage_pct),hours(c.unavailable_hours)+' outside common coverage');
  const g=grid(p,'science-grid');for(const role of ROLES){const card=el('section',undefined,'card'),energy=t.energy_kwh_by_device?.[role];card.append(el('h2',DEVICE[role]));metric(card,'Energy',kw(energy));metric(card,'Energy share',finite(energy)&&t.energy_kwh>0?pct(100*energy/t.energy_kwh):'—');metric(card,role==='frigidaire'?'Compressor duty':'Fan running time',pct(t.active_pct_by_device?.[role]));g.append(card)}
  metric(p,'Combined Vornado share of energy',pct(t.fan_energy_share_pct));
  if(c.outside_declared_mapping_hours>0)p.append(point(hours(c.outside_declared_mapping_hours)+' of common meter coverage predates or lies outside the declared equipment mapping; historical attribution is provisional.'));
  heading(p,'Daily recorded energy on common intervals');
  const days=calendarDays(d);if(!days.length){p.append(point('No common daily observations.'));return}
  const max=Math.max(0,...days.map(x=>finite(x.energy_kwh)?x.energy_kwh:0));
  legend(p);p.append(point('Bar scale: 0–'+num(max,2,'kWh')+' · partial days and missing intervals are not extrapolated. Dash = no common observations.'));
  const chart=el('div',undefined,'science-day-chart'),read=el('p','Hover or focus a day for its recorded energy, cost and common coverage.','science-chart-readout');
  for(const day of days){
   const button=el('button',undefined,'science-day');button.type='button';
   const info=day.missing?day.date+' · No common meter coverage; energy and cost unavailable':day.date+' · '+kw(day.energy_kwh)+' · '+cost(day.cost_usd)+' · '+hours(day.observed_hours)+' common · '+ROLES.map(role=>DEVICE[role]+' '+kw(day.energy_kwh_by_device?.[role])).join(' · ');
   button.title=info;button.setAttribute('aria-label',info);const update=()=>{read.textContent=info};button.addEventListener('mouseenter',update);button.addEventListener('focus',update);button.addEventListener('click',update);
   const stack=el('span',undefined,'science-day-stack');for(const role of ROLES){const part=el('span',undefined,'science-'+role),amount=day.energy_kwh_by_device?.[role];part.style.height=(max>0&&finite(amount)?Math.max(0,125*amount/max):0)+'px';stack.append(part)}
   if(day.missing){stack.className+=' science-day-missing';stack.append(el('span','—','muted'))}button.append(stack,el('span',String(day.date||'').slice(5)));chart.append(button);
  }
  p.append(chart,read);
 });
}
function states(parent,m){
 table(parent,['Measured state','Hours','Energy','Cost','Mean power'],Object.entries(m.states||{}).map(([key,v])=>[titleCase(key),hours(v.observed_hours),kw(v.energy_kwh),cost(v.cost_usd,3),num(v.mean_power_w,2,'W')]));
}
function fans(){
 fill('science-fans','joint',(p,d)=>{
  for(const r of ['living_room','bedroom']){
   const m=d.meters?.[r]||{},run=m.runs||{},s=m.schedule||{},c=el('section',undefined,'card');c.append(el('h2',DEVICE[r]));
   metric(c,'Median running power',num(m.median_running_sample_power_w,2,'W'));metric(c,'Running duty',pct(m.duty_pct));metric(c,'Recorded running time',hours(m.active_hours));metric(c,'Observed energy',kw(m.energy_kwh));metric(c,'Observed estimated cost',cost(m.cost_usd,3));metric(c,'Cost per 24 observed hours',cost(m.cost_per_24_observed_hours,3));metric(c,'Meter coverage',pct(m.coverage_pct)+' · '+hours(m.observed_hours));metric(c,'Complete / partial runs',num(run.complete_runs,0)+' / '+num(run.partial_runs,0));metric(c,'Median complete-run duration',num(run.median_duration_minutes,1,'min'));metric(c,'Median complete-run energy',wh(run.median_energy_wh));
   const detail=sub(c,'Measured states and schedule');states(detail,m);metric(detail,'Latest recorded configuration',s.latest_configuration?num(s.latest_configuration.on_minutes,0,'min')+' on / '+num(s.latest_configuration.off_minutes,0,'min')+' off · rev '+clean(s.latest_configuration.revision):'—');metric(detail,'Comparable schedule time',hours(s.comparable_hours));metric(detail,'Measured relay match',pct(s.relay_match_pct));metric(detail,'Known excluded override/recovery',hours(s.known_override_or_recovery_excluded_hours));detail.append(point(s.limitations||'No qualifying schedule comparison.'));
   const bins=Object.entries(m.running_sample_power_1w_bins||{});if(bins.length){const b=sub(c,'Running power distribution');table(b,['Power bin','Samples'],bins.map(([key,n])=>[(key==='101'?'≥101':key)+' W',num(n,0)]));b.append(point('One-watt measured sample bins; sample counts, not elapsed hours.'))}
   p.append(c);
  }
 });
}
function frig(){
 fill('science-frig','frig',(p,d)=>{
  const c=el('section',undefined,'card'),e=d.energy||{},r=d.cycles||{},v=d.coverage||{};c.append(el('h2','Frigidaire · independent meter analysis'),point('Uses the Frigidaire snapshot and its own observed intervals, not the common three-meter totals.'));
  const k=grid(c);tile(k,'Recorded counter increase',kw(e.recorded_nonnegative_counter_increase_kwh),cost(e.estimated_total_cost_usd)+' estimated');tile(k,'Compressor duty',pct(e.compressor_duty_pct),hours(v.observed_hours)+' qualified meter time');tile(k,'Complete compressor runs',num(r.complete_runs,0),num(r.partial_runs,0)+' partial');tile(k,'Median compressor run',num(r.median_duration_minutes,1,'min'),wh(r.median_energy_wh)+' · '+cost(r.median_cost_usd,4));tile(k,'Median full cycle',num(r.median_full_cycle_minutes,1,'min'),wh(r.median_full_cycle_energy_wh)+' · '+cost(r.median_full_cycle_cost_usd,4));tile(k,'Median running power',num(r.median_running_power_w,1,'W'));
  metric(c,'Allocated counter energy',kw(e.allocated_kwh));metric(c,'Unallocated counter increase',kw(e.unallocated_counter_increase_kwh),'Excluded intervals or transitions; not attributed to individual runs/settings.');
  const detail=sub(c,'Compressor, fan-only and idle phases');table(detail,['Inferred phase','Hours','Energy','Cost','Median power'],Object.entries(e.phases||{}).map(([key,x])=>[titleCase(key),hours(x.observed_hours),kw(x.energy_kwh),cost(x.estimated_cost_usd,3),num(x.median_sample_power_w,1,'W')]));
  p.append(c);
 });
}
const groupLabel=(r,mode)=>({
 by_setting:()=>clean(r.setting),by_fan_pattern:()=>titleCase(r.fan_pattern),
 by_setting_and_fans:()=>clean(r.setting)+' · '+titleCase(r.fan_pattern),
 by_frigidaire_cloud_state:()=>titleCase(r.cloud_appliance_state),
 by_local_time_block:()=>clean(r.setting)+' · '+clean(r.local_time_block)+' ChST',
 by_operating_state:()=>[r.living_room_state,r.bedroom_state,r.frigidaire_state].map(titleCase).join(' / ')
}[mode]?.()||'Unknown');
function comparison(){
 fill('science-comparison-content','joint',(p,d)=>{
  const mode=$('science-comparison-mode').value,rows=arr(d.combined?.[mode]);
  p.append(point('Observed comparisons, normalized to 24 qualified hours. They are not 24-hour forecasts or causal savings estimates. Compare coverage, outdoor moisture and baseline attainment before judging cost.'));
  if(mode==='by_setting'&&rows.length){
   const max=Math.max(0,...rows.map(r=>finite(r.cost_per_24_observed_hours)?r.cost_per_24_observed_hours:0));const bars=el('div',undefined,'science-compare-bars');
   for(const r of rows){const row=el('div',undefined,'science-compare-row'),label=groupLabel(r,mode);row.append(el('span',label));const b=el('div',undefined,'science-bar'),x=el('span');if(max>0&&finite(r.cost_per_24_observed_hours))x.style.width=100*r.cost_per_24_observed_hours/max+'%';else x.style.width='0';b.append(x);b.title=label+' · '+cost(r.cost_per_24_observed_hours)+' per 24 observed hours · '+hours(r.observed_hours);row.append(b,el('span',cost(r.cost_per_24_observed_hours)));bars.append(row)}p.append(bars);
  }
  table(p,['Configuration','Common h','kWh / 24h','Cost / 24h','LV fan %','BR fan %','Compressor %','Both rooms in band','Both rooms h','LV AH','BR AH','Outdoor AH','LV T','BR T','Outdoor T','Outdoor h','Historical mapping h'],rows.map(r=>[groupLabel(r,mode),hours(r.observed_hours),kw(r.kwh_per_24_observed_hours),cost(r.cost_per_24_observed_hours),pct(r.active_pct_by_device?.living_room),pct(r.active_pct_by_device?.bedroom),pct(r.active_pct_by_device?.frigidaire),pct(r.both_rooms_in_baseline_pct),hours(r.both_rooms_observed_hours),num(r.environment?.living_room?.mean_absolute_humidity_g_m3,2,'g/m³'),num(r.environment?.bedroom?.mean_absolute_humidity_g_m3,2,'g/m³'),num(r.environment?.outdoor?.mean_absolute_humidity_g_m3,2,'g/m³'),num(r.environment?.living_room?.mean_temperature_c,2,'°C'),num(r.environment?.bedroom?.mean_temperature_c,2,'°C'),num(r.environment?.outdoor?.mean_temperature_c,2,'°C'),hours(r.environment?.outdoor?.observed_hours),hours(r.outside_declared_mapping_hours)]));
 });
}
function cycles(){
 fill('science-cycles-content','joint',(p,d)=>{
  const full=$('science-cycle-mode').value==='full_cycle_comparison',rows=arr(d.combined?.[full?'full_cycle_comparison':'compressor_run_comparison']),s=d.combined?.full_cycle_summary||{};
  p.append(point(full?'Full cycle = compressor start to next start (includes intervening fan-only/idle). '+num(s.qualified_comparison_cycles,0)+' / '+num(s.full_cycles,0)+' qualified comparison cycles.':'Compressor runs compare complete compressor intervals meeting the joint coverage policy.'));
  p.append(point('Temperature and absolute humidity changes are medians of matched observation pairs. Pair counts and coverage differ; no causality inferred.'));
  table(p,['Setting','Fan pattern',full?'Cycles':'Runs','Median duration','Joint energy','Joint cost','Joint coverage','LV ΔAH / pairs','BR ΔAH / pairs','Outdoor ΔAH / pairs','LV ΔT','BR ΔT','Outdoor ΔT'],rows.map(r=>{
   const e=r.environment_change||{},ah=role=>signed(e[role]?.median_absolute_humidity_delta_g_m3,'g/m³')+' / '+num(e[role]?.pairs,0),dt=role=>signed(e[role]?.median_temperature_delta_c,'°C');
   return [clean(r.setting),clean(r.fan_pattern),num(full?r.cycles:r.complete_runs,0),num(full?r.median_cycle_minutes:r.median_duration_minutes,1,'min'),wh(r.median_joint_energy_wh_on_overlap),cost(full?r.median_joint_cost_usd_on_overlap:finite(r.median_joint_energy_wh_on_overlap)&&finite(d.policy?.rate_usd_per_kwh)?r.median_joint_energy_wh_on_overlap*d.policy.rate_usd_per_kwh/1000:null,4),pct(r.median_joint_coverage_pct),ah('living_room'),ah('bedroom'),ah('outdoor'),dt('living_room'),dt('bedroom'),dt('outdoor')];
  }));
 });
}
function settings(){
 fill('science-settings-content','frig',(p,d)=>{
  const rows=arr(d.settings);p.append(point('Frigidaire-only snapshot · complete compressor runs and normalized energy over qualified setting intervals. Full-cycle energy includes the intervening fan-only/idle phase.'));
  table(p,['Setting','Observed h','Complete runs','Duty','Cost / 24h','kWh / 24h','Run min','Run Wh','Run cost','Full cycle count','Cycle min','Cycle Wh','Cycle cost'],rows.map(r=>[clean(r.setting),hours(r.observed_hours),num(r.complete_runs,0),pct(r.compressor_duty_pct),cost(r.cost_per_24_observed_hours),kw(r.kwh_per_24_observed_hours),num(r.median_duration_minutes,1),wh(r.median_energy_wh),cost(r.median_cost_usd,4),num(r.full_cycle_count,0),num(r.median_full_cycle_minutes,1),wh(r.median_full_cycle_energy_wh),cost(r.median_full_cycle_cost_usd,4)]));
  if(d.unknown_or_other_setting?.observed_hours>0)p.append(point('Unknown/other setting: '+hours(d.unknown_or_other_setting.observed_hours)+' · '+kw(d.unknown_or_other_setting.energy_kwh)+'. These intervals are not assigned to the four Dry settings.'));
  heading(p,'Conditions at run start (median of available observations)');
  const envRows=[];for(const r of rows)for(const role of ['internal','living_room','bedroom','outdoor']){const v=r.environment?.[role]?.start||{};envRows.push([clean(r.setting),LABEL[role],num(v.count,0),num(v.median_temperature_c,2,'°C'),pct(v.median_relative_humidity_pct),num(v.median_absolute_humidity_g_m3,2,'g/m³')])}
  table(p,['Setting','Location','Count','Temperature','RH','Absolute humidity'],envRows);
  const detail=sub(p,'Compressor runs by internal humidity above setpoint');
  table(detail,['Setting','RH above setpoint','Complete runs','Median duration','Median energy','Median cost'],arr(d.rh_bins).map(r=>[clean(r.setting),titleCase(r.rh_above_target_band),num(r.complete_runs,0),num(r.median_duration_minutes,1,'min'),wh(r.median_energy_wh),cost(r.median_cost_usd,4)]));
  detail.append(point('Bins use the appliance’s internal RH versus its own setting, not the apartment baseline.'));
 });
}
function quality(){
 const p=$('science-quality-content');p.replaceChildren();
 for(const source of ['joint','frig']){
  const c=el('section',undefined,'card');c.append(el('h2',titles[source]));const d=data(source);
  if(!d){unavailable(c,source);p.append(c);continue}
  const v=d.coverage||{},q=d.provenance||{};
  metric(c,'Snapshot revision',clean(d.revision));metric(c,'Observed coverage',pct(v.coverage_pct)+' · '+hours(v.observed_hours));metric(c,'Outside declared mapping',hours(source==='joint'?v.outside_declared_mapping_hours:v.outside_declared_meter_mapping_hours));metric(c,'Recorded gaps',num(v.gap_count,0));metric(c,'Rows processed',num(q.source_rows,0));metric(c,'Worker processing time',num(q.elapsed_seconds,3,'s'));
  if(source==='joint')table(c,['Meter','Coverage','Gaps','Unpaired/invalid','Relay inconsistencies','Negative counter changes'],ROLES.map(r=>{const m=d.meters?.[r]||{};return [DEVICE[r],pct(m.coverage_pct),num(m.gap_count,0),num(m.invalid_or_unpaired_timestamps,0),num(m.relay_power_inconsistencies,0),num(m.counter?.negative_changes,0)]}));
  p.append(c);
 }
}
let selectedHours=24,epoch=0,loading=false,lastFetch=0,abort=null;
let runSerial=0,runOffset=0,runNext=null,runLoading=false,runAbort=null,drawerTrigger=null;
const PAGE_SIZE=25;
function closeDrawer(restoreFocus=true){
 const drawer=$('science-run-drawer');if(drawer.hidden)return;drawer.hidden=true;
 if(restoreFocus&&drawerTrigger?.isConnected)drawerTrigger.focus();
 drawerTrigger=null;
}
function invalidateRuns(){
 runSerial++;runAbort?.abort();runLoading=false;runOffset=0;runNext=null;
 $('science-runs-prev').disabled=true;$('science-runs-next').disabled=true;$('science-runs-count').textContent='';
 $('science-runs-content').replaceChildren(point('Open this panel to load the cached run history.'));
 closeDrawer(false);
}
function status(source){
 const st=sourceState[source],r=st.report,p=$('science-'+source+'-status');
 const usable=r?.status==='observed',warn=st.error||r?.stale||r?.cache_status==='attention'||r?.status==='attention'||r?.last_error;
 const parts=[titles[source],st.error?'Request failed'+(usable?' · showing last received snapshot':''):r?titleCase(r.status):'Loading'];
 if(r?.start_ms&&r?.end_ms)parts.push(time(r.start_ms)+' to '+time(r.end_ms));
 if(r?.generated_at_ms)parts.push('Generated '+time(r.generated_at_ms));
 if(r?.stale)parts.push('Stale snapshot');
 if(r?.cache_status==='attention'||r?.last_error)parts.push('Worker attention');
 if(st.error)parts.push(st.error);
 else if(r?.reason)parts.push(String(r.reason));
 if(!st.error&&r?.last_error)parts.push(String(r.last_error));
 p.textContent=parts.join(' · ');p.className='panel-note'+(warn?' warn':'');
}
function renderSource(source){
 if(source==='joint'){baseline();combined();fans();comparison();cycles()}else{frig();settings()}
}
async function loadSource(source,generation,requested,signal){
 const st=sourceState[source];let changed=false;
 try{
  const res=await fetch(endpoints[source]+'?hours='+requested,{cache:'no-store',signal});
  if(!res.ok)throw Error('HTTP '+res.status);
  const d=await res.json();
  if(generation!==epoch||signal.aborted)return false;
  if(Number(d.hours)!==requested)throw Error('Unexpected report period');
  if(d.status==='observed'&&!d.revision)throw Error('Missing report revision');
  // Do not rebuild tables/scroll positions when the worker has not published a new revision.
  changed=!st.report||st.report.revision!==d.revision||st.report.status!==d.status||Boolean(st.error&&!st.report);
  st.report=d;st.error=null;
 }catch(e){if(generation!==epoch||signal.aborted)return false;changed=!st.report;st.error=e.message||String(e)}
 status(source);if(changed)renderSource(source);
 if(source==='joint'&&$('science-baseline-drawer').open)baselineDrawerStatus();
 return changed;
}
export async function loadScientificAnalysis({automatic=false}={}){
 if($('tab-analysis').hidden)return;
 const requested=Number($('science-hours').value);
 const changed=requested!==selectedHours;
 if(automatic&&!changed){
  const unsettled=Object.values(sourceState).some(s=>!s.report||s.error||s.report.stale||s.report.cache_status==='attention'||s.report.status==='pending');
  if(loading||Date.now()-lastFetch<(requested===24||unsettled?55000:295000))return;
 }
 if(loading&&!changed)return;
 if(changed){selectedHours=requested;abort?.abort();for(const source of ['joint','frig'])sourceState[source]={};invalidateRuns();for(const source of ['joint','frig']){status(source);renderSource(source)}quality()}
 const generation=++epoch;abort?.abort();abort=new AbortController();const signal=abort.signal;
 loading=true;lastFetch=Date.now();
 $('science-refresh').disabled=true;
 const results=await Promise.allSettled(['joint','frig'].map(source=>loadSource(source,generation,requested,signal)));
 if(generation!==epoch)return;
 loading=false;$('science-refresh').disabled=false;
 if(results.some(x=>x.status==='rejected'))console.error('Scientific view rendering failed',results);
 if(results.some(x=>x.status==='fulfilled'&&x.value)||!$('science-quality-content').childElementCount)quality();
 const idx=$('science-run-source').value==='joint'?0:1;
 if(results[idx]?.status==='fulfilled'&&results[idx].value){invalidateRuns()}
 if($('science-runs-panel').open&&(!$('science-runs-count').textContent))loadRuns(0);
}
function runName(r,source){return source==='frig'?'Frigidaire compressor':r.role==='frigidaire'?'Frigidaire compressor':DEVICE[r.role]||titleCase(r.role)}
function runFlags(r){return [r.complete?'Complete':'Partial',r.left_censored?'start censored':'',r.right_censored?'end censored':'',r.outside_declared_meter_mapping_period?'historical mapping':''].filter(Boolean).join(' · ')}
function openRun(r,source,revision,trigger){
 drawerTrigger=trigger;const p=$('science-run-detail');p.replaceChildren();
 $('science-run-title').textContent=runName(r,source)+' · run '+clean(r.run_id);
 p.append(point('Cached '+titles[source].toLowerCase()+' revision '+revision+' · '+selectedHours+' h period. '+runFlags(r)+'.'));
 const k=grid(p);tile(k,'Observed duration',num(r.duration_minutes,2,'min'));tile(k,'Run energy',wh(r.energy_wh));tile(k,'Estimated cost',cost(r.estimated_cost_usd,5));tile(k,source==='frig'?'Median measured power':'Mean measured power',num(source==='frig'?r.median_power_w:r.mean_power_w,2,'W'));
 metric(p,'Start (ChST)',time(r.start_ms));metric(p,'End (ChST)',time(r.end_ms));metric(p,'Frigidaire setting',clean(r.setting));if(r.frigidaire_cloud_state!=null)metric(p,'Reported appliance state',titleCase(r.frigidaire_cloud_state));
 const bracket=v=>Array.isArray(v)&&v.length===2?time(v[0])+' – '+time(v[1]):'—';
 metric(p,'Start transition bracket',bracket(r.start_bracket_ms));metric(p,'End transition bracket',bracket(r.end_bracket_ms));
 heading(p,'Environmental observations near run boundaries');
 p.append(point('Nearest qualified observations, not interpolated values. Signed offsets indicate time before or after the estimated boundary.'));
 const env=[];for(const role of ['living_room','bedroom','outdoor','internal']){
  const a=r.environment_start?.[role],b=r.environment_end?.[role];if(!a&&!b&&role==='internal'&&source==='joint'&&r.role!=='frigidaire')continue;
  for(const [stage,v] of [['Start',a],['End',b]])env.push([LABEL[role]+' · '+stage,time(v?.at_ms),num(v?.temperature_c,2,'°C'),pct(v?.relative_humidity_pct),num(v?.absolute_humidity_g_m3,2,'g/m³'),signed(v?.offset_seconds,'s')])
 }
 table(p,['Observation','Time','Temperature','RH','AH','Offset'],env);
 if(r.environment_change){heading(p,'Matched change during run');table(p,['Location','Δ temperature','Δ absolute humidity','Elapsed pair time'],Object.entries(r.environment_change).map(([role,v])=>[LABEL[role]||role,signed(v?.temperature_delta_c,'°C'),signed(v?.absolute_humidity_delta_g_m3,'g/m³'),num(v?.observed_elapsed_minutes,1,'min')]))}
 for(const [label,v] of [['Joint run overlap',r.joint],['Full cycle joint overlap',r.full_cycle_joint]]){
  if(!v)continue;heading(p,label);metric(p,'Overlap coverage',pct(v.coverage_pct));metric(p,'Joint energy',wh(v.energy_wh));if(v.estimated_cost_usd!=null)metric(p,'Joint cost',cost(v.estimated_cost_usd,4));if(v.duration_minutes!=null)metric(p,'Full cycle duration',num(v.duration_minutes,2,'min'));metric(p,'Living room fan running',pct(v.living_room_running_pct));metric(p,'Bedroom fan running',pct(v.bedroom_running_pct));metric(p,'Fan pattern',clean(v.fan_pattern));metric(p,'Qualified for comparison',v.eligible_for_comparison==null?'—':v.eligible_for_comparison?'Yes':'No');for(const role of ROLES)metric(p,DEVICE[role]+' energy',wh(v.energy_wh_by_device?.[role]));
 }
 if(r.full_cycle){heading(p,'Frigidaire full cycle');metric(p,'Duration',num(r.full_cycle.duration_minutes,2,'min'));metric(p,'Energy',wh(r.full_cycle.energy_wh));metric(p,'Estimated cost',cost(r.full_cycle.cost_usd,4))}
 $('science-run-drawer').hidden=false;$('science-run-drawer').scrollTop=0;$('science-run-close').focus();
}
async function loadRuns(offset){
 const source=$('science-run-source').value,d=data(source),p=$('science-runs-content');
 if(!$('science-runs-panel').open||$('tab-analysis').hidden)return;
 if(!d?.revision){p.replaceChildren();unavailable(p,source);$('science-runs-count').textContent='No published run history';return}
 const serial=++runSerial,revision=d.revision,h=selectedHours;
 runAbort?.abort();runAbort=new AbortController();const signal=runAbort.signal;
 runLoading=true;$('science-runs-prev').disabled=true;$('science-runs-next').disabled=true;$('science-runs-count').textContent='Loading runs…';
 try{
  const res=await fetch(endpoints[source]+'/runs?'+new URLSearchParams({hours:String(h),limit:String(PAGE_SIZE),offset:String(offset),revision}),{cache:'no-store',signal});
  if(serial!==runSerial||signal.aborted)return;
  if(res.status===409){
   p.replaceChildren(point('The worker published a new revision. Reloading the report before displaying more runs.'));
   $('science-runs-count').textContent='Snapshot changed';
   await loadScientificAnalysis();return;
  }
  if(!res.ok)throw Error('HTTP '+res.status);
  const result=await res.json();
  if(serial!==runSerial||signal.aborted)return;
  if(result.revision!==revision||Number(result.hours)!==h||result.status!=='ready')throw Error('Run page does not match the selected snapshot');
  const rows=arr(result.runs);runOffset=offset;runNext=result.next_offset??null;
  p.replaceChildren();p.append(point('Chronological cached run records · '+titles[source]+' · revision '+revision+'. Partial runs are flagged.'));
  table(p,['Start (ChST)','Equipment','Duration','Energy','Cost','Completeness','Setting','Details'],rows.map(r=>{
   const b=el('button','Inspect');b.type='button';b.setAttribute('aria-label','Inspect '+runName(r,source)+' run '+clean(r.run_id));b.addEventListener('click',()=>openRun(r,source,revision,b));
   return [time(r.start_ms),runName(r,source),num(r.duration_minutes,1,'min'),wh(r.energy_wh),cost(r.estimated_cost_usd,4),runFlags(r),clean(r.setting),b]
  }));
  $('science-runs-count').textContent=rows.length?(offset+1)+'–'+(offset+rows.length)+' of '+clean(result.run_count):'No runs';
  $('science-runs-prev').disabled=offset<=0;$('science-runs-next').disabled=runNext===null;
 }catch(e){
  if(serial!==runSerial||signal.aborted)return;
  p.replaceChildren(point('Could not load run history: '+(e.message||String(e)),'history-error'));
  const retry=el('button','Retry run page');retry.type='button';retry.addEventListener('click',()=>loadRuns(offset));p.append(retry);
  $('science-runs-count').textContent='Run page unavailable';$('science-runs-prev').disabled=offset<=0;
 }finally{if(serial===runSerial)runLoading=false}
}
export function bindScientificAnalysis(){
 bindBaseline();
 $('science-hours').addEventListener('change',()=>loadScientificAnalysis());
 $('science-refresh').addEventListener('click',()=>loadScientificAnalysis());
 $('science-comparison-mode').addEventListener('change',comparison);
 $('science-cycle-mode').addEventListener('change',cycles);
 $('science-runs-panel').addEventListener('toggle',()=>{if($('science-runs-panel').open){if(!runLoading)loadRuns(runOffset)}else{runSerial++;runAbort?.abort();runLoading=false;closeDrawer(false)}});
 $('science-run-source').addEventListener('change',()=>{invalidateRuns();loadRuns(0)});
 $('science-runs-prev').addEventListener('click',()=>{if(!runLoading)loadRuns(Math.max(0,runOffset-PAGE_SIZE))});
 $('science-runs-next').addEventListener('click',()=>{if(!runLoading&&runNext!==null)loadRuns(runNext)});
 $('science-run-close').addEventListener('click',()=>closeDrawer());
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!$('science-run-drawer').hidden)closeDrawer()});
 for(const b of document.querySelectorAll('[data-tab]'))if(b.dataset.tab!=='analysis')b.addEventListener('click',()=>closeDrawer(false));
 // Prepare empty sections without contacting the scientific APIs.
 for(const source of ['joint','frig'])renderSource(source);quality();
 invalidateRuns();
}
