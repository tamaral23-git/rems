import assert from 'node:assert/strict';
const nodes=new Map();
function node(tag='div'){return {tag,textContent:'',dataset:{},style:{},open:false,children:[],append(...x){this.children.push(...x)},replaceChildren(){this.children=[]},querySelector(s){return this.children.find(x=>x.tag==='details'&&x.dataset.key==='discovery-health')??null},querySelectorAll(){return []}}}
globalThis.document={createElement:node,getElementById(id){if(!nodes.has(id))nodes.set(id,node());return nodes.get(id)}};
globalThis.fetch=async()=>({ok:true,json:async()=>({devices:[],discoveries:[],discovery_health:{last_cycle:'2026-12-03T08:26:51Z',mdns:'query completed',mqtt_announcements:0,probe_failures:0}})});
const {loadDM}=await import('../../src/rems/static/js/views/device-management.js');
const flatten=n=>[n.textContent,...n.children.flatMap(flatten)];
await loadDM();const report=nodes.get('dm-reporting');let detail=report.children[0];assert.equal(detail.open,false);const labels=flatten(detail);for(const v of ['Discovery Diagnostics','Last discovery cycle','mDNS','MQTT announcements','Probe failures'])assert.ok(labels.includes(v),v);assert.ok(labels.some(v=>v.includes('18:26:51')&&v.endsWith('ChST')));detail.open=true;await loadDM();assert.equal(report.children[0].open,true);report.children[0].open=false;await loadDM();assert.equal(report.children[0].open,false);console.log('Discovery diagnostics smoke passed');
