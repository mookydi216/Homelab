package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import org.json.JSONObject

/** How new camera photos are filed on the PC (the server's `LAYOUTS`; the phone applies it in [photoRemotePath]). */
internal val LAYOUT_CHOICES = listOf(
    Triple("device", "By phone", "Phone/<phone>/<its folders>"),
    Triple("device-year", "By phone, year", "Phone/<phone>/2026/"),
    Triple("device-year-month", "By phone, year, month", "Phone/<phone>/2026/03/"),
)

/** "Where are this account's files?" - choose the PC drive and folder for an account's cloud and auto-synced photos (manager phones only). */
@Composable
fun StorageDialog(id: String, account: String, onDismiss: () -> Unit, onDone: (String) -> Unit) {
    val r = rememberRunner()
    var view by remember { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableStateOf(0) }
    var browsing by remember { mutableStateOf(false) }
    var volumes by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var here by remember { mutableStateOf<JSONObject?>(null) }          // the folder being browsed (null = the list of drives)
    var newFolder by remember { mutableStateOf("") }
    var picked by remember { mutableStateOf<String?>(null) }            // a folder chosen with "Use this folder"
    var check by remember { mutableStateOf<JSONObject?>(null) }
    var existing by remember { mutableStateOf("keep") }
    var layout by remember { mutableStateOf("device") }
    var job by remember { mutableStateOf<JSONObject?>(null) }
    var jobId by remember { mutableStateOf<String?>(null) }
    var note by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(id, account, tick) {
        r.run {
            val v = Repo.syncDest(id, account)
            view = v
            v?.optString("layout")?.takeIf { it.isNotBlank() }?.let { layout = it }
        }
    }
    LaunchedEffect(jobId) {                                              // follow a running move
        val j = jobId ?: return@LaunchedEffect
        while (true) {
            val s = runCatching { Repo.syncDestJob(id, j) }.getOrNull() ?: break
            job = s
            if (s.optString("state") != "running") break
            delay(1000)
        }
        tick++
    }

    fun browse(path: String?) = r.run {
        if (path == null) { volumes = Repo.storageVolumes(id)?.optJSONArray("volumes").objects(); here = null }
        else here = Repo.storageBrowse(id, path)
        picked = null; check = null
    }

    val cur = view
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Where ${account}'s files are kept") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                r.error?.let { ErrorFix(it, 13.sp) }
                note?.let { Text(it, color = Good, fontSize = 13.sp) }
                val j = job
                if (j != null && j.optString("state") == "running") {
                    GroupLbl("Moving files…")
                    val total = j.optInt("files").coerceAtLeast(1)
                    HlProgress(j.optInt("done").toFloat() / total)
                    Lbl("${j.optInt("done")} of ${j.optInt("files")} files · ${j.optString("current").takeLast(40)}", mono = true)
                    HlButton("Stop moving") { r.run { Repo.syncDestCancel(id, jobId ?: return@run) } }
                } else if (!browsing) {
                    if (j != null) Lbl(when (j.optString("state")) {
                        "done" -> "Moved ${j.optJSONObject("result")?.optInt("moved") ?: 0} files."
                        "cancelled" -> "Stopped. The files already moved are in the new folder; the rest are still in the old one."
                        else -> "The move failed: ${j.optString("error")}"
                    }, if (j.optString("state") == "done") Good else Bad)
                    if (cur != null) {
                        GroupLbl("Now")
                        Text(cur.optString("path"), fontSize = 13.sp)
                        Lbl((if (cur.optBoolean("custom")) "A folder you chose" else "The default folder on the PC") +
                            " · ${size(cur.optLong("bytes"))} in ${cur.optInt("files")} files")
                        Lbl("${size(cur.optLong("free"))} free of ${size(cur.optLong("total"))} on that drive")
                        GroupLbl("New photos are filed as")
                        ChipRow {
                            LAYOUT_CHOICES.forEach { (k, label, _) -> HlChip(label, layout == k) { layout = k } }
                        }
                        Lbl(LAYOUT_CHOICES.firstOrNull { it.first == layout }?.third ?: "", mono = true)
                        Lbl("Only affects photos synced from now on; photos already on the PC stay where they are.")
                        HlButton("Choose another drive or folder…", Modifier.fillMaxWidth()) { browsing = true; browse(null) }
                        if (cur.optBoolean("custom")) HlButton("Back to the default folder", Modifier.fillMaxWidth()) {
                            r.run {
                                val d = Repo.syncDestReset(id, account, existing)
                                d?.optString("job")?.takeIf { it.isNotBlank() }?.let { jobId = it }
                                if (d?.has("left_behind") == true) note = "Files in the old folder stay there."
                                tick++
                            }
                        }
                    }
                } else {
                    // ---- browse the PC's drives and folders
                    val h = here
                    if (h == null) {
                        GroupLbl("Drives")
                        volumes.forEach { v ->
                            ListRow(v.optString("label").ifBlank { v.optString("id") },
                                "${size(v.optLong("free"))} free of ${size(v.optLong("total"))} · ${v.optString("kind")}",
                                onClick = { browse(v.optString("id")) })
                        }
                    } else {
                        GroupLbl("Folder")
                        Text(h.optString("path"), fontSize = 13.sp)
                        Lbl("${size(h.optLong("free"))} free on this drive")
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            HlButton("Up", small = true) { val p = h.optString("parent"); if (p.isBlank()) browse(null) else browse(p) }
                            HlButton("Drives", small = true) { browse(null) }
                        }
                        h.optJSONArray("dirs").strings().forEach { d ->
                            ListRow(d, onClick = { browse(h.optString("path").trimEnd('\\', '/') + (if (h.optString("path").contains('\\')) "\\" else "/") + d) })
                        }
                        if (h.optBoolean("truncated")) Lbl("Only the first folders are shown.")
                        OutlinedTextField(newFolder, { newFolder = it.take(60) }, label = { Text("New folder here") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                        HlButton("Create folder", enabled = newFolder.isNotBlank()) {
                            r.run { val p = Repo.storageMkdir(id, h.optString("path"), newFolder.trim())?.optString("path"); newFolder = ""; if (p != null) browse(p) }
                        }
                        HlButton("Use this folder", Modifier.fillMaxWidth(), fill = true) {
                            r.run { picked = h.optString("path"); check = Repo.syncDestCheck(id, account, h.optString("path"), existing) }
                        }
                    }
                    val c = check
                    if (c != null) {
                        GroupLbl("Check")
                        c.optJSONArray("errors").strings().forEach { IconText("✗ $it", color = Bad, fontSize = 13.sp) }
                        c.optJSONArray("warnings").strings().forEach { Lbl("! $it") }
                        if (c.optBoolean("ok")) {
                            IconText("✓ ${c.optString("path")}", color = Good, fontSize = 13.sp)
                            Lbl("${size(c.optLong("free"))} free · writable" + if (c.optBoolean("creatable")) " · will be created" else "")
                            GroupLbl("The files already there")
                            ChipRow {
                                HlChip("Keep where they are", existing == "keep") { existing = "keep"; r.run { check = Repo.syncDestCheck(id, account, picked ?: return@run, "keep") } }
                                HlChip("Move them here", existing == "move") { existing = "move"; r.run { check = Repo.syncDestCheck(id, account, picked ?: return@run, "move") } }
                            }
                            Lbl(if (existing == "keep") "Old files stay in the old folder (they are not shown in the app). Photos still on the phone will upload again here."
                                else "Everything moves to the new folder with a progress bar. Keep the phone's sync paused until it finishes.")
                        }
                    }
                }
            }
        },
        confirmButton = {
            val c = check
            if (browsing && c != null && c.optBoolean("ok")) TextButton(enabled = !r.busy, onClick = {
                r.run {
                    val d = Repo.syncDestApply(id, account, picked, layout, existing)
                    d?.optString("job")?.takeIf { it.isNotBlank() }?.let { jobId = it; job = null }
                    note = if (d?.has("job") == true) null else "Saved." + if (d?.has("left_behind") == true) " Existing files stay in the old folder." else ""
                    browsing = false; check = null; tick++
                }
            }) { Text("Apply") }
            else if (!browsing) TextButton(enabled = !r.busy && cur != null && layout != cur.optString("layout"), onClick = {
                r.run { Repo.syncDestApply(id, account, null, layout, "keep"); note = "Saved."; tick++ }
            }) { Text("Save layout") }
        },
        dismissButton = { TextButton(onClick = { if (browsing) { browsing = false; check = null } else onDismiss() }) { Text(if (browsing) "Back" else "Close") } },
    )
}
