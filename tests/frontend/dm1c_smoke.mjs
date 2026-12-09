import assert from 'node:assert/strict';
const nodes=new Map();
function node(tag='div'){return {tag,textContent:'',dataset:{},style:{},open:false,children:[],append(...x){this.children.push(...x)},replaceChildren(){this.children=[]},querySelector(){return null},querySelectorAll(){return []}}}
globalThis.document={createElement:node,getElementById(id){if(!nodes.has(id))nodes.set(id,node());return nodes.get(id)}};
const at='2026-12-05T11:10:15.031378+00:00';
globalThis.fetch=async()=>({ok:true,json:async()=>({devices:[{device_id:'h',type:'shelly_ht_gen3',label:'Sensor',state:'reporting',power_health:{status:'external power; battery warning not applicable'}},{device_id:'f',type:'frigidaire_cloud',label:'Dehum',state:'reporting',filter_diagnostics:{value:{filterState:'clean'},at,quality:'reported'}},{device_id:'p',type:'shelly_plug_gen4',label:'Plug',state:'reporting',interface_evidence:{last_inspection_attempt:at}}],discoveries:[]})});
const {loadDM}=await import('../../src/rems/static/js/views/device-management.js');
const {powerLabel}=await import('../../src/rems/static/js/components/formatting.js');
await loadDM();const flatten=n=>[n.textContent,...n.children.flatMap(flatten)];const labels=flatten(nodes.get('dm-inventory'));
for(const v of ['External power','Sensor power health','Filter diagnostics — latest cloud poll','clean','Dec 5, 21:10:15 ChST'])assert.ok(labels.includes(v),v);
assert.equal(powerLabel({status:'battery replacement recommended',battery_percent:5}),'Replace battery · 5%');assert.equal(powerLabel(null),'Power status unverified');console.log('DM.1C populated inventory smoke passed');
