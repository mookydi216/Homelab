"""The public converter page behind a share link (kind "convert", made with POST /v1/convert/link).

Anyone with the link (and its password, if one was set) gets one small page: drop a file, pick a format,
download the result. Pictures to PNG/JPEG/WebP are converted IN THE BROWSER (nothing leaves the device);
everything else is uploaded to the server's converter (converter.py) under the owner "link:<token>", so a
link only ever sees its own uploads and jobs. Nothing else of the server is reachable through it.

Routes under /s/<token>/ (ShareServer hands kind == "convert" links here after the password check):
  GET  /s/<t>                          the page
  GET  /s/<t>/targets?ext=png          what that file can become
  POST /s/<t>/upload?name=&id=&offset=&total=&final=   raw bytes of one piece
  POST /s/<t>/convert   {upload, to, op?}              -> {job}
  GET  /s/<t>/job/<id>                 -> job
  GET  /s/<t>/result/<id>              -> the converted file (download)
"""
from __future__ import annotations

import asyncio
import json
import urllib.parse
from pathlib import Path
from typing import Any

import converter as conv_mod

PIECE = 8 << 20
MAX_JOBS = 2  # a link may have at most this many conversions queued/running at once
LOCAL_FORMATS = ("png", "jpg", "jpeg", "webp")  # pictures converted in the browser, nothing uploaded


def is_local_format(to: str, ext: str) -> bool:
    """Whether a picture conversion can happen in the browser (no upload / server job)."""
    return str(to or "").lower() in LOCAL_FORMATS and str(ext or "").lower().lstrip(".") in LOCAL_FORMATS


def size_limit_text(max_bytes: int) -> str:
    """The link's upload cap as a short line: 'up to 500 MB'."""
    return f"up to {max_bytes >> 20} MB"


def parse_target(value: str) -> tuple[str, str]:
    """Split a page's 'to|op' select value into its format and operation."""
    parts = str(value or "").split("|", 1)
    return parts[0].strip(), (parts[1].strip() if len(parts) > 1 else "")


def parse_exts(value: str) -> list[str]:
    """Clean a comma-separated extension list from a query into lowercase names without dots."""
    return [e.strip().lower().lstrip(".") for e in str(value or "").split(",") if e.strip()]


def job_stage(view: dict[str, Any]) -> str:
    """A plain stage word for a conversion job row, for the link page's status line."""
    status = str(view.get("status") or "")
    if status == "done":
        return "Done"
    if status == "error":
        return "Failed"
    stage = str(view.get("stage") or "").strip()
    pct = view.get("progress")
    if stage:
        return stage.title()
    if status in ("queued", "running") and isinstance(pct, (int, float)):
        return f"{status.title()} {int(pct * 100)}%"
    return status.title() or "Waiting"


async def _body(receive: Any, limit: int) -> bytes:
    out = bytearray()
    while True:
        m = await receive()
        if m.get("type") == "http.disconnect":     # half a piece must not be added to the file
            raise ValueError("the connection was lost")
        out += m.get("body", b"")
        if len(out) > limit:
            raise ValueError("too big")
        if not m.get("more_body"):
            return bytes(out)


async def _send(send: Any, status: int, ctype: str, data: bytes, extra: list[tuple[bytes, bytes]] | None = None) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", ctype.encode()), (b"content-length", str(len(data)).encode()),
                            (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"),
                            (b"referrer-policy", b"no-referrer"), *(extra or [])]})
    await send({"type": "http.response.body", "body": data})


