import {loadOverviewBaseline} from '../views/scientific-analysis.js';
import {loadOutdoorOverview} from '../views/outdoor-overview.js';
import {loadAnalysis} from '../views/environmental.js';
import {refresh} from '../views/dashboard.js';
import {loadEnergy} from '../views/energy.js';
import {loadDM} from '../views/device-management.js';
import {loadHistory,historyLoading} from '../views/history.js';
import {refreshCommandAudit} from '../views/commands.js';
export function startRefresh(){
setInterval(()=>{if(!document.getElementById('tab-system').hidden)refreshCommandAudit()},5000);
loadDM();setInterval(()=>{if(!document.getElementById('tab-overview').hidden||!document.getElementById('tab-devices').hidden)loadDM()},30000);
loadOverviewBaseline();loadOutdoorOverview();
refresh();loadEnergy();setInterval(()=>{refresh();loadEnergy()},30000);
// History is intentionally refreshed separately from status. Avoid re-rendering while inspecting a tooltip.
setInterval(()=>{const tab=document.getElementById('tab-history');if(!tab.hidden&&!historyLoading&&!tab.querySelector('.chart-tooltip[style*="display: block"]'))loadHistory()},60000);
setInterval(()=>{
 if(document.hidden)return;
 if(!document.getElementById('tab-analysis').hidden)loadAnalysis({automatic:true});
 if(!document.getElementById('tab-overview').hidden){loadOverviewBaseline({automatic:true});loadOutdoorOverview({automatic:true})}
},60000);
document.addEventListener('visibilitychange',()=>{
 if(document.hidden)return;
 if(!document.getElementById('tab-analysis').hidden)loadAnalysis({automatic:true});
 if(!document.getElementById('tab-overview').hidden){loadOverviewBaseline({automatic:true});loadOutdoorOverview({automatic:true})}
});
}
