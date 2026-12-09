import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const nodes=new Map();
function node(tag='div'){return {tag,textContent:'',dataset:{},style:{},open:false,children:[],append(...x){this.children.push(...x)},replaceChildren(){this.children=[]},querySelector(){return null},querySelectorAll(){return []}}}
globalThis.document={createElement:node,getElementById(id){if(!nodes.has(id))nodes.set(id,node());return nodes.get(id)}};
let posts=0;
globalThis.fetch=async(url,opts)=>{if(opts?.method==='POST')posts++;return {ok:true,json:async()=>({devices:[],discoveries:[{identity:'shelly-test',host:'192.168.1.4',association_status:'already monitored',associated_devices:[{label:'Fan'}],registration_allowed:false},{identity:'shelly-new',host:'192.168.1.5',association_status:'unregistered',registration_allowed:true}]})}};
const {loadDM}=await import('../../src/rems/static/js/views/device-management.js');
assert.match(readFileSync(new URL('../../src/rems/static/index.html',import.meta.url),'utf8'),/<details id="dm-discovery-panel">/);
await loadDM();const disc=nodes.get('dm-discoveries');const button=d=>d.children.find(x=>x.tag==='button');assert.equal(button(disc.children[0]).disabled,true);assert.equal(button(disc.children[1]).disabled,false);await button(disc.children[0]).onclick();assert.equal(posts,0);assert.ok(disc.children[0].children.some(x=>x.textContent==='Fan'));const panel=document.getElementById('dm-discovery-panel');panel.open=true;await loadDM();assert.equal(panel.open,true);console.log('Unified inventory smoke passed');
