// Homelab Passwords: the only part that talks to Homelab Desktop (127.0.0.1). The site always comes from the browser itself
// (the tab that asks), never from what a page says.
const PORTS=[47811,47812,47813];const store=chrome.storage.local;
async function ask(what,body){const {token,port}=await store.get(["token","port"]);
  for(const p of [port,...PORTS.filter(x=>x!==port)].filter(Boolean)){let r;
    try{r=await fetch(`http://127.0.0.1:${p}/addon/${what}`,{method:"POST",headers:{"content-type":"application/json","x-addon":token||""},body:JSON.stringify(body||{})})}catch(e){continue}
    if(p!==port)await store.set({port:p});
    const j=await r.json().catch(()=>({}));
    if(what==="pair"&&j.token)await store.set({token:j.token});
    return {status:r.status,...j}}
  return {status:0,error:"Homelab Desktop is not running on this computer."}}
chrome.runtime.onMessage.addListener((m,from,reply)=>{(async()=>{
  if(from.id!==chrome.runtime.id)return reply({error:"no"});
  if(from.tab&&!from.url?.startsWith(chrome.runtime.getURL(""))){              // a page's own script: only for its own site, main page only
    if(!["find","get","save","make"].includes(m.what)||from.frameId!==0)return reply({error:"no"});
    return reply(await ask(m.what,{id:m.id,user:m.user,password:m.password,ask:m.ask,host:new URL(from.url).hostname}))}
  reply(await ask(m.what,m.body))})();return true});
