import {bindStrategies,loadStrategies} from './operating-strategies.js';
import {bindResponseModel,loadResponseModel} from './response-model.js';
import {bindForecastAnalysis,loadForecastAnalysis} from './forecast-analysis.js';
import {el,localTime} from '../components/formatting.js';

const $=id=>document.getElementById(id);
const LABEL={living_room:'Living room',bedroom:'Bedroom',frigidaire:'Frigidaire',outdoor:'Outdoor PGSN',internal:'Frigidaire internal'};
const DEVICE={living_room:'Living room Vornado',bedroom:'Bedroom Vornado',frigidaire:'Frigidaire'};
const ROLES=['living_room','bedroom','frigidaire'];
const endpoints={joint:'/api/joint-analysis',frig:'/api/frigidaire-analysis'};
const titles={joint:'Joint analysis',frig:'Frigidaire analysis'};
const sourceState={joint:{},frig:{}};
// Independent consumers, shared short-lived joint snapshot reads. A period
// change never replaces the other view's selection or displayed report.
const jointReads=new Map();
async function readJoint(hours,{force=false}={}){
 const entry=jointReads.get(hours);
 if(entry?.pending)return entry.pending;
 if(!force&&entry?.report&&Date.now()-entry.at<10000)return entry.report;
 const next={};
 next.pending=(async()=>{
  const response=await fetch(endpoints.joint+'?hours='+hours,{cache:'no-store'});
  if(!response.ok)throw Error('HTTP '+response.status);
  const report=await response.json();validateReport(report,hours);
  next.report=report;next.at=Date.now();return report;
 })();
 jointReads.set(hours,next);
 try{return await next.pending}finally{next.pending=null;if(!next.report&&jointReads.get(hours)===next)jointReads.delete(hours)}
}
function validateReport(d,hours){
 if(Number(d.hours)!==hours)throw Error('Unexpected report period');
 if(d.status==='observed'&&!d.revision)throw Error('Missing report revision');
}
let baselineState={},baselineHours=24,baselineEpoch=0,baselineLoading=false,baselineLastFetch=0;
let objectiveState=null,objectiveError='',objectiveEdit=null,objectiveBusy=false;
const currentObjective=()=>objectiveState?.current;
const objectiveMatches=r=>{
 const active=currentObjective();if(!active)return true;
 if(objectiveState.persisted)return r?.policy?.objective_revision?.id===active.id;
 const b=r?.policy?.baseline;
 return ['temperature_c','relative_humidity_pct'].every(k=>b?.[k]?.every((v,i)=>v===active.baseline[k][i])&&b[k].length===2);
};
const baselineData=()=>baselineState.report?.status==='observed'&&objectiveMatches(baselineState.report)?baselineState.report:null;
const awaitingObjectiveReport=()=>Boolean(currentObjective()&&(!baselineState.report||baselineState.report.status==='pending'||(baselineState.report.status==='observed'&&!objectiveMatches(baselineState.report))));
async function readObjectives(){
 try{
  const res=await fetch('/api/environmental-objectives',{cache:'no-store'});
  if(!res.ok)throw Error('HTTP '+res.status);
  const out=await res.json();
  if(!out.current?.id||!out.current?.baseline)throw Error('Invalid objectives');
  return {state:out,error:''};
 }catch(e){return {state:null,error:e.message||String(e)}}
}
function acceptObjectives(result){
 const old=currentObjective()?.id;
 if(result.state)objectiveState=result.state;
 objectiveError=result.error||'';
 if(old&&currentObjective()?.id!==old)jointReads.clear();
}
const needsAttention=st=>Boolean(st.error||st.report?.stale||st.report?.cache_status==='attention'||st.report?.last_error||
 (st.report&&st.report.status!=='observed'));
