const t=document.getElementById("t"),f=document.getElementById("f"),c=document.getElementById("c");
const send=(what,body)=>new Promise(r=>chrome.runtime.sendMessage({what,body},r));
async function look(){const r=await send("find",{host:"example.invalid"});f.hidden=r.status!==401;
  t.textContent=r.status===200?"Connected. Click into a login field on a website and choose your login.":r.status===423?"Connected, but locked. Open Homelab Desktop, then Passwords.":r.status===401?"In Homelab Desktop open Passwords, press Connect a browser, and type the code here.":r.error||"Something went wrong."}
f.onsubmit=async e=>{e.preventDefault();const r=await send("pair",{code:c.value.trim()});if(r.token){c.value="";look()}else t.textContent=r.error};look();
