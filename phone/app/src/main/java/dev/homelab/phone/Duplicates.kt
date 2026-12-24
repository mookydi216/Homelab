package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import org.json.JSONArray
import org.json.JSONObject

/*
 * Duplicates (2.64, server duplicates.py): byte-identical files, and photos that look the same, across the Files roots.
 * Nothing is picked for deletion on its own: "Suggest" only ticks every copy but the oldest of one group, for you to
 * look at; the server refuses to remove the last copy of an exact group, and everything goes to the normal trash.
 */

private val P get() = ThemeState.palette

@Composable
fun DuplicatesScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var kind by remember { mutableStateOf("exact") }
    var data by keptState<JSONObject?>("Duplicates.DuplicatesScreen.data:$id", null)
    var missing by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    val picked = remember { mutableStateListOf<String>() }          // "root|path"
    var note by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, kind, tick) {
        while (true) {
            val got = attempt { Features.probe(id, "dupes") { Repo.duplicates(id, kind) } }
            got.onSuccess { if (it == null) missing = true else data = it }.onFailure { r.error = friendlyError(it) }
            if (missing || data?.optJSONObject("state")?.optBoolean("running") != true) break
            delay(3_000)
        }
    }
    val groups = remember(data) { data?.optJSONArray("groups").objects() }
    fun key(f: JSONObject) = f.optString("root") + "|" + f.optString("path")
    val sizes = remember(groups) {
        HashMap<String, Long>().also { m -> groups.forEach { g -> g.optJSONArray("files").objects().forEach { m[key(it)] = it.optLong("size", g.optLong("size")) } } }
    }
    val pickedBytes = picked.sumOf { sizes[it] ?: 0L }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Duplicates", { nav.popBackStack() }, kicker = "Files // Duplicates")
        if (missing) {
            Column(Modifier.padding(16.dp)) { Panel { PanelHead("Needs a server update", null); Text("This server can't look for duplicates yet.", fontSize = 13.sp) } }
            return@Column
        }
        Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            ChipRow {
                HlChip("Exact copies", kind == "exact") { kind = "exact"; picked.clear() }
                HlChip("Look-alike photos", kind == "similar") { kind = "similar"; picked.clear() }
                HlChip("Same film / album twice", false) { nav.navigate("panel/${android.net.Uri.encode(id)}/mediadupes") }
            }
            val st = data?.optJSONObject("state")
            val running = st?.optBoolean("running") == true
            Panel {
                PanelHead(if (running) "Scanning…" else "${groups.size} group(s)", data?.let { "${bytesLabel(it.optLong("wasted"))} wasted" }, P.acc, small = true)
                if (running) {
                    val todo = st!!.optLong("todo")
                    if (todo > 0) HlProgress(st.optLong("done").toFloat() / todo)
                    Lbl(st.optString("phase"), mono = true)
                } else Lbl("Last scan: " + (data?.optString("last_scan")?.takeIf { it.isNotBlank() && it != "null" } ?: "never"), mono = true)
                st?.optString("error")?.takeIf { it.isNotBlank() && it != "null" }?.let { Text(it, color = Bad, fontSize = 12.sp) }
                Spacer(Modifier.height(6.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    if (running) HlButton("Stop", small = true) { r.run { Repo.duplicatesStop(id); tick++ } }
                    else HlButton("Scan now", small = true, fill = true) { r.run { Repo.duplicatesScan(id, photos = kind == "similar"); delay(800); tick++ } }
                    // owner 2026-11-29: one tap for every group - keeps the oldest copy of each, ticks the rest for review
                    if (!running && groups.isNotEmpty()) HlButton("Suggest all", small = true) {
                        val all = LinkedHashSet(picked)
                        groups.forEach { g ->
                            val files = g.optJSONArray("files").objects()
                            val keep = files.minByOrNull { it.optLong("mtime", Long.MAX_VALUE) }
                            files.forEach { if (it !== keep) all.add(key(it)) }
                        }
                        picked.clear(); picked.addAll(all)
                    }
                }
            }
            if (picked.isNotEmpty()) Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("${picked.size} picked · ${bytesLabel(pickedBytes)}", fontSize = 13.sp, modifier = Modifier.weight(1f))
                HlButton("Clear", small = true) { picked.clear() }
                HlButton("Move to trash", small = true, color = Bad) {
                    confirm.ask("Move ${picked.size} file(s) to the trash? They can be restored from Files > Trash.") {
                        r.run {
                            val arr = JSONArray(picked.map { k -> JSONObject().put("root", k.substringBefore('|')).put("path", k.substringAfter('|')) })
                            val res = Repo.duplicatesTrash(id, arr)
                            note = "Moved ${res?.optJSONArray("deleted")?.length() ?: 0} file(s) to the trash"
                            picked.clear(); tick++
                        }
                    }
                }
            }
            note?.let { Text(it, color = Good, fontSize = 12.sp) }
            r.error?.let { Text(friendlyError(Exception(it)), color = Bad, fontSize = 12.sp) }
        }
        LazyColumn(Modifier.weight(1f), contentPadding = PaddingValues(14.dp, 6.dp, 14.dp, 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (data != null && groups.isEmpty()) item { Hint(if (kind == "exact") "No exact copies found (yet). Scan now to look." else "No look-alike photos found. A scan with photos compares how they look.") }
            itemsSafe(groups, key = { it.optString("id") }) { g ->
                val files = g.optJSONArray("files").objects()
                Panel {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("${g.optInt("count", files.size)} copies · ${bytesLabel(g.optLong("size"))} each", fontSize = 13.sp, modifier = Modifier.weight(1f))
                        HlButton("Suggest", small = true) {
                            // tick every copy but the oldest, for the owner to check - nothing happens until "Move to trash"
                            val keep = files.minByOrNull { it.optLong("mtime", Long.MAX_VALUE) }
                            files.filter { it !== keep }.forEach { if (key(it) !in picked) picked.add(key(it)) }
                        }
                    }
                    files.forEach { f ->
                        val k = key(f)
                        val on = k in picked
                        val e = FEntry.hit(f.put("name", f.optString("path").substringAfterLast('/')))
                        Row(Modifier.fillMaxWidth().padding(top = 6.dp).clip(panelShape())
                            .background(if (on) P.bad.copy(alpha = 0.14f) else Color.Transparent)
                            .clickable { if (on) picked.remove(k) else picked.add(k) }.padding(4.dp),
                            verticalAlignment = Alignment.CenterVertically) {
                            if (e.kind == "image" || e.kind == "video") FileThumbSmall(id, e)
                            Column(Modifier.weight(1f).padding(start = 8.dp)) {
                                Text(e.name, fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Lbl(f.optString("root") + "/" + f.optString("path").substringBeforeLast('/', "") + " · " + fileDate(f.optLong("mtime")), mono = true)
                            }
                            Text(if (on) "trash" else "keep", color = if (on) Bad else Good, fontSize = 11.sp)
                        }
                    }
                }
            }
        }
    }
}

private fun fileDate(mtime: Long): String {
    if (mtime <= 0) return ""
    val ms = if (mtime < 100_000_000_000L) mtime * 1000 else mtime
    return java.text.SimpleDateFormat("d MMM yyyy", java.util.Locale.getDefault()).format(java.util.Date(ms))
}

@Composable
private fun FileThumbSmall(id: String, e: FEntry) = FileThumbPublic(id, e, Modifier.size(48.dp).clip(panelShape()))
