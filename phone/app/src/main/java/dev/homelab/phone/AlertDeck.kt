package dev.homelab.phone

import android.content.Context
import androidx.compose.animation.core.Animatable
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.OutlinedButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

/** 2026-12-02 (J3, owner pick): "Needs you" as a stack of cards. Swipe right = fix it, swipe left = later (hidden 4 hours). */
object AlertSnooze {
    val tick = MutableStateFlow(0)
    const val HOURS = 4
    private fun prefs() = Repo.app.getSharedPreferences("alert-snooze", Context.MODE_PRIVATE)

    fun snooze(serverId: String, a: Alert, now: Long = System.currentTimeMillis()) {
        val p = prefs()
        val e = p.edit().putLong("$serverId|${a.id}", now + HOURS * 3_600_000L)
        p.all.forEach { (k, until) -> if (until is Long && until <= now && k != "$serverId|${a.id}") e.remove(k) }   // over: forget it
        e.apply()
        tick.value = tick.value + 1
    }

    fun visible(serverId: String, alerts: List<Alert>, now: Long = System.currentTimeMillis()): List<Alert> {
        val p = prefs()
        // 2026-12-18 (Q3): "done:" = a long job finished - a notification, not a warning on Home
        return alerts.filter { !it.id.startsWith("done:") && p.getLong("$serverId|${it.id}", 0L) <= now }
    }
}

/** Real problems first (red), information last; otherwise the server's own order. Pure, tested in AlertDeckTest. */
internal fun deckOrder(alerts: List<Alert>): List<Alert> = alerts.sortedBy { if (it.level == "info") 1 else 0 }

@Composable
fun AlertDeck(serverId: String, alerts: List<Alert>, nav: NavHostController, open: (Alert) -> Unit) {
    val snoozeTick by AlertSnooze.tick.collectAsState()
    val list = remember(alerts, snoozeTick) { deckOrder(AlertSnooze.visible(serverId, alerts)) }
    if (list.isEmpty()) return
    val top = list.first()
    val r = rememberRunner()
    val scope = rememberCoroutineScope()
    val density = LocalDensity.current.density
    val threshold = 110f * density
    val dx = remember(top.id) { Animatable(0f) }
    LaunchedEffect(list.size) { Haptics.cue(Haptics.Cue.NEEDS_YOU) }

    fun fix(a: Alert) {
        val first = a.actions.firstOrNull()
        if (first == null) { open(a); return }
        r.run {
            Repo.alertAction(serverId, first.optString("method", "POST"), first.optString("path"), first.optJSONObject("body"))
            AlertHides.dismiss(serverId, a)
            Repo.kick(serverId)
        }
    }

    @Composable
    fun Body(a: Alert, interactive: Boolean) {
        val info = a.level == "info"
        AlertStrip(if (info) "◆ Info" else "⚠ Alert", a.text, if (info) ThemeState.palette.acc else ThemeState.palette.bad, content = {
            if (interactive && a.actions.size > 1) Row(Modifier.padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                a.actions.drop(1).take(2).forEach { act -> HlButton(act.optString("label", "OK"), small = true, enabled = !r.busy) {
                    r.run { Repo.alertAction(serverId, act.optString("method", "POST"), act.optString("path"), act.optJSONObject("body")); AlertHides.dismiss(serverId, a); Repo.kick(serverId) }
                } }
            }
            r.error?.let { Text(it, color = ThemeState.palette.bad, fontSize = 12.sp) }
        })
    }

    // 2026-12-03 (owner screenshot): the cards behind the top one used to be drawn with their full text and a see-through background, so
    // their words showed THROUGH the top card; the buttons also squeezed "View" into a sliver. Now: the top card sits on an opaque base,
    // the cards behind are plain stripes under it (no text), and the buttons are a full-width first action plus an equal Later / View row.
    val shape = androidx.compose.foundation.shape.RoundedCornerShape(16.dp)
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        androidx.compose.foundation.layout.Row(Modifier.fillMaxWidth(), verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            Text("${list.size} waiting for you · swipe right to fix, left for later", fontSize = 12.sp, color = ThemeState.palette.mute, modifier = Modifier.weight(1f))
            ClearAllAlerts(serverId, list)
        }
        Column(Modifier.fillMaxWidth()) {
            Box(Modifier.fillMaxWidth()
                .offset { IntOffset(dx.value.roundToInt(), 0) }
                .graphicsLayer { rotationZ = dx.value / (40f * density) }
                .draggable(rememberDraggableState { d -> scope.launch { dx.snapTo(dx.value + d) } }, Orientation.Horizontal,
                    onDragStopped = {
                        scope.launch {
                            when {
                                dx.value > threshold -> { dx.animateTo(1400f); fix(top); dx.snapTo(0f) }
                                dx.value < -threshold -> { dx.animateTo(-1400f); AlertSnooze.snooze(serverId, top); Haptics.tap(); dx.snapTo(0f) }
                                else -> dx.animateTo(0f)
                            }
                        }
                    })
                .clip(shape).background(ThemeState.palette.bg)) { Body(top, true) }
            // the rest of the deck: up to two thin stripes peeking out under the top card (no text, nothing shows through)
            list.drop(1).take(2).forEachIndexed { k, _ ->
                Box(Modifier.fillMaxWidth().padding(horizontal = (10 + 10 * k).dp).height(7.dp)
                    .clip(androidx.compose.foundation.shape.RoundedCornerShape(bottomStart = 10.dp, bottomEnd = 10.dp))
                    .background(ThemeState.palette.surf2))   // solid: covers the cards under it
            }
        }
        val first = top.actions.firstOrNull()
        if (first != null) {
            androidx.compose.material3.Button(onClick = { fix(top) }, enabled = !r.busy, modifier = Modifier.fillMaxWidth()) {
                Text(first.optString("label", "Fix"), textAlign = androidx.compose.ui.text.style.TextAlign.Center)
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = { AlertSnooze.snooze(serverId, top) }, modifier = Modifier.weight(1f)) { Text("Later") }
            if (first == null) androidx.compose.material3.Button(onClick = { open(top) }, modifier = Modifier.weight(1f)) { Text("View") }
            else OutlinedButton(onClick = { open(top) }, modifier = Modifier.weight(1f)) { Text("View") }
        }
        // 2026-12-08 (improvement 5 "only problems on Home, each with its fix"): an alert with no ready fix goes to Claude Code
        if (first == null) {
            val ctxF = androidx.compose.ui.platform.LocalContext.current
            HlButton("✨ Fix with Claude Code", small = true, modifier = Modifier.fillMaxWidth()) { startClaudeFix(ctxF, null, serverId, "Server alert: " + top.text) }
        }
    }
}
