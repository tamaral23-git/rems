import {el} from './formatting.js';

// Independent of relay controls: no browser credential fields or arbitrary RPCs.
export function mountSensorProvisioning(parent,device){
 const root=el('section');parent.append(root);
 root.append(el('h3','Sensor connection'));
 root.append(el('p','Wake the H&T with its rear button, then inspect its MQTT connection. No Wi-Fi settings are changed.'));
 const field=el('label','Sensor IP address');field.style.display='flex';field.style.flexDirection='column';field.style.gap='6px';
 const input=el('input');input.type='text';input.placeholder='Private IPv4 address';input.value=device.host||'';field.append(input);root.append(field);
 const actions=el('div');actions.style.display='flex';actions.style.flexWrap='wrap';actions.style.gap='8px';actions.style.margin='12px 0';root.append(actions);
 const inspect=el('button','Inspect connection'),apply=el('button','Apply MQTT settings');inspect.type=apply.type='button';apply.hidden=true;actions.append(inspect,apply);
 const status=el('p','Loading connection status…');status.setAttribute('role','status');root.append(status);
 const result=el('div');root.append(result);
 const history=el('details');history.append(el('summary','Connection repair history'));const entries=el('div');history.append(entries);root.append(history);
 const endpoint='/api/device-management/sensor-provisioning?device_id='+encodeURIComponent(device.id);
 let plan=null,busy=false,authorized=false,initialized=false,actionMessage='';
 function paintButtons(){inspect.disabled=busy||!authorized;apply.disabled=busy||!authorized||!plan;input.disabled=busy;}
 async function refresh(){
  try{
   const r=await fetch(endpoint,{cache:'no-store'}),d=await r.json();if(!r.ok)throw Error(d.error);
   if(!root.isConnected)return;
   authorized=d.commands_authorized&&!!d.identity;
   if(!initialized){input.value=d.host||input.value;initialized=true;}
   status.textContent=(actionMessage?actionMessage+' · ':'')+(d.identity?'Enrolled hardware: '+d.identity:'Hardware identity unavailable')+(d.reporting_after_repair?' · Fresh MQTT report received after repair':d.latest_full_status?' · Last full MQTT report: '+new Date(d.latest_full_status).toLocaleString():' · No full MQTT report yet');
   if(!d.commands_authorized)status.textContent+=' · Commands disabled';
   entries.replaceChildren();
   for(const h of d.history||[]){
    const line=el('p',new Date(h.at*1000).toLocaleString()+' · '+h.event.replaceAll('_',' ')+(h.host?' · '+h.host:''));entries.append(line);
    if(h.previous){const detail=el('details');detail.append(el('summary','Previous MQTT settings (no password)'));for(const [key,val] of Object.entries(h.previous))detail.append(el('p',key+': '+String(val)));entries.append(detail);}
   }
  }catch(e){if(root.isConnected){status.textContent=e.message||'Connection status unavailable';authorized=false;}}
  paintButtons();
 }
 async function send(body){
  const r=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({device_id:device.id,...body})});
  const d=await r.json();if(!r.ok)throw Error(d.error||'Sensor operation rejected');return d;
 }
 input.oninput=()=>{plan=null;apply.hidden=true;result.replaceChildren();paintButtons();};
 inspect.onclick=async()=>{
  if(busy)return;busy=true;plan=null;apply.hidden=true;actionMessage='Inspecting awake sensor…';result.replaceChildren();status.textContent=actionMessage;paintButtons();
  try{
   const d=await send({action:'inspect',host:input.value.trim()});
   actionMessage=d.connected?'MQTT connected':'MQTT not connected';
   result.append(el('p',Object.keys(d.differences).length?'Configuration changes needed:':'MQTT settings match the REMS configuration.'));
   for(const [key,v] of Object.entries(d.differences))result.append(el('p',key+': '+String(v.current)+' → '+String(v.desired)));
   if(d.repair_needed){plan=d.plan;apply.hidden=false;apply.textContent=d.restart_only?'Restart sensor to activate saved settings':'Apply MQTT settings and restart if required';result.append(el('p','Wake the sensor again if needed. The inspection is valid for 3 minutes.'));}
  }catch(e){actionMessage=e.message;}
  finally{busy=false;await refresh();}
 };
 apply.onclick=async()=>{
  if(busy||!plan)return;busy=true;const token=plan;plan=null;apply.hidden=true;actionMessage='Applying MQTT settings…';status.textContent=actionMessage;paintButtons();
  try{const d=await send({action:'apply',plan:token});actionMessage=d.outcome;}
  catch(e){actionMessage=e.message;}
  finally{busy=false;result.replaceChildren();await refresh();}
 };
 void refresh();const timer=setInterval(()=>{if(!root.isConnected){clearInterval(timer);return;}if(!busy)void refresh();},5000);
}
