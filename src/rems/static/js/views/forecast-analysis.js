// E4.5b. Persisted, prospective forecasts only; no forecast generation here.
import {el,localTime} from '../components/formatting.js';
const $=id=>document.getElementById(id);
const ROOMS=['living_room','bedroom'];
const LABEL={living_room:'Living room',bedroom:'Bedroom'};
const POLICIES={adaptive_condition:'Condition-adaptive',adaptive_global:'Global-adaptive',persistence:'Persistence'};
const H=[30,60,120,240], FIELDS=['temperature_c','absolute_humidity_g_m3'];
const METRICS=['Temperature','Absolute humidity'], U=['°C','g/m³'];
const DEFAULT='adaptive_condition';
const PAIRING={'exact-v1':'Original exact timestamps','mqtt-pair-15s-v1':'15-second MQTT pairing'};
const pairingLabel=x=>PAIRING[x]||x||'—';
const number=(v,d=2)=>typeof v==='number'&&Number.isFinite(v)?v.toFixed(d):'—';
const valid=v=>typeof v==='number'&&Number.isFinite(v);
const fmt=(v,k)=>valid(v)?number(v)+' '+U[k]:'—';
const label=v=>v?String(v).replaceAll('_',' '):'—';
const period=h=>({24:'24 hours',168:'7 days',672:'28 days'})[h]||'—';
const getLatest=(r,role)=>r?.latest?.[role];
const parent=()=>$('forecast-drawer-body');
let report=null, selected=24, loading=false, lastFetch=0, serial=0, controller, failed=false, trigger=null;
let activeTip=null;
function point(p,text){p.append(el('p',text,'panel-note'))}
function metric(p,name,value){const row=el('div',undefined,'metric');row.append(el('span',name),el('span',value));p.append(row)}
function section(p,title){const d=el('section',undefined,'card forecast-detail');d.append(el('h3',title,'science-section-title'));p.append(d);return d}
function table(p,headers,rows){
 if(!rows.length){point(p,'No qualifying observations yet.');return}
 const wrap=el('div',undefined,'science-table-wrap');wrap.tabIndex=0;wrap.setAttribute('aria-label','Scrollable forecast table');
 const t=el('table',undefined,'science-table'),head=el('thead'),hr=el('tr');
 for(const x of headers){const th=el('th',x);th.scope='col';hr.append(th)}head.append(hr);t.append(head);
 const body=el('tbody');for(const row of rows){const tr=el('tr');for(const x of row)tr.append(el('td',x??'—'));body.append(tr)}t.append(body);wrap.append(t);p.append(wrap);
}
function select(p,id,name,options,value,callback){
 const l=el('label',name);l.htmlFor=id;const s=el('select');s.id=id;
 for(const [v,t] of options){const o=el('option',t);o.value=v;s.append(o)}
 s.value=value;s.addEventListener('change',callback);p.append(l,s);return s;
}
function currentStatus(){return failed?'Forecast ledger unavailable':!report?'Loading forecasts':report.status==='pending'?'Waiting for eligible forecasts':'Latest issued · condition-adaptive'}
function renderCard(){
 $('forecast-card-status').textContent=currentStatus();
 for(const role of ROOMS){
  const r=getLatest(report,role),f=r?.forecasts.find(x=>x.horizon_minutes===120);
  for(let k=0;k<2;k++)$('forecast-'+(k?'ah':'temp')+'-'+role).textContent=fmt(f?.predictions?.[DEFAULT]?.[k],k);
  $('forecast-issued-'+role).textContent=r?'Target '+localTime(f?.due_ms):'';
 }
 if(activeTip)renderTip(activeTip);
}
export async function loadForecastAnalysis({automatic=false,force=false}={}){
 if($('tab-analysis').hidden||document.hidden)return;
 const h=Number($('science-hours').value),change=h!==selected;
 if(loading&&!change)return;
 if(!change&&automatic&&!force&&Date.now()-lastFetch<55000)return;
 if(change){selected=h;report=null;failed=false;renderCard()}
 const token=++serial;controller?.abort();controller=new AbortController();
 loading=true;lastFetch=Date.now();
 try{
  const response=await fetch('/api/forecast-analysis?hours='+h,{cache:'no-store',signal:controller.signal});
  if(!response.ok)throw Error('Forecast analysis unavailable');
  const next=await response.json();
  if(next.hours!==h||!['pending','observed'].includes(next.status))throw Error('Unexpected forecast report');
  if(token!==serial)return;
  report=next;failed=false;
 }catch(e){if(token!==serial)return;report=null;failed=true}
 finally{if(token===serial){loading=false;renderCard()}}
}
function hideTips(){for(const role of ['',...ROOMS])$('forecast-tip'+(role?'-'+role:'')).hidden=true;activeTip=null}
function renderTip(key){
 const role=key==='card'?null:key,t=$('forecast-tip'+(role?'-'+role:''));
 t.replaceChildren(el('strong',role?LABEL[role]+' · latest issue':'Forecast verification · '+period(selected)));
 if(!report||report.status!=='observed'){point(t,currentStatus());return}
 if(role){
  const x=getLatest(report,role);
  if(!x){point(t,'No eligible issue in the selected period.');return}
  point(t,'Issued '+localTime(x.issued_ms)+' · '+POLICIES[DEFAULT]);
  for(const f of x.forecasts){
   const v=f.predictions[DEFAULT];metric(t,f.horizon_minutes+' min',fmt(v[0],0)+' · '+fmt(v[1],1));
  }
 }else{
  const cohort=report.cohorts?.[report.active_pairing]||report;
  for(const k of ['qualified','pending','unavailable','expired'])metric(t,label(k).replace(/^./,c=>c.toUpperCase()),String(cohort.counts[k]));
  point(t,report.active_pairing?pairingLabel(report.active_pairing)+' · room-horizon records':'Room-horizon records · paired target observations only');
  for(const role of ROOMS){
   const rows=report.metrics.filter(x=>x.room===role&&x.horizon_minutes===120&&x.policy===DEFAULT);
   metric(t,LABEL[role]+' · 2 h MAE',FIELDS.map((field,k)=>fmt(rows.find(x=>x.metric===field)?.mae,k)).join(' · '));
  }
 }
}
function showTip(key,e,anchor){
 if($('forecast-drawer').open||activeTip===key)return;
 hideTips();activeTip=key;renderTip(key);
 const t=$('forecast-tip'+(key==='card'?'':'-'+key)),r=anchor.getBoundingClientRect();
 t.hidden=false;const x=e?.clientX??r.right,y=e?.clientY??r.bottom;
 t.style.left=Math.max(8,Math.min(x+14,innerWidth-t.offsetWidth-8))+'px';
 t.style.top=Math.max(8,Math.min(y+14,innerHeight-t.offsetHeight-8))+'px';
}
function svg(parent,tag,attrs={},text){
 const x=document.createElementNS('http://www.w3.org/2000/svg',tag);
 for(const [k,v] of Object.entries(attrs))x.setAttribute(k,String(v));
 if(text!==undefined)x.textContent=text;
 parent.append(x);return x;
}
// Forecasts are endpoints at their due times; qualifying actual measurements
// are dots at the recorded timestamps, not interpolated observations.
function forecastGraph(p,r,k,policy){
 const chart=el('div',undefined,'forecast-chart'),w=600,h=244,L=68,R=20,T=20,B=43;
 p.append(chart);chart.append(el('h4',METRICS[k]+' ('+U[k]+')'));
 const base=k===0?r.revision.baseline.temperature_c:r.revision.ah_reference;
 const data=r.forecasts.map(f=>({f,x:f.due_ms,y:f.predictions[policy][k],band:f.intervals?.[policy]?.[k],actual:f.actual?.[k],actualMs:f.actual_ms}));
 const actual=[{x:r.initial_ms,y:r.initial[k]},...data.filter(a=>valid(a.actual)&&valid(a.actualMs)).map(a=>({x:a.actualMs,y:a.actual}))];
 const ys=[...base,...data.flatMap(d=>[d.y,d.band?.lower,d.band?.upper]),...actual.map(d=>d.y)].filter(valid);
 const ymin=Math.min(...ys),ymax=Math.max(...ys),pad=Math.max((ymax-ymin)*.09,.05),lo=ymin-pad,hi=ymax+pad;
 const start=Math.min(r.issued_ms,...actual.map(d=>d.x)),end=Math.max(...data.map(d=>d.x+5*60000),...actual.map(d=>d.x),r.issued_ms+4*3600000);
 const X=t=>L+(w-L-R)*(t-start)/(end-start),Y=v=>T+(h-T-B)*(hi-v)/(hi-lo);
 const s=svg(chart,'svg',{viewBox:'0 0 '+w+' '+h,role:'img','aria-label':METRICS[k]+' forecast endpoints, empirical intervals and qualified observations'});
 svg(s,'rect',{x:L,y:Y(base[1]),width:w-L-R,height:Math.max(1,Y(base[0])-Y(base[1])),fill:'#74d4a7','fill-opacity':.17});
 for(let i=0;i<=4;i++){const val=lo+(hi-lo)*i/4,y=Y(val);svg(s,'line',{x1:L,y1:y,x2:w-R,y2:y,stroke:'#405268'});svg(s,'text',{x:L-7,y:y+4,'text-anchor':'end',fill:'#c0d4e9','font-size':11},number(val));}
 for(const minutes of [0,30,60,120,180,240]){
  const x=X(r.issued_ms+minutes*60000);svg(s,'text',{x,y:h-B+17,'text-anchor':'middle',fill:'#c0d4e9','font-size':10},minutes===0?'Issue':minutes+'m');
 }
 for(const d of data){
  const x=X(d.x),y=Y(d.y);
  if(d.band){const a=Y(d.band.upper),b=Y(d.band.lower);for(const coords of [[x,a,x,b],[x-5,a,x+5,a],[x-5,b,x+5,b]])svg(s,'line',{x1:coords[0],y1:coords[1],x2:coords[2],y2:coords[3],stroke:'#71b5fb','stroke-width':2,'stroke-opacity':.8});}
  const c=svg(s,'circle',{cx:x,cy:y,r:4,fill:'#71b5fb'});svg(c,'title',{},localTime(d.x)+' · '+fmt(d.y,k));
 }
 for(const d of actual){const c=svg(s,'circle',{cx:X(d.x),cy:Y(d.y),r:4,fill:'#ffba72',stroke:'#142235','stroke-width':1});svg(c,'title',{},localTime(d.x)+' · '+fmt(d.y,k));}
 const legend=el('div',undefined,'forecast-legend');for(const [cls,t] of [['forecast-blue','Predicted endpoint / interval'],['forecast-orange','Qualified measurement'],['forecast-green',k?'AH reference at '+number(r.revision.ah_reference_temperature_c,2)+' °C':'Temperature baseline']]){const l=el('span');l.append(el('i',undefined,cls),document.createTextNode(t));legend.append(l)}chart.append(legend);
}
function showRoom(p,snap,role){
 const r=getLatest(snap,role);
 if(!r){point(p,'No eligible forecast in this period.');return}
 const a=section(p,'Latest issued forecast');
 metric(a,'Published',localTime(r.issued_ms));metric(a,'Initial observation',localTime(r.initial_ms)+' · '+fmt(r.initial[0],0)+' · '+fmt(r.initial[1],1));
 metric(a,'Condition',label(r.condition));metric(a,'Model trained',localTime(r.revision.trained_ms));metric(a,'Revision',r.revision.id.slice(0,12));
 if(r.room_pairing)metric(a,'Observation pairing',pairingLabel(r.room_pairing));
 const objective=r.revision.objective_revision;
 metric(a,'Objective at issue',objective?'Revision '+objective.number+' · '+(objective.effective_ms?localTime(objective.effective_ms):'Initial reference'):'Pre-objective-ledger reference');
 const controls=el('div',undefined,'history-controls');p.append(controls);const content=el('div');p.append(content);
 const pol=select(controls,'forecast-policy','Prediction policy',Object.entries(POLICIES),DEFAULT,render);
 function render(){
  const policy=pol.value;content.replaceChildren();
  for(let k=0;k<2;k++)forecastGraph(content,r,k,policy);
  point(content,'Recorded endpoints only. Uncertainty bars use the recorded historical calibration; missing intervals are not estimated. Absolute-humidity shading is a midpoint-temperature reference, not a fixed moisture compliance band.');
  const detail=section(content,'Forecast targets and verification');
  table(detail,['Horizon / target','Temperature','Absolute humidity','Verification','Observed T / AH'],r.forecasts.map(f=>[
   f.horizon_minutes+' min · '+localTime(f.due_ms),fmt(f.predictions[policy][0],0),fmt(f.predictions[policy][1],1),
   label(f.status)+(f.reason?' · '+label(f.reason):'')+(f.actual_ms?' · '+localTime(f.actual_ms):''),
   f.actual?fmt(f.actual[0],0)+' · '+fmt(f.actual[1],1):'—']));
  const routes=section(content,'Model selection and calibration');
  if(policy==='persistence'){point(routes,'Persistence holds the initial measured value. No calibrated interval is recorded for this comparator.');return}
  table(routes,['Horizon','Metric','Requested → effective','Reason','Interval · calibration samples'],r.forecasts.flatMap(f=>FIELDS.map((_,k)=>{
   const route=f.routes[policy][k],b=f.intervals[policy][k];
   return [f.horizon_minutes+' min',METRICS[k],label(route.requested)+' → '+label(route.effective),label(route.reason),b?fmt(b.lower,k)+' – '+fmt(b.upper,k)+' · n='+b.calibration_samples+' · '+label(b.scope):'Not calibrated'];
  })));
 }
 render();
}
function verificationGraph(p,rows,k){
 if(!rows.length)return;
 const days=[...new Set(rows.map(x=>x.date))].sort(), points=[];
 const first=Date.parse(days[0]),last=Date.parse(days.at(-1));
 for(const d of days){
  const daily=rows.filter(x=>x.date===d);
  for(const x of daily)points.push({date:d,value:x.mae,series:x.policy,n:x.qualified});
  points.push({date:d,value:daily[0].persistence_mae,series:'persistence',n:daily[0].qualified});
 }
 const colors={adaptive_condition:'#71b5fb',adaptive_global:'#ffba72',persistence:'#74d4a7'};
 const chart=el('div',undefined,'forecast-chart');p.append(chart);
 chart.append(el('h4','Daily mean absolute error ('+U[k]+')'));
 const w=600,h=190,L=62,R=24,T=14,B=34,top=Math.max(.01,...points.map(x=>x.value))*1.1;
 const x=d=>first===last?(L+w-R)/2:L+(w-L-R)*(Date.parse(d)-first)/(last-first),y=v=>T+(h-T-B)*(top-v)/top;
 const g=svg(chart,'svg',{viewBox:'0 0 '+w+' '+h,role:'img','aria-label':'Daily mean absolute error on matched qualified forecast targets'});
 for(let i=0;i<=4;i++){const v=top*i/4,z=y(v);svg(g,'line',{x1:L,y1:z,x2:w-R,y2:z,stroke:'#405268'});svg(g,'text',{x:L-6,y:z+4,'text-anchor':'end',fill:'#c0d4e9','font-size':11},number(v));}
 for(const d of [days[0],...(days.length>2?[days[Math.floor(days.length/2)]]:[]),...(days.length>1?[days.at(-1)]:[])]){
  svg(g,'text',{x:x(d),y:h-B+18,'text-anchor':'middle',fill:'#c0d4e9','font-size':11},d.slice(5));
 }
 // Only recorded daily aggregates; neither absent days nor intervening values are fabricated.
 for(const item of points){
  const dx=item.series==='adaptive_condition'?-5:item.series==='adaptive_global'?0:5;
  const dot=svg(g,'circle',{cx:x(item.date)+dx,cy:y(item.value),r:3.8,fill:colors[item.series]});
  svg(dot,'title',{},item.date+' · '+POLICIES[item.series]+' · '+fmt(item.value,k)+' · n='+item.n);
 }
 const legend=el('div',undefined,'forecast-legend');
 for(const [series,cls] of [['adaptive_condition','forecast-blue'],['adaptive_global','forecast-orange'],['persistence','forecast-green']]){
  const l=el('span');l.append(el('i',undefined,cls),document.createTextNode(POLICIES[series]));legend.append(l);
 }
 chart.append(legend);
}
function showPerformance(p,snap){
 const c=section(p,'Prospective verification');
 const methods=Object.keys(snap.cohorts||{});
 const controls=el('div',undefined,'history-controls');p.append(controls);
 const method=methods.length>1?select(controls,'forecast-perf-pairing','Observation pairing',methods.map(x=>[x,pairingLabel(x)]),snap.active_pairing,render):null;
 const room=select(controls,'forecast-perf-room','Room',ROOMS.map(r=>[r,LABEL[r]]),ROOMS[0],render);
 const field=select(controls,'forecast-perf-metric','Metric',FIELDS.map((f,k)=>[f,METRICS[k]]),FIELDS[0],render);
 const horizon=select(controls,'forecast-perf-horizon','Horizon',H.map(h=>[h,h+' min']),120,render);
 const content=el('div');p.append(content);
 function render(){
  const selectedMethod=method?.value||snap.active_pairing,cohort=snap.cohorts?.[selectedMethod]||snap;
  c.replaceChildren(el('h3','Prospective verification','science-section-title'));
  if(selectedMethod)point(c,pairingLabel(selectedMethod));
  for(const key of ['qualified','pending','unavailable','expired'])metric(c,label(key).replace(/^./,x=>x.toUpperCase()),String(cohort.counts[key]));
  point(c,'Room-horizon records issued within the selected period. Errors use the original issued forecasts across model and objective revisions. Pending and unavailable targets are not scored.');
  content.replaceChildren();const k=FIELDS.indexOf(field.value),matches=x=>x.room===room.value&&x.metric===field.value&&x.horizon_minutes===Number(horizon.value);
  const summary=section(content,'Matched performance against persistence');
  const rows=cohort.metrics.filter(matches);
  table(summary,['Policy','Qualified','Learned','MAE ('+U[k]+')','Persistence MAE','Skill','Interval n','Coverage','Mean width'],rows.map(x=>[
   POLICIES[x.policy],String(x.qualified),String(x.learned),number(x.mae),number(x.persistence_mae),valid(x.skill)?number(x.skill*100,1)+' %':'—',
   String(x.interval_n),valid(x.coverage_pct)?number(x.coverage_pct,1)+' %':'—',number(x.mean_width)]));
  point(summary,'Positive skill means lower mean absolute error than persistence on the same qualified targets. Zero persistence error leaves skill undefined.');
  const route=section(content,'Effective model use');
  table(route,['Policy','Model','Qualified targets'],rows.flatMap(x=>Object.entries(x.effective_models).map(([model,n])=>[POLICIES[x.policy],label(model),String(n)])));
  const daily=section(content,'Daily verification · ChST issue date');
  const data=cohort.daily.filter(matches).sort((a,b)=>a.date.localeCompare(b.date)||a.policy.localeCompare(b.policy));
  verificationGraph(daily,data,k);
  table(daily,['Date','Policy','Qualified','MAE ('+U[k]+')','Persistence MAE','Skill'],data.map(x=>[x.date,POLICIES[x.policy],String(x.qualified),number(x.mae),number(x.persistence_mae),valid(x.skill)?number(x.skill*100,1)+' %':'—']));
  if(Object.keys(cohort.reasons).length){const reasons=section(content,'Unqualified targets · all rooms and horizons');for(const [reason,count] of Object.entries(cohort.reasons))metric(reasons,label(reason),String(count))}
 }
 render();
}
function open(role,anchor){
 hideTips();const drawer=$('forecast-drawer');if(drawer.open)return;
 trigger=anchor;const snap=report;
 $('forecast-drawer-title').textContent=role?LABEL[role]+' · Environmental forecasting':'Environmental forecasting · performance';
 $('forecast-drawer-period').textContent=snap?period(snap.hours)+' · '+localTime(snap.start_ms)+' – '+localTime(snap.end_ms):period(selected);
 const p=parent();p.replaceChildren();
 if(!snap||snap.status!=='observed')point(p,currentStatus());
 else if(role)showRoom(p,snap,role);else showPerformance(p,snap);
 drawer.showModal();drawer.scrollTop=0;
}
export function bindForecastAnalysis(){
 const card=$('forecast-card'),head=$('forecast-open'),drawer=$('forecast-drawer');
 card.addEventListener('mousemove',e=>{if(!e.target.closest('[data-forecast-room]'))showTip('card',e,head)});
 card.addEventListener('mouseleave',hideTips);
 card.addEventListener('click',e=>{if(!e.target.closest('[data-forecast-room]'))open(null,head)});
 head.addEventListener('focus',()=>showTip('card',null,head));head.addEventListener('blur',hideTips);
 for(const role of ROOMS){
  const b=$('forecast-room-'+role);
  b.addEventListener('mouseenter',e=>showTip(role,e,b));b.addEventListener('mouseleave',hideTips);
  b.addEventListener('focus',()=>showTip(role,null,b));b.addEventListener('blur',hideTips);
  b.addEventListener('click',e=>{e.stopPropagation();open(role,b)});
 }
 $('forecast-close').addEventListener('click',()=>drawer.close());
 drawer.addEventListener('click',e=>{if(e.target===drawer){const r=drawer.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right)drawer.close()}});
 drawer.addEventListener('close',()=>{trigger?.focus({preventScroll:true});trigger=null;hideTips()});
 for(const b of document.querySelectorAll('[data-tab]'))if(b.dataset.tab!=='analysis')b.addEventListener('click',()=>{if(drawer.open)drawer.close();hideTips()});
}
