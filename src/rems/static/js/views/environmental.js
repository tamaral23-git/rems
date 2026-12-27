// The active Analysis & Optimization workspace consumes scientific snapshots only.
import {loadScientificAnalysis} from './scientific-analysis.js';
export function loadAnalysis(options={}){
 return loadScientificAnalysis(options);
}
