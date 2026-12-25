import {el} from '../components/formatting.js';
const endpoint='/api/environmental-context', $=id=>document.getElementById(id);
const labels={building:'Building / envelope',equipment:'Equipment settings',activity:'Activity / occupancy',experiment:'Experiment',network:'Network / data quality',other:'Other',event:'One-time event',interval:'Activity interval',state:'Lasting condition',exact:'Recorded time',approximate:'Approximate time',date:'Date only'};
let initialized=false,editing=null,zone='Pacific/Saipan',scopes=[],busy=false,historySerial=0;
const msg=(t,error=false)=>{const m=$('context-message');m.textContent=t;m.className=error?'history-error':'muted';};
const fmt=(value,precision='exact')=>{
 if(!value)return 'Ongoing';
 const options={timeZone:zone,year:'numeric',month:'short',day:'numeric',...(precision==='date'?{}:{hour:'numeric',minute:'2-digit',second:'2-digit'})};
 return (precision==='approximate'?'Approx. ':'')+new Intl.DateTimeFormat('en-US',options).format(new Date(value))+(precision==='date'?' (date only)':'');
};
function localValue(value,precision='exact'){
 const parts=Object.fromEntries(new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}).formatToParts(new Date(value)).map(p=>[p.type,p.value]));
 const date=parts.year+'-'+parts.month+'-'+parts.day;
 return precision==='date'?date:date+'T'+parts.hour+':'+parts.minute+':'+parts.second;
}
const option=(parent,value,label)=>{const o=el('option',label);o.value=value;parent.append(o);};
function changeType(){
 const kind=$('context-kind').value, precision=$('context-precision'), start=$('context-start'), prior=start.value;
 precision.querySelector('option[value="date"]').disabled=kind==='interval';
 if(kind==='interval'&&precision.value==='date')precision.value='exact';
 start.type=precision.value==='date'?'date':'datetime-local';
 if(prior&&start.type==='date')start.value=prior.slice(0,10);
 if(!start.value)start.value=localValue(Date.now(),precision.value);
 $('context-end-fields').hidden=kind!=='interval';
 $('context-value').placeholder=kind==='state'?'e.g. Installed or Low / Dry / 60%':'e.g. Prepared dinner';
}
function resetForm(){
 editing=null;$('context-form').reset();$('context-start').value=localValue(Date.now());$('context-save').textContent='Record context';
 $('context-edit-caption').textContent='';$('context-withdraw').hidden=true;$('context-cancel').hidden=true;
 $('context-end-fields').hidden=true;changeType();
}
function edit(r,close=false){
 editing=r;for(const [key,val] of Object.entries({kind:r.kind,category:r.category,scope:r.scope,subject:r.subject,value:r.value,precision:r.precision,notes:r.notes})){
  $('context-'+key).value=val;
 }
 changeType();$('context-start').value=localValue(r.start_at,r.precision);
 $('context-end').value=close?localValue(Date.now()):r.end_at?localValue(r.end_at):'';
 $('context-end-precision').value=r.end_precision||'exact';
 $('context-form-panel').open=true;$('context-save').textContent=close?'Record activity end':'Save revision';
 $('context-edit-caption').textContent='Revising '+r.subject+' · revision '+r.revision;
 $('context-cancel').hidden=false;$('context-withdraw').hidden=false;$('context-withdraw').textContent='Withdraw incorrect record';
 $('context-subject').focus();msg('Previous revision is retained.');
}
function record(){
 const val=k=>$('context-'+k).value;const end=val('kind')==='interval'&&val('end')?val('end'):null;
 return {kind:val('kind'),category:val('category'),scope:val('scope'),subject:val('subject').trim(),value:val('value').trim(),start:val('start'),end,precision:val('precision'),end_precision:end?val('end-precision'):null,notes:val('notes').trim()};
}
async function write(data){
 if(busy)return;busy=true;$('context-save').disabled=true;
 try{
  const r=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const d=await r.json();if(!r.ok)throw Error(d.error||'Could not record context');
  resetForm();msg('Context saved; measurements and device controls unchanged.');await loadRegistry();
 }catch(e){msg(e.message,true);}
 finally{busy=false;$('context-save').disabled=false;}
}
function mount(data){
 if(initialized)return;initialized=true;zone=data.timezone;scopes=data.scopes;
 for(const v of data.kinds)option($('context-kind'),v,labels[v]);
 for(const v of data.categories)option($('context-category'),v,labels[v]);
 for(const v of scopes)option($('context-scope'),v,v);
 for(const v of ['exact','approximate','date'])option($('context-precision'),v,labels[v]);
 for(const v of ['exact','approximate'])option($('context-end-precision'),v,labels[v]);
 $('context-timezone').textContent=zone+' local time';
 $('context-kind').onchange=changeType;$('context-precision').onchange=changeType;
 $('context-form').onsubmit=e=>{e.preventDefault();const r=record();void write(editing?{action:'revise',record_id:editing.record_id,revision:editing.revision,record:r}:{action:'create',record:r});};
 $('context-cancel').onclick=()=>{resetForm();msg('');};
 $('context-withdraw').onclick=()=>{
  if(!editing)return;
  if($('context-withdraw').textContent!=='Confirm withdrawal'){$('context-withdraw').textContent='Confirm withdrawal';msg('The record will be excluded from current context; all revisions remain.');return;}
  void write({action:'withdraw',record_id:editing.record_id,revision:editing.revision});
 };
 $('context-range').onchange=loadRegistry;$('context-reload').onclick=loadRegistry;resetForm();
}
function card(r,active=false){
 const item=el('div',undefined,'context-entry');
 const head=el('div',undefined,'context-entry-header');head.append(el('strong',r.subject),el('span',r.scope+' · '+labels[r.category],'muted'));item.append(head);
 item.append(el('div',r.value));
 let timing=fmt(r.start_at,r.precision);
 if(r.kind==='interval')timing+=' → '+fmt(r.end_at,r.end_precision);
 if(r.kind==='state'&&r.effective_end)timing+=' → next recorded condition '+fmt(r.effective_end,r.effective_end_precision||'exact');
 item.append(el('div',labels[r.kind]+' · '+timing+(r.applicability==='uncertain'?' · onset/end uncertain':''),'muted'));
 if(r.notes)item.append(el('p',r.notes,'context-note'));
 const actions=el('div',undefined,'context-actions');
 if(!r.voided){const revise=el('button','Revise');revise.type='button';revise.onclick=()=>edit(r);actions.append(revise);}else item.append(el('p','Withdrawn — excluded from active context','muted'));
 if(!r.voided&&r.kind==='interval'&&!r.end_at){const end=el('button','End activity');end.type='button';end.onclick=()=>edit(r,true);actions.append(end);}
 const hist=el('details'),summary=el('summary',r.source+' · revision '+r.revision);hist.append(summary);
 hist.ontoggle=async()=>{if(!hist.open||hist.dataset.loaded)return;try{
  const resp=await fetch(endpoint+'?record_id='+encodeURIComponent(r.record_id));if(!resp.ok)throw Error('Revision history unavailable');
  const d=await resp.json();for(const v of d.revisions){hist.append(el('p','Revision '+v.revision+' · '+fmt(v.recorded_at)+' · '+v.source+(v.voided?' · withdrawn':'')+' · '+v.value+' · '+fmt(v.start_at,v.precision)+(v.kind==='interval'?' → '+fmt(v.end_at,v.end_precision):'')+(v.notes?' · '+v.notes:''),'muted'));}
  hist.dataset.loaded='true';
 }catch(e){hist.append(el('p',e.message,'muted'));}};
 actions.append(hist);item.append(actions);return item;
}
let lastRegistrySignature='';
async function loadRegistry(){
 const seq=++historySerial;
 try{
  const response=await fetch(endpoint+'?hours='+$('context-range').value,{cache:'no-store'});
  const data=await response.json();if(!response.ok)throw Error(data.error||'Registry unavailable');if(seq!==historySerial)return;
  mount(data);
  const signature=JSON.stringify([data.active,data.records,data.withdrawn,data.truncated]);if(signature!==lastRegistrySignature){
   lastRegistrySignature=signature;
   const active=$('context-active'),history=$('context-records');active.replaceChildren();history.replaceChildren();
   for(const r of data.active)active.append(card(r,true));
   if(!data.active.length)active.append(el('p','No ongoing conditions or activities recorded.','muted'));
   for(const r of data.records)history.append(card(r));
   if(!data.records.length)history.append(el('p','No records in the selected window.','muted'));
   if(data.withdrawn?.length){history.append(el('h4','Withdrawn records'));for(const r of data.withdrawn)history.append(card(r));}
   if(data.truncated)history.append(el('p','More than 500 records; select a shorter period.','muted'));
   $('context-summary').textContent='Environmental context · '+data.active.length+' ongoing';
  }
  return data;
 }catch(e){if(seq===historySerial)msg(e.message,true);return null;}
}
export {loadRegistry};