function statusParts(st,includeDates=true){
 const r=st.report,usable=r?.status==='observed';
 const parts=[st.error?'Request failed'+(usable?' · showing last received snapshot':''):r?titleCase(r.status):'Loading'];
 if(includeDates&&r?.start_ms&&r?.end_ms)parts.push(time(r.start_ms)+' to '+time(r.end_ms));
 if(includeDates&&r?.generated_at_ms)parts.push('Generated '+time(r.generated_at_ms));
 if(r?.stale)parts.push('Stale snapshot');
 if(r?.cache_status==='attention'||r?.last_error)parts.push('Worker attention');
 if(st.error)parts.push(st.error);
 else if(r?.reason)parts.push(String(r.reason));
 if(!st.error&&r?.last_error)parts.push(String(r.last_error));
 return parts;
}
const num=(v,d=1,u='')=>typeof v==='number'&&Number.isFinite(v)?v.toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d})+(u?' '+u:''):'—';
const pct=v=>num(v,1,'%'), hours=v=>num(v,1,'h'), kw=v=>num(v,3,'kWh'), wh=v=>num(v,2,'Wh'), cost=(v,d=2)=>typeof v==='number'&&Number.isFinite(v)?'$'+num(v,d):'—';
const signed=(v,u)=>typeof v==='number'&&Number.isFinite(v)?(v>0?'+':'')+num(v,2,u):'—';
const titleCase=v=>v==null?'Unknown':String(v).replaceAll('_',' ').replace(/^./,x=>x.toUpperCase());
const clean=(v)=>v==null?'—':String(v);
const arr=v=>Array.isArray(v)?v:[];
const finite=v=>typeof v==='number'&&Number.isFinite(v);
const time=v=>v?localTime(v):'—';
const band=(v,u)=>Array.isArray(v)&&v.length===2?v.map(x=>typeof x==='number'?x.toLocaleString('en-US',{minimumFractionDigits:1,maximumFractionDigits:6}):'—').join('–')+' '+u:'—';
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
function unavailable(parent,source,st=sourceState[source]){
 const r=st.report;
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
 tip.append(el('h3',label),el('p',period+' · observed time'+(currentObjective()?' · objective rev '+currentObjective().number:''),'science-tip-note'));
 if(awaitingObjectiveReport())tip.append(el('p','Waiting for analysis under the active objective.','science-tip-note'));
 else if(!baselineData())tip.append(el('p','No usable observed comparison.','science-tip-note'));
 else if(needsAttention(baselineState))tip.append(el('p','Data needs attention; see baseline status.','science-tip-note'));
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
 const report=baselineState.report,d=baselineData(),t=d?.combined?.total||{},active=currentObjective(),b=active?.baseline||report?.policy?.baseline||{};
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
 const description=active?'Objective revision '+active.number+' · Observation only; not a control command.':report?.policy?.baseline?(report.policy.baseline_origin==='configured'?'Configured baseline':'Proposed reference baseline')+' · Observation only; not a control command.':'Waiting for environmental objectives';
 const waiting=awaitingObjectiveReport();
 origin.textContent=description+(waiting?' · Waiting for analysis under this revision.':needsAttention(baselineState)?' · '+statusParts(baselineState).join(' · '):'')+(objectiveError?' · Objective settings unavailable.':'');
 origin.className='panel-note'+(needsAttention(baselineState)||objectiveError||waiting?' warn':'');
 for(const kind of BASELINE_KINDS)baselineTip(kind,t,periodLabel(baselineHours));
 if($('science-baseline-drawer').open)renderBaselineDrawer();
}
function hideBaselineTips(){for(const kind of BASELINE_KINDS)$('science-tip-'+kind).hidden=true}
let baselineTrigger=null;
function baselineDrawerStatus(){
 const p=$('science-baseline-drawer-status'),st=baselineState,d=st.report;
 const parts=[periodLabel(baselineHours)+' · observed means'];
 if(d?.start_ms&&d?.end_ms)parts.push(time(d.start_ms)+' – '+time(d.end_ms));
 if(st.error)parts.push('Request failed'+(baselineData()?' · last received snapshot':''));
 if(d?.stale)parts.push('Stale snapshot');
 if(d?.cache_status==='attention'||d?.last_error)parts.push('Worker attention');
 if(d&&d.status!=='observed')parts.push(titleCase(d.status));
 if(awaitingObjectiveReport())parts.push('Waiting for analysis under objective revision '+currentObjective().number);
 p.textContent=parts.join(' · ');p.className='panel-note'+(needsAttention(st)?' warn':'');
}
function meanGraph(){
 const p=$('science-baseline-graph');p.replaceChildren();
 const d=baselineData();if(!d)return;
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
function renderObjectiveHistory(){
 const h=$('objective-history'),p=$('objective-history-content');
 h.hidden=!objectiveState;p.replaceChildren();
 if(!objectiveState)return;
 table(p,['Revision','Effective (ChST)','Temperature','RH reference'],arr(objectiveState.history).map(r=>[
  String(r.number),r.effective_ms?time(r.effective_ms):'Initial reference',band(r.baseline.temperature_c,'°C'),band(r.baseline.relative_humidity_pct,'%')]));
 if(objectiveState.history_has_more)p.append(point('Showing latest 30 revisions.'));
}
function initObjectiveEditor(kind){
 const form=$('objective-form'),editor=$('objective-editor'),r=currentObjective();
 objectiveEdit=null;editor.hidden=!['temp','rh'].includes(kind);
 $('objective-message').textContent='';
 if(editor.hidden)return;
 $('objective-editor-title').textContent=kind==='temp'?'Temperature target (°C)':'Relative humidity target (%)';
 form.hidden=!r||!!objectiveError||!objectiveState?.can_edit;
 if(form.hidden){
  $('objective-message').textContent=objectiveError||!r?'Objective settings unavailable. Reopen the card to retry.':'Target editing is not authorized from this client.';
  return;
 }
 const field=kind==='temp'?'temperature_c':'relative_humidity_pct',lo=kind==='temp'?-40:1,hi=kind==='temp'?60:100;
 objectiveEdit={id:r.id,field,kind,baseline:structuredClone(r.baseline)};
 for(const [i,id] of ['objective-min','objective-max'].entries()){
  const input=$(id);input.min=lo;input.max=hi;input.value=r.baseline[field][i];
 }
 $('objective-info').textContent='Revision '+r.number+' · '+(kind==='rh'?'REMS converts RH to absolute humidity at each observed temperature. ':'')+'Saving changes analysis and future model training, not device settings.';
}
async function saveObjective(event){
 event.preventDefault();
 if(objectiveBusy||!objectiveEdit)return;
 if(objectiveError||!objectiveState?.can_edit){$('objective-message').textContent='Objective settings unavailable; reload before saving.';return}
 const edit=objectiveEdit,lo=$('objective-min').valueAsNumber,hi=$('objective-max').valueAsNumber,msg=$('objective-message');
 if(!Number.isFinite(lo)||!Number.isFinite(hi)||lo>hi){msg.textContent='Minimum must be no greater than maximum.';return}
 objectiveBusy=true;$('objective-save').disabled=true;$('objective-reload').disabled=true;
 try{
  const res=await fetch('/api/environmental-objectives',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({expected_revision:edit.id,baseline:{...edit.baseline,[edit.field]:[lo,hi]}})});
  const payload=await res.json();
  if(!res.ok)throw Error(payload.error||'HTTP '+res.status);
  acceptObjectives({state:payload,error:''});
  if(payload.current.id!==edit.id){
   // Old report and outstanding requests cannot be relabeled with the new objective.
   ++baselineEpoch;baselineLoading=false;baselineState={};jointReads.clear();
   ++epoch;abort?.abort();loading=false;sourceState.joint={};invalidateRuns();renderSource('joint');renderSummaryCards();
  }
  if($('science-baseline-drawer').open){const kind=baselineTrigger?.id.replace('science-baseline-','')||edit.kind;initObjectiveEditor(kind);renderObjectiveHistory();if(kind===edit.kind){const saved=payload.saved_revision||payload.current;msg.textContent=saved.id===edit.id?'No change to target.':'Saved objective revision '+saved.number+'. '+(saved.id!==payload.current.id?'A newer revision is already active.':'Analysis will refresh automatically.')}}
  baseline();loadOverviewBaseline({force:true});if(!$('tab-analysis').hidden)loadScientificAnalysis({force:true});
 }catch(e){msg.textContent=e.message||String(e)}
 finally{objectiveBusy=false;$('objective-save').disabled=false;$('objective-reload').disabled=false}
}
async function reloadObjective(){
 if(!objectiveEdit||objectiveBusy)return;
 const kind=objectiveEdit.kind;
 acceptObjectives(await readObjectives());initObjectiveEditor(kind);renderObjectiveHistory();baseline();
}
function renderBaselineDrawer(){
 baselineDrawerStatus();
 const p=$('science-baseline-means'),d=baselineData();p.replaceChildren();
 $('science-mean-controls').hidden=!d;
 if(!d){if(awaitingObjectiveReport())p.append(point('Observed comparison will appear after analysis for the active objective is available.'));else unavailable(p,'joint',baselineState);$('science-baseline-graph').replaceChildren();return}
 const t=d.combined?.total||{},e=t.environment||{};
 table(p,['Location','Temp. (°C)','RH (%)','AH (g/m³)','Environment coverage'],LOCATIONS.map(role=>{
  const v=e[role]||{};
  return [LABEL[role],num(v.mean_temperature_c,2),num(v.mean_relative_humidity_pct,1),num(v.mean_absolute_humidity_g_m3,2),hours(v.observed_hours)+' · '+pct(v.coverage_pct)];
 }));
 p.append(point('Time-weighted means within common meter intervals. Each location uses its own qualified observations; outdoor is a station proxy, not an indoor target.'));
 if(d.policy?.objective_revision)p.append(point('In-band statistics apply objective revision '+d.policy.objective_revision.number+' retrospectively across the selected period.'));
 meanGraph();
}
function openBaselineDrawer(kind,trigger){
 const drawer=$('science-baseline-drawer');
 closeDrawer(false);hideBaselineTips();baselineTrigger=trigger;
 $('science-mean-metric').value=kind==='both'?'ah':kind;
 if(!drawer.open)drawer.showModal();
 initObjectiveEditor(kind);renderObjectiveHistory();$('objective-history').open=false;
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
 $('objective-form').addEventListener('submit',saveObjective);
 $('objective-reload').addEventListener('click',reloadObjective);
 $('science-mean-metric').addEventListener('change',meanGraph);
 drawer.addEventListener('close',()=>{if(baselineTrigger?.isConnected)baselineTrigger.focus();baselineTrigger=null;hideBaselineTips()});
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!drawer.open)hideBaselineTips()});
 for(const b of document.querySelectorAll('[data-tab]'))if(b.dataset.tab!=='overview')b.addEventListener('click',()=>{hideBaselineTips();if(drawer.open)drawer.close()});
 $('baseline-hours').addEventListener('change',()=>loadOverviewBaseline());
 baseline();
}
export async function loadOverviewBaseline({automatic=false,force=false}={}){
 if($('tab-overview').hidden||document.hidden)return;
 const requested=Number($('baseline-hours').value),changed=requested!==baselineHours;
 if(automatic&&!changed){
  const unsettled=!baselineState.report||needsAttention(baselineState);
  if(baselineLoading||Date.now()-baselineLastFetch<(requested===24||unsettled?55000:295000))return;
 }
 if(baselineLoading&&!changed)return;
 if(changed){baselineHours=requested;baselineState={};baseline()}
 const generation=++baselineEpoch;baselineLoading=true;baselineLastFetch=Date.now();
 try{
  const [objectiveResult,jointResult]=await Promise.allSettled([readObjectives(),readJoint(requested,{force})]);
  if(generation!==baselineEpoch)return;
  if(objectiveResult.status==='fulfilled')acceptObjectives(objectiveResult.value);
  if(jointResult.status==='rejected')throw jointResult.reason;
  baselineState={report:jointResult.value};
 }catch(e){
  if(generation!==baselineEpoch)return;
  baselineState.error=e.message||String(e);
 }finally{
  if(generation===baselineEpoch){baselineLoading=false;baseline();if($('science-baseline-drawer').open){renderObjectiveHistory();if(!objectiveEdit&&baselineTrigger){const kind=baselineTrigger.id.replace('science-baseline-','');initObjectiveEditor(kind)}}}
 }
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
   const m=d.meters?.[r]||{},run=m.runs||{},s=m.schedule||{},c=el('section',undefined,'card');c.dataset.meterRole=r;c.append(el('h2',DEVICE[r]));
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
  const c=el('section',undefined,'card');c.append(el('h2',titles[source]));const d=data(source),st=sourceState[source];
  const r=st.report;
  metric(c,'Status',statusParts(st,false).join(' · '));
  if(r?.start_ms!=null&&r?.end_ms!=null)metric(c,'Observation window',time(r.start_ms)+' – '+time(r.end_ms));
  if(r?.generated_at_ms!=null)metric(c,'Generated',time(r.generated_at_ms));
  if(r?.revision!=null)metric(c,'Snapshot revision',clean(r.revision));
  if(!d){unavailable(c,source);p.append(c);continue}
  const v=d.coverage||{},q=d.provenance||{};
  metric(c,'Observed coverage',pct(v.coverage_pct)+' · '+hours(v.observed_hours));metric(c,'Outside declared mapping',hours(source==='joint'?v.outside_declared_mapping_hours:v.outside_declared_meter_mapping_hours));metric(c,'Recorded gaps',num(v.gap_count,0));metric(c,'Rows processed',num(q.source_rows,0));metric(c,'Worker processing time',num(q.elapsed_seconds,3,'s'));
  if(source==='joint')table(c,['Meter','Coverage','Gaps','Unpaired/invalid','Relay inconsistencies','Negative counter changes'],ROLES.map(r=>{const m=d.meters?.[r]||{};return [DEVICE[r],pct(m.coverage_pct),num(m.gap_count,0),num(m.invalid_or_unpaired_timestamps,0),num(m.relay_power_inconsistencies,0),num(m.counter?.negative_changes,0)]}));
  p.append(c);
 }
}
let selectedHours=24,epoch=0,loading=false,lastFetch=0,abort=null;
let runSerial=0,runOffset=0,runNext=null,runLoading=false,runAbort=null,drawerTrigger=null;
const PAGE_SIZE=25;
function closeDrawer(restoreFocus=true){
 const drawer=$('science-run-drawer');if(!drawer.open)return;drawer.close();
 if(restoreFocus&&drawerTrigger?.isConnected)drawerTrigger.focus();
 drawerTrigger=null;
}
function invalidateRuns(){
 runSerial++;runAbort?.abort();runLoading=false;runOffset=0;runNext=null;
 $('science-runs-prev').disabled=true;$('science-runs-next').disabled=true;$('science-runs-count').textContent='';
 $('science-runs-content').replaceChildren(point('Open this panel to load the cached run history.'));
 closeDrawer(false);
}
function renderWarnings(){
 const p=$('science-warnings');p.replaceChildren();
 for(const source of ['joint','frig']){
  const st=sourceState[source],r=st.report;
  if(!needsAttention(st))continue;
  const text=[titles[source],st.error?'Request failed'+(r?.status==='observed'?' · showing last received snapshot':''):r?titleCase(r.status):'Unavailable'];
  if(r?.stale)text.push('Stale snapshot');
  if(r?.cache_status==='attention'||r?.last_error)text.push('Worker attention');
  text.push('See Scientific data quality');
  p.append(point(text.join(' · '),'panel-note warn'));
 }
 p.hidden=!p.childElementCount;
}
// E4.3 environmental card uses today’s qualified observations. Room icons retain
// selected-period behavior; longer response-change evidence is a separate cached read.
const RESPONSE_ROOMS=['living_room','bedroom'];
let responseRole=null,responseTrigger=null,changeState={},changeHours=168,changeEpoch=0,changeLoading=false,changeLastFetch=0;
const responseRoom=role=>sourceState.joint.report?.environmental_response?.rooms?.[role];
const responseDrawer=()=>$('science-response-drawer');
function responseRows(r){
 const v=r?.response||{},c=r?.coverage||{};
 return [
  ['Median temperature rise / fall',signed(v.median_warming_rate_c_h,'°C/h')+' / '+signed(v.median_cooling_rate_c_h,'°C/h')],
  ['Median moisture rise / fall',signed(v.median_moisture_rise_g_m3_h,'g/m³/h')+' / '+signed(v.median_moisture_fall_g_m3_h,'g/m³/h')],
  ['Low-variation windows',pct(v.low_variation_pct)],
  ['Qualified hours',hours(v.observed_hours)],
  ['Hourly windows',num(c.qualified_room_windows,0)+' / '+num(c.clock_hours,0)],
  ['Common meter qualified',num(c.meter_qualified_windows,0)],
  ['Outdoor qualified',num(c.weather_qualified_windows,0)]
 ];
}
function hideResponseTips(){for(const role of RESPONSE_ROOMS)$('science-room-tip-'+role).hidden=true;$('science-today-tip').hidden=true}
function renderResponseTip(role){
 const tip=$('science-room-tip-'+role),r=responseRoom(role);
 tip.replaceChildren(el('strong',LABEL[role]+' · '+periodLabel(selectedHours)));
 if(r)for(const [label,value] of responseRows(r).slice(0,3))metric(tip,label,value);
 else unavailable(tip,'joint');
 if(needsAttention(sourceState.joint))tip.append(point('Snapshot needs attention. See Scientific data quality.','panel-note warn'));
}
function placeResponseTip(tip,e,trigger){
 const box=trigger.getBoundingClientRect();tip.hidden=false;
 const x=e.type==='focus'?box.left+12:e.clientX,y=e.type==='focus'?box.top+12:e.clientY;
 tip.style.left=Math.max(8,Math.min(x+14,innerWidth-tip.offsetWidth-8))+'px';
 tip.style.top=Math.max(8,Math.min(y+14,innerHeight-tip.offsetHeight-8))+'px';
}
function showResponseTip(role,e){
 if(responseDrawer().open||$('tab-analysis').hidden)return;
 hideSummaryTips();
 const tip=$('science-room-tip-'+role);
 if(!tip.hidden)return;
 hideResponseTips();renderResponseTip(role);
 placeResponseTip(tip,e,$('science-room-'+role));
}
function showDailyResponseTip(e){
 if(responseDrawer().open||$('tab-analysis').hidden)return;
 hideSummaryTips();
 const tip=$('science-today-tip');
 if(!tip.hidden)return;
 hideResponseTips();renderDailyResponseCard();
 placeResponseTip(tip,e,$('science-behavior-open'));
}
// Calendar day in the dashboard’s local timezone, never yesterday's last row.
function responseDayKey(now=Date.now()){
 const parts=new Intl.DateTimeFormat('en-US',{timeZone:'Pacific/Saipan',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date(now));
 const part=k=>parts.find(p=>p.type===k)?.value;
 return part('year')+'-'+part('month')+'-'+part('day');
}
function renderDailyResponseCard(){
 const today=responseDayKey(),rows=RESPONSE_ROOMS.map(role=>arr(responseRoom(role)?.daily).find(x=>x.date===today));
 $('science-response-today').textContent='Today · '+today+' ChST';
 $('science-today-tip-title').textContent='Daily response · '+today+' ChST';
 RESPONSE_ROOMS.forEach((role,i)=>{
  $('science-today-temp-'+role).textContent=signed(rows[i]?.median_temperature_rate_c_h,'°C/h');
  $('science-today-ah-'+role).textContent=signed(rows[i]?.median_moisture_rate_g_m3_h,'g/m³/h');
 });
 const body=$('science-response-today-values');body.replaceChildren();
 const fields=[
  ['Qualified windows',v=>num(v?.windows,0)],
  ['Observed hours',v=>hours(v?.observed_hours)],
  ['Median ΔT/h (°C/h)',v=>signed(v?.median_temperature_rate_c_h,'')],
  ['Median ΔAH/h (g/m³/h)',v=>signed(v?.median_moisture_rate_g_m3_h,'')],
  ['Low variation',v=>pct(v?.low_variation_pct)]
 ];
 for(const [label,format] of fields){
  const tr=el('tr'),th=el('th',label);th.scope='row';tr.append(th);
  for(const row of rows)tr.append(el('td',format(row)));
  body.append(tr);
 }
 const status=$('science-response-today-status');
 status.hidden=rows.every(Boolean);
 status.textContent=rows.some(Boolean)?'No qualifying observations today for the other room.':sourceState.joint.report?'No qualifying observations today.':'Waiting for scientific snapshot.';
 const tipStatus=$('science-today-tip-status'),warnings=[];
 if(!status.hidden)warnings.push(status.textContent);
 if(needsAttention(sourceState.joint))warnings.push('Snapshot needs attention. See Scientific data quality.');
 tipStatus.textContent=warnings.join(' · ');tipStatus.hidden=!warnings.length;
}
function renderBehavior(){
 renderDailyResponseCard();
 for(const role of RESPONSE_ROOMS)if(!$('science-room-tip-'+role).hidden)renderResponseTip(role);
 if(responseDrawer().open)renderResponseDetails();
}
function renderResponseStatus(){
 const p=$('science-response-status'),st=sourceState.joint,d=st.report;
 const parts=[periodLabel(selectedHours)+' · observed response'];
 if(d?.start_ms&&d?.end_ms)parts.push(time(d.start_ms)+' – '+time(d.end_ms));
 if(needsAttention(st))parts.push(statusParts(st,false).join(' · '));
 p.textContent=parts.join(' · ');p.className='panel-note'+(needsAttention(st)?' warn':'');
}
function renderResponseChange(){
 const parent=$('science-response-change-content'),st=changeState,d=st.report;
 parent.replaceChildren();
 const dates=d?.start_ms&&d?.end_ms?time(d.start_ms)+' – '+time(d.end_ms):periodLabel(changeHours);
 parent.append(point(dates));
 if(st.error)parent.append(point('Comparison read failed'+(d?' · showing last received snapshot':'')+': '+st.error,'panel-note warn'));
 else if(changeLoading&&!d)parent.append(point('Loading cached comparison…'));
 if(d&&(d.stale||d.cache_status==='attention'||d.last_error))parent.append(point(statusParts(st,false).join(' · '),'panel-note warn'));
 const reg=d?.environmental_response?.rooms?.[responseRole]?.regime_comparison;
 if(!reg){
  if(!changeLoading||d)parent.append(point(d?.status==='pending'?'Waiting for the scientific worker to publish this period.':'Comparison unavailable for this period.'));
  return;
 }
 if(['observed','limited_matched_evidence'].includes(reg.status)){
  metric(parent,'Matched earlier / recent windows',num(reg.early_windows,0)+' / '+num(reg.recent_windows,0));
  metric(parent,'Matched operating/weather groups',num(reg.matched_strata,0));
  metric(parent,'Change in temperature rate',signed(reg.temperature_shift_c_h,'°C/h'));
  metric(parent,'Change in moisture rate',signed(reg.moisture_shift_g_m3_h,'g/m³/h'));
  metric(parent,'Assessment',reg.status==='limited_matched_evidence'?'Limited matched evidence · more groups needed':reg.temperature_candidate||reg.moisture_candidate?'Candidate response shift · '+[reg.temperature_candidate?'temperature':null,reg.moisture_candidate?'moisture':null].filter(Boolean).join(' and '):'No qualifying shift detected');
 }else{
  parent.append(point(reg.status==='insufficient_window'?'At least 48 hours are required for a comparison.':'Not enough comparable observations yet. Try a longer comparison period.'));
  metric(parent,'Matched operating/weather groups',num(reg.matched_strata,0));
 }
 parent.append(point('Earlier and recent periods are matched by weather, starting conditions and measured operation. Differences are exploratory; they do not establish a physical cause.'));
}
async function loadResponseChange({automatic=false}={}){
 if(!responseDrawer().open||!responseRole||$('tab-analysis').hidden||document.hidden)return;
 const requested=Number($('science-response-change-hours').value),changed=requested!==changeHours;
 if(changed){changeHours=requested;changeState={};changeLoading=false}
 // Reuse the exact report currently displayed whenever the periods coincide.
 if(requested===selectedHours&&sourceState.joint.report){
  ++changeEpoch;changeLoading=false;changeState={...sourceState.joint};renderResponseChange();return;
 }
 if(changeLoading&&!changed)return;
 if(automatic&&!changed&&Date.now()-changeLastFetch<(!changeState.report||needsAttention(changeState)?55000:295000))return;
 const generation=++changeEpoch;
 changeLoading=true;changeLastFetch=Date.now();renderResponseChange();
 try{
  const d=await readJoint(requested);
  if(generation!==changeEpoch||!responseDrawer().open)return;
  changeState={report:d};
 }catch(e){
  if(generation!==changeEpoch||!responseDrawer().open)return;
  changeState.error=e.message||String(e);
 }finally{
  if(generation===changeEpoch&&responseDrawer().open){changeLoading=false;renderResponseChange()}
 }
}
function renderResponseDetails(){
 const overview=$('science-response-room-detail'),detail=$('science-response-content');
 renderResponseStatus();
 overview.hidden=!responseRole;
 $('science-response-change').hidden=!responseRole;
 detail.hidden=Boolean(responseRole);
 if(!responseRole){renderEnvironmentResponse(detail);return}
 const r=responseRoom(responseRole);overview.replaceChildren();
 if(!r){unavailable(overview,'joint');return}
 const summary=el('section',undefined,'card');summary.append(el('h2','Observed behavior'));
 for(const [label,value] of responseRows(r))metric(summary,label,value);
 const v=r.response||{};
 metric(summary,'Median net temperature change',signed(v.median_temperature_rate_c_h,'°C/h'));
 metric(summary,'Median net moisture change',signed(v.median_moisture_rate_g_m3_h,'g/m³/h'));
 metric(summary,'Median hourly temperature range',num(v.median_temperature_range_c,2,'°C'));
 metric(summary,'Median hourly moisture range',num(v.median_moisture_range_g_m3,2,'g/m³'));
 summary.append(point('Measured changes over hourly observation spans of at least 45 minutes. Low variation: temperature range ≤0.2 °C and absolute humidity range ≤0.3 g/m³; not proof of equilibrium or equipment causality.'));
 overview.append(summary);
}
function renderEnvironmentResponse(detail){
 const previouslyOpen=new Set([...detail.querySelectorAll('details[open]')].map(d=>d.querySelector(':scope > summary')?.textContent));
 detail.replaceChildren();
 const rooms=RESPONSE_ROOMS.map(role=>[role,responseRoom(role)]).filter(([,r])=>r);
 if(!rooms.length){unavailable(detail,'joint');return}
 if(rooms.length<RESPONSE_ROOMS.length)detail.append(point('Response data unavailable for '+LABEL[RESPONSE_ROOMS.find(role=>!responseRoom(role))]+'.'));
 const dim={temperature:'Temperature',moisture:'Moisture',combined:'Both objectives'};
 const recovery=sub(detail,'Recovery performance');
 table(recovery,['Room','Objective','Confirmed excursions','Complete recoveries','Median observed time','Meter-qualified recoveries','Median common energy','Median estimated cost'],rooms.flatMap(([role,r])=>Object.entries(r.recoveries||{}).map(([k,v])=>[
  LABEL[role],dim[k],num(v.confirmed_excursions,0),num(v.complete_recoveries,0),num(v.median_recovery_minutes,1,'min'),num(v.energy_qualified_recoveries,0),wh(v.median_common_energy_wh),cost(v.median_common_cost_usd,4)
 ])));
 recovery.append(point('Two consecutive out-of-band observations and two in-band observations confirm an excursion and return. Gaps and censored boundaries are excluded from complete recoveries. Energy covers the three common meters; rooms and objectives may overlap and must not be summed.'));
 const rec=sub(detail,'Recent observed episodes');
 table(rec,['Room','Objective','First observed outside','Last observed / return','Observed duration','Outcome','Common meter coverage'],rooms.flatMap(([role,r])=>Object.entries(r.recoveries||{}).flatMap(([k,v])=>arr(v.recent).map(x=>[
  LABEL[role],dim[k],time(x.start_ms),time(x.end_ms),num(x.observed_minutes,1,'min'),x.complete?'Recovered':(x.left_censored?'Left-censored · ':'')+titleCase(x.end_reason),pct(x.equipment?.coverage_pct)
 ]))));
 const profiles=sub(detail,'Response by measured operation');
 table(profiles,['Room','Setting','Room fan','Fan running power','Compressor duty','Windows (outdoor qualified)','Provisional mapping windows','Median ΔT/h','Median ΔAH/h','Outdoor − indoor AH','Common mean power'],rooms.flatMap(([role,r])=>arr(r.operating_profiles).map(x=>[
  LABEL[role],titleCase(x.setting),titleCase(x.room_fan),num(x.median_room_fan_running_power_w,1,'W'),pct(x.median_compressor_duty_pct),num(x.windows,0)+' ('+num(x.weather_qualified_windows,0)+')',num(x.provisional_windows,0),signed(x.median_temperature_rate_c_h,'°C/h'),signed(x.median_moisture_rate_g_m3_h,'g/m³/h'),signed(x.median_outdoor_moisture_gradient_g_m3,'g/m³'),num(x.median_common_power_w,1,'W')
 ])));
 profiles.append(point('Common meter coverage ≥95%; duty categories: off, mixed, mostly on (≥80%). Different weather, settings and prior operation can confound these observations.'));
 const daily=sub(detail,'Daily response comparison');
 const dates=[...new Set(rooms.flatMap(([,r])=>arr(r.daily).map(x=>x.date)))].sort();
 table(daily,['Date','Room','Qualified windows','Observed hours','Median ΔT/h','Median ΔAH/h','Low variation'],dates.flatMap(date=>RESPONSE_ROOMS.map(role=>{
  const x=arr(responseRoom(role)?.daily).find(v=>v.date===date);
  return [date,LABEL[role],num(x?.windows,0),hours(x?.observed_hours),signed(x?.median_temperature_rate_c_h,'°C/h'),signed(x?.median_moisture_rate_g_m3_h,'g/m³/h'),pct(x?.low_variation_pct)];
 })));
 for(const disclosure of detail.querySelectorAll('details'))disclosure.open=previouslyOpen.has(disclosure.querySelector(':scope > summary')?.textContent);
}
function openResponseDrawer(role,trigger){
 const drawer=responseDrawer();
 if(drawer.open)return;
 closeDrawer(false);hideResponseTips();responseRole=role;responseTrigger=trigger;
 changeEpoch++;changeState={};changeLoading=false;changeLastFetch=0;
 changeHours=selectedHours===672?672:168;$('science-response-change-hours').value=String(changeHours);
 $('science-response-title').textContent=role?LABEL[role]+' · Environmental behavior':'Environmental behavior and recovery';
 $('science-response-content').replaceChildren();
 renderResponseDetails();
 drawer.showModal();
 $('science-response-close').focus({preventScroll:true});drawer.scrollTop=0;
 if(role)loadResponseChange();
}
function bindResponseCards(){
 const drawer=responseDrawer();
 for(const role of RESPONSE_ROOMS){
  const card=$('science-room-'+role),tip=$('science-room-tip-'+role);
  card.addEventListener('focus',e=>showResponseTip(role,e));
  card.addEventListener('blur',()=>{tip.hidden=true});
  card.addEventListener('click',()=>openResponseDrawer(role,card));
 }
 const behavior=$('science-behavior'),trigger=$('science-behavior-open');
 // One active popup: the room icon takes precedence over the surrounding card.
 // Pointerover handles moving between the icon and the card without leaving it.
 behavior.addEventListener('pointerover',e=>{
  const role=e.target.closest('[data-response-room]')?.dataset.responseRoom;
  if(RESPONSE_ROOMS.includes(role))showResponseTip(role,e);else showDailyResponseTip(e);
 });
 behavior.addEventListener('pointerleave',hideResponseTips);
 trigger.addEventListener('focus',showDailyResponseTip);
 trigger.addEventListener('blur',()=>{$('science-today-tip').hidden=true});
 trigger.addEventListener('click',()=>openResponseDrawer(null,trigger));
 behavior.addEventListener('click',e=>{if(!e.target.closest('button'))openResponseDrawer(null,trigger)});
 $('science-response-close').addEventListener('click',()=>drawer.close());
 $('science-response-change-hours').addEventListener('change',()=>loadResponseChange());
 drawer.addEventListener('close',()=>{
  changeEpoch++;changeLoading=false;responseRole=null;
  if(responseTrigger?.isConnected)responseTrigger.focus();
  responseTrigger=null;hideResponseTips();
 });
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!drawer.open)hideResponseTips()});
 window.addEventListener('resize',hideResponseTips);
 for(const b of document.querySelectorAll('[data-tab]'))if(b.dataset.tab!=='analysis')b.addEventListener('click',()=>{hideResponseTips();if(drawer.open)drawer.close()});
}

