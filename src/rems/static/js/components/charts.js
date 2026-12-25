import {el} from './formatting.js';
const seriesColors=['#6bb9ff','#f6b86a','#8de0aa'];
function drawChart(id,series,rangeHours,options={}){
 const svg=document.getElementById('chart-'+id),NS='http://www.w3.org/2000/svg';
 svg.onpointermove=null;svg.onpointerleave=null;
 const existingTip=svg.parentElement.querySelector('.chart-tooltip');
 if(existingTip){existingTip.style.display='none';existingTip.replaceChildren();}
 svg.replaceChildren();svg.setAttribute('viewBox','0 0 850 240');
 const add=(tag,attrs,text)=>{const e=document.createElementNS(NS,tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,v);if(text!==undefined)e.textContent=text;svg.append(e);return e};
 const legend=document.getElementById('legend-'+id);legend.replaceChildren();
 const colors=id.startsWith('frig-')?['#8de0aa']:series.map((_,i)=>seriesColors[i%seriesColors.length]);
 series.forEach((s,i)=>{const span=el('span',s.label+' ('+s.samples.length+' readings)');span.style.setProperty('--line',colors[i]);legend.append(span)});
 const all=series.flatMap(s=>s.samples.filter(x=>Number.isFinite(x.value)&&Number.isFinite(x.t)));
 if(!all.length){add('text',{x:425,y:125,fill:'#aebed0','text-anchor':'middle'},'No observations for selected period');return}
 const tmin=Math.min(...all.map(x=>x.t)),tmax=Math.max(...all.map(x=>x.t)),vmin=Math.min(...all.map(x=>x.value)),vmax=Math.max(...all.map(x=>x.value));
 const left=54,right=830,top=16,bottom=206;
 const xmin=tmin===tmax?tmin-3600000:tmin,xmax=tmin===tmax?tmax+3600000:tmax;
 const ymin=vmin===vmax?vmin-1:vmin-(vmax-vmin)*.1,ymax=vmin===vmax?vmax+1:vmax+(vmax-vmin)*.1;
 const X=t=>left+(t-xmin)/(xmax-xmin)*(right-left),Y=v=>bottom-(v-ymin)/(ymax-ymin)*(bottom-top);
 for(let i=0;i<=4;i++){const y=top+i*(bottom-top)/4;add('line',{x1:left,x2:right,y1:y,y2:y,stroke:'#33455d'});add('text',{x:left-7,y:y+4,fill:'#b7c5d5','font-size':11,'text-anchor':'end'},(ymax-(ymax-ymin)*i/4).toFixed(1))}
 for(let i=0;i<=4;i++){const t=xmin+(xmax-xmin)*i/4;add('text',{x:X(t),y:227,fill:'#b7c5d5','font-size':11,'text-anchor':'middle'},new Intl.DateTimeFormat('en-US',{timeZone:'Pacific/Saipan',month:'numeric',day:'numeric',hour:'2-digit',hour12:false}).format(new Date(t)))}
 const ordered=series.map(s=>s.samples.filter(x=>Number.isFinite(x.value)&&Number.isFinite(x.t)).sort((a,b)=>a.t-b.t));
 ordered.forEach((samples,i)=>{
  let group=[];
  const flush=()=>{if(group.length>1)add('polyline',{points:group.map(x=>`${X(x.t).toFixed(1)},${Y(x.value).toFixed(1)}`).join(' '),fill:'none',stroke:colors[i],'stroke-width':2});else if(group.length===1)add('circle',{cx:X(group[0].t),cy:Y(group[0].value),r:3,fill:colors[i]});group=[]};
  for(let j=0;j<samples.length;j++){if(j&&samples[j].t-samples[j-1].t>(series[i].gapMs??options.gapMs??Math.max(30*60*1000,(xmax-xmin)/12)))flush();group.push(samples[j])}flush();
 });
 // Pointer interaction uses actual recorded samples; no synthetic/interpolated values.
 const parent=svg.parentElement;parent.classList.add('chart-container');
 let tip=parent.querySelector('.chart-tooltip');if(!tip){tip=el('div',undefined,'chart-tooltip');parent.append(tip)}
 const cross=add('line',{x1:left,x2:left,y1:top,y2:bottom,stroke:'#d4e6ff','stroke-width':1,'stroke-dasharray':'3 4',visibility:'hidden'});
 const dots=ordered.map((_,i)=>add('circle',{cx:0,cy:0,r:4,fill:colors[i],stroke:'#142235','stroke-width':2,visibility:'hidden'}));
 const nearest=(arr,t)=>{if(!arr.length)return null;let lo=0,hi=arr.length;while(lo<hi){const m=(lo+hi)>>1;if(arr[m].t<t)lo=m+1;else hi=m}if(lo===0)return arr[0];if(lo===arr.length)return arr[arr.length-1];return t-arr[lo-1].t<=arr[lo].t-t?arr[lo-1]:arr[lo]};
 const fmt=t=>new Intl.DateTimeFormat('en-US',{timeZone:'Pacific/Saipan',month:'short',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit',second:'2-digit'}).format(new Date(t))+' ChST';
 const unit=options.unit??(id.includes('ah')?'g/m³':id.includes('rh')?'%':'°C');
 svg.onpointermove=event=>{
  const rect=svg.getBoundingClientRect();if(!rect.width)return;
  const px=(event.clientX-rect.left)*850/rect.width;
  if(px<left||px>right){tip.style.display='none';cross.setAttribute('visibility','hidden');dots.forEach(d=>d.setAttribute('visibility','hidden'));return}
  const t=xmin+(px-left)/(right-left)*(xmax-xmin);
  const candidates=ordered.map(arr=>nearest(arr,t));
  const primary=candidates.reduce((best,p)=>p&&(!best||Math.abs(p.t-t)<Math.abs(best.t-t))?p:best,null);
  if(!primary)return;
  cross.setAttribute('x1',X(primary.t));cross.setAttribute('x2',X(primary.t));cross.setAttribute('visibility','visible');
  tip.replaceChildren();tip.append(el('strong',fmt(primary.t)));
  const tolerance=Math.max(12*60*1000,Math.min(35*60*1000,rangeHours*3600000/60));
  candidates.forEach((p,i)=>{
   if(p&&Math.abs(p.t-primary.t)<=tolerance){
    dots[i].setAttribute('cx',X(p.t));dots[i].setAttribute('cy',Y(p.value));dots[i].setAttribute('visibility','visible');
    const line=el('div',series[i].label+': '+p.value.toFixed(2)+' '+unit+(p.t!==primary.t?' · '+fmt(p.t):''));line.style.color=colors[i];tip.append(line);
   }else dots[i].setAttribute('visibility','hidden');
  });
  tip.style.display='block';const ratio=Math.min(1,Math.max(0,(event.clientX-rect.left)/rect.width));tip.style.left=ratio>.6?'auto':Math.round(ratio*100)+'%';tip.style.right=ratio>.6?Math.round((1-ratio)*100)+'%':'auto';tip.style.top='10px';
 };
 svg.onpointerleave=()=>{tip.style.display='none';cross.setAttribute('visibility','hidden');dots.forEach(d=>d.setAttribute('visibility','hidden'))};
}

export {drawChart};
