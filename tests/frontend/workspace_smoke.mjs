import assert from 'node:assert/strict';
globalThis.document={addEventListener(){},getElementById(){return {addEventListener(){}}}};
const {buildZones,reportingStatus,reportingColor,relayState}=await import('../../src/rems/static/js/views/workspace.js');
const ds=[{id:'p',room:'Living Room',type:'shelly_plug_gen4'},{id:'s',room:'Living Room',type:'shelly_ht_gen3'},{id:'f',room:'Living Room',type:'frigidaire_cloud'},{id:'d',room:'Living Room',type:'shelly_plug_gen4'},{id:'r',room:'Living Room',type:'shelly_plug_gen4'},{id:'x',room:'Pantry',type:'shelly_ht_gen3'}];
const g={resources:[{id:'vornado-lv',category:'appliance',label:'Fan'},{id:'router',category:'appliance',label:'Router'},{id:'f',category:'device'}],relationships:[{source:'p',target:'vornado-lv',kind:'supplies'},{source:'d',target:'f',kind:'supplies'},{source:'r',target:'router',kind:'supplies'}]};
const z=buildZones(ds,g);assert.equal(z.length,3);assert.equal(z[0].items.length,5);assert.equal(z[0].items.find(i=>i.id==='f').meter.id,'d');assert.equal(z[0].items.find(i=>i.id==='vornado-lv').meter.id,'p');assert.equal(z.find(x=>x.label==='Shared infrastructure').items.length,2);assert.equal(z.find(x=>x.label==='Pantry').items.length,1);assert.equal(buildZones(ds,null).flatMap(z=>z.items).length,ds.length);console.log('Workspace grouping smoke passed');

const plug={type:'shelly_plug_gen4',enabled:true,metrics:{switch_output:{value:1,quality:'good'}}};
assert.equal(relayState(plug),'on');assert.equal(reportingColor(reportingStatus(plug)),'good');
plug.metrics.switch_output.value=0;assert.equal(relayState(plug),'off');
plug.metrics.switch_output.quality='stale';assert.equal(relayState(plug),'unknown');assert.equal(reportingColor(reportingStatus(plug)),'warn');
plug.health={error:'timeout'};assert.equal(reportingColor(reportingStatus(plug)),'bad');assert.equal(relayState(plug),'unknown');
assert.equal(reportingColor(reportingStatus(plug,false)),'unknown');
plug.health={};plug.metrics.switch_output={value:null,quality:'good'};assert.equal(relayState(plug),'unknown');
console.log('Independent reporting and relay status smoke passed');
