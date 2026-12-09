import {localTime} from "../components/formatting.js";

const rebootDialog=document.getElementById('reboot-dialog');
let pendingReboot=null;
let activeRebootDeviceId=null;
document.getElementById('reboot-cancel').addEventListener('click',()=>rebootDialog.close());
rebootDialog.addEventListener('close',()=>{pendingReboot=null});
document.getElementById('reboot-ok').addEventListener('click',async()=>{
 const device=pendingReboot;rebootDialog.close();if(!device)return;
 const msg=document.getElementById('command-message');msg.textContent='Sending reboot request…';
 try{const r=await fetch('/api/devices/'+encodeURIComponent(device.id)+'/reboot',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({confirm:device.id})});const result=await r.json();if(r.ok){activeRebootDeviceId=device.id;msg.textContent='Reboot requested · checking recovery…';await refreshCommandAudit();}else{activeRebootDeviceId=null;msg.textContent=result.error||'Command failed';}}catch(e){msg.textContent='Request failed: '+e.message}
});
async function refreshCommandAudit(){
 try{
  const response=await fetch('/api/command-audit',{cache:'no-store'});
  if(!response.ok)throw Error('Audit unavailable');
  const audit=await response.json();
  const last=audit[0];
  const labels={identity_blocked:'Blocked — physical identity unverified',verifying:'Rebooting — checking recovery',recovered:'Recovered — reporting normally',connected_unverified:'Connected — metering not yet verified',recovery_failed:'Recovery failed',error:'Reboot command failed',sent:'Reboot requested'};
  document.getElementById('command-audit').textContent=last?'Latest reboot: '+last.device_id+' · '+(labels[last.outcome]||last.outcome)+' · '+localTime(last.at):'No reboot commands recorded';
  // Keep the immediate command message in sync with the persisted recovery outcome.
  // Only update it for the reboot this browser initiated; never mistake an older audit entry for a new recovery.
  if(activeRebootDeviceId && last && last.device_id===activeRebootDeviceId){
   const outcome=last.outcome;
   document.getElementById('command-message').textContent=labels[outcome]||'Reboot status: '+outcome;
   if(['recovered','connected_unverified','recovery_failed','error'].includes(outcome))activeRebootDeviceId=null;
  }
 }catch(e){document.getElementById('command-audit').textContent='Recovery status unavailable'}
}

function setPendingReboot(value){pendingReboot=value;}
export { refreshCommandAudit, rebootDialog, setPendingReboot };
