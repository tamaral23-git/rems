// Latest stored METAR observation, not an independent weather acquisition loop.
import {localTime} from '../components/formatting.js';
import {probe,hideProbe} from './workspace.js';
const $=id=>document.getElementById(id);
const finite=v=>typeof v==='number'&&Number.isFinite(v);
const value=(v,d,u)=>finite(v)?v.toFixed(d)+' '+u:'—';
let last=null,receivedAt=0,error=null,inFlight=null,probeBound=false;
function outdoorProbeRows(){
 const sample=last?.samples?.find(s=>s.at===last.latest_observation);
 const rows=[
  ['Temperature',value(sample?.temperature_c,1,'°C')],
  ['Relative humidity',value(sample?.relative_humidity_pct,1,'%')],
  ['Absolute humidity',value(sample?.absolute_humidity_g_m3,2,'g/m³')],
  ['Dew point',value(sample?.dew_point_c,1,'°C')],
  ['Wind speed',value(sample?.wind_speed_mps,1,'m/s')],
  ['Wind direction',value(sample?.wind_direction_deg,0,'°')],
  ['Wind gust',value(sample?.wind_gust_mps,1,'m/s')],
  ['Observation',sample?localTime(sample.at):'—'],
  ['Status',$('outdoor-status').textContent]
 ];
 if(error||last?.error)rows.push(['Detail',error||last.error]);
 return rows;
}
function bindOutdoorProbe(){
 if(probeBound)return;
 probeBound=true;
 const card=$('outdoor-conditions');
 const show=e=>{
  const box=card.getBoundingClientRect();
  const anchor=e.type==='focus'?{clientX:box.left+12,clientY:box.top+12}:e;
  probe(anchor,'Outdoor Conditions · PGSN',outdoorProbeRows());
 };
 card.addEventListener('pointerenter',show);
 card.addEventListener('pointerleave',hideProbe);
 card.addEventListener('focus',show);
 card.addEventListener('blur',hideProbe);
}
function render(){
 const sample=last?.samples?.find(s=>s.at===last.latest_observation);
 const age=finite(last?.age_seconds)?last.age_seconds+(Date.now()-receivedAt)/1000:null;
 const stale=last?.state==='stale'||(finite(age)&&age>5400);
 const complete=sample&&['temperature_c','relative_humidity_pct','absolute_humidity_g_m3'].every(k=>finite(sample[k]));
 const status=$('outdoor-status');
 $('outdoor-temp').textContent=value(sample?.temperature_c,1,'°C');
 $('outdoor-rh').textContent=value(sample?.relative_humidity_pct,1,'%');
 $('outdoor-ah').textContent=value(sample?.absolute_humidity_g_m3,2,'g/m³');
 $('outdoor-observed').textContent=sample?'Observed '+localTime(sample.at):'No observation available';
 const condition=error?(sample?'Read failed · retained observation':'Unavailable'):!sample?'Unavailable':stale?'Stale observation':last.state==='degraded'?'Collection degraded':!complete?'Partial observation':'Reporting';
 status.textContent=condition+(error&&stale?' · stale':'');
 status.className='status '+(condition==='Reporting'?'ok':error||stale||sample?'warn':'off');

}
export async function loadOutdoorOverview({automatic=false}={}){
 bindOutdoorProbe();
 if($('tab-overview').hidden||document.hidden)return;
 if(inFlight)return inFlight;
 if(automatic&&Date.now()-receivedAt<55000){if(last)render();return}
 inFlight=(async()=>{
  try{
   const r=await fetch('/api/outdoor-environment?hours=24',{cache:'no-store'});
   if(!r.ok)throw Error('HTTP '+r.status);
   const d=await r.json();
   if(d.station!=='PGSN'||!Array.isArray(d.samples))throw Error('Invalid PGSN observations');
   last=d;receivedAt=Date.now();error=null;
  }catch(e){error=e.message||String(e)}
  render();
 })();
 try{await inFlight}finally{inFlight=null}
}
