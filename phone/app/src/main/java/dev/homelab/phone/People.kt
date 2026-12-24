package dev.homelab.phone

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.LruCache
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONObject

/*
 * People (2.60, owner request: "a thing in the gallery that auto-finds faces and lets me define who they are, through
 * Immich"). Immich finds and groups the faces on the server; here you see each group and give it a name
 * (/v1/immich/people). Unnamed groups come first, so naming new faces is quick.
 */

private val P get() = ThemeState.palette

private object FaceThumbs {
    val cache = object : LruCache<String, Bitmap>(12 * 1024 * 1024) { override fun sizeOf(key: String, value: Bitmap) = value.byteCount }
    val gate = Semaphore(4)
    val failed = HashSet<String>()
    @Volatile var assetsWork = true      // the server may not offer asset thumbnails; stop asking after the first miss

    suspend fun get(key: String, fetch: suspend () -> ByteArray): Bitmap? {
        cache.get(key)?.let { return it }
        if (key in failed) return null
        return gate.withPermit {
            val r = attempt { val b = fetch(); withContext(Dispatchers.Default) { BitmapFactory.decodeByteArray(b, 0, b.size) } }
            r.getOrNull()?.also { cache.put(key, it) } ?: run { if (noPicture(r.exceptionOrNull())) failed += key; null }
        }
    }
}

@Composable
private fun Face(id: String, pid: String, modifier: Modifier) {
    var bmp by remember(pid) { mutableStateOf<Bitmap?>(null) }
    LaunchedEffect(id, pid) { bmp = FaceThumbs.get("$id|p|$pid") { Repo.immichThumb(id, pid) } }
    Box(modifier.clip(CircleShape).background(P.fill), contentAlignment = Alignment.Center) {
        bmp?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop) } ?: LineIcon(Ico.PHOTO, P.mute, 26.dp)
    }
}

/** The People tab of the Gallery. */
@Composable
fun PeopleBody(id: String, modifier: Modifier = Modifier) {
    val r = rememberRunner()
    var people by remember(id) { mutableStateOf<List<JSONObject>?>(null) }
    var missing by remember(id) { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    var editing by remember { mutableStateOf<JSONObject?>(null) }
    var showing by remember { mutableStateOf<JSONObject?>(null) }
    var filter by remember { mutableStateOf("unnamed") }
    LaunchedEffect(id, tick) {
        r.run {
            val got = Features.probe(id, "immich") { Repo.immichPeople(id) }
            if (got == null) { missing = true; return@run }
            people = rowsIn(got, "people", "items").sortedByDescending { it.optInt("faces", it.optInt("count")) }
        }
    }
    editing?.let { p ->
        var name by remember(p) { mutableStateOf(p.optString("name")) }
        AlertDialog(onDismissRequest = { editing = null }, title = { Text(if (p.optString("name").isBlank()) "Who is this?" else "Rename") },
            text = {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Face(id, p.optString("id"), Modifier.padding(bottom = 10.dp).height(96.dp).aspectRatio(1f))
                    OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("Name") }, modifier = Modifier.fillMaxWidth())
                    val known = people.orEmpty().mapNotNull { it.optString("name").takeIf { n -> n.isNotBlank() } }.distinct()
                        .filter { name.isNotBlank() && it.startsWith(name, true) && !it.equals(name, true) }.take(4)
                    if (known.isNotEmpty()) ChipRow { known.forEach { k -> HlChip(k, false) { name = k } } }
                }
            },
            confirmButton = {
                TextButton(enabled = name.isNotBlank(), onClick = {
                    val pid = p.optString("id")
                    editing = null
                    r.run { Repo.immichRename(id, pid, name.trim()); tick++ }
                }) { Text("Save") }
            },
            dismissButton = { TextButton(onClick = { editing = null }) { Text("Cancel") } })
    }
    showing?.let { p -> PersonPhotos(id, p, onClose = { showing = null }, onRename = { editing = p }); return }

    Column(modifier.fillMaxSize()) {
        if (missing) {
            Column(Modifier.padding(16.dp)) {
                Panel {
                    PanelHead("People needs Immich", null)
                    Text("Face finding runs in Immich on the server. Once the Homelab server is updated and Immich is running, the faces it finds show up here to name.", fontSize = 13.sp)
                }
            }
            return@Column
        }
        val all = people.orEmpty()
        val unnamed = all.count { it.optString("name").isBlank() }
        Column(Modifier.padding(horizontal = 16.dp)) {
            ChipRow {
                HlChip("To name $unnamed", filter == "unnamed") { filter = "unnamed" }
                HlChip("Named ${all.size - unnamed}", filter == "named") { filter = "named" }
                HlChip("All ${all.size}", filter == "all") { filter = "all" }
            }
            r.error?.let { Text(friendlyError(Exception(it)), color = Bad, fontSize = 12.sp) }
            if (people == null) Lbl(if (r.busy) "Asking Immich…" else "")
        }
        val shown = all.filter {
            when (filter) { "unnamed" -> it.optString("name").isBlank(); "named" -> it.optString("name").isNotBlank(); else -> true }
        }
        LazyVerticalGrid(GridCells.Adaptive(96.dp), Modifier.weight(1f), contentPadding = PaddingValues(14.dp, 6.dp, 14.dp, 16.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (people != null && shown.isEmpty()) item(span = { GridItemSpan(maxLineSpan) }) {
                Hint(if (filter == "unnamed") "Every face group has a name. New photos are scanned by Immich on its own." else "Nobody here yet.")
            }
            itemsSafe(shown, key = { it.optString("id") }) { p ->
                Column(Modifier.clip(RoundedCornerShape(12.dp)).clickable { if (p.optString("name").isBlank()) editing = p else showing = p }.padding(4.dp),
                    horizontalAlignment = Alignment.CenterHorizontally) {
                    Face(id, p.optString("id"), Modifier.fillMaxWidth().aspectRatio(1f))
                    Text(p.optString("name").ifBlank { "Add a name" }, fontSize = 12.5.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
                        color = if (p.optString("name").isBlank()) P.acc else P.text, textAlign = TextAlign.Center)
                    val n = p.optInt("faces", p.optInt("count"))
                    if (n > 0) Lbl("$n photo" + if (n == 1) "" else "s", mono = true)
                }
            }
        }
    }
}

