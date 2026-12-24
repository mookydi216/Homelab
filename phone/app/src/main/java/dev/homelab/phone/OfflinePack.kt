package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONObject

/**
 * 2026-12-07 (owner: "save all the mangas I follow to the phone so I can keep reading without the server online. Same for
 * anime and books. When I get back, the server gets everything I read"). One plan, shown with its size before anything
 * starts; then the phone's background download queue (OfflineWorker) fetches it over the local Wi-Fi / hotspot.
 * Reading progress made offline goes back to the server on reconnect (BookState.load merges, newest wins).
 */
internal object OfflinePlan {
    data class Item(val kind: String, val item: LibItem, val size: Long)
    data class Plan(val manga: List<Item>, val books: List<Item>, val video: List<Item>) {
        val all get() = manga + books + video
        val bytes get() = all.sumOf { it.size }
    }

    suspend fun build(ctx: android.content.Context, id: String, episodesPerShow: Int = 3): Plan {
        val places = BookState(id).also { it.load() }
        // manga: every unread saved chapter of the series you follow (not archived as read)
        val st = runCatching { Repo.mangaState(id) }.getOrNull()
        val follow = st?.optJSONArray("following").objects().filter { it.optString("status") != "read" }.map { it.optString("id") }.toSet()
        val lib = runCatching { Repo.mangaLibrary(id) }.getOrNull()
        val manga = lib?.optJSONArray("series").objects().filter { s -> s.optString("mid").ifBlank { s.optString("id") } in follow }.flatMap { s ->
            s.optJSONArray("items").objects().mapNotNull { c ->
                val iid = c.optString("iid").ifBlank { return@mapNotNull null }
                if (places.isRead(iid) || OfflineBooks.has(ctx, id, iid)) null
                else Item("manga", LibItem(iid, "Ch ${c.optString("chapter")}", s.optString("title"), "cbz", c.optLong("size"), c.optLong("mtime")), c.optLong("size"))
            }
        }
        // books: the ones you are part-way through, plus their audiobooks
        val pos = places.root.optJSONObject("pos") ?: JSONObject()
        val reading = pos.keys().asSequence().filter { k -> pos.optJSONObject(k)?.optDouble("f", 0.0)?.let { it > 0.0 && it < 0.97 } == true }.toSet()
        val bookList = runCatching { Repo.libraryList(id, "books").map(LibItem::of) }.getOrDefault(emptyList())
        val books = bookList.filter { it.id in reading }.flatMap { b ->
            listOfNotNull(if (!OfflineBooks.has(ctx, id, b.id)) Item("books", b, b.size) else null,
                if (b.hasAudio) Item("audiobook", b, b.audioSize) else null)
        }
        // anime / series / films: what you are watching, and the next unwatched episodes of those shows
        val resume = runCatching { Repo.jfResume(id)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
        val video = mutableListOf<Item>()
        resume.forEach { r -> video += Item("jf", LibItem(r.optString("id"), r.optString("name"), "", "mkv", r.optLong("size")), r.optLong("size")) }
        resume.map { it.optString("series_id") }.filter { it.isNotBlank() }.distinct().forEach { sid ->
            runCatching { Repo.jfItems(id, sid, "", "Episode", 0, "SortName", limit = 300)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
                .filter { !it.optBoolean("played") && video.none { v -> v.item.id == it.optString("id") } }.take(episodesPerShow)
                .forEach { e -> video += Item("jf", LibItem(e.optString("id"), listOfNotNull(e.optString("series_name").ifBlank { null }, e.optString("name")).joinToString(" · "), "", "mkv", e.optLong("size")), e.optLong("size")) }
        }
        val queued = OfflineMedia.all(ctx).map { it.kind + "|" + it.id }.toSet()
        fun fresh(l: List<Item>) = l.filter { (it.kind + "|" + it.item.id) !in queued }
        return Plan(fresh(manga), fresh(books), fresh(video))
    }

    fun start(ctx: android.content.Context, id: String, plan: Plan): String {
        val (n, err) = OfflineMedia.keepMany(ctx, id, plan.all.map { p -> Triple(p.kind, p.item, p.size) })
        return err?.let { "$n queued, then: $it" } ?: "$n downloads queued. They run in the background over Wi-Fi or your hotspot - see the notification."
    }
}

@Composable
fun OfflinePackPanel(id: String) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var plan by remember { mutableStateOf<OfflinePlan.Plan?>(null) }
    var msg by remember { mutableStateOf<String?>(null) }
    Panel {
        PanelHead("Get ready for offline", null, small = true)
        Lbl("Saves the manga you follow, the books you are reading (with audiobooks) and the next episodes of what you watch. " +
            "What you read offline goes back to the server when you reconnect.")
        val p = plan
        if (p == null) HlButton(if (r.busy) "Looking…" else "See what it would save", small = true, enabled = !r.busy) {
            r.run { plan = OfflinePlan.build(ctx, id) }
        } else {
            Lbl("Manga: ${p.manga.size} chapters · Books & audio: ${p.books.size} · Episodes: ${p.video.size} · about ${bytesLabel(p.bytes)}", mono = true)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton("Save all on this phone", small = true, enabled = p.all.isNotEmpty()) { msg = OfflinePlan.start(ctx, id, p); plan = null }
                HlButton("Cancel", small = true) { plan = null }
            }
            if (p.bytes > OfflineMedia.limitGb(ctx) * 1_000_000_000L) Lbl("That is more than the offline limit (${OfflineMedia.limitGb(ctx)} GB): raise it in Read › More › Kept on this phone first.")
        }
        msg?.let { Text(it, fontSize = 12.sp) }
        r.error?.let { ErrorFix(it) }
    }
}
