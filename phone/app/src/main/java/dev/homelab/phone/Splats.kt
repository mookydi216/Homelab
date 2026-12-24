package dev.homelab.phone

import android.annotation.SuppressLint
import android.net.Uri
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/**
 * 2026-12-06 (owner): "send the server a video or a set of photos; it sends them to the gaming PC, which turns them
 * into a Gaussian splat; it comes back and can be seen and moved around in the app".
 * Server: agent/splat_jobs.py + routes_splat.py; PC: tools/gaming-pc/splat-job.ps1 (COLMAP + Brush on the RTX).
 * The viewer is a page on the server (same address as the .ply, so it may load it) shown in a WebView here:
 * one finger turns, two fingers move and zoom, Spin / Flip / Reset buttons.
 */
@Composable
fun SplatsScreen(id: String, nav: NavHostController) {
    val confirm = rememberConfirm()   // 2026-12-22 (QoL 9)
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val r = rememberRunner()
    var jobs by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var status by keptState<JSONObject?>("Splats.SplatsScreen.status:$id", null)
    var name by remember { mutableStateOf("") }
    var quality by remember { mutableStateOf("normal") }
    var sending by remember { mutableStateOf<String?>(null) }
    var viewing by remember { mutableStateOf<String?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        status = runCatching { Repo.splatStatus(id) }.getOrNull()
        while (true) {
            jobs = runCatching { Repo.splatJobs(id)?.optJSONArray("items").objects() }.getOrDefault(jobs)
            if (jobs.none { it.optString("state") in setOf("queued", "frames", "pc") }) break
            delay(10_000)
        }
    }
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris: List<Uri> ->
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        scope.launch {
            val res = runCatching {
                val job = Repo.splatNew(id, name.ifBlank { "Splat ${java.text.SimpleDateFormat("d MMM HH:mm").format(java.util.Date())}" }, quality)
                    ?: error("the server did not answer")
                val jid = job.optString("id")
                uris.forEachIndexed { i, uri ->
                    val fname = runCatching {
                        ctx.contentResolver.query(uri, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                            if (c.moveToFirst()) c.getString(0) else null
                        }
                    }.getOrNull() ?: "file$i.jpg"
                    withContext(Dispatchers.IO) {
                        ctx.contentResolver.openInputStream(uri)!!.use { input ->
                            val buf = ByteArray(3 * 1024 * 1024)
                            var part = 0
                            var n = input.read(buf)
                            while (true) {
                                val chunk = if (n > 0) buf.copyOf(n) else ByteArray(0)
                                val next = if (n > 0) input.read(buf) else -1
                                Repo.splatUploadPart(id, jid, fname, part, next <= 0, chunk)
                                part++
                                sending = "Sending ${i + 1} of ${uris.size}: $fname (${part * 3} MB)"
                                if (next <= 0) break
                                n = next
                            }
                        }
                    }
                }
                Repo.splatStart(id, jid)
            }
            sending = null
            r.error = res.exceptionOrNull()?.message
            name = ""
            tick++
        }
    }
    viewing?.let { url ->
        SplatViewer(url) { viewing = null }
        return
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("3D splats", { nav.popBackStack() }, kicker = "Photos // 3D")
        LazyColumn(Modifier.fillMaxSize().padding(horizontal = 14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            item {
                Panel {
                    PanelHead("Make a 3D splat", if (status?.optBoolean("ready") == true) "PC ready" else "PC not ready",
                        if (status?.optBoolean("ready") == true) Good else Warn, small = true)
                    Text("Walk slowly all the way around something and film it (30-60 s), or take 30-150 photos from every side. " +
                        "The gaming PC turns them into a 3D scene you can turn and zoom here.", fontSize = 13.sp)
                    status?.optString("why")?.takeIf { it.isNotBlank() }?.let { Lbl("Gaming PC: $it", color = Warn) }
                    if (status != null && !status!!.optBoolean("pc_online")) Lbl("The gaming PC is off; it is woken up when a splat starts.")
                    OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("Name (optional)") }, modifier = Modifier.fillMaxWidth())
                    ChipRow {
                        HlChip("Fast", quality == "fast") { quality = "fast" }
                        HlChip("Normal", quality == "normal") { quality = "normal" }
                        HlChip("High", quality == "high") { quality = "high" }
                    }
                    HlButton(sending ?: "Pick photos or a video", fill = true, enabled = sending == null) { pick.launch(arrayOf("image/*", "video/*")) }
                    r.error?.let { ErrorFix(it) }
                }
            }
            if (jobs.isEmpty()) item { EmptyArt(EmptyKind.ORBIT, "No splats yet", "Your 3D scenes show here.") }
            items(jobs, key = { it.optString("id") }) { j ->
                val state = j.optString("state")
                Panel(onClick = if (state == "done") ({ r.run {
                    val v = Repo.splatView(id, j.optString("id")) ?: error("no answer")
                    val base = Repo.mediaBase(id) ?: error("Open this at home or over Tailscale to view splats.")
                    // 2026-12-08: the page itself is built here (the server's /ui/m/ answers with a sandbox CSP that
                    // blocks the viewer's scripts - it stayed on "Loading the splat…"); only the .ply comes from there
                    viewing = base.trimEnd('/') + "\n" + v.optString("ply") + "\n" + v.optString("name")
                } }) else null) {
                    PanelHead(j.optString("name"), when (state) {
                        "done" -> "Open"; "failed" -> "Failed"; "cancelled" -> "Cancelled"; "uploading" -> "Not sent"; else -> "Working"
                    }, when (state) { "done" -> Good; "failed" -> Bad; else -> Warn }, small = true)
                    Lbl(listOf("${j.optJSONArray("files")?.length() ?: 0} files", if (j.optInt("frames") > 0) "${j.optInt("frames")} pictures" else "",
                        j.optString("quality")).filter { it.isNotBlank() }.joinToString(" · "), mono = true)
                    j.optString("step").takeIf { it.isNotBlank() }?.let { Lbl(it) }
                    j.optString("error").takeIf { it.isNotBlank() && state == "failed" }?.let { Lbl(it, color = Bad) }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (state in setOf("queued", "frames", "pc")) HlButton("Cancel", small = true) { r.run { Repo.splatCancel(id, j.optString("id")); tick++ } }
                        if (state in setOf("failed", "cancelled")) HlButton("Try again", small = true) { r.run { Repo.splatStart(id, j.optString("id")); tick++ } }
                        if (state !in setOf("queued", "frames", "pc")) HlButton("Delete", small = true, color = Bad) { confirm.ask("Delete this 3D scene?") { r.run { Repo.splatDelete(id, j.optString("id")); tick++ } } }
                    }
                }
            }
        }
    }
}

