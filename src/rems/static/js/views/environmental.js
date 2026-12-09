import {el,localTime} from '../components/formatting.js';
async function loadEnvironmentalResponse(hours){
 const summary=document.getElementById('response-summary'),notes=document.getElementById('response-annotations'),msg=document.getElementById('response-message');
 summary.replaceChildren();notes.replaceChildren();msg.textContent='';
 try{
  const r=await fetch('/api/environmental-response?hours='+encodeURIComponent(hours),{cache:'no-store'});
  if(!r.ok)throw Error('Response API HTTP '+r.status);
  const data=await r.json();
  for(const d of (data.devices||[]).filter(x=>x.source==='shelly_ht_gen3')){
   const card=el('section',undefined,'card');card.append(el('h2',d.label+' · '+d.room));
   const t=d.temperature||{},ah=d.absolute_humidity||{};
   const line=(label,value)=>{const item=el('div',undefined,'metric');item.append(el('span',label),el('span',value));card.append(item)};
   line('Temperature range',t.range==null?'Insufficient data':Number(t.range).toFixed(2)+' °C');
   line('Temperature MAD',t.median_absolute_deviation==null?'Insufficient data':Number(t.median_absolute_deviation).toFixed(2)+' °C');
   line('Absolute humidity range',ah.range==null?'Insufficient data':Number(ah.range).toFixed(2)+' g/m³');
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
  notes.textContent=annotations.length?annotations.length+' explicitly recorded environmental event annotation(s) in this window.':'No explicitly recorded environmental event annotations in this window.';
 }catch(e){msg.textContent='Could not load environmental response: '+e.message;msg.className='history-error'}
}

export { loadEnvironmentalResponse };
