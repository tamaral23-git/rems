// Read-only E5.2c: current one-hour conditional comparisons, not schedules.
const $=id=>document.getElementById(id);
const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n};
const number=x=>typeof x==='number'&&Number.isFinite(x);
const fmt=(x,n=2)=>number(x)?x.toFixed(n):'—';
const dollars=x=>number(x)?'$'+fmt(x,3):'—';
const time=x=>number(x)?new Date(x).toLocaleString('en-US',{timeZone:'Pacific/Saipan',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false})+' ChST':'—';
const roomNames={living_room:'Living room',bedroom:'Bedroom'};
const name=x=>({model_skill_gate_not_met:'Skill gate not met',local_exposure_or_context_unsupported:'No comparable analogs',uncertainty_unavailable:'Uncertainty unavailable',incremental_evidence:'Added skill',no_incremental_evidence:'No added skill',insufficient_evidence:'Insufficient evidence',fan_schedule_mapping_unavailable:'Fan schedule mapping unavailable',recent_fan_running_power_unavailable:'Recent running power unavailable',incomplete_recent_meter_exposure:'Incomplete recent meter exposure',stale_or_missing_room_pair:'Missing or stale room readings',incomplete_weather_or_trend:'Incomplete weather or trend history',awaiting_current_response_model:'Awaiting current response model',response_revision_changed:'Awaiting updated model',strategy_snapshot_stale:'Awaiting fresh evaluation',strategy_version_changed:'Awaiting revised evaluation',scientific_worker_busy:'Scientific processing busy',strategy_disabled:'Disabled'})[x]||String(x||'').replaceAll('_',' ');
let status=null,loading=false,lastFetch=0,failed=false,trigger=null;
const note=(p,t)=>p.append(el('p',t,'panel-note'));
function metric(p,k,v){const d=el('div',undefined,'metric');d.append(el('span',k),el('span',String(v??'—')));p.append(d)}
function section(p,t){const d=el('section',undefined,'card forecast-detail');d.append(el('h3',t,'science-section-title'));p.append(d);return d}
function details(p,t){const d=el('details',undefined,'science-detail');d.append(el('summary',t));p.append(d);return d}
function table(p,headers,rows){
 const w=el('div',undefined,'science-table-wrap');w.tabIndex=0;w.setAttribute('aria-label','Scrollable strategy comparison');
 const t=el('table',undefined,'science-table'),head=el('thead'),tr=el('tr');for(const h of headers){const n=el('th',h);n.scope='col';tr.append(n)}head.append(tr);t.append(head);
 const body=el('tbody');for(const row of rows){const r=el('tr');for(const v of row)r.append(el('td',String(v??'—')));body.append(r)}t.append(body);w.append(t);p.append(w);
}
function stateText(){
 const r=status?.report;
 if(failed||status?.state==='attention')return 'Evaluation unavailable';
 if(r?.state==='awaiting_context')return name(r.reason);
 if(r?.candidate_generation_reason)return name(r.candidate_generation_reason);
 return status?.state==='ready'?'Latest evaluation · 1 h conditional':status?.state==='evaluating'?'Evaluating':name(status?.reason)||'Awaiting evaluation';
}
function decisionText(){
 const r=status?.report;
 if(failed||['attention','stopped'].includes(status?.state))return 'Unavailable';
 if(status?.state==='disabled')return 'Disabled';
 if(!r||r.state!=='evaluated'||r.candidate_generation_reason==='recent_fan_running_power_unavailable')return 'Pending';
 if(!r.counts.candidates||!r.counts.conditional_estimates_both||!r.ranking?.recent_eligible_count)return 'Withheld';
 return r.ranking.state==='compared'?'Compared':'Limited'; // no recommendation
}
function ambiguityRows(p,r){
 for(const [role,label] of Object.entries(roomNames)){
  const e=r.context?.prior?.[role]?.evidence;
  const profile=r.fan_profiles?.[role];
  if(profile)metric(p,label+' measured running power',fmt(profile.on_w,1)+' W'+(profile.off_w_assumed?' · off assumed 0 W':''));
  else if(e)metric(p,label+' measured running power','Unavailable · '+fmt(e.active_minutes,1)+' min active');
  if(number(e?.ambiguous_minutes)&&e.ambiguous_minutes>0)metric(p,label+' relay-on / low power',fmt(e.ambiguous_minutes,2)+' min (ambiguous)');
 }
}
function render(){
 const r=status?.report,counts=r?.state==='evaluated'?r.counts:null;
 $('strategy-summary').textContent=stateText()+(r?.objective_revision?' · rev '+r.objective_revision.number:'');
 $('strategy-count').textContent=counts?counts.recent_candidates+' ('+counts.candidates+' total)':'—';
 $('strategy-support').textContent=counts?.candidates?counts.local_support_both+' / '+counts.candidates:'—';
 $('strategy-estimates').textContent=counts?.candidates?counts.conditional_estimates_both+' / '+counts.candidates:'—';
 $('strategy-decision').textContent=decisionText();
 if(!$('strategy-tip').hidden)renderTip();
 // If current evidence disappears while the drawer is open, remove obsolete
 // numbers instead of leaving historic results looking current.
 if($('strategy-drawer').open && !r)renderDrawer();
}
export async function loadStrategies({automatic=false,force=false}={}){
 if($('tab-analysis').hidden||document.hidden||loading)return;
 if(automatic&&!force&&Date.now()-lastFetch<55000)return;
 loading=true;lastFetch=Date.now();const previous=status?.report?.id;
 try{
  const res=await fetch('/api/operating-strategies',{cache:'no-store'});
  if(!res.ok)throw Error('Unavailable');
  const next=await res.json();if(next.authority!=='observation_only'||typeof next.state!=='string'||(next.report&&(next.report.recommendation!==null||next.report.ranking?.recommendation!=null)))throw Error('Unexpected authority');
  status=next;failed=false;
 }catch(e){status=null;failed=true}
 finally{loading=false;render();if($('strategy-drawer').open&&status?.report?.id!==previous)renderDrawer()}
}
function renderTip(){
 const t=$('strategy-tip');t.replaceChildren(el('strong','Conditional strategy evaluation'));
 const r=status?.report;note(t,stateText());if(!r||r.state!=='evaluated')return;
 metric(t,'Recent exposure fan configurations',r.counts.recent_candidates);
 metric(t,'Historical sensitivity configurations',r.counts.candidates-r.counts.recent_candidates);
 metric(t,'Local support · both rooms',r.counts.local_support_both);
 metric(t,'Qualified estimates · both rooms',r.counts.conditional_estimates_both);
 if(r.ranking){metric(t,'Recent candidates eligible for ranking',r.ranking.recent_eligible_count);metric(t,'Tier 1 · unresolved alternatives',r.ranking.recent_front_count);}
 ambiguityRows(t,r);
 for(const [role,state] of Object.entries(r.model_room_states))metric(t,roomNames[role],name(state));
 note(t,'No recommendations or equipment changes.');
}
function showTip(e){const t=$('strategy-tip'),h=$('strategy-open');if($('strategy-drawer').open||!t.hidden)return;renderTip();t.hidden=false;const r=h.getBoundingClientRect();t.style.left=Math.max(8,Math.min((e?.clientX??r.right)+14,innerWidth-t.offsetWidth-8))+'px';t.style.top=Math.max(8,Math.min((e?.clientY??r.bottom)+14,innerHeight-t.offsetHeight-8))+'px'}
function hideTip(){$('strategy-tip').hidden=true}
function response(x){
 if(!x||!x.prediction)return name(x?.reason)||'—';
 const interval=x.marginal_intervals;
 return fmt(x.prediction[0])+' °C · '+fmt(x.prediction[1])+' g/m³'+
 (interval?' ('+interval[0].map(v=>fmt(v)).join('–')+' °C; '+interval[1].map(v=>fmt(v)).join('–')+' g/m³)':'');
}
function support(x){return x?.support?x.support.neighbor_count+' / '+x.support.distinct_utc_days+' days':'—'}
function distance(x){return x?.distance?fmt(x.distance[0])+' °C / '+fmt(x.distance[1])+' g/m³':'—'}

