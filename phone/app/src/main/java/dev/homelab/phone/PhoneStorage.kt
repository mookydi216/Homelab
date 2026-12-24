package dev.homelab.phone

import android.content.Context
import android.os.Build
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/** Finished films and episodes for the report; chapters and books are read from the book store instead. */
internal fun inventoryMedia(all: List<OfflineEntry>, server: String): List<OfflineEntry> =
    all.filter { it.server == server && it.state == "done" && it.kind != "manga" && it.kind != "books" }

/**
 * 2026-12-13 (owner): "Make the server use the phone like an external storage unit and see the downloaded anime and/or
 * manga and look for new chapters or episodes." After each keep-on-phone pass (Away.topUp) the phone tells the server
 * what it keeps for it - episodes, films, chapters, books, with sizes, plus its free space - and the server shows the
 * phone as a storage unit (GET /v1/phone/storage). For manga series on relay, every complete chapter on the phone is
 * reported so the server deletes its CBZ (it checks the size first and counts the chapter as owned from then on).
 * Anime relay works the same way inside Away.topUp (animeRelayDone).
 */
object PhoneStorage {
    suspend fun report(ctx: Context, server: String): String = withContext(Dispatchers.IO) {
        if (PhoneOnly.isPhone(server)) return@withContext ""
        val items = JSONArray()
        // 2026-12-19: chapters and books come from the book store below (the files really there). Their finished downloads
        // used to be listed here too: every chapter counted twice, and one removed later still counted as on the phone.
        inventoryMedia(OfflineMedia.all(ctx), server).forEach { e ->
            items.put(JSONObject().put("kind", e.kind).put("id", e.id).put("title", e.title).put("size", e.size))
        }
        val books = OfflineBooks.list(ctx, server, localToo = false)
        books.forEach { b ->
            val kind = if (b.ext.equals("cbz", true) || b.ext.equals("cbr", true)) "manga" else "books"
            items.put(JSONObject().put("kind", kind).put("id", b.id).put("title", b.title).put("series", b.folder).put("size", b.size))
        }
        val dir = OfflineMedia.dir(ctx)
        runCatching {
            Repo.phoneInventory(server, JSONObject().put("device", Repo.prefs.deviceId).put("name", Build.MODEL ?: "Phone")
                .put("free", dir.usableSpace).put("total", dir.totalSpace).put("items", items))
        }
        // manga relay: the server deletes its copy of each chapter that is complete on this phone
        var relayed = 0
        val relay = runCatching { Repo.mangaRelay(server)?.optJSONArray("series").objects() }.getOrNull().orEmpty()
        for (s in relay) {
            val title = s.optString("title")
            books.filter { it.folder.equals(title, true) }.forEach { b ->
                val f = OfflineBooks.file(ctx, server, b.id)
                if (f.exists() && f.length() > 0)
                    runCatching { Repo.mangaRelayDone(server, s.optString("mid"), b.id, f.length()) }
                        .onSuccess { r -> if (r?.optBoolean("ok") == true) relayed++ }
            }
        }
        if (relayed > 0) " $relayed relayed chapter(s) were removed from the server." else ""
    }

    // ------------------------------------------------------------- the "all anime / all manga" switches (2026-12-13)
    private fun prefs(ctx: Context) = ctx.getSharedPreferences("phonestorage", Context.MODE_PRIVATE)
    /** The server's switches, remembered here so the keep-on-phone pass knows to run (and to keep everything). */
    fun on(ctx: Context, server: String, kind: String) = prefs(ctx).getBoolean("${server}_$kind", false)
    fun anyOn(ctx: Context, server: String) = on(ctx, server, "anime") || on(ctx, server, "manga")
    private fun keep(ctx: Context, server: String, o: JSONObject?) {
        o ?: return
        prefs(ctx).edit().putBoolean("${server}_anime", o.optBoolean("anime")).putBoolean("${server}_manga", o.optBoolean("manga")).apply()
    }
    suspend fun refresh(ctx: Context, server: String) = runCatching { keep(ctx, server, Repo.phoneRelay(server)) }

    /** Episodes the server already let go of (relayed): the phone is now their only copy, so "Watched episodes leave the
     *  phone" never removes them. */
    fun markRelayed(ctx: Context, jfId: String) {
        val now = prefs(ctx).getStringSet("relayed", emptySet())!!.toMutableSet(); now += jfId
        prefs(ctx).edit().putStringSet("relayed", now).apply()
    }
    fun isRelayed(ctx: Context, jfId: String) = prefs(ctx).getStringSet("relayed", emptySet())!!.contains(jfId)
}

/**
 * The "use this phone as storage" switches - the same component in Manga › Settings (manga), the Anime page (anime) and
 * Server settings (both), so there is one setting, not three copies of it.
 */
@Composable
fun PhoneStorageSwitches(id: String, kinds: List<String>) {
    if (PhoneOnly.isPhone(id)) return   // "This phone" IS the storage
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var state by remember(id) { mutableStateOf<Map<String, Boolean>>(kinds.associateWith { PhoneStorage.on(ctx, id, it) }) }
    var msg by remember(id) { mutableStateOf<String?>(null) }
    LaunchedEffect(id) {
        PhoneStorage.refresh(ctx, id)
        state = kinds.associateWith { PhoneStorage.on(ctx, id, it) }
    }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        kinds.forEach { kind ->
            val what = if (kind == "anime") "anime" else "manga"
            SwitchRow("Use this phone as storage for all $what",
                if (kind == "anime") "The server keeps watching every anime and downloading new episodes; each one is copied to this phone, then the server deletes its own copy (only after checking the phone's copy is complete). Relayed episodes are never auto-removed from the phone."
                else "The server keeps following every manga and downloading new chapters; every chapter is copied to this phone, then the server deletes its own CBZ. It never downloads those chapters again.",
                state[kind] == true) { on ->
                state = state + (kind to on)
                scope.launch {
                    msg = runCatching {
                        Repo.phoneRelaySet(id, kind, on); PhoneStorage.refresh(ctx, id)
                        if (on) "On: copying your $what to this phone now - " + Away.topUp(ctx, id, force = true, wide = Away.keepOn(ctx))
                        else "Off: new $what stays on the server as usual (series switched one by one keep their own setting)."
                    }.getOrElse { state = state + (kind to !on); friendlyError(it) }
                }
            }
        }
        msg?.let { Lbl(it) }
    }
}
