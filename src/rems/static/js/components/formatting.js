
const names={temperature_c:'Temperature',relative_humidity_pct:'Humidity',power_w:'Power',energy_wh_counter:'Energy counter',switch_output:'Switch output',internal_humidity_pct:'Internal humidity',target_humidity_pct:'Humidity target',internal_temperature_c:'Internal temperature'};
function el(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n}
function format(m){if(m===undefined||m===null)return '—';if(m.unit==='bool')return m.value?'ON':'OFF';return `${Number(m.value).toLocaleString(undefined,{maximumFractionDigits:2})} ${m.unit}`}
function fresh(m){return m && m.quality!=='stale' && Number.isFinite(Number(m.value))}
function set(id,value){document.getElementById(id).textContent=value}
const localTime = iso => {if(!iso)return '—';const d=new Date(iso);return Number.isNaN(d.getTime())?'—':new Intl.DateTimeFormat('en-US',{timeZone:'Pacific/Saipan',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}).format(d)+' ChST'};

function powerLabel(p){switch(p?.status){case 'external power; battery warning not applicable':return 'External power';case 'battery powered':return `Battery: ${p.battery_percent}%`;case 'battery replacement recommended':return `Replace battery · ${p.battery_percent}%`;default:return 'Power status unverified'}}
export { powerLabel, names, el, format, fresh, set, localTime };