const rankReason=x=>({both_room_estimates_required:'Both-room estimates required',energy_unavailable:'Energy unavailable',invalid_or_unavailable_envelope:'Invalid or unavailable uncertainty envelope',different_scenario:'Different scenario'})[x]||'—';
const relationText=x=>({dominates_reference:'Dominates reference envelope',dominated_by_reference:'Dominated by reference envelope',unresolved:'Unresolved',not_comparable:'Not comparable'})[x]||'—';
const progressText=x=>({in_band_envelope:'In band',closer_envelope:'Closer',farther_envelope:'Farther',uncertain:'Uncertain',unknown:'Unknown'})[x]||'—';
const range=(v,n=3)=>v?fmt(v[0],n)+'–'+fmt(v[1],n):'—';
const signed=(v,n=3)=>number(v)?(v>0?'+':'')+fmt(v,n):'—';
function rankingSection(p,r){
 const s=section(p,'Conditional strategy ranking');
 const ranking=r.ranking, recent=ranking?.groups?.recent;
 if(!recent){note(s,'Awaiting current ranking evidence.');return}
 metric(s,'Recent configurations eligible',recent.eligible_count+' / '+recent.candidate_count);
 metric(s,'Tier 1 · not dominated',recent.fronts.length?recent.fronts[0].length:'—');
 metric(s,'Comparison tiers',recent.fronts.length||'—');
 if(!recent.eligible_count)note(s,'Withheld: no recent configuration has qualified estimates and valid uncertainty for both rooms.');
 else if(recent.eligible_count===1)note(s,'Limited: only one eligible configuration; no comparison between eligible strategies.');
 else note(s,'Compared within the same assumed Frigidaire exposure. Tier 1 contains the alternatives not dominated by any other qualified candidate; equal tiers are not necessarily equivalent.');
 if(recent.excluded_count)note(s,recent.excluded_count+' configuration(s) excluded for insufficient evidence; no claim of optimality over them.');
 if(!recent.reference_assessment)note(s,'Reference environmental comparison withheld. Conditional energy and cost differences remain arithmetic, not savings predictions.');
 note(s,'Dominance requires no worse energy or room departure even at the compared uncertainty bounds, and at least one strictly better dimension. No comfort weights, joint probability, or predicted recovery time.');
 for(const scenario of r.scenarios){
  const g=ranking.groups[scenario.id];if(!g)continue;
  const d=details(s,scenario.id==='recent'?'Recent exposure · ranking details':'Historical '+scenario.regime+' exposure · sensitivity ranking');
  if(scenario.id!=='recent')note(d,'Separate sensitivity only. Not a controllable Frigidaire setting; never ranked against recent exposure.');
  metric(d,'Eligible / total',g.eligible_count+' / '+g.candidate_count);
  if(!g.eligible_count){note(d,'No eligible strategies.');continue}
  const entries=g.items.filter(x=>x.assessment).sort((a,b)=>a.tier-b.tier||a.candidate_id.localeCompare(b.candidate_id));
  const candidates=new Map(r.candidates.map(x=>[x.id,x]));
  function cycle(x,role){const m=candidates.get(x.candidate_id)?.fan_minutes?.[role];return number(m)?m+'/'+(60-m):'—'}
  table(d,['Tier','LV on/off','BR on/off','kWh / 1 h','Cost / 1 h','Δ kWh vs ref','Δ cost USD','Reference comparison'],entries.map(x=>[
   x.tier,cycle(x,'living_room'),cycle(x,'bedroom'),fmt(candidates.get(x.candidate_id)?.conditional_kwh,3),dollars(candidates.get(x.candidate_id)?.conditional_cost_usd),
   signed(x.conditional_energy_delta_kwh,4),signed(x.conditional_cost_delta_usd,4),relationText(x.reference_relation)]));
  const bounds=details(d,'Environmental departure ranges and progress');
  table(bounds,['Tier','LV on/off','BR on/off','LV T (°C)','LV AH (g/m³)','BR T (°C)','BR AH (g/m³)'],entries.map(x=>[
   x.tier,cycle(x,'living_room'),cycle(x,'bedroom'),...Object.keys(roomNames).flatMap(role=>{
    const v=x.assessment.rooms[role];return [range(v.temperature_departure)+' · '+progressText(v.temperature_progress),range(v.moisture_departure)+' · '+progressText(v.moisture_progress)]})]));
  note(bounds,'Zero departure means an endpoint inside the corresponding baseline. Moisture bounds vary with endpoint temperature. Progress compares each endpoint envelope with its observed starting departure; not a confirmed recovery.');
  const excluded=g.items.filter(x=>!x.assessment);
  if(excluded.length){const e=details(d,'Excluded configurations');table(e,['LV on/off','BR on/off','Reason'],excluded.map(x=>[cycle(x,'living_room'),cycle(x,'bedroom'),rankReason(x.reason)]))}
 }
}

