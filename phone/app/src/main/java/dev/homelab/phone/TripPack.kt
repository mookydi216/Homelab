package dev.homelab.phone

import android.content.Context
import android.content.Intent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.FileProvider
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/*
 * Offline trip packs (feature 90): a hand-picked set of library items to take with you. Everything is on-device —
 * the pack is just a list of ids in SharedPreferences, pointing at the same local copies the normal offline downloader
 * uses. [TripPacks.verify] checks the local bytes (size, and SHA-256 when the server can supply one); it never claims
 * that a file plays on every device.
 */

data class TripItem(val kind: String, val id: String, val title: String, val size: Long,
                    val sha256: String = "", val state: String = "queued",
                    val verified: Boolean = false, val note: String = "") {
    fun json() = JSONObject().put("kind", kind).put("id", id).put("title", title).put("size", size)
        .put("sha256", sha256).put("state", state).put("verified", verified).put("note", note)

    companion object {
        fun of(o: JSONObject) = TripItem(o.optString("kind"), o.optString("id"), o.optString("title"), o.optLong("size"),
            o.optString("sha256"), o.optString("state", "queued"), o.optBoolean("verified"), o.optString("note"))
    }
}

data class TripPack(val name: String, val created: Long, val items: MutableList<TripItem>) {
    fun json(): JSONObject {
        val a = JSONArray()
        items.forEach { a.put(it.json()) }
        return JSONObject().put("name", name).put("created", created).put("items", a)
    }

    companion object {
        fun of(o: JSONObject) = TripPack(o.optString("name"), o.optLong("created"),
            o.optJSONArray("items").objects().map { TripItem.of(it) }.toMutableList())
    }
}

object TripPacks {
    private const val PREFS = "trip_packs"
    private const val KEY = "list"
    private const val MAX = 20

    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    /** Saved packs, newest first. A corrupt index is treated as empty rather than crashing the screen. */
    fun all(ctx: Context): List<TripPack> = runCatching {
        JSONArray(sp(ctx).getString(KEY, "[]")).objects().map { TripPack.of(it) }
    }.getOrDefault(emptyList())

    fun save(ctx: Context, packs: List<TripPack>) {
        val a = JSONArray()
        packs.take(MAX).forEach { a.put(it.json()) }
        sp(ctx).edit().putString(KEY, a.toString()).apply()
    }

    fun upsert(ctx: Context, pack: TripPack) {
        val out = all(ctx).filter { it.name != pack.name }.toMutableList()
        out.add(0, pack)
        save(ctx, out)
    }

    /** Deletes the saved manifest only — never touches downloaded media. */
    fun remove(ctx: Context, name: String) = save(ctx, all(ctx).filter { it.name != name })

    /**
     * Verify one item against the bytes actually on this phone. Size is checked first; SHA-256 is compared only when
     * one is known (from the pack, or freshly read from the server). Existence alone is never reported as verified.
     */
    suspend fun verify(ctx: Context, server: String, item: TripItem): TripItem {
        val local = if (item.kind == "books" || item.kind == "manga") {
            if (OfflineBooks.find(ctx, server, item.id) == null) null else OfflineBooks.file(ctx, server, item.id)
        } else OfflineMedia.localFile(ctx, server, item.kind, item.id)

        // No point paying for a streamed server hash when there is nothing here to check.
        if (local == null || !local.exists() || local.length() <= 0L)
            return item.copy(verified = false, note = "not downloaded")

        var expectedSize = item.size
        var expectedHash = item.sha256
        if (expectedHash.isBlank() || expectedSize <= 0) {
            val h = runCatching { Repo.libraryHash(server, item.kind, item.id) }.getOrNull()
            if (h != null) {
                h.optString("sha256").takeIf { it.isNotBlank() }?.let { expectedHash = it }
                h.optLong("size", 0L).takeIf { it > 0 }?.let { expectedSize = it }
            }
        }

        val got = local.length()
        if (expectedSize > 0 && got != expectedSize)
            return item.copy(size = expectedSize, sha256 = expectedHash, verified = false,
                note = "size mismatch: expected $expectedSize got $got")

        if (expectedHash.isNotBlank()) {
            val actual = sha256File(local)
                ?: return item.copy(size = expectedSize, sha256 = expectedHash, verified = false, note = "sha256 unavailable")
            if (!actual.equals(expectedHash, ignoreCase = true))
                return item.copy(size = expectedSize, sha256 = expectedHash, verified = false, note = "sha256 mismatch")
            return item.copy(size = expectedSize, sha256 = expectedHash, verified = true,
                note = if (expectedSize > 0) "size + sha256 match" else "sha256 match")
        }
        if (expectedSize <= 0)
            return item.copy(size = expectedSize, sha256 = expectedHash, verified = false, note = "size unknown — not verified")
        // Size matched but no hash was obtainable: say so plainly instead of implying a content check.
        return item.copy(size = expectedSize, sha256 = expectedHash, verified = true, note = "hash unavailable — verified size only")
    }