@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun SplatViewer(url: String, onClose: () -> Unit) {
    BackHandler(onBack = onClose)
    Box(Modifier.fillMaxSize().background(Color.Black)) {
        AndroidView(factory = { c ->
            WebView(c).apply {
                settings.javaScriptEnabled = true
                settings.domStorageEnabled = true
                webViewClient = WebViewClient()
                val (base, ply, name) = (url.split("\n") + listOf("", "", "")).let { Triple(it[0], it[1], it[2]) }
                if (ply.isBlank()) loadUrl(url) else loadDataWithBaseURL("$base/", splatPage(name, ply), "text/html", "utf-8", null)
            }
        }, modifier = Modifier.fillMaxSize(), onRelease = { it.destroy() })
        Text("✕", color = Color.White, fontSize = 22.sp, lineHeight = 27.sp, modifier = Modifier.align(Alignment.TopEnd).padding(12.dp)
            .clip(RoundedCornerShape(20.dp)).background(Color(0x66000000)).clickable(onClick = onClose).padding(horizontal = 12.dp, vertical = 6.dp))
    }
}


/** The splat viewer page (same as agent/splat_jobs.py VIEWER), loaded with the server as its origin so the .ply loads. */
private fun splatPage(name: String, src: String): String = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,user-scalable=no">
<title>${android.text.Html.escapeHtml(name)}</title><style>html,body{margin:0;height:100%;background:#07060a;color:#eee;font-family:system-ui;overflow:hidden}
#bar{position:fixed;left:8px;right:8px;bottom:10px;display:flex;gap:8px;justify-content:center;flex-wrap:wrap;z-index:5}
#bar button{background:rgba(30,20,30,.75);color:#fff;border:1px solid rgba(255,255,255,.2);border-radius:20px;padding:8px 14px;font-size:14px}
#msg{position:fixed;top:14px;left:0;right:0;text-align:center;font-size:13px;opacity:.85;z-index:5}</style>
<script type="importmap">{"imports":{"three":"https://unpkg.com/three@0.160.0/build/three.module.js",
"@mkkellogg/gaussian-splats-3d":"https://unpkg.com/@mkkellogg/gaussian-splats-3d@0.4.6/build/gaussian-splats-3d.module.js"}}</script>
</head><body><div id="msg">Loading the splat…</div><div id="bar"><button id="spin">Spin</button><button id="flip">Flip</button><button id="reset">Reset view</button></div>
<script>setTimeout(()=>{const m=document.getElementById('msg');if(m.textContent.startsWith('Loading'))m.textContent='Still loading - the viewer needs the internet once to fetch its 3D library';},20000)</script>
<script type="module">
import * as GS from '@mkkellogg/gaussian-splats-3d';
const msg=document.getElementById('msg');
let up=[0,-1,0];
const make=()=>new GS.Viewer({cameraUp:up,initialCameraPosition:[0,-1,-4],initialCameraLookAt:[0,0,0],
  sharedMemoryForWorkers:false,dynamicScene:false,selfDrivenMode:true,useBuiltInControls:true});
let viewer=make();
async function load(){try{await viewer.addSplatScene('$src',{format:GS.SceneFormat.Ply,progressiveLoad:true,showLoadingUI:false});
  viewer.start();msg.textContent='Drag to turn · two fingers to move and zoom';setTimeout(()=>msg.textContent='',4000)}
  catch(e){msg.textContent='Could not open the splat: '+e}}
load();
let spin=false;document.getElementById('spin').onclick=()=>{spin=!spin;if(viewer.controls){viewer.controls.autoRotate=spin;viewer.controls.autoRotateSpeed=1.2}};
document.getElementById('reset').onclick=()=>{if(viewer.controls)viewer.controls.reset()};
document.getElementById('flip').onclick=async()=>{up=[0,-up[1],0];try{viewer.dispose()}catch(e){};document.querySelectorAll('canvas').forEach(c=>c.remove());viewer=make();load()};
</script></body></html>"""