/** One person's photos (from Immich), with Rename. */
@Composable
private fun PersonPhotos(id: String, p: JSONObject, onClose: () -> Unit, onRename: () -> Unit) {
    val r = rememberRunner()
    var assets by remember { mutableStateOf<List<JSONObject>?>(null) }
    LaunchedEffect(p.optString("id")) { r.run { assets = rowsIn(Repo.immichAssets(id, p.optString("id")), "assets", "items") } }
    androidx.activity.compose.BackHandler { onClose() }
    Column(Modifier.fillMaxSize()) {
        androidx.compose.foundation.layout.Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Face(id, p.optString("id"), Modifier.height(44.dp).aspectRatio(1f))
            Text("  " + p.optString("name"), fontSize = 16.sp, modifier = Modifier.weight(1f))
            HlButton("Rename", small = true, onClick = onRename)
            androidx.compose.foundation.layout.Spacer(Modifier.padding(3.dp))
            HlButton("Back", small = true, onClick = onClose)
        }
        r.error?.let { Text(it, color = Bad, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 16.dp)) }
        LazyVerticalGrid(GridCells.Adaptive(100.dp), Modifier.weight(1f), contentPadding = PaddingValues(14.dp, 6.dp, 14.dp, 16.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            if (assets == null) item(span = { GridItemSpan(maxLineSpan) }) { Skeleton() }
            itemsSafe(assets.orEmpty(), key = { it.optString("id") }) { a ->
                var bmp by remember(a.optString("id")) { mutableStateOf<Bitmap?>(null) }
                LaunchedEffect(a.optString("id")) {
                    if (FaceThumbs.assetsWork) bmp = FaceThumbs.get("$id|a|${a.optString("id")}") { Repo.immichAssetThumb(id, a.optString("id")) }
                        .also { if (it == null && "$id|a|${a.optString("id")}" in FaceThumbs.failed) FaceThumbs.assetsWork = false }
                }
                Box(Modifier.aspectRatio(1f).background(P.fill), contentAlignment = Alignment.Center) {
                    bmp?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop) }
                        ?: Text(a.optString("originalFileName", a.optString("name")).ifBlank { a.optString("fileCreatedAt").take(10) },
                            fontSize = 10.sp, color = P.mute, maxLines = 3, textAlign = TextAlign.Center, modifier = Modifier.padding(4.dp))
                }
            }
        }
    }
}
