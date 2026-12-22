import {localTime} from '../components/formatting.js';
import {state} from '../core/state.js';
import {drawChart} from '../components/charts.js';
import {loadEnvironmentalResponse} from './environmental.js';
const chartSeries=[{id:'temp',metric:'temperature_c',frigidaireMetric:'internal_temperature_c'},{id:'rh',metric:'relative_humidity_pct',frigidaireMetric:'internal_humidity_pct'}];
let historyLoading=false;
async function loadHistory(){
 if(historyLoading)return;
 historyLoading=true;
 const msg=document.getElementById('history-message');msg.className='muted';msg.textContent='Loading history…';
 try{
  const sensors=state.lastDevices.filter(d=>d.enabled&&d.type!=='frigidaire_cloud'&&['bedroom','living room'].includes((d.room||'').toLowerCase().trim())&&(d.metrics?.temperature_c||d.metrics?.relative_humidity_pct));
  const dehumidifier=state.lastDevices.find(d=>d.enabled&&d.type==='frigidaire_cloud');
  const hours=document.getElementById('history-range').value;
  let outdoor=null;
  try { const r=await fetch("/api/outdoor-environment?hours="+hours,{cache:"no-store"}); if(r.ok) outdoor=await r.json(); } catch {}
  const overlay=metric=>document.getElementById("outdoor-overlay").checked&&outdoor?.samples?.length?[{label:"Outdoor PGSN",gapMs:5400000,samples:outdoor.samples.filter(p=>Number.isFinite(p[metric])).map(p=>({t:Date.parse(p.at),value:p[metric]}))}]:[];
  async function getSeries(device,metric){
   const r=await fetch('/api/history?device_id='+encodeURIComponent(device.id)+'&metric='+encodeURIComponent(metric)+'&hours='+hours,{cache:'no-store'});
   if(!r.ok)throw Error('History HTTP '+r.status);
   const data=await r.json();
   return {label:device.label,samples:(data.samples||[]).filter(x=>x.quality!=='stale').map(x=>({t:new Date(x.at).getTime(),value:Number(x.value)})).filter(x=>Number.isFinite(x.t)&&Number.isFinite(x.value))};
  }
  for(const {id,metric,frigidaireMetric} of chartSeries){
   const rooms=await Promise.all(sensors.slice(0,2).map(d=>getSeries(d,metric)));
   drawChart(id,[...rooms,...overlay(metric)],Number(hours));
   const frig=dehumidifier?[await getSeries(dehumidifier,frigidaireMetric)]:[];
   drawChart('frig-'+id,frig,Number(hours));
  }
  const analyticsResponse=await fetch('/api/environmental-history?hours='+hours+'&aggregation_minutes=15',{cache:'no-store'});
  if(!analyticsResponse.ok)throw Error('Environmental history HTTP '+analyticsResponse.status);
  const analytics=await analyticsResponse.json();
  const roomAnalytics=(analytics.devices||[]).filter(d=>d.source==='shelly_ht_gen3'&&['bedroom','living room'].includes((d.room||'').toLowerCase().trim()));
  const makeSeries=(metric)=>roomAnalytics.map(d=>({label:d.label,samples:(d.samples||[]).map(p=>({t:new Date(p.at).getTime(),value:Number(p[metric])}))}));
  drawChart('dew',[...makeSeries('dew_point_c'),...overlay('dew_point_c')],Number(hours));
  drawChart('ah',[...makeSeries('absolute_humidity_g_m3'),...overlay('absolute_humidity_g_m3')],Number(hours));
  drawChart('delta-ah',[{label:'Bedroom − Living Room',samples:(analytics.bedroom_minus_living_room||[]).map(p=>({t:new Date(p.at).getTime(),value:Number(p.absolute_humidity_g_m3)}))}],Number(hours));
  for(const [id,metric] of [['outdoor-delta-temp','temperature_c'],['outdoor-delta-ah','absolute_humidity_g_m3']]){
   drawChart(id,(analytics.indoor_minus_outdoor||[]).map(d=>({label:d.label+' − PGSN',gapMs:5400000,samples:d.samples.filter(p=>Number.isFinite(p[metric])).map(p=>({t:Date.parse(p.at),value:p[metric]}))})),Number(hours));
  }
  document.getElementById('environment-trends').textContent=roomAnalytics.map(d=>d.label+': 3h moisture trend '+(d.trend_3h?.absolute_humidity_g_m3_per_h==null?'insufficient data':d.trend_3h.absolute_humidity_g_m3_per_h.toFixed(3)+' g/m³/h')).join(' · ');
  await loadEnvironmentalResponse(hours);
  msg.textContent='Charts updated: '+localTime(Date.now())+' · PGSN: '+(outdoor?.state||'unavailable');
 }catch(e){msg.textContent='Could not load history: '+e.message;msg.className='history-error'}
 finally{historyLoading=false}
}

export {loadHistory,historyLoading};
