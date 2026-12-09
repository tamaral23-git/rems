
async function getOptionalJson(url){try{const r=await fetch(url,{cache:'no-store'});if(!r.ok)throw Error('HTTP '+r.status);return {data:await r.json(),error:null}}catch(e){return {data:null,error:e.message}}}

export { getOptionalJson };