// Compact analysis cards: only cached aggregates are read here; opening a
// drawer does not run another scientific calculation or fetch another report.
const CARD_PANELS={combined:'science-combined',equipment:'science-equipment',comparison:'science-comparison',runs:'science-runs-panel',quality:'science-quality'};
let equipmentRole=null;
function equipmentStats(role){
 const d=data(role==='frigidaire'?'frig':'joint'),m=d?.meters?.[role]||{};
 if(role==='frigidaire')return {power:d?.cycles?.median_running_power_w,duty:d?.energy?.compressor_duty_pct,energy:d?.energy?.recorded_nonnegative_counter_increase_kwh,cost:d?.energy?.estimated_total_cost_usd,coverage:d?.coverage?.coverage_pct,complete:d?.cycles?.complete_runs,partial:d?.cycles?.partial_runs};
 return {power:m.median_running_sample_power_w,duty:m.duty_pct,energy:m.energy_kwh,cost:m.cost_usd,coverage:m.coverage_pct,complete:m.runs?.complete_runs,partial:m.runs?.partial_runs};
}
function equipmentRows(role){
 const v=equipmentStats(role);
 return [['Median running power',num(v.power,2,'W')],[role==='frigidaire'?'Compressor duty':'Running duty',pct(v.duty)],['Observed energy',kw(v.energy)],['Estimated cost',cost(v.cost,3)],['Meter coverage',pct(v.coverage)],['Complete / partial runs',num(v.complete,0)+' / '+num(v.partial,0)]];
}
function observedRange(rows,key,format){
 const values=rows.map(r=>r[key]).filter(finite);
 if(!values.length)return '—';
 const lo=Math.min(...values),hi=Math.max(...values);
 return lo===hi?format(lo):format(lo)+' – '+format(hi);
}
function cardStatus(source){
 const st=sourceState[source],r=st.report;
 if(st.error)return data(source)?'Read failed · retained snapshot':'Read failed';
 if(!r)return 'Awaiting snapshot';
 if(r.stale)return 'Stale snapshot';
 if(r.cache_status==='attention'||r.last_error)return 'Worker attention';
 return r.status==='observed'?'Observed':titleCase(r.status);
}
function renderSummaryCards(){
 const j=data('joint'),f=data('frig'),t=j?.combined?.total||{},settingsRows=arr(j?.combined?.by_setting);
 const set=(id,value)=>{$('science-card-'+id).textContent=value};
 for(const key of Object.keys(CARD_PANELS)){
  set(key+'-period',periodLabel(selectedHours)+(key==='comparison'?' · by Frigidaire setting':''));
  const drawer=$(CARD_PANELS[key]);
  drawer.querySelector('[data-science-drawer-period]').textContent=periodLabel(selectedHours)+' · observed data';
 }
 set('energy',kw(t.energy_kwh));set('cost',cost(t.cost_usd));set('normalized-cost',cost(t.cost_per_24_observed_hours));set('fan-share',pct(t.fan_energy_share_pct));
 for(const role of ROLES){
  const v=equipmentStats(role);
  $('science-equipment-power-'+role).textContent=num(v.power,1,'W');
  $('science-equipment-duty-'+role).textContent=pct(v.duty);
 }
 set('setting-count',j&&Array.isArray(j.combined?.by_setting)?num(settingsRows.length,0):'—');
 set('setting-cost',observedRange(settingsRows,'cost_per_24_observed_hours',cost));
 set('setting-band',observedRange(settingsRows,'both_rooms_in_baseline_pct',pct));
 set('joint-runs',num(j?.run_count,0));set('frig-runs',num(f?.run_count,0));
 for(const source of ['joint','frig']){
  set(source+'-coverage',pct(data(source)?.coverage?.coverage_pct));
  const status=$('science-card-'+source+'-status');status.textContent=cardStatus(source);status.classList.toggle('attention',needsAttention(sourceState[source]));
 }
 for(const key of Object.keys(CARD_PANELS))if(!$('science-card-'+key+'-tip').hidden)renderCardTip(key);
 for(const role of ROLES)if(!$('science-equipment-tip-'+role).hidden)renderCardTip('equipment',role);
 applyEquipmentFilter();
}
function hideSummaryTips(){
 for(const key of Object.keys(CARD_PANELS))$('science-card-'+key+'-tip').hidden=true;
 for(const role of ROLES)$('science-equipment-tip-'+role).hidden=true;
}
function renderCardTip(key,role=null){
 const card=$('science-card-'+key+'-open'),tip=role?$('science-equipment-tip-'+role):$('science-card-'+key+'-tip');
 const j=data('joint'),f=data('frig'),t=j?.combined?.total||{};
 tip.replaceChildren(el('strong',(role?DEVICE[role]:card.textContent)+' · '+periodLabel(selectedHours)));
 const rows=items=>{for(const [label,value] of items)metric(tip,label,value)};
 const attention=sources=>{for(const source of sources)if(needsAttention(sourceState[source]))tip.append(point(titles[source]+': '+cardStatus(source),'panel-note warn'))};
 if(key==='combined'){
  rows([['Common meter coverage',pct(j?.coverage?.coverage_pct)],['Observed hours',hours(t.observed_hours)],['Energy',kw(t.energy_kwh)],['Estimated cost',cost(t.cost_usd)],['Cost / 24 observed h',cost(t.cost_per_24_observed_hours)],['Combined Vornado share',pct(t.fan_energy_share_pct)]]);
  for(const r of ROLES)metric(tip,DEVICE[r],kw(t.energy_kwh_by_device?.[r]));
  attention(['joint']);
 }else if(key==='equipment'){
  for(const r of role?[role]:ROLES){
   if(role)rows(equipmentRows(r));
   else metric(tip,DEVICE[r],kw(equipmentStats(r).energy)+' · '+cost(equipmentStats(r).cost,3));
  }
  tip.append(point('Independent meter intervals; not directly additive to common totals.'));
  attention(role?[role==='frigidaire'?'frig':'joint']:['joint','frig']);
 }else if(key==='comparison'){
  const groups=arr(j?.combined?.by_setting);
  if(!groups.length)tip.append(point('No qualifying setting comparisons.'));
  for(const r of groups){
   metric(tip,clean(r.setting),cost(r.cost_per_24_observed_hours)+' / 24h');
   metric(tip,'Common hours · both rooms in baseline',hours(r.observed_hours)+' · '+pct(r.both_rooms_in_baseline_pct));
  }
  tip.append(point('Observed comparisons, not forecasts or recommendations.'));
  attention(['joint']);
 }else if(key==='runs'){
  rows([['Joint run records',num(j?.run_count,0)],['Frigidaire run records',num(f?.run_count,0)],['Frigidaire complete / partial',num(f?.cycles?.complete_runs,0)+' / '+num(f?.cycles?.partial_runs,0)]]);
  tip.append(point('Reports overlap; do not add these counts.'));
  attention(['joint','frig']);
 }else{
  for(const source of ['joint','frig']){
   const v=data(source)?.coverage||{};
   rows([[titles[source],cardStatus(source)],['Observed coverage',pct(v.coverage_pct)+' · '+hours(v.observed_hours)],['Recorded gaps',num(v.gap_count,0)]]);
  }
 }
 return tip;
}
function applyEquipmentFilter(){
 const fans=$('science-fans'),frig=$('science-frig');
 fans.hidden=equipmentRole==='frigidaire';frig.hidden=Boolean(equipmentRole&&equipmentRole!=='frigidaire');
 for(const card of fans.querySelectorAll('[data-meter-role]'))card.hidden=Boolean(equipmentRole&&card.dataset.meterRole!==equipmentRole);
}
function openAnalysisCard(key,trigger,role=null){
 const drawer=$(CARD_PANELS[key]);if(drawer.open)return;
 hideResponseTips();hideSummaryTips();
 equipmentRole=key==='equipment'?role:null;applyEquipmentFilter();
 if(key==='equipment')$('science-equipment-title').textContent=role?DEVICE[role]+' · Equipment analysis':'Equipment analysis';
 for(const d of drawer.querySelectorAll('details'))d.open=false;
 drawer.showModal();drawer.querySelector('[data-science-close]').focus({preventScroll:true});drawer.scrollTop=0;
 if(key==='runs'&&!runLoading)loadRuns(runOffset);
 // Native dialog restores focus to the invoking button; for a card-body
 // click the explicit trigger ensures the same keyboard return target.
 drawer._scienceTrigger=trigger;
}
function bindSummaryCards(){
 for(const [key,id] of Object.entries(CARD_PANELS)){
  const card=$('science-card-'+key),trigger=$('science-card-'+key+'-open'),drawer=$(id);
  const show=(e,role=null)=>{
   if($('tab-analysis').hidden||document.querySelector('#tab-analysis dialog[open]'))return;
   const tip=role?$('science-equipment-tip-'+role):$('science-card-'+key+'-tip');
   if(!tip.hidden)return;
   hideResponseTips();hideSummaryTips();renderCardTip(key,role);
   placeResponseTip(tip,e,role?$('science-equipment-'+role):trigger);
  };
  card.addEventListener('pointerover',e=>show(e,e.target.closest('[data-equipment-role]')?.dataset.equipmentRole||null));
  card.addEventListener('pointerleave',hideSummaryTips);
  trigger.addEventListener('focus',e=>show(e));
  trigger.addEventListener('blur',hideSummaryTips);
  trigger.addEventListener('click',()=>openAnalysisCard(key,trigger));
  card.addEventListener('click',e=>{if(!e.target.closest('button'))openAnalysisCard(key,trigger)});
  if(key==='equipment')for(const role of ROLES){
   const button=$('science-equipment-'+role);
   button.addEventListener('focus',e=>show(e,role));button.addEventListener('blur',hideSummaryTips);
   button.addEventListener('click',()=>openAnalysisCard(key,button,role));
  }
  drawer.querySelector('[data-science-close]').addEventListener('click',()=>drawer.close());
  drawer.addEventListener('close',()=>{
   if(key==='runs'){runSerial++;runAbort?.abort();runLoading=false;closeDrawer(false)}
   if(key==='equipment'){equipmentRole=null;applyEquipmentFilter()}
   if(!$('tab-analysis').hidden)drawer._scienceTrigger?.focus({preventScroll:true});
   drawer._scienceTrigger=null;hideSummaryTips();
  });
 }
 document.addEventListener('keydown',e=>{if(e.key==='Escape')hideSummaryTips()});
 window.addEventListener('resize',hideSummaryTips);
 for(const b of document.querySelectorAll('[data-tab]'))if(b.dataset.tab!=='analysis')b.addEventListener('click',()=>{
  hideSummaryTips();closeDrawer(false);
  for(const id of Object.values(CARD_PANELS))if($(id).open)$(id).close();
 });
 renderSummaryCards();
}

