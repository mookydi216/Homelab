package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * Long storage for books, films and series (owner request 2026-11-23, like manga's): a finished item can be hidden
 * from the lists ("send to long storage"), deleted, or always sent from now on. Hidden is not moved - only a file
 * on the SSD goes to the hard drive (the server does that). kind: "books" | "movies" | "tv".
 */
object LongStore {
    /** server id -> the server's /v1/longstore answer */
    val state = MutableStateFlow<Map<String, JSONObject>>(emptyMap())

    suspend fun refresh(id: String) {
        runCatching { Repo.longstore(id) }.getOrNull()?.let { state.value = state.value + (id to it) }
    }

    fun hidden(all: Map<String, JSONObject>, id: String, kind: String): Set<String> =
        all[id]?.optJSONObject("hidden")?.optJSONObject(kind)?.keys()?.asSequence()?.toSet() ?: emptySet()

    fun auto(all: Map<String, JSONObject>, id: String, kind: String) =
        all[id]?.optJSONObject("auto")?.optBoolean(kind) == true

    /** "Not now" answers, kept on this phone so the same item is not asked about again. */
    private fun sp() = Repo.app.getSharedPreferences("longstore", android.content.Context.MODE_PRIVATE)
    fun dismissed(id: String, kind: String, key: String) = sp().getBoolean("$id|$kind|$key", false)
    fun dismiss(id: String, kind: String, key: String) = sp().edit().putBoolean("$id|$kind|$key", true).apply()

    fun label(kind: String) = when (kind) { "books" -> "books"; "movies" -> "films"; else -> "series" }
}

/** The ids hidden in long storage for this kind (kept fresh; empty until the server answers). */
@Composable
fun rememberHidden(id: String, kind: String): Set<String> {
    val all by LongStore.state.collectAsState()
    LaunchedEffect(id) { LongStore.refresh(id) }
    return LongStore.hidden(all, id, kind)
}

/**
 * The "You finished …" row above a list. [finished] = (key, title) of finished items. With "always send" on, they
 * go to long storage by themselves; otherwise the first one not answered yet asks: long storage, delete, always, not now.
 */
@Composable
fun FinishedPrompt(id: String, kind: String, finished: List<Pair<String, String>>, onChanged: () -> Unit = {}) {
    val all by LongStore.state.collectAsState()
    val scope = rememberCoroutineScope()
    val hidden = LongStore.hidden(all, id, kind)
    val auto = LongStore.auto(all, id, kind)
    var msg by remember { mutableStateOf<String?>(null) }
    var confirmDelete by remember { mutableStateOf<Pair<String, String>?>(null) }
    var tick by remember { mutableStateOf(0) }
    val open = finished.filter { it.first !in hidden }
    LaunchedEffect(auto, open.map { it.first }) {
        if (!auto || open.isEmpty()) return@LaunchedEffect
        open.forEach { (k, t) -> runCatching { Repo.longstoreHide(id, kind, k, t, true) } }
        LongStore.refresh(id); onChanged()
    }
    val ask = if (auto) null else open.firstOrNull { !LongStore.dismissed(id, kind, it.first) }.also { tick }
    msg?.let { Lbl(it, color = ThemeState.palette.acc) }
    ask?.let { (key, title) ->
        Panel {
            PanelHead("You finished “${title.substringBefore(" -- ").take(60)}”", "Keep it in the list?", ThemeState.palette.acc, small = true)
            Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                HlButton("Long storage", small = true, fill = true) {
                    scope.launch {
                        msg = runCatching { Repo.longstoreHide(id, kind, key, title, true); "Sent to long storage - find it under Long storage" }
                            .getOrElse { friendlyError(it) }
                        LongStore.refresh(id); onChanged()
                    }
                }
                HlButton("Always send", small = true) {
                    scope.launch {
                        msg = runCatching {
                            Repo.longstoreAuto(id, kind, true); Repo.longstoreHide(id, kind, key, title, true)
                            "Finished ${LongStore.label(kind)} now go to long storage by themselves (turn off under Long storage)"
                        }.getOrElse { friendlyError(it) }
                        LongStore.refresh(id); onChanged()
                    }
                }
                HlButton("Delete", small = true, color = Bad) { confirmDelete = key to title }
                HlButton("Not now", small = true) { LongStore.dismiss(id, kind, key); tick++; msg = null }
            }
        }
    }
    confirmDelete?.let { (key, title) ->
        AlertDialog(onDismissRequest = { confirmDelete = null }, title = { Text("Delete “${title.substringBefore(" -- ").take(60)}”?") },
            text = { Text(if (kind == "books") "The book goes to the books folder's trash on the server (it can be put back from the PC)."
                          else "The files go to the library's trash folder on the server (they can be put back from the PC), and " +
                               (if (kind == "movies") "Radarr" else "Sonarr") + " stops downloading it again.") },
            confirmButton = {
                TextButton(onClick = {
                    confirmDelete = null
                    scope.launch {
                        msg = runCatching { Repo.longstoreDelete(id, kind, key)?.optString("note").orEmpty().let { n -> "Deleted" + if (n.isNotBlank()) " · $n" else "" } }
                            .getOrElse { friendlyError(it) }
                        LongStore.refresh(id); onChanged()
                    }
                }) { Text("Delete", color = Bad) }
            }, dismissButton = { TextButton(onClick = { confirmDelete = null }) { Text("Cancel") } })
    }
}

