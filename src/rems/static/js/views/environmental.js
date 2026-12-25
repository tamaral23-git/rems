import {el,localTime} from '../components/formatting.js';
import {loadRegistry} from './context.js';
let responseSerial=0;
async function loadEnvironmentalResponse(hours){
 const serial=++responseSerial;
 const summary=document.getElementById('response-summary'),notes=document.getElementById('response-annotations'),msg=document.getElementById('response-message');
 msg.className='muted';msg.textContent='Loading environmental response…';
 try{
  const r=await fetch('/api/environmental-response?hours='+encodeURIComponent(hours),{cache:'no-store'});
  if(!r.ok)throw Error('Response API HTTP '+r.status);
  const data=await r.json();
  if(serial!==responseSerial)return;
  summary.replaceChildren();notes.replaceChildren();
  for(const d of (data.devices||[]).filter(x=>x.source==='shelly_ht_gen3')){
   const card=el('section',undefined,'card');card.append(el('h2',d.label+' · '+d.room));
   const t=d.temperature||{},ah=d.absolute_humidity||{};
   const line=(label,value)=>{const item=el('div',undefined,'metric');item.append(el('span',label),el('span',value));card.append(item)};
   line('Temperature range',t.range==null?'Insufficient data':Number(t.range).toFixed(2)+' °C');
   line('Temperature MAD',t.median_absolute_deviation==null?'Insufficient data':Number(t.median_absolute_deviation).toFixed(2)+' °C');
   line('Absolute humidity range',ah.range==null?'Insufficient data':Number(ah.range).toFixed(2)+' g/m³');
   const trend=d.trend_3h?.absolute_humidity_g_m3_per_h;
   line('3h moisture trend',trend==null?'Insufficient data':Number(trend).toFixed(3)+' g/m³/h');
   const episodes=d.rebound_candidates||[];
   line('Candidate episodes',String(episodes.length));
   for(const e of episodes){
    const item=el('div',undefined,'status-row');
    const when=e.minimum_at?localTime(e.minimum_at):'Unknown time';
    const drop=e.observed_drop_c==null?'?':Number(e.observed_drop_c).toFixed(2);
    const rebound=e.observed_rebound_c==null?'?':Number(e.observed_rebound_c).toFixed(2);
    item.append(el('span',when+' · drop '+drop+'°C, rebound '+rebound+'°C'),el('span',(e.recovery_status==='observed_to_pre_drop_level'?'Observed recovery':'Partial recovery')+' · '+(e.candidate_count||1)+' grouped'));
    card.append(item);
   }
   if(!episodes.length)card.append(el('p','No qualifying observed rebound episodes in this window.','muted'));
   summary.append(card);
  }
  const annotations=data.event_annotations||[];
  notes.textContent=annotations.length?annotations.length+' legacy environmental event annotation(s) in this window.':'No legacy environmental event annotations in this window.';
  msg.textContent='Analysis updated: '+localTime(Date.now());
 }catch(e){if(serial!==responseSerial)return;msg.textContent='Could not load environmental response: '+e.message;msg.className='history-error'}
}

export async function loadAnalysis(){
 const hours=document.getElementById('analysis-range').value;
 await Promise.all([loadRegistry(),loadEnvironmentalResponse(hours)]);
}
export {loadEnvironmentalResponse};
