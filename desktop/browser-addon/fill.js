// Homelab Passwords on the page: a small list under the login fields. Nothing is filled before you press a name.
(()=>{const send=m=>new Promise(r=>chrome.runtime.sendMessage(m,x=>r(chrome.runtime.lastError?{error:"off"}:x||{})));
const seen=e=>{const r=e.getBoundingClientRect();return r.width>20&&r.height>8&&getComputedStyle(e).visibility!=="hidden"};
const words=e=>[e.name,e.id,e.autocomplete,e.placeholder,e.getAttribute("aria-label")].join(" ");
function kind(e){if(!(e instanceof HTMLInputElement)||e.disabled||e.readOnly)return "";const w=words(e),a=(e.autocomplete||"").toLowerCase();
  if(/one-time-code/.test(a)||["text","tel","number","password"].includes(e.type)&&/one.?time|\botp\b|totp|2fa|two.?factor|verification.?code|security.?code|auth.?code/i.test(w))return "code";
  if(e.type==="password")return /new-password/.test(a)||/new.?pass|confirm|repeat|retype/i.test(w)?"new":"password";
  if(/search|captcha|coupon/i.test(w))return "";
  if(["text","email","tel"].includes(e.type)&&(/username|email/.test(a)||e.type==="email"||/user.?name|user.?id|\blogin\b|e-?mail|account/i.test(w)))return "user";return ""}
const inputs=e=>[...(e.form||document).querySelectorAll("input")].filter(seen);
function put(e,v){const s=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value").set;s.call(e,v);e.dispatchEvent(new Event("input",{bubbles:true}));e.dispatchEvent(new Event("change",{bubbles:true}))}
let box=null,root=null;
function close(){box?.remove();box=root=null}
function open(at,rows){close();box=document.createElement("div");root=box.attachShadow({mode:"closed"});const r=at.getBoundingClientRect();
  box.style.cssText=`all:initial;position:absolute;z-index:2147483647;left:${r.left+scrollX}px;top:${r.bottom+scrollY+4}px`;
  const d=document.createElement("div");d.style.cssText="font:14px system-ui,sans-serif;background:#221a1c;color:#f3e9e4;border:1px solid #5a4242;border-radius:12px;padding:6px;min-width:220px;max-width:340px;box-shadow:0 8px 30px rgba(0,0,0,.45)";
  for(const [t,sub,act] of rows){const b=document.createElement("button");b.style.cssText="all:unset;display:block;box-sizing:border-box;width:100%;padding:8px 10px;border-radius:8px;cursor:"+(act?"pointer":"default");
    const x=document.createElement("div");x.textContent=t;b.append(x);if(sub){const y=document.createElement("div");y.textContent=sub;y.style.cssText="opacity:.7;font-size:12px";b.append(y)}
    if(act){b.onmouseenter=()=>b.style.background="#3a2a2c";b.onmouseleave=()=>b.style.background="";b.onmousedown=e=>e.preventDefault();b.onclick=e=>{if(e.isTrusted){close();act()}}}d.append(b)}
  root.append(d);document.documentElement.append(box)}
async function use(at,id){const g=await send({what:"get",id});if(g.error)return open(at,[[g.error]]);
  const all=inputs(at),pw=all.find(x=>kind(x)==="password"),us=all.find(x=>kind(x)==="user"),co=all.find(x=>kind(x)==="code");
  if(us&&g.user)put(us,g.user);if(pw&&g.password)put(pw,g.password);if(co&&g.code)put(co,g.code)}
async function offer(at){const k=kind(at);if(!k)return;const f=await send({what:"find"});if(document.activeElement!==at)return;
  if(f.status===401||f.status===0||f.error==="off")return;                 // not paired, or Homelab Desktop is closed: stay quiet
  if(f.status===423)return open(at,[["Homelab passwords are locked","Open Homelab Desktop, then Passwords"]]);
  const rows=(f.rows||[]).filter(x=>k!=="code"||x.code).map(x=>[x.title+(k==="code"?" · code":""),x.user,()=>use(at,x.id)]);
  if(k==="new")rows.unshift(["Use a strong password","Made now. You are asked to save it when you sign up.",async()=>{const m=await send({what:"make"});if(m.password)inputs(at).filter(x=>x.type==="password"&&kind(x)==="new").forEach(x=>put(x,m.password))}]);
  if(rows.length)open(at,rows)}
document.addEventListener("focusin",e=>{if(e.isTrusted||document.activeElement===e.target)offer(e.target)});
document.addEventListener("mousedown",e=>{if(box&&e.target!==box)close()},true);
document.addEventListener("keydown",e=>{if(e.key==="Escape")close()},true);
// offer to save what was just typed
let last="";async function typed(form){const all=inputs(form.querySelector("input")||document.body).filter(x=>x.value),pw=all.filter(x=>x.type==="password"&&kind(x)!=="code").pop();if(!pw)return;
  const i=all.indexOf(all.find(x=>x.type==="password")),us=all.find(x=>kind(x)==="user")||all.slice(0,i).reverse().find(x=>["text","email","tel"].includes(x.type)),key=(us?.value||"")+"\n"+pw.value;if(key===last)return;last=key;
  const m={what:"save",user:us?.value||"",password:pw.value},a=await send({...m,ask:true});if(!a.ask)return;
  open(pw,[[a.ask==="new"?"Save this login in Homelab?":"Save the new password in Homelab?",m.user],["Save","",async()=>{const r=await send(m);if(r.error)open(pw,[[r.error]])}],["Not now","",()=>{}]])}
document.addEventListener("submit",e=>typed(e.target),true);
})();
