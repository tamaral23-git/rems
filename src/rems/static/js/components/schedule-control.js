import {el} from './formatting.js';
export const scheduleDevice='shelly-vornado-lv';
export const isScheduleDevice=id=>[scheduleDevice,'shelly-vornado-br'].includes(id);
const controllers=new Map();
function controller(device){
if(controllers.has(device))return controllers.get(device);
let busy=false,message='',latest=null,request=null;
const url='/api/authoritative-schedule';
const endpoint=(suffix='')=>url+suffix+'?device_id='+encodeURIComponent(device);
function scheduleLabel(s){
 if(!s)return 'Status unavailable';
 if(!s.enabled)return 'Not enabled';
 if(s.anchor===null)return 'Not activated';
 if(s.override)return 'Manual '+(s.override.desired_on?'ON':'OFF')+' — '+({verified:'verified',deferred:'waiting for safety arbitration',failed:'recovery required',requested:'awaiting verification',pending:'awaiting verification',unavailable:'observation unavailable'}[s.override.outcome]||s.override.outcome);
 if(s.suspended)return s.outcome==='manual suspension'?'Paused manually':'Paused — recovery required';
 if(['recovery_requested','deferred_arbitration','pending'].includes(s.outcome))return s.resume_pending?'Resuming schedule — awaiting verification':'Reconciling schedule — awaiting verification';
 if(['verified','recovery_observed_compliant'].includes(s.outcome))return 'Running — device state verified';
 return s.outcome==='armed'?'Starting':'Status awaiting verification';
}
function paint(root){
 root.replaceChildren(el('p','Fan schedule: '+scheduleLabel(latest)));
 if(latest?.enabled&&latest.anchor!==null){const c=el('p');c.dataset.scheduleCountdown=device;root.append(c);updateCountdown(c);}
 if(latest?.enabled&&latest.recoverable&&!busy){const b=el('button','Recover schedule');b.type='button';b.onclick=recover;root.append(b);}
 if(latest?.wait_reason){const w=el('p');w.dataset.scheduleWait=device;root.append(w);updateWait(w);}
 const status=el('p',busy?'Requesting schedule recovery…':message);status.setAttribute('role','status');root.append(status);
}
function repaint(){document.querySelectorAll(`[data-fan-schedule="${device}"]`).forEach(paint);}
async function refreshSchedule(){
 if(request)return request;
 request=(async()=>{try{const r=await fetch(endpoint(),{cache:'no-store'});latest=r.ok?await r.json():null;receivedAt=performance.now();}catch{latest=null;}finally{if(latest?.enabled&&!latest.suspended&&['verified','recovery_observed_compliant'].includes(latest.outcome)&&message.startsWith('Recovery requested'))message='';repaint();}})();
 try{await request;}finally{request=null;}
}
async function recover(){
 if(busy||!latest?.recoverable)return;
 busy=true;message='';repaint();
 try{const r=await fetch(endpoint('/recover'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({confirm:device})});message=r.ok?'Recovery requested. Waiting for device verification.':'Recovery request rejected. Check schedule status.';}catch{message='Unable to confirm recovery request. Check schedule status.';}
 finally{await refreshSchedule();busy=false;repaint();}
}
function mountSchedule(parent){const root=el('div');root.dataset.fanSchedule=device;parent.append(root);paint(root);void refreshSchedule();}

let receivedAt=0;
function updateWait(node){
 if(!latest?.wait_reason){node.textContent='';return;}
 const remaining=latest.retry_at==null?null:Math.max(0,Math.ceil(latest.retry_at-latest.server_time-(performance.now()-receivedAt)/1000));
 node.textContent=latest.wait_reason+(remaining===null?' — retrying automatically':remaining===0?' — retry eligible; awaiting verification':' — retry eligible in '+Math.floor(remaining/60)+'m '+String(remaining%60).padStart(2,'0')+'s');
}
function updateCountdown(node){
 if(latest?.override){const o=latest.override;node.textContent=o.expires===null?'Override until resumed':'Override remaining: '+Math.max(0,Math.ceil((o.expires-latest.server_time-(performance.now()-receivedAt)/1000)/60))+' min';return;}
 if(!latest?.next_transition){node.textContent=latest?.suspended?'No scheduled activity while paused':'Next activity: awaiting verified schedule';return;}
 const remaining=Math.max(0,Math.ceil(latest.next_transition-latest.server_time-(performance.now()-receivedAt)/1000));
 const time=[Math.floor(remaining/3600),Math.floor(remaining/60)%60,remaining%60].map(v=>String(v).padStart(2,'0')).join(':');
 node.textContent=remaining===0?'Transition due — awaiting verification':(latest.desired_on?'Stop in ':'Run in ')+time;
}
setInterval(()=>{document.querySelectorAll(`[data-schedule-countdown="${device}"]`).forEach(updateCountdown);document.querySelectorAll(`[data-schedule-wait="${device}"]`).forEach(updateWait);},1000);
function mountScheduleEditor(parent){
 const root=el('section');parent.append(root);root.append(el('h3','Schedule configuration'));
 const info=el('p','Loading schedule…');root.append(info);
 const fields=el('div');fields.style.display='grid';fields.style.gridTemplateColumns='repeat(auto-fit,minmax(160px,1fr))';fields.style.gap='12px';fields.style.marginBottom='12px';root.append(fields);
 const inputs=['Run duration (minutes)','Stop duration (minutes)'].map(name=>{const label=el('label',name);const input=el('input');input.type='number';input.min=5;input.max=1440;input.step=1;label.style.display='flex';label.style.flexDirection='column';label.style.gap='6px';input.style.width='100%';input.style.boxSizing='border-box';label.append(input);fields.append(label);return input;});
 const save=el('button','Apply schedule');save.type='button';save.disabled=true;root.append(save);
 const msg=el('p');msg.setAttribute('role','status');root.append(msg);
 let revision=null;
 let pendingRevision=null;
 async function checkVerification(){
  if(!root.isConnected||pendingRevision===null)return;
  await refreshSchedule();
  if(!root.isConnected)return;
  if(latest?.revision===pendingRevision){
   if(latest.suspended){msg.textContent='Schedule saved; paused — check recovery status.';pendingRevision=null;}
   else if(['verified','recovery_observed_compliant'].includes(latest.outcome)){msg.textContent='Schedule saved — device state verified.';pendingRevision=null;}
  }else if(latest?.revision>pendingRevision){msg.textContent='Schedule changed again — reopen panel to refresh.';pendingRevision=null;}
  if(pendingRevision!==null)setTimeout(checkVerification,2000);
 }
 async function load(){await refreshSchedule();if(!latest?.enabled){info.textContent='Schedule unavailable';return;}revision=latest.revision;inputs[0].value=latest.on_seconds/60;inputs[1].value=latest.off_seconds/60;info.textContent=(latest.anchor===null?'Not activated':'REMS managed')+' · Revision '+revision;save.textContent=latest.anchor===null?'Activate schedule':'Apply schedule';save.disabled=latest.anchor===null&&!latest.activatable;}
 save.onclick=async()=>{if(save.disabled||pendingRevision!==null)return;const values=inputs.map(i=>Number(i.value));if(values.some(v=>!Number.isInteger(v)||v<5||v>1440)){msg.textContent='Enter whole minutes from 5 to 1440.';return;}save.disabled=true;inputs.forEach(i=>i.disabled=true);try{const r=await fetch(endpoint(latest?.anchor===null?'/activate':'/configure'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({device_id:device,on_seconds:values[0]*60,off_seconds:values[1]*60,revision})});const data=await r.json();if(!r.ok)throw Error(data.error||'Configuration rejected');msg.textContent='Schedule saved; awaiting device verification.';pendingRevision=data.revision;await load();void checkVerification();}catch(e){msg.textContent=e.message+' — reopen panel to refresh configuration.';}finally{save.disabled=false;inputs.forEach(i=>i.disabled=false);}};
 const controls=el('section');root.append(controls);controls.append(el('h3','Control authority and manual override'));
 const authority=el('p');controls.append(authority);
 const duration=el('select');duration.setAttribute('aria-label','Override duration');for(const [v,t] of [['15','15 minutes'],['30','30 minutes'],['60','60 minutes'],['','Until manually resumed']]){const o=el('option',t);o.value=v;duration.append(o);}const durationLabel=el('label','Override duration');durationLabel.style.display='flex';durationLabel.style.flexDirection='column';durationLabel.style.gap='6px';durationLabel.append(duration);controls.append(durationLabel);
 const actions=el('div');actions.style.display='flex';actions.style.flexWrap='wrap';actions.style.gap='8px';actions.style.margin='12px 0';controls.append(actions);
 const wait=el('p');wait.dataset.scheduleWait=device;controls.append(wait);
 const feedback=el('p');feedback.setAttribute('role','status');
 const buttons=[];let sending=false,requestedMode=null,feedbackMode=null;
 for(const [label,mode,desired] of [['Run override','override',true],['Stop override','override',false],['Resume schedule','resume',null],['Suspend schedule','suspend',null]]){const b=el('button',label);b.type='button';b.dataset.mode=mode;b.dataset.desired=String(desired);buttons.push(b);actions.append(b);b.onclick=async()=>{if(sending)return;sending=true;buttons.forEach(x=>x.disabled=true);try{const r=await fetch(endpoint('/override'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({device_id:device,mode,desired,minutes:mode==='override'&&duration.value?Number(duration.value):null})});const d=await r.json();if(!r.ok)throw Error(d.error);requestedMode=mode;feedbackMode=mode;feedback.textContent='Request accepted — awaiting verification.';}catch(e){feedback.textContent=e.message;}finally{sending=false;await updateAuthority();}};}
 controls.append(feedback);const history=el('details');history.append(el('summary','Recent override history'));const entries=el('div');history.append(entries);controls.append(history);
 async function updateAuthority(){
  await refreshSchedule();if(!root.isConnected)return;
  authority.textContent=scheduleLabel(latest);updateWait(wait);
  const active=latest?.override,manualPause=latest?.outcome==='manual suspension';
  const blocked=!latest?.enabled||!latest.commands_authorized||latest.anchor===null||(latest.suspended&&!manualPause)||['pending','failed'].includes(active?.outcome)||sending;
  for(const b of buttons){
   const mode=b.dataset.mode,desired=b.dataset.desired==='true';
   b.hidden=mode==='resume'?!(active||manualPause):mode==='suspend'?manualPause:false;
   b.disabled=blocked||(mode==='override'&&active?.desired_on===desired);
  }
  duration.disabled=blocked; inputs.forEach(i=>i.disabled=!!active||!!latest?.suspended&&latest?.anchor!==null||!latest?.commands_authorized);
  if(!requestedMode&&feedbackMode&&latest){
   if((feedbackMode==='override'&&!active)||(feedbackMode==='resume'&&(active||manualPause))||(feedbackMode==='suspend'&&!manualPause)){feedback.textContent='';feedbackMode=null;}
  }
  if(requestedMode&&latest){
   if(latest.suspended&&!manualPause||active?.outcome==='failed'){feedback.textContent='Verification unsuccessful — check recovery status.';requestedMode=null;}
   else if(requestedMode==='suspend'&&manualPause){feedback.textContent='Schedule paused; relay state unchanged.';requestedMode=null;}
   else if(requestedMode==='override'&&active?.outcome==='verified'){feedback.textContent='Manual override verified.';requestedMode=null;}
   else if(requestedMode==='override'&&!active&&!latest.resume_pending&&['verified','recovery_observed_compliant'].includes(latest.outcome)){feedback.textContent='Override ended — automated schedule verified.';requestedMode=null;feedbackMode='resume';}
   else if(requestedMode==='resume'&&!active&&!latest.resume_pending&&['verified','recovery_observed_compliant'].includes(latest.outcome)){feedback.textContent='Automated schedule resumed — verified.';requestedMode=null;}
  }
  entries.replaceChildren();
  const rows=latest?.override_history||[];
  for(let i=0;i<rows.length;){
   const [at,event,desired,expires,outcome]=rows[i];let j=i+1;
   if(event==='dispatch'&&outcome==='deferred')while(j<rows.length&&rows[j][1]===event&&rows[j][2]===desired&&rows[j][3]===expires&&rows[j][4]===outcome)j++;
   const suffix=j-i>1?' ('+(j-i)+' attempts; since '+new Date(rows[j-1][0]*1000).toLocaleTimeString()+')':'';
   entries.append(el('p',new Date(at*1000).toLocaleString()+' · '+event+' · '+(desired===null?'':desired?'ON · ':'OFF · ')+outcome+suffix));i=j;
  }
  if(!pendingRevision)save.disabled=!latest?.enabled||!latest.commands_authorized||!!active||(latest.anchor===null?!latest.activatable:latest.suspended||!['verified','recovery_observed_compliant'].includes(latest.outcome));
 }
 void load();void updateAuthority();const timer=setInterval(()=>{if(!root.isConnected){clearInterval(timer);return;}void updateAuthority();},5000);
}

const api={mountSchedule,mountScheduleEditor};controllers.set(device,api);return api;
}
export function mountSchedule(parent,device=scheduleDevice){controller(device).mountSchedule(parent);}
export function mountScheduleEditor(parent,device=scheduleDevice){controller(device).mountScheduleEditor(parent);}
