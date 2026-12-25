import {loadAnalysis,loadEnvironmentalResponse} from '../views/environmental.js';
import {loadHistory} from '../views/history.js';
import {loadEnergy} from '../views/energy.js';
import {refresh} from '../views/dashboard.js';
import {loadDM,probeDM} from '../views/device-management.js';
export function bindNavigation(){
for(const b of document.querySelectorAll('[data-tab]'))b.addEventListener('click',()=>{const id=b.dataset.tab;for(const btn of document.querySelectorAll('[data-tab]'))btn.setAttribute('aria-selected',String(btn===b));for(const p of document.querySelectorAll('.tab-page'))p.hidden=p.id!=='tab-'+id;if(id==='history')loadHistory();if(id==='analysis')loadAnalysis();if(id==='energy')loadEnergy();if(id==='system')refresh()});document.getElementById('history-refresh').addEventListener('click',loadHistory);document.getElementById('energy-refresh').addEventListener('click',loadEnergy);document.getElementById('energy-range').addEventListener('change',loadEnergy);document.getElementById('history-range').addEventListener('change',loadHistory);
document.getElementById('dm-refresh').onclick=loadDM;document.getElementById('dm-probe').onclick=probeDM;document.querySelector('[data-tab="devices"]').addEventListener('click',loadDM);
}

document.getElementById("outdoor-overlay").addEventListener("change",loadHistory);

const refreshAnalysis=()=>loadEnvironmentalResponse(document.getElementById('analysis-range').value);
document.getElementById('analysis-range').addEventListener('change',refreshAnalysis);
document.getElementById('analysis-refresh').addEventListener('click',refreshAnalysis);