function renderSource(source){
 if(source==='joint'){combined();fans();comparison();cycles();renderBehavior()}else{frig();settings()}
}
async function loadSource(source,generation,requested,signal,force){
 const st=sourceState[source];let changed=false;
 try{
  let d;
  if(source==='joint')d=await readJoint(requested,{force});
  else{
   const res=await fetch(endpoints[source]+'?hours='+requested,{cache:'no-store',signal});
   if(!res.ok)throw Error('HTTP '+res.status);
   d=await res.json();
  }
  if(generation!==epoch||signal.aborted)return false;
  validateReport(d,requested);
  // Do not rebuild tables/scroll positions when the worker has not published a new revision.
  changed=!st.report||st.report.revision!==d.revision||st.report.status!==d.status||Boolean(st.error&&!st.report);
  st.report=d;st.error=null;
 }catch(e){if(generation!==epoch||signal.aborted)return false;changed=!st.report;st.error=e.message||String(e)}
 renderWarnings();if(changed)renderSource(source);renderSummaryCards();
 if(source==='joint'){if(!changed)renderDailyResponseCard();if(responseDrawer().open)renderResponseStatus();}
 return changed;
}
export async function loadScientificAnalysis({automatic=false,force=false}={}){
 if($('tab-analysis').hidden)return;
 if(document.hidden)return;
 loadForecastAnalysis({automatic,force});
 loadResponseModel({automatic,force});
 loadStrategies({automatic,force});
 const requested=Number($('science-hours').value);
 const changed=requested!==selectedHours;
 if(automatic&&!changed){
  const unsettled=Object.values(sourceState).some(s=>!s.report||needsAttention(s));
  if(loading||Date.now()-lastFetch<(requested===24||unsettled?55000:295000))return;
 }
 if(loading&&!changed)return;
 if(changed){selectedHours=requested;abort?.abort();for(const source of ['joint','frig'])sourceState[source]={};invalidateRuns();for(const source of ['joint','frig'])renderSource(source);renderWarnings();quality();renderSummaryCards()}
 const generation=++epoch;abort?.abort();abort=new AbortController();const signal=abort.signal;
 loading=true;lastFetch=Date.now();
 const results=await Promise.allSettled(['joint','frig'].map(source=>loadSource(source,generation,requested,signal,force)));
 if(generation!==epoch)return;
 loading=false;
 if(results.some(x=>x.status==='rejected'))console.error('Scientific view rendering failed',results);
 quality();renderWarnings();renderSummaryCards();
 if(responseDrawer().open)loadResponseChange({automatic:true});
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
 $('science-run-drawer').showModal();$('science-run-close').focus({preventScroll:true});$('science-run-drawer').scrollTop=0;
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
   await loadScientificAnalysis({force:true});return;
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
 bindForecastAnalysis();
 bindResponseModel();
 bindStrategies();
 bindBaseline();
 $('science-hours').addEventListener('change',()=>loadScientificAnalysis());
 bindResponseCards();
 bindSummaryCards();
 $('science-comparison-mode').addEventListener('change',comparison);
 $('science-cycle-mode').addEventListener('change',cycles);
 $('science-run-source').addEventListener('change',()=>{invalidateRuns();loadRuns(0)});
 $('science-runs-prev').addEventListener('click',()=>{if(!runLoading)loadRuns(Math.max(0,runOffset-PAGE_SIZE))});
 $('science-runs-next').addEventListener('click',()=>{if(!runLoading&&runNext!==null)loadRuns(runNext)});
 $('science-run-close').addEventListener('click',()=>closeDrawer());
 $('science-run-drawer').addEventListener('close',()=>{if(drawerTrigger?.isConnected&&$('science-runs-panel').open)drawerTrigger.focus({preventScroll:true});drawerTrigger=null});
 for(const b of document.querySelectorAll('[data-tab]'))if(b.dataset.tab!=='analysis')b.addEventListener('click',()=>closeDrawer(false));
 // Prepare empty sections without contacting the scientific APIs.
 for(const source of ['joint','frig'])renderSource(source);quality();renderSummaryCards();
 invalidateRuns();
}
