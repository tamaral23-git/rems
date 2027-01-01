import {el,set,localTime} from '../components/formatting.js';
import {getOptionalJson} from '../core/api.js';
import {refreshCommandAudit,rebootDialog,setPendingReboot} from './commands.js';
const reportingNames={reporting:'Reporting',stale:'Stale',collection_error:'Collection error',no_data:'No data',disabled:'Disabled'};
function ageLabel(seconds){if(seconds==null)return 'unknown';if(seconds<120)return Math.round(seconds)+'s ago';if(seconds<7200)return Math.round(seconds/60)+'m ago';return Math.round(seconds/3600)+'h ago'}
function rebootButton(device){const b=el('button','Reboot');b.type='button';b.title='Manually reboot '+device.label;b.addEventListener('click',()=>{setPendingReboot({id:device.id,label:device.label});document.getElementById('reboot-detail').textContent='Reboot '+device.label+'? The device may briefly disconnect.';rebootDialog.showModal()});return b}
function networkDate(value){return value?localTime(value):'—'}
function routerRow(label, detail){const row=el('div',undefined,'status-row');row.append(el('span',label),el('span',detail));return row}
async function renderRouterStatus(result){
 const badge=document.getElementById('router-state'),history=document.getElementById('router-history');
 const latest=result.data?.latest, settings=result.data?.monitoring;
 const checked=latest?.checked_at?Date.parse(latest.checked_at):NaN;
 const interval=Number(settings?.interval_seconds)||60;
 const stale=!Number.isFinite(checked)||Date.now()-checked>Math.max(180000,interval*3000)||checked-Date.now()>120000;
 const enabled=settings?.enabled;
 const states={online:'Online',degraded:'Degraded',wan_unreachable:'WAN offline',router_unreachable:'Router unreachable'};
 const state=(!result.data||!enabled||stale)?'unavailable':latest.state;
 badge.textContent=!result.data?'Monitoring unavailable':!enabled?'Monitoring disabled':stale?'Monitoring stale':states[state]||'Unknown';
 badge.className='system-health '+(state==='online'?'ok':state==='unavailable'?'off':'warn');
 document.getElementById('router-lan').textContent=!latest?'—':latest.router_reachable?'Reachable':'Unreachable';
 document.getElementById('router-probes').textContent=latest?latest.wan_successes+' / '+latest.wan_attempts+' successful':'—';
 document.getElementById('router-last-check').textContent=networkDate(latest?.checked_at);
 document.getElementById('router-auto-recovery').textContent=!settings?'Unknown':!enabled?'Monitoring off':settings.automatic_recovery_enabled?'Enabled':'Disabled';
 const incidents=result.data?.incidents||[],attempts=result.data?.recovery_attempts||[];
 const active=incidents.find(i=>!i.recovered_at);
 document.getElementById('router-detail').textContent=result.error?'Network status unavailable: '+result.error:stale?'No recent network check; displayed readings may be outdated':active?'Active WAN incident #'+active.id+' · confirmed '+networkDate(active.confirmed_at):'No active WAN incident · '+incidents.length+' recorded incident(s) · '+attempts.length+' recorded recovery attempt(s)';
 history.replaceChildren();
 if(!incidents.length&&!attempts.length){history.append(el('p','No recorded WAN incidents or router recovery attempts.','muted'));return}
 for(const incident of incidents.slice(0,10)){
  const outcome=incident.recovered_at?'Recovered '+networkDate(incident.recovered_at):'Not yet recorded as recovered';
  history.append(routerRow('Incident #'+incident.id+' · '+networkDate(incident.confirmed_at),outcome));
 }
 for(const attempt of attempts.slice(0,10)){
  const outcome={command_sent:'Power-cycle command sent',failed:'Command failed',reserved:'Command pending',identity_blocked:'Identity blocked',command_uncertain:'Command uncertain',identity_and_wan_verified:'Plug identity and WAN verified'}[attempt.outcome]||attempt.outcome;
  const row=routerRow('Recovery · incident #'+attempt.incident_id+' · '+networkDate(attempt.attempted_at),outcome);
  row.title=attempt.detail||'';history.append(row);
 }
}
function op(key,level,label,detail){const n=document.getElementById('op-'+key);n.className='op-indicator '+level;n.textContent=label;n.title=detail||label}
function recent(at,seconds,now=Date.now()){const age=(now-Date.parse(at))/1000;return Number.isFinite(age)&&age>=-60&&age<=seconds}
function bucketStatus(status,reports,now=Date.now()){
 const d=status.devices.find(x=>x.type==='frigidaire_cloud'&&x.enabled);
 const b=d?.states?.waterTankFull, r=reports?.devices?.find(x=>x.device_id===d?.id);
 const value=String(b?.value||'').toUpperCase();
 const limit=Math.max(120,3*(Number(status.frigidaire_poll_seconds)||300));
 const valid=r?.state==='reporting'&&b?.quality==='reported'&&recent(b?.at,limit,now);
 if(value==='YES')return valid?['danger','Empty water bucket','Appliance reports full bucket']:['danger','Bucket last seen full','Current bucket status unverified; check appliance'];
 if(valid&&value==='NO')return ['ok','Bucket OK','Appliance reports bucket not full'];
 return ['off','Bucket unknown','No fresh verified bucket status'];
}
function renderOperational(status,reports,meters,network,recovery){
 const devices=status.devices.filter(x=>x.enabled), rs=reports?.devices||[];
 const bad=devices.filter(d=>rs.find(r=>r.device_id===d.id)?.state!=='reporting');
 op('system',!reports?.enabled||!devices.length?'off':bad.length?'warn':'ok',!reports?.enabled||!devices.length?'System unknown':bad.length?'Reporting '+(devices.length-bad.length)+'/'+devices.length:'Reporting OK',bad.map(d=>d.label).join(', ')||'Device reporting health');
 const n=network?.latest, cfg=network?.monitoring;
 const valid=cfg?.enabled&&recent(n?.checked_at,Math.max(180,3*(cfg.interval_seconds||60)));
 const ns=valid?n.state:'unknown';
 op('wan',ns==='online'?'ok':ns==='degraded'?'warn':['wan_unreachable','router_unreachable'].includes(ns)?'danger':'off',({online:'WAN online',degraded:'WAN degraded',wan_unreachable:'WAN offline',router_unreachable:'Router offline'})[ns]||'WAN unknown');
 const plugs=devices.filter(d=>d.type==='shelly_plug_gen4'), ms=meters?.devices||[], active=(recovery?.history||[]).filter(x=>!x.closed_at);
 const frozen=ms.filter(x=>x.suspected_frozen), failed=active.some(x=>x.outcome==='unverified');
 const diagnosticWarnings=ms.filter(x=>x.device_diagnostics?.state==='warning');
 const good=plugs.filter(d=>rs.find(r=>r.device_id===d.id)?.state==='reporting'&&ms.find(m=>m.device_id===d.id)?.device_diagnostics?.state==='no_anomaly_detected'&&['switch_off','idle_or_low_consumption','changing_readings'].includes(ms.find(m=>m.device_id===d.id)?.reason)).length;
 op('meters',failed?'danger':frozen.length||active.length||diagnosticWarnings.length?'warn':meters?.enabled&&plugs.length&&good===plugs.length&&recovery?'ok':'off',failed?'Meter recovery unverified':active.length?'Meter recovery active':frozen.length?'Meter suspected frozen':diagnosticWarnings.length?'Device diagnostic warning':`Meters ${good}/${plugs.length}`, diagnosticWarnings.map(x=>x.label+': '+x.device_diagnostics.issues.join(', ')).join('; ')||'Meter and device diagnostic evidence');
 op('bucket',...bucketStatus(status,reports));
}
function renderMeterRecovery(result,devices){
 const list=document.getElementById('meter-recovery-history');list.replaceChildren();
 const data=result.data, rows=data?.history||[], active=rows.filter(x=>!x.closed_at);
 set('meter-recovery-summary',!data?'History unavailable':(data.enabled?'Enabled':'Disabled')+' · '+active.length+' active · '+rows.length+' recent records');
 if(!rows.length){list.append(el('p',result.error||'No recorded meter recovery attempts.','muted'));return}
 for(const x of rows){const card=el('div',undefined,'card');const label=devices.find(d=>d.id===x.device_id)?.label||x.device_id;
 card.append(el('strong',label+' · #'+x.id),routerRow('Outcome',x.outcome.replaceAll('_',' ')),routerRow('Detected',networkDate(x.suspected_at)),routerRow('Reboot attempted',networkDate(x.attempted_at)),routerRow('Closed',networkDate(x.closed_at)));
 if(x.attempted_at&&x.closed_at){const seconds=(Date.parse(x.closed_at)-Date.parse(x.attempted_at))/1000;if(Number.isFinite(seconds)&&seconds>=0)card.append(routerRow('Attempt to closure',Math.round(seconds)+' s'))}
 card.append(el('p',x.detail||'No additional detail','muted'));list.append(card)}
}
function renderForecastStatus(result){
 const d=result.data, badge=document.getElementById('forecast-health');
 const names={starting:'Starting',running:'Reporting',attention:'Attention',waiting_for_lock:'Deferred',disabled:'Disabled',not_started:'Not started',stopped:'Stopped',stopping:'Stopping'};
 const reasonNames={scientific_worker_busy:'Training deferred: scientific analysis busy',ledger_locked:'Ledger owned by another worker',worker_error:'Worker error',worker_exited:'Worker stopped unexpectedly',compact_repository_required:'Compact repository required',scientific_processing_disabled:'Scientific processing disabled',forecasting_disabled:'Forecasting disabled',invalid_forecast_config:'Invalid forecast configuration',application_worker_not_started:'Application worker not started',shutdown_wait_exceeded:'Shutdown in progress'};
 const number=v=>typeof v==='number'&&Number.isFinite(v);
 const format=(v,n,unit)=>number(v)?v.toFixed(n)+unit:'—';
 const mib=v=>number(v)?(v/1024).toFixed(1)+' MiB':'—';
 const bytes=v=>number(v)?(v/1048576).toFixed(1)+' MiB':'—';
 const healthy=d?.state==='running'&&!d?.stale&&!d?.reason&&d?.model_status==='ready';
 badge.textContent=!d?'Unavailable':d.stale?'Stale':d.reason==='scientific_worker_busy'?'Training deferred':d.model_status==='stale'?'Model stale':d.state==='running'&&!d.last_success_ms?'Starting':names[d.state]||'Unknown';
 badge.className='system-health '+(healthy?'ok':d?.stale||['attention','waiting_for_lock'].includes(d?.state)||d?.reason==='scientific_worker_busy'||d?.model_status==='stale'?'warn':'off');
 const counts=d?.counts, r=d?.resources, rev=d?.revision;
 const note=d?.reason?reasonNames[d.reason]||'Status requires review':'';
 const recent=counts?.recent_24h||{};
 const issued=Object.values(recent).reduce((a,b)=>a+b,0);
 const health=counts?`24h: ${issued} issued · ${recent.qualified??0} qualified · ${recent.unavailable??0} unavailable · ${recent.expired??0} expired · ${counts.pending_total} pending (${counts.verification_due} due)`:'No forecast counts yet';
 set('forecast-status',!d?'Forecast status unavailable':[
  health,d.last_success_ms?'Last successful check: '+localTime(d.last_success_ms):null,note,d.last_error?'Last error: '+d.last_error:null
 ].filter(Boolean).join(' · '));
 set('forecast-resources',r?
  `REMS process: CPU ${format(r.process_cpu_pct_one_core,1,'% (one core)')} · RSS ${mib(r.process_rss_kib)} · disk read/write ${bytes(r.process_read_bytes)} / ${bytes(r.process_write_bytes)} per sample · Forecast tick ${format(r.tick_wall_seconds,3,' s')} (worker CPU ${format(r.worker_cpu_seconds,3,' s')}; whole process CPU ${format(r.process_cpu_seconds_during_tick,3,' s')}) · Ledger ${bytes(r.ledger_bytes)}`:'');
 set('forecast-training',rev?`Last model fit: ${localTime(rev.trained_ms)} · ${format(rev.training_elapsed_seconds,2,' s')} · ${number(rev.source_rows)?rev.source_rows.toLocaleString():'—'} source rows${rev.objective_revision?' · Objective revision '+rev.objective_revision.number:''} · ${d.model_status==='stale'?'stale model; forecasting paused':d.model_status==='awaiting_refit'?'awaiting model refit':'Observation only'}`:d?.enabled?'No model revision yet':'');
}
async function renderSystemStatus(devices,status){
 const [reports,meters,commands,network,recovery,scientific,forecast,response,strategy]=await Promise.all([getOptionalJson('/api/reporting-health'),getOptionalJson('/api/meter-health'),getOptionalJson('/api/commands'),getOptionalJson('/api/network-health'),getOptionalJson('/api/meter-recovery'),getOptionalJson('/api/scientific-status'),getOptionalJson('/api/forecast-status'),getOptionalJson('/api/response-model-status'),getOptionalJson('/api/operating-strategies-status')]);
 const sh=scientific.data, sr=sh?.report; set('scientific-status',!sh||sh.stale?'Status unavailable or stale':`${sr?.status||'unknown'} · Backlog: ${sr?.remaining_backlog??'unknown'} · Last successful cycle: ${sh.last_success?localTime(sh.last_success*1000):'none'} · Raw retention disabled`);
 renderForecastStatus(forecast);
 const responseState=response.data, responseBadge=document.getElementById('response-model-health'),rm=responseState?.report;
 responseBadge.textContent=responseState?.state?.replaceAll('_',' ')||'Unavailable';
 responseBadge.className='system-health '+(responseState?.state==='ready'?'ok':['attention','stale','deferred'].includes(responseState?.state)?'warn':'off');
 set('response-model-system',rm?('Last fit: '+localTime(rm.trained_ms)+' · '+rm.elapsed_seconds+' s · '+rm.source_rows.toLocaleString()+' source rows · Objective revision '+(rm.objective_revision?.number??'—')+' · Observation only'):(responseState?.reason?.replaceAll('_',' ')||'Awaiting model evidence'));
 const strategyState=strategy.data,st=strategyState?.report,sb=document.getElementById('strategy-health');
 sb.className='system-health '+(strategyState?.state==='ready'?'ok':strategyState?.state==='attention'?'warn':'off');
 sb.textContent=strategyState?.state==='ready'?'Ready':strategyState?.state==='attention'?'Attention':strategyState?.state==='disabled'?'Disabled':'Pending';
 set('strategy-system',st?'Last evaluation: '+localTime(st.issued_ms)+' · '+st.counts.candidates+' candidates · '+st.counts.conditional_estimates_both+' both-room estimates · Observation only':strategyState?.reason?.replaceAll('_',' ')||'Awaiting evaluation');

 renderOperational(status,reports.data,meters.data,network.data,recovery.data);
 renderMeterRecovery(recovery,devices);
 const reportById=new Map((reports.data?.devices||[]).map(x=>[x.device_id,x]));
 const meterById=new Map((meters.data?.devices||[]).map(x=>[x.device_id,x]));
 const allowed=new Set(commands.data?.enabled?commands.data.manual_reboot_device_ids||[]:[]);
 const list=document.getElementById('system-list');list.replaceChildren();
 for(const device of devices){
  const report=reportById.get(device.id),meter=meterById.get(device.id);
  const line=el('div',undefined,'status-row system-device'),main=el('div',undefined,'system-device-main'),controls=el('div',undefined,'system-device-controls');
  const state=report?.state||'unknown';
  const badge=el('span',reportingNames[state]||'Health unavailable','system-health '+(state==='reporting'?'ok':state==='disabled'||state==='unknown'?'off':'warn'));
  main.append(el('strong',device.label+' · '),badge);
  const sub=el('div',undefined,'system-subtext');
  if(report){sub.textContent='Last sample: '+ageLabel(report.sample_age_seconds)+' · '+localTime(report.last_sample_at)+' · stale after '+Math.round(report.stale_after_seconds/60)+'m';if(report.collector_error)sub.textContent+=' · Collection error: '+report.collector_error;if(report.note&&state!=='reporting')sub.textContent+=' · '+report.note}
  else{sub.textContent='Reporting health unavailable'+(reports.error?' ('+reports.error+')':'')+' · Last success: '+localTime(device.health?.last_success)}
  main.append(sub);
  if(device.type==='shelly_plug_gen4'){
   if(meter){const names={switch_off:'Off',idle_or_low_consumption:'On · Idle',changing_readings:'Meter: changing',energy_not_advancing_under_load:'Meter: suspected frozen',switch_state_unknown:'Meter: switch state unknown',insufficient_data:'Meter: checking',insufficient_time_coverage_or_stale:'Meter: checking'};const label=names[meter.reason]||'Meter: not verified';const ok=['switch_off','idle_or_low_consumption','changing_readings'].includes(meter.reason);const m=el('span',label,'system-health '+(meter.suspected_frozen?'warn':ok?'ok':'off'));m.title='Independent meter analysis · '+meter.reason;controls.append(m)}
   if(meter?.device_diagnostics?.state==='warning'){const diag=el('span','Device diagnostic warning','system-health warn');diag.title=meter.device_diagnostics.issues.join(', ');controls.append(diag)}
   if(!meter) controls.append(el('span',meters.error?'Meter health unavailable':'Meter not evaluated','system-subtext'));
  }
  if(allowed.has(device.id)&&device.type==='shelly_plug_gen4')controls.append(rebootButton(device));
  line.append(main,controls);list.append(line);
 }
 if(commands.error)list.append(el('p','Manual reboot controls unavailable: '+commands.error,'system-subtext'));
 await Promise.all([refreshCommandAudit(),renderRouterStatus(network)]);
}

export { renderSystemStatus, op };
