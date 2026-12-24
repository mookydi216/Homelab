package dev.homelab.phone

import android.content.Context
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import org.json.JSONObject

/*
 * Swipe a warning away (2.60, owner: "add a dismiss for the warnings by sliding my finger left or right over them").
 * The strip slides out, an Undo bar shows for 4 s, and the server is told (POST /v1/alerts/{id}/dismiss). An older
 * server answers 404: then the alert stays hidden on this phone only, until its id changes. Sign-in Allow/Deny strips
 * are never swipeable.
 */

object AlertHides {
    private const val PREFS = "alert-hides"
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    /** "serverId|alertId" hidden on this phone. */
    val hidden = MutableStateFlow<Set<String>>(emptySet())
    /** The last one swiped away, for the Undo bar: (server, alert id, text, when). */
    val undo = MutableStateFlow<Triple<String, Alert, Long>?>(null)
    private var loaded = false

    private fun prefs() = Repo.app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    private fun load() { if (!loaded) { loaded = true; hidden.value = prefs().getStringSet("h", emptySet())!!.toSet() } }
    private fun save() = prefs().edit().putStringSet("h", hidden.value).apply()

    fun visible(serverId: String, alerts: List<Alert>): List<Alert> {
        load()
        val h = hidden.value
        return alerts.filter { "$serverId|${it.id}" !in h }
    }

    fun dismiss(serverId: String, a: Alert) {
        load()
        hidden.value = hidden.value + "$serverId|${a.id}"
        save()
        undo.value = Triple(serverId, a, System.currentTimeMillis())
        scope.launch { runCatching { Repo.callAny(serverId, "POST", "/v1/alerts/${android.net.Uri.encode(a.id)}/dismiss", JSONObject()) } }
    }

    /** 2026-12-22 (QoL 7): hide them all at once; "n hidden · show" brings them back. */
    fun dismissAll(serverId: String, list: List<Alert>) {
        load()
        hidden.value = hidden.value + list.map { "$serverId|${it.id}" }
        save()
        undo.value = null
        scope.launch {
            list.forEach { a -> runCatching { Repo.callAny(serverId, "POST", "/v1/alerts/${android.net.Uri.encode(a.id)}/dismiss", JSONObject()) } }
            Repo.kick(serverId)
        }
    }

    fun undo() {
        val (sid, a, _) = undo.value ?: return
        undo.value = null
        hidden.value = hidden.value - "$sid|${a.id}"
        save()
        // the id is for a server that can restore one alert; today's shows all of them again
        scope.launch { runCatching { Repo.callAny(sid, "POST", "/v1/alerts/restore", JSONObject().put("id", a.id)) } }
    }

    /** "n hidden · show": bring every hidden alert of this server back. */
    fun restoreAll(serverId: String) {
        load()
        hidden.value = hidden.value.filterNot { it.startsWith("$serverId|") }.toSet()
        save()
        scope.launch { runCatching { Repo.callAny(serverId, "POST", "/v1/alerts/restore", JSONObject()) }; Repo.kick(serverId) }
    }

    /** Forget local hides for alerts the server no longer sends (so a new alert with an old id isn't hidden forever). */
    fun prune(serverId: String, current: List<Alert>) {
        load()
        val ids = current.map { "$serverId|${it.id}" }.toSet()
        val keep = hidden.value.filter { !it.startsWith("$serverId|") || it in ids }.toSet()
        if (keep != hidden.value) { hidden.value = keep; save() }
    }
}

/** An alert strip that slides out to either side; the server's own buttons (2.64: "Sort as movie", "Open"…) under it. */
@Composable
fun SwipeAlert(serverId: String, a: Alert, action: String? = null, nav: androidx.navigation.NavHostController? = null, onAction: () -> Unit = {}) {
    val current by rememberUpdatedState(a)   // the state keeps its first lambda, the alert in this row can change
    val state = rememberSwipeToDismissBoxState(confirmValueChange = { v ->
        if (v != SwipeToDismissBoxValue.Settled) { AlertHides.dismiss(serverId, current); true } else false
    })
    // The slid-out position is saved with the row: after Undo it would come back off screen.
    LaunchedEffect(Unit) { if (state.currentValue != SwipeToDismissBoxValue.Settled) state.snapTo(SwipeToDismissBoxValue.Settled) }
    val r = rememberRunner()
    val info = a.level == "info"
    SwipeToDismissBox(state, backgroundContent = {}) {
        AlertStrip(if (info) "◆ Info" else "⚠ Alert", a.text, if (info) ThemeState.palette.acc else ThemeState.palette.bad, content = {
            if (a.actions.isNotEmpty()) androidx.compose.foundation.layout.Row(
                Modifier.padding(top = 6.dp).sideScroll(),
                horizontalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(6.dp)) {
                a.actions.forEachIndexed { i, act ->
                    HlButton(act.optString("label", "OK"), small = true, fill = i == 0, enabled = !r.busy) {
                        val path = act.optString("path")
                        if (act.optString("method").equals("GET", true) && path.startsWith("/v1/briefing") && nav != null)
                            nav.navigate("briefing/" + android.net.Uri.encode(serverId))
                        else r.run {
                            Repo.alertAction(serverId, act.optString("method", "POST"), path, act.optJSONObject("body"))
                            AlertHides.dismiss(serverId, a)   // done: hide it now, don't wait for the next refresh (2.71)
                            Repo.kick(serverId)
                        }
                    }
                }
            }
            r.error?.let { Text(it, color = ThemeState.palette.bad, fontSize = 12.sp) }
        }, action = action, onAction = onAction)
    }
}

/** "2 hidden · show" under a server's alerts, when the server (or this phone) hides some. */
@Composable
fun HiddenAlertsLink(serverId: String, serverCount: Int) {
    val hidden by AlertHides.hidden.collectAsState()
    val n = maxOf(serverCount, hidden.count { it.startsWith("$serverId|") })
    if (n <= 0) return
    Text("$n hidden warning" + (if (n == 1) "" else "s") + " · show", fontSize = 11.5.sp, color = ThemeState.palette.mute,
        modifier = Modifier.clickable { AlertHides.restoreAll(serverId) }.padding(vertical = 4.dp, horizontal = 2.dp))
}

/** The Undo bar after a swipe, shown for 4 seconds above the bottom bar. */
@Composable
fun AlertUndoBar() {
    val u by AlertHides.undo.collectAsState()
    val (_, a, t) = u ?: return
    LaunchedEffect(t) { delay(4_000); if (AlertHides.undo.value?.third == t) AlertHides.undo.value = null }
    val p = ThemeState.palette
    Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 6.dp).clip(panelShape()).background(p.surf2)   // solid: floats over the page
        .border(1.dp, p.line, panelShape()).padding(horizontal = 12.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Text("Warning hidden: ${a.text}", fontSize = 12.5.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
        Text(caps("Undo"), color = p.acc, fontSize = 13.sp, modifier = Modifier.clickable { AlertHides.undo() }.padding(start = 12.dp, top = 2.dp, bottom = 2.dp))
    }
}