/** What is in long storage for this kind: bring back, delete, and the "always send" switch. */
@Composable
fun LongStoreDialog(id: String, kind: String, onClose: () -> Unit, onChanged: () -> Unit = {}) {
    val all by LongStore.state.collectAsState()
    val scope = rememberCoroutineScope()
    val shelf = all[id]?.optJSONObject("hidden")?.optJSONObject(kind) ?: JSONObject()
    val keys = shelf.keys().asSequence().toList().sortedByDescending { shelf.optJSONObject(it)?.optLong("at") ?: 0 }
    var msg by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id) { LongStore.refresh(id) }
    AlertDialog(onDismissRequest = onClose, title = { Text((if (kind == "books") "Long storage · " else "Watched · ") + LongStore.label(kind)) }, text = {
        Column(Modifier.heightIn(max = 520.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            SwitchRow(if (kind == "books") "Always send finished books" else "Hide ${LongStore.label(kind)} once watched",
                "Hidden as soon as you finish one", LongStore.auto(all, id, kind)) { on ->
                scope.launch { runCatching { Repo.longstoreAuto(id, kind, on) }; LongStore.refresh(id) }
            }
            Lbl("Hidden from the lists, still on the server. Nothing here is deleted unless you tap Delete.")
            msg?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.acc) }
            if (keys.isEmpty()) Hint(if (kind == "books") "Nothing in long storage yet." else "Nothing watched yet.")
            keys.forEach { k ->
                val e = shelf.optJSONObject(k) ?: JSONObject()
                Panel {
                    Text(e.optString("title").substringBefore(" -- ").ifBlank { k }, fontSize = 14.sp, maxLines = 2)
                    if (e.has("moved")) Lbl("moved from the SSD to the hard drive")
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        HlButton("Bring back", small = true) {
                            scope.launch {
                                msg = runCatching { Repo.longstoreHide(id, kind, k, e.optString("title"), false); "Back in the list" }.getOrElse { friendlyError(it) }
                                LongStore.refresh(id); onChanged()
                            }
                        }
                    }
                }
            }
        }
    }, confirmButton = { TextButton(onClick = onClose) { Text("Done") } })
}

/** Hold a film / series poster (2026-11-23): open, move to Watched, delete (to the library's trash). */
@Composable
fun MediaItemMenu(id: String, item: JSONObject, kind: String, onOpen: () -> Unit, onClose: () -> Unit, onChanged: () -> Unit,
                  extra: (@Composable (close: () -> Unit) -> Unit)? = null) {
    val scope = rememberCoroutineScope()
    var confirm by remember { mutableStateOf(false) }
    val name = item.optString("name").ifBlank { item.optString("title") }
    val key = item.optString("id")
    if (confirm) {
        AlertDialog(onDismissRequest = { confirm = false; onClose() }, title = { Text("Delete “${name.take(60)}”?") },
            text = { Text("The files go to the library's trash folder on the server (they can be put back from the PC), and " +
                (if (kind == "movies") "Radarr" else "Sonarr") + " stops downloading it again.") },
            confirmButton = {
                TextButton(onClick = {
                    confirm = false
                    scope.launch {
                        val note = runCatching { Repo.longstoreDelete(id, kind, key)?.optString("note").orEmpty() }.getOrElse { friendlyError(it) }
                        android.widget.Toast.makeText(Repo.app, "Deleted $name" + if (note.isNotBlank()) " · $note" else "", android.widget.Toast.LENGTH_LONG).show()
                        LongStore.refresh(id); onChanged(); onClose()
                    }
                }) { Text("Delete", color = Bad) }
            }, dismissButton = { TextButton(onClick = { confirm = false; onClose() }) { Text("Cancel") } })
        return
    }
    AlertDialog(onDismissRequest = onClose, title = { Text(name, maxLines = 2) }, text = {
        Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState())) {
            TextButton(onClick = { onClose(); onOpen() }) { Text("Open") }
            TextButton(onClick = {
                scope.launch {
                    runCatching { Repo.longstoreHide(id, kind, key, name, true) }
                    LongStore.refresh(id); onChanged(); onClose()
                }
            }) { IconText("✓ Move to Watched") }
            extra?.invoke(onClose)
            TextButton(onClick = { confirm = true }) { Text("Delete…", color = Bad) }
        }
    }, confirmButton = {}, dismissButton = { TextButton(onClick = onClose) { Text("Close") } })
}