async def _send_file(send: Any, f: Path) -> None:
    """A download in pieces: a converted film is hundreds of MB, too much to hold in memory."""
    fh = await asyncio.to_thread(open, f, "rb")
    try:
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/octet-stream"), (b"content-length", str(f.stat().st_size).encode()),
                                (b"content-disposition", f"attachment; filename*=UTF-8''{urllib.parse.quote(f.name)}".encode()),
                                (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer")]})
        while data := await asyncio.to_thread(fh.read, 1 << 20):
            await send({"type": "http.response.body", "body": data, "more_body": True})
        await send({"type": "http.response.body", "body": b""})
    finally:
        fh.close()


async def _json(send: Any, status: int, obj: Any) -> None:  # noqa: ANN401
    await _send(send, status, "application/json", json.dumps(obj).encode())


class LinkConverter:
    def __init__(self, converter: conv_mod.Converter, max_bytes: int = 500 << 20) -> None:
        self.c, self.max_bytes = converter, max_bytes

    def _view(self, j: conv_mod.Job) -> dict[str, Any]:
        v = j.view()
        if v.get("result"):
            v["result"] = {"name": v["result"]["name"], "size": v["result"]["size"], "download": f"result/{j.id}"}
        v.pop("sources", None)
        v.pop("options", None)
        return v

    async def handle(self, scope: dict[str, Any], receive: Any, send: Any, token: str, rest: str, link: dict[str, Any]) -> None:  # noqa: ANN401
        owner, method = f"link:{token}", scope["method"]
        q = dict(urllib.parse.parse_qsl(scope.get("query_string", b"").decode()))
        try:
            if rest == "" and method == "GET":
                return await _send(send, 200, "text/html; charset=utf-8", page(self.max_bytes).encode(),
                                   [(b"content-security-policy", b"default-src 'self'; img-src 'self' blob: data:; "
                                     b"style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'")])
            if rest == "targets" and method == "GET":
                exts = parse_exts(q.get("ext", ""))
                return await _json(send, 200, {"single": conv_mod.targets(conv_mod.SAME.get(exts[0], exts[0])) if exts else []})
            if rest == "upload" and method == "POST":
                data = await _body(receive, PIECE + 1024)
                r = await asyncio.to_thread(self.c.upload_piece, owner, q.get("id", ""), q.get("name", ""), int(q.get("offset", 0)),
                                            data, int(q.get("total", 0) or 0), q.get("final") == "1", self.max_bytes)
                return await _json(send, 200, r)
            if rest == "convert" and method == "POST":
                b = json.loads(await _body(receive, 8192) or b"{}")
                src = self.c.upload_source(owner, str(b.get("upload", "")))
                j = self.c.submit([src], str(b.get("to", "")), str(b.get("op", "") or ""), {}, owner=owner, max_queued=MAX_JOBS)
                return await _json(send, 200, {"job": self._view(j)})
            if rest.startswith("job/") and method == "GET":
                j = self.c.get(rest[4:])
                if j is None or j.owner != owner:
                    return await _json(send, 404, {"detail": "no such job"})
                return await _json(send, 200, self._view(j))
            if rest.startswith("result/") and method == "GET":
                j = self.c.get(rest[7:])
                if j is None or j.owner != owner or j.result is None or not Path(j.result).exists():
                    return await _json(send, 404, {"detail": "no result"})
                return await _send_file(send, Path(j.result))
        except (conv_mod.ConvertError, ValueError) as e:
            return await _json(send, 400, {"detail": str(e)})
        return await _json(send, 404, {"detail": "not found"})


def page(max_bytes: int) -> str:
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>File converter</title><style>
:root{{--bg:#151815;--s:#1f241f;--l:#3a443a;--t:#e6eadf;--m:#9aa596;--a:#a9bf6a}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--t);font:16px system-ui,sans-serif}}
main{{max-width:560px;margin:0 auto;padding:24px 16px}}h1{{font-size:20px;letter-spacing:.08em;text-transform:uppercase;margin:0 0 4px}}
.m{{color:var(--m);font-size:14px}}#drop{{margin:18px 0;border:2px dashed var(--l);border-radius:10px;padding:34px 12px;text-align:center;cursor:pointer}}
#drop.on{{border-color:var(--a)}}select,button{{font:inherit;padding:10px 12px;border-radius:8px;border:1px solid var(--l);background:var(--s);color:var(--t)}}
button{{background:var(--a);color:#151815;border:0;font-weight:600}}button:disabled{{opacity:.5}}.row{{display:flex;gap:8px;margin:10px 0}}
.row>*{{flex:1}}progress{{width:100%;height:10px}}a{{color:var(--a)}}#out div{{background:var(--s);border-radius:8px;padding:10px;margin:8px 0}}
</style></head><body><main><h1>File converter</h1>
<div class="m">Pictures are converted on this device. Other files go to the server and come back converted (up to {max_bytes >> 20} MB). Results are kept for 24 hours.</div>
<div id="drop">Tap to pick a file, or drop it here<input id="f" type="file" hidden></div>
<div class="row"><select id="to" disabled><option>Pick a file first</option></select><button id="go" disabled>Convert</button></div>
<progress id="p" value="0" max="1" hidden></progress><div id="st" class="m"></div><div id="out"></div>
<script>
const B=location.pathname.replace(/\\/$/,'');let file=null;const $=i=>document.getElementById(i);
const local={{png:'image/png',jpg:'image/jpeg',jpeg:'image/jpeg',webp:'image/webp'}};
$('drop').onclick=()=>$('f').click();$('f').onchange=e=>pick(e.target.files[0]);
['dragover','dragenter'].forEach(ev=>$('drop').addEventListener(ev,e=>{{e.preventDefault();$('drop').classList.add('on')}}));
$('drop').addEventListener('drop',e=>{{e.preventDefault();$('drop').classList.remove('on');pick(e.dataTransfer.files[0])}});
const ext=n=>(n.split('.').pop()||'').toLowerCase();
async function pick(f){{if(!f)return;file=f;$('drop').textContent=f.name+' ('+(f.size/1048576).toFixed(1)+' MB)';
 const r=await fetch(B+'/targets?ext='+encodeURIComponent(ext(f.name)));const j=await r.json();const s=$('to');s.innerHTML='';
 (j.single||[]).forEach(o=>{{const x=document.createElement('option');x.value=o.to+'|'+(o.op||'');x.textContent=(o.label||o.to.toUpperCase())+(local[o.to]&&local[ext(f.name)]?'  (on this device)':'');s.appendChild(x)}});
 if(!s.options.length){{s.innerHTML='<option>This kind of file can\\'t be converted here</option>';s.disabled=true;$('go').disabled=true;return}}
 s.disabled=false;$('go').disabled=false;}}
function add(name,url){{const d=document.createElement('div');d.innerHTML='&#10003; <a download></a>';const a=d.querySelector('a');a.href=url;a.download=name;a.textContent=name;$('out').prepend(d)}}
$('go').onclick=async()=>{{const [to,op]=$('to').value.split('|');$('go').disabled=true;$('st').textContent='';
 try{{ if(local[to]&&local[ext(file.name)]&&!op){{ // in the browser
   const img=await createImageBitmap(file);const c=document.createElement('canvas');c.width=img.width;c.height=img.height;
   const g=c.getContext('2d');if(to!=='png'){{g.fillStyle='#fff';g.fillRect(0,0,c.width,c.height)}}g.drawImage(img,0,0);
   const b=await new Promise(r=>c.toBlob(r,local[to],.9));add(file.name.replace(/\\.[^.]+$/,'')+'.'+to,URL.createObjectURL(b));$('st').textContent='Done on this device.';
  }} else {{ await server(to,op) }} }}catch(e){{$('st').textContent='Failed: '+e.message}} $('go').disabled=false;}};
async function server(to,op){{const P=$('p');P.hidden=false;let id='',off=0;const N=8*1048576;
 while(off<file.size||off===0){{const piece=file.slice(off,off+N);const fin=off+piece.size>=file.size?1:0;
  const u=B+'/upload?name='+encodeURIComponent(file.name)+'&id='+id+'&offset='+off+'&total='+file.size+'&final='+fin;
  const r=await fetch(u,{{method:'POST',body:piece}});const j=await r.json();if(!r.ok)throw new Error(j.detail||r.status);
  id=j.id;off+=piece.size;P.value=off/file.size*0.4;$('st').textContent='Uploading… '+Math.round(off/file.size*100)+'%';if(fin)break;}}
 let r=await fetch(B+'/convert',{{method:'POST',headers:{{'content-type':'application/json'}},body:JSON.stringify({{upload:id,to,op}})}});
 let j=await r.json();if(!r.ok)throw new Error(j.detail||r.status);let job=j.job;
 while(job.status==='queued'||job.status==='running'){{await new Promise(r=>setTimeout(r,1500));
  job=await (await fetch(B+'/job/'+job.id)).json();P.value=0.4+0.6*Math.max(0,job.progress||0);$('st').textContent=(job.stage||job.status)+'…';}}
 P.hidden=true;if(job.status!=='done')throw new Error(job.error||job.status);add(job.result.name,B+'/'+job.result.download);$('st').textContent='Done.';}}
</script></main></body></html>"""