    /** SHA-256 in 1 MB chunks — large audiobooks and movies are never loaded into memory at once. */
    private suspend fun sha256File(f: File): String? = withContext(Dispatchers.IO) {
        runCatching {
            val md = MessageDigest.getInstance("SHA-256")
            java.io.BufferedInputStream(java.io.FileInputStream(f)).use { input ->
                val buf = ByteArray(1024 * 1024)
                while (true) {
                    val n = input.read(buf)
                    if (n <= 0) break
                    md.update(buf, 0, n)
                }
            }
            md.digest().joinToString("") { (it.toInt() and 0xff).toString(16).padStart(2, '0') }
        }.getOrNull()
    }
}

/** Shared with another app through the app's own .files FileProvider (only cacheDir/open is exposed). */
private fun exportTripManifest(ctx: Context, id: String, pack: TripPack): String? = runCatching {
    val dir = File(ctx.cacheDir, "open").apply { mkdirs() }
    val safe = pack.name.filter { it.isLetterOrDigit() || it == '-' || it == '_' }.take(48).ifEmpty { "trip" }
    val f = File(dir, "trip-$safe.json")
    val a = JSONArray()
    pack.items.forEach { a.put(it.json().put("server", id)) }
    f.writeText(JSONObject().put("name", pack.name).put("created", pack.created).put("server", id)
        .put("generated", System.currentTimeMillis()).put("items", a).toString(2))
    val uri = FileProvider.getUriForFile(ctx, ctx.packageName + ".files", f)
    val send = Intent(Intent.ACTION_SEND).setType("application/json")
        .putExtra(Intent.EXTRA_STREAM, uri)
        .putExtra(Intent.EXTRA_SUBJECT, "Trip pack: ${pack.name}")
        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    ctx.startActivity(Intent.createChooser(send, "Share trip pack manifest").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    null
}.exceptionOrNull()?.message

/** Embedded in Library > Downloaded (not a separate route). [nav] is kept for a uniform section signature. */
@Composable
@Suppress("UNUSED_PARAMETER")
fun TripPackSection(id: String, nav: NavHostController?) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val tick by OfflineMedia.changes.collectAsState()
    var rev by remember { mutableIntStateOf(0) }
    val packs = remember(tick, rev) { TripPacks.all(ctx) }
    var name by remember { mutableStateOf("") }
    val draft = remember { mutableStateListOf<TripItem>() }
    var picker by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf<kotlinx.coroutines.Job?>(null) }
    val rows = remember { mutableStateListOf<JSONObject>() }
    val chosen = remember { mutableStateListOf<JSONObject>() }
    var query by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    val confirm = rememberConfirm()

    fun reload() { rev++ }

    fun openPicker(kind: String) {
        msg = null
        picker = kind
        query = ""
        chosen.clear()
        rows.clear()
        loading?.cancel()   // else a slow list lands in the picker opened after it
        loading = scope.launch {
            // 2026-12-07 (owner: "add mangas and better selections"): manga series (their unread saved chapters) and shows
            // (their unwatched episodes) can be picked too; one row per series.
            when (kind) {
                "manga" -> attempt {
                    val places = BookState(id).also { it.load() }
                    Repo.mangaLibrary(id)?.optJSONArray("series").objects().mapNotNull { sr ->
                        val ch = sr.optJSONArray("items").objects().filter { c -> c.optString("iid").let { it.isNotBlank() && !places.isRead(it) } }
                        if (ch.isEmpty()) null else JSONObject().put("id", sr.optString("title")).put("title", sr.optString("title"))
                            .put("size", ch.sumOf { it.optLong("size") }).put("note", "${ch.size} unread")
                            .put("chapters", org.json.JSONArray(ch.map { JSONObject().put("iid", it.optString("iid")).put("ch", it.optString("chapter")).put("size", it.optLong("size")) }))
                    }.sortedBy { it.optString("title").lowercase() }
                }.onSuccess { rows.addAll(it) }.onFailure { msg = it.message ?: "Could not load the manga" }
                "jf" -> attempt {
                    Repo.jfItems(id, "", "", "Series", 0, "SortName", limit = 500)?.optJSONArray("items").objects()
                        .map { JSONObject().put("id", it.optString("id")).put("title", it.optString("name")).put("size", 0L).put("note", "unwatched episodes") }
                }.onSuccess { rows.addAll(it) }.onFailure { msg = it.message ?: "Could not load the shows" }
                else -> attempt { Repo.libraryList(id, kind) }
                    .onSuccess { rows.addAll(it) }
                    .onFailure { msg = it.message ?: "Could not load the $kind library" }
            }
        }
    }

    fun addToDraft(kind: String) {
        when (kind) {
            "manga" -> chosen.forEach { o -> o.optJSONArray("chapters").objects().forEach { c ->
                draft += TripItem("manga", c.optString("iid"), o.optString("title") + " › Ch " + c.optString("ch"), c.optLong("size")) } }
            "jf" -> { val picked = chosen.toList(); scope.launch {
                picked.forEach { o ->
                    runCatching { Repo.jfItems(id, o.optString("id"), "", "Episode", 0, "SortName", limit = 300)?.optJSONArray("items").objects() }
                        .getOrDefault(emptyList()).filter { !it.optBoolean("played") }.forEach { e ->
                            draft += TripItem("jf", e.optString("id"), o.optString("title") + " · " + e.optString("name"), e.optLong("size"))
                        }
                }
            } }
            else -> chosen.forEach { o -> draft += TripItem(kind, o.optString("id"), o.optString("title"), o.optLong("size")) }
        }
        picker = null
    }

    fun savePack() {
        val n = name.trim()
        if (n.isBlank() || draft.isEmpty()) { msg = "Give the pack a name and pick at least one item."; return }
        TripPacks.upsert(ctx, TripPack(n, System.currentTimeMillis(), draft.toMutableList()))
        name = ""; draft.clear(); msg = "Saved “$n”."; reload()
    }

    /** Store one changed item of a pack; [work] is the live copy so earlier changes in a loop are not lost. */
    fun put(pack: TripPack, work: List<TripItem>) {
        if (TripPacks.all(ctx).none { it.name == pack.name }) return   // deleted meanwhile
        TripPacks.upsert(ctx, pack.copy(items = work.toMutableList()))
        reload()
    }

    fun downloadAll(pack: TripPack) {
        if (busy) return
        busy = true; msg = null
        scope.launch {
            var bad = 0
            val work = pack.items.toMutableList()
            val library = if (work.any { it.kind == "books" }) runCatching { Repo.libraryList(id, "books") }.getOrNull() else null
            work.forEachIndexed { i, item ->
                fun set(x: TripItem) { work[i] = x; put(pack, work) }
                set(item.copy(state = "downloading", note = "downloading…"))
                val err: String? = if (item.kind == "books") {
                    runCatching {
                        // Prefer the real library entry (format/folder/mtime); fall back to the manifest's own data.
                        val fresh = library?.firstOrNull { it.optString("id") == item.id }
                        val b = fresh?.let { LibItem.of(it) }
                            ?: LibItem(item.id, item.title, "", "", if (item.size > 0) item.size else OfflineBooks.file(ctx, id, item.id).length())
                        OfflineBooks.download(ctx, id, b)
                        // Explicitly pin: the recently-opened book cache must never evict a trip-pack book.
                        OfflineBooks.pin(ctx, id, item.id, true)
                    }.exceptionOrNull()?.message
                } else {
                    // keep() enforces the offline GB limit, free space, and starts the Wi-Fi-only worker.
                    if (item.kind == "manga") OfflineMedia.keep(ctx, id, "manga",
                        LibItem(item.id, item.title.substringAfter(" › "), item.title.substringBefore(" › "), "cbz", item.size), item.size)
                    else OfflineMedia.keep(ctx, id, item.kind, LibItem(item.id, item.title, "", "", item.size), item.size)
                }
                // Leaving the page stops a book half-way; that is not a failed download
                if (err != null && !isActive) { set(item); return@forEachIndexed }
                if (err == null) set(item.copy(state = if (item.kind == "books") "ready" else "queued",
                    note = if (item.kind == "books") "downloaded" else "queued for Wi-Fi download"))
                else { bad++; set(item.copy(state = "error", note = err)) }
            }
            msg = if (bad == 0) "Started every item in “${pack.name}”." else "$bad item(s) could not be started."
            busy = false
        }
    }

    fun verifyAll(pack: TripPack) {
        if (busy) return
        busy = true; msg = null
        scope.launch {
            val work = pack.items.toMutableList()
            work.forEachIndexed { i, item ->
                work[i] = attempt { TripPacks.verify(ctx, id, item) }
                    .getOrDefault(item.copy(verified = false, note = "verification failed"))
                put(pack, work)
            }
            msg = "Verified ${work.count { it.verified }} of ${work.size} item(s) in “${pack.name}”."
            busy = false
        }
    }

    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Lbl("NEW TRIP PACK")
        OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("Pack name") }, modifier = Modifier.fillMaxWidth())
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            HlButton("Pick books", small = true) { openPicker("books") }
            HlButton("Pick music", small = true) { openPicker("music") }
            HlButton("Pick manga", small = true) { openPicker("manga") }
            HlButton("Pick shows", small = true) { openPicker("jf") }
            HlButton("Save pack", small = true, enabled = !busy && name.isNotBlank() && draft.isNotEmpty()) { savePack() }
        }
        if (draft.isNotEmpty()) {
            Lbl("IN THIS PACK (${draft.size})")
            draft.forEach { t ->
                ListRow(t.title, listOf(when (t.kind) { "books" -> "Book"; "music" -> "Music"; "manga" -> "Manga"; "jf" -> "Episode"; else -> "Audiobook" },
                    bytesLabel(t.size)).joinToString(" · "))
            }
        }
        Text("Packs download media for offline use. Verification checks local size and, when available, SHA-256 against the server; it does not test playback on every device.",
            fontSize = 11.sp, color = ThemeState.palette.mute)
        Lbl("Music downloads respect the offline limit and Wi-Fi-only rule. Books download straight into the book cache, which auto-evicts old books; trip-pack books are pinned so they are kept.")
        msg?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.acc) }
        if (packs.isEmpty()) EmptyArt(EmptyKind.BOX, "No trip packs yet", "Name one, pick a few books or tracks, then save it.")
        packs.forEach { pack ->
            Panel {
                val count = pack.items.size
                PanelHead(pack.name, "$count item" + (if (count == 1) "" else "s"))
                Lbl("created " + SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.getDefault()).format(Date(pack.created)) +
                    " · " + bytesLabel(pack.items.sumOf { it.size }))
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    HlButton("Download all", small = true, enabled = !busy) { downloadAll(pack) }
                    HlButton("Verify", small = true, enabled = !busy) { verifyAll(pack) }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    HlButton("Export manifest", small = true) { msg = exportTripManifest(ctx, id, pack) ?: "Manifest shared." }
                    HlButton("Delete pack", small = true, color = Bad) {
                        confirm.ask("Delete the pack “${pack.name}”? Downloaded files stay on the phone.") {
                            TripPacks.remove(ctx, pack.name)
                            val safe = pack.name.filter { c -> c.isLetterOrDigit() || c == '-' || c == '_' }.take(48).ifEmpty { "trip" }
                            runCatching { File(File(ctx.cacheDir, "open"), "trip-$safe.json").delete() }
                            msg = "Pack deleted. Downloaded media was not touched."; reload()
                        }
                    }
                }
                pack.items.forEach { t ->
                    ListRow(t.title, buildString {
                        append(when (t.kind) { "books" -> "Book"; "music" -> "Music"; "manga" -> "Manga"; "jf" -> "Episode"; else -> "Audiobook" })
                        append(" · ").append(bytesLabel(t.size))
                        append(" · ").append(t.state)
                        append(" · ").append(if (t.verified) "verified" else "not verified")
                        if (t.note.isNotBlank()) append(" · ").append(t.note)
                    })
                }
            }
        }
    }

    if (picker != null) {
        val kind = picker!!
        AlertDialog(
            onDismissRequest = { picker = null },
            title = { Text("Pick " + when (kind) { "books" -> "books"; "manga" -> "manga"; "jf" -> "series and anime"; else -> "music" }) },
            text = {
                Column {
                    SearchField(query, { query = it }, singleLine = true, placeholder = { Text("Search") },
                        modifier = Modifier.fillMaxWidth())
                    Column(Modifier.heightIn(max = 320.dp).verticalScroll(rememberScrollState())) {
                        val shown = rows.filter { Fuzzy.matches(query, it.optString("title")) }
                        // better selections: pick or clear everything shown at once
                        if (shown.isNotEmpty()) Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            TextButton(onClick = { shown.forEach { if (it !in chosen) chosen.add(it) } }) { Text("Select all ${shown.size}") }
                            TextButton(onClick = { chosen.clear() }) { Text("Clear") }
                        }
                        if (shown.isEmpty()) Text(if (rows.isEmpty()) "Loading…" else "Nothing matches.",
                            fontSize = 12.sp, color = ThemeState.palette.mute)
                        shown.forEach { o ->
                            Row(Modifier.fillMaxWidth().padding(vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                                Checkbox(o in chosen, { if (it) chosen.add(o) else chosen.remove(o) })
                                Column(Modifier.weight(1f)) {
                                    Text(o.optString("title"), fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                    Text(listOfNotNull(o.optLong("size").takeIf { it > 0 }?.let { bytesLabel(it) }, o.optString("note").ifBlank { null }).joinToString(" · "),
                                        fontSize = 11.sp, color = ThemeState.palette.mute)
                                }
                            }
                        }
                    }
                }
            },
            confirmButton = { TextButton(onClick = { addToDraft(kind) }) { Text("Add ${chosen.size}") } },
            dismissButton = { TextButton(onClick = { picker = null }) { Text("Cancel") } },
        )
    }
}