function renderDrawer(){
 const p=$('strategy-body'),r=status?.report;p.replaceChildren();
 $('strategy-period').textContent=r?time(r.issued_ms)+' – '+time(r.target_ms)+' · Objective revision '+(r.objective_revision?.number??'—'):stateText();
 if(!r){note(p,'No current evaluation. Existing equipment operation continues independently.');return}
 if(r.state!=='evaluated'){note(p,name(r.reason)+'. No candidate estimates available.');return}
 rankingSection(p,r);
 const ref=section(p,'Measured-operation reference');
 note(ref,'Assumes the previous hour’s measured power and duty repeat for one hour. It is not a prediction of the current schedule.');
 table(ref,['Device','Prior mean power','Prior duty'],['LV Vornado','BR Vornado','Frigidaire'].map((v,i)=>[v,fmt(r.reference.exposure[2*i],1)+' W',fmt(r.reference.exposure[2*i+1],1)+' %']));
 metric(ref,'Conditional one-hour energy / cost',fmt(r.reference.conditional_kwh,3)+' kWh / '+dollars(r.reference.conditional_cost_usd));
 for(const [key,v] of Object.entries(r.reference.rooms)){metric(ref,roomNames[key]+' estimate',response(v));metric(ref,'Local analogs / distinct days',support(v));}
 const s=section(p,'Candidate comparisons');
 note(s,'Fan durations assume the stated running duty is realized. Relay-on low-power intervals are ambiguous, not running or off; they do not guarantee future fan operation. Frigidaire exposure is held constant within each scenario. No changes to device settings or schedules.');
 ambiguityRows(s,r);
 if(r.candidate_generation_reason)note(s,name(r.candidate_generation_reason));
 else{
  for(const scenario of r.scenarios){
   const group=details(s,scenario.kind==='recent_assumption'?'Recent Frigidaire exposure':'Historical '+scenario.regime+' compressor sensitivity');
   note(group,fmt(scenario.exposure[0],1)+' W · '+fmt(scenario.exposure[1],1)+'% compressor duty'+(scenario.kind==='historical_sensitivity'?' · not a controllable setting':''));
   const rows=r.candidates.filter(v=>v.scenario_id===scenario.id);
   const cycle=(v,role)=>v.fan_minutes[role]+'/'+(60-v.fan_minutes[role]);
   table(group,['LV on/off (min)','BR on/off (min)','kWh / 1 h','Cost / 1 h','LV analogs / days','BR analogs / days'],rows.map(v=>[
      cycle(v,'living_room'),cycle(v,'bedroom'),fmt(v.conditional_kwh,3),dollars(v.conditional_cost_usd),support(v.rooms.living_room),support(v.rooms.bedroom)]));
   for(const [role,label] of Object.entries(roomNames)){
    const d=details(group,label+' · conditional response');
    table(d,['LV on/off','BR on/off','Endpoint / marginal intervals','Distance from baseline (T / AH)'],rows.map(v=>[
       cycle(v,'living_room'),cycle(v,'bedroom'),response(v.rooms[role]),distance(v.rooms[role])]));
   }
  }
 }
 const methods=details(p,'Evidence and limitations');
 for(const [role,state] of Object.entries(r.model_room_states))metric(methods,roomNames[role]+' model',name(state));
 for(const v of r.limitations)note(methods,v);
}
function open(){hideTip();const d=$('strategy-drawer');if(d.open)return;trigger=$('strategy-open');renderDrawer();d.showModal();d.scrollTop=0}
export function bindStrategies(){
 const card=$('strategy-card'),head=$('strategy-open'),drawer=$('strategy-drawer');
 card.addEventListener('mousemove',showTip);card.addEventListener('mouseleave',hideTip);card.addEventListener('click',open);
 head.addEventListener('focus',()=>showTip(null));head.addEventListener('blur',hideTip);
 $('strategy-close').addEventListener('click',()=>drawer.close());
 drawer.addEventListener('close',()=>{trigger?.focus({preventScroll:true});trigger=null;hideTip()});
 drawer.addEventListener('click',e=>{if(e.target===drawer){const r=drawer.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right)drawer.close()}});
 for(const b of document.querySelectorAll('[data-tab]'))if(b.dataset.tab!=='analysis')b.addEventListener('click',()=>{if(drawer.open)drawer.close();hideTip()});
}
