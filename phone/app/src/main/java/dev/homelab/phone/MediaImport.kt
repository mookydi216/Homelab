@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import org.json.JSONArray
import org.json.JSONObject

private val P get() = ThemeState.palette

private fun jsonObjects(a: JSONArray?): List<JSONObject> {
    val out = mutableListOf<JSONObject>()
    if (a != null) for (i in 0 until a.length()) a.optJSONObject(i)?.let { out += it }
    return out
}

private fun importJobText(j: JSONObject?): Pair<String, List<JSONObject>> {
    if (j == null) return "Waiting for the computer…" to emptyList()
    val total = j.optInt("total", 0)
    val processed = j.optInt("done", j.optInt("done_count", j.optInt("processed", j.optInt("index", 0))))
    val ok = j.optInt("succeeded", j.optInt("imported", 0))
    val failed = j.optInt("failed", 0)
    val error = j.optString("error").orEmpty()
    val running = j.optBoolean("running") || j.optInt("running") == 1
    val base = if (!running) {
        "Finished · $ok added · $failed failed"
    } else if (total > 0) {
        "$processed of $total · $ok added · $failed failed"
    } else {
        "Working on your list · $ok added · $failed failed"
    }
    return (if (error.isNotBlank()) "$base · $error" else base) to
        jsonObjects(j.optJSONArray("results") ?: j.optJSONArray("items"))
}

/**
 * Phone 3.26: paste a plain name list, add one short instruction, and let the server's AI sort it,
 * search for the right titles and set up/downloads everything. The model never sees a token, path,
 * shell command or raw URL; it only picks server-held item refs. Downloads run as a server job, so
 * leaving this screen does not stop the work.
 */
@Composable
fun MediaImportScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var list by rememberSaveable { mutableStateOf("") }
    var prompt by rememberSaveable { mutableStateOf("") }
    var engine by rememberSaveable { mutableStateOf("auto") }
    var plan by keptState<JSONObject?>("MediaImport.MediaImportScreen.plan:$id", null)
    var status by remember { mutableStateOf<String?>(null) }
    var results by remember { mutableStateOf<List<JSONObject>>(emptyList()) }

    fun start() {
        if (list.isBlank()) {
            status = "Paste at least one title first."
            return
        }
        r.run {
            status = "Asking the AI to sort your list…"
            plan = null
            results = emptyList()
            val planned = Repo.mediaImportPlan(id, list.trim(), prompt.trim(), engine)
            if (planned == null) {
                status = "The computer did not return an import plan. Please try again."
                return@run
            }
            plan = planned
            val items = jsonObjects(planned.optJSONArray("items"))
            status = "Sorted ${items.size} item(s). Starting the downloads and setup…"
            val planId = planned.optString("plan_id").ifBlank { planned.optString("planId") }
            if (planId.isBlank()) {
                status = "The plan has no id. Please try again."
                return@run
            }
            val job = Repo.mediaImportRun(id, planId)?.optString("job").orEmpty()
            if (job.isBlank()) {
                status = "The computer did not start an import job. Please try again."
                return@run
            }
            var view: JSONObject? = Repo.mediaImportStatus(id, job)
            // Terminal condition is `running == false`; stop the poll instead of burning ~8 min of polls.
            while (view != null) {
                val text = importJobText(view)
                status = text.first
                results = text.second
                val running = view.optBoolean("running") || view.optInt("running") == 1
                if (!running) break
                delay(2_000)
                view = Repo.mediaImportStatus(id, job)
            }
            if (view == null) {
                status = "The import is still running on the computer. Check Downloads for progress."
            }
        }
    }

    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Import list", { nav.popBackStack() }, kicker = "Manga · Anime · Films · Books") {
            HlButton("Clear", small = true) {
                if (!r.busy) {
                    list = ""
                    prompt = ""
                    plan = null
                    results = emptyList()
                    status = null
                }
            }
        }
        Column(
            Modifier.weight(1f).verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp).padding(bottom = 20.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Panel {
                PanelHead("Your list", "one title per line", P.acc)
                OutlinedTextField(
                    value = list,
                    onValueChange = { list = it },
                    label = { Text("Paste your list") },
                    placeholder = { Text("Dune\nThe Hobbit\nOne Piece\nInterstellar") },
                    minLines = 6,
                    maxLines = 12,
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(6.dp))
                Text(
                    "Normal names are enough. Books, manga, series, anime, films and music are fine — the AI works out what each one is, then the computer searches, downloads and sets them up.",
                    fontSize = 12.sp,
                    color = P.mute,
                )
            }

            Panel {
                PanelHead("Instruction", "optional", P.mute)
                OutlinedTextField(
                    value = prompt,
                    onValueChange = { prompt = it },
                    label = { Text("Anything the AI should know") },
                    placeholder = { Text("Portuguese subtitles, 1080p, only what I don't own yet") },
                    minLines = 2,
                    maxLines = 5,
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(8.dp))
                Lbl("AI engine")
                ChipRow {
                    listOf("auto" to "Auto", "local" to "Local", "cloud" to "Cloud").forEach { (value, label) ->
                        HlChip(label, engine == value) { engine = value }
                    }
                }
                Text(
                    "Auto uses your own model first and only asks the cloud agent if it is unavailable. Nothing sensitive is sent to either.",
                    fontSize = 12.sp,
                    color = P.mute,
                )
            }

            HlButton(
                text = if (r.busy) "Importing…" else "Import everything",
                modifier = Modifier.fillMaxWidth(),
                fill = true,
                enabled = !r.busy && list.isNotBlank(),
            ) { start() }

            status?.let {
                Panel {
                    PanelHead("Progress", if (r.busy) "running" else "ready", if (r.busy) P.acc else P.good)
                    Text(it, fontSize = 12.sp, color = P.text)
                    r.error?.let { e -> Text(e, fontSize = 12.sp, color = P.bad) }
                }
            }
            if (status == null) r.error?.let { e -> Text(e, fontSize = 12.sp, color = P.bad) }

            plan?.let { p ->
                val items = jsonObjects(p.optJSONArray("items"))
                if (items.isNotEmpty()) {
                    Panel {
                        PanelHead("AI plan", "${p.optString("engine", engine)} · ${items.size} item(s)", P.acc)
                        items.take(100).forEach { item ->
                            val kind = item.optString("kind").ifBlank { "item" }
                            val title = item.optString("title").ifBlank { item.optString("name") }
                            Text("$kind · $title", fontSize = 12.sp, color = P.text)
                            val why = item.optString("why").ifBlank { item.optString("reason") }
                            if (why.isNotBlank()) Text(why, fontSize = 11.sp, color = P.mute)
                        }
                    }
                }
            }

            if (results.isNotEmpty()) {
                Panel {
                    PanelHead("Items", "${results.size} shown", P.mute)
                    results.take(100).forEach { item ->
                        val title = item.optString("title").ifBlank { item.optString("input").ifBlank { item.optString("name") } }
                        val state = item.optString("status").ifBlank { item.optString("result") }
                        val ok = item.optBoolean("ok") || item.optBoolean("success") || state.equals("ok", true) || state.equals("added", true)
                        Text(
                            "${if (ok) "✓" else "•"} $title${if (state.isNotBlank()) " · $state" else ""}",
                            fontSize = 12.sp,
                            color = if (ok) P.good else P.mute,
                        )
                    }
                }
            }
        }
    }
}
