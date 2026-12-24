package dev.homelab

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.sp
import androidx.wear.compose.material.Chip
import androidx.wear.compose.material.ChipDefaults
import androidx.wear.compose.material.ListHeader
import androidx.wear.compose.material.Switch
import androidx.wear.compose.material.Text
import androidx.wear.compose.material.ToggleChip
import androidx.wear.compose.material.ToggleChipDefaults
import kotlinx.coroutines.launch
import org.json.JSONObject

/** Find-my-watch controls: share on/off, send now, silence, timing. */
@Composable
fun LocatorScreen(id: String, nav: androidx.navigation.NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val sharing by Loc.sharing.collectAsState()
    val silenced by Loc.silenced.collectAsState()
    val status by Loc.status.collectAsState()
    val watchedAt by Loc.watched.collectAsState()
    val prefs = Repo.prefs

    var interval by remember { mutableStateOf(300) }
    var minMove by remember { mutableStateOf(20) }
    var sentMsg by remember { mutableStateOf<String?>(null) }

    // Ask Android to stop dozing this app so the share loop keeps running with the screen off.
    fun askBatteryExemption() {
        runCatching {
            val pm = ctx.getSystemService(PowerManager::class.java)
            if (Build.VERSION.SDK_INT >= 23 && pm != null && !pm.isIgnoringBatteryOptimizations(ctx.packageName)) {
                ctx.startActivity(
                    Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:" + ctx.packageName))
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                )
            }
        }
    }

    // "Allow all the time" (background location) MUST be requested on its own, after foreground is granted.
    val bgLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { askBatteryExemption() }

    val permLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { grants ->
        if (grants.values.any { it }) {
            Loc.setSharing(ctx, true)
            if (Build.VERSION.SDK_INT >= 29 &&
                ctx.checkSelfPermission(Manifest.permission.ACCESS_BACKGROUND_LOCATION) != PackageManager.PERMISSION_GRANTED
            ) {
                bgLauncher.launch(Manifest.permission.ACCESS_BACKGROUND_LOCATION)  // its callback asks battery next
            } else {
                askBatteryExemption()
            }
        }
    }

    // Pull the current shared settings (interval / distance / silence) so the watch agrees with the phone.
    LaunchedEffect(id) {
        prefs.locatorServerId = id
        runCatching { Repo.locatorView(id) }.getOrNull()?.optJSONObject("settings")?.let { s ->
            interval = s.optInt("interval_s", 300)
            minMove = s.optInt("min_move_m", 20)
            Loc.silenced.value = s.optBoolean("silenced", false)
        }
    }

    // A finder looked within the last ~10 s → show the warning banner.
    val beingWatched = System.currentTimeMillis() - watchedAt < 10_000

    fun pushSettings() = scope.launch {
        runCatching { Repo.locatorSettings(id, JSONObject().put("interval_s", interval).put("min_move_m", minMove)) }
    }

    Screen {
        item { ListHeader { Text("Find my watch") } }
        item {
            Chip(
                onClick = { nav.navigate("findphone/$id") },
                label = { Text("📱 Find my phone") },
                secondaryLabel = { Text("Ring, flash, last-known place") },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        if (beingWatched) {
            item { Notice("⚠ Someone is viewing your location right now", BadTint) }
        }
        item {
            Text(
                if (sharing) status else "Sharing is off — the phone can't see this watch",
                fontSize = 12.sp, color = Dim, textAlign = TextAlign.Center,
            )
        }
        item {
            ToggleChip(
                checked = sharing,
                onCheckedChange = { on ->
                    if (on) permLauncher.launch(arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION))
                    else Loc.setSharing(ctx, false)
                },
                label = { Text("Share location") },
                secondaryLabel = { Text(if (sharing) "On · low power" else "Off") },
                toggleControl = { Switch(checked = sharing) },
                colors = ToggleChipDefaults.toggleChipColors(checkedStartBackgroundColor = Teal, checkedEndBackgroundColor = Teal),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        if (sharing) {
            item {
                ToggleChip(
                    checked = !silenced,
                    onCheckedChange = { on -> Loc.setSilenced(!on) },
                    label = { Text(if (silenced) "Sharing paused" else "Sending position") },
                    secondaryLabel = { Text(if (silenced) "Tap to resume (battery still shown)" else "Tap to silence") },
                    toggleControl = { Switch(checked = !silenced) },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            item {
                Chip(
                    onClick = { Loc.sendNow(); sentMsg = "Sending a fresh fix…" },
                    label = { Text("📍 Send location now") },
                    secondaryLabel = sentMsg?.let { m -> { Text(m) } },
                    colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            item {
                Chip(
                    onClick = { scope.launch { runCatching { Repo.locatorBoost(id, 300) }; sentMsg = "Faster updates for 5 min" } },
                    label = { Text("⚡ Update faster (5 min)") },
                    colors = ChipDefaults.secondaryChipColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
            }

            item {
                val n by Loc.checkCount.collectAsState()
                Chip(
                    onClick = { nav.navigate("looked/$id") },
                    label = { Text("👁 Who looked") },
                    secondaryLabel = { Text(if (n > 0) "$n times · tap to see" else "tap to see the history") },
                    colors = ChipDefaults.secondaryChipColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
            }

            // ---- timing ----
            item { ListHeader { Text("Update rate", fontSize = 13.sp) } }
            item { RateChip("Battery saver", 600, interval) { interval = it; pushSettings() } }
            item { RateChip("Normal", 300, interval) { interval = it; pushSettings() } }
            item { RateChip("Active", 60, interval) { interval = it; pushSettings() } }
            item { ListHeader { Text("Move before a new fix", fontSize = 13.sp) } }
            item { MoveChip(10, minMove) { minMove = it; pushSettings() } }
            item { MoveChip(20, minMove) { minMove = it; pushSettings() } }
            item { MoveChip(50, minMove) { minMove = it; pushSettings() } }

        }
    }
    DisposableEffect(id) { onDispose { } }
}

@Composable
private fun RateChip(label: String, seconds: Int, current: Int, onPick: (Int) -> Unit) {
    val on = current == seconds
    Chip(
        onClick = { onPick(seconds) },
        label = { Text(label) },
        secondaryLabel = { Text(if (seconds >= 60) "every ${seconds / 60} min" else "every ${seconds}s") },
        colors = if (on) ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal) else ChipDefaults.secondaryChipColors(),
        modifier = Modifier.fillMaxWidth(),
    )
}

@Composable
private fun MoveChip(m: Int, current: Int, onPick: (Int) -> Unit) {
    val on = current == m
    Chip(
        onClick = { onPick(m) },
        label = { Text("$m metres") },
        colors = if (on) ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal) else ChipDefaults.secondaryChipColors(),
        modifier = Modifier.fillMaxWidth(),
    )
}


/** "Who looked": every time somebody opened the finder map for this watch, newest first, with the name a manager gave that phone. */
@Composable
fun LookedScreen(id: String) {
    val scope = rememberCoroutineScope()
    var rows by remember { mutableStateOf(Repo.prefs.checkHistory) }
    var msg by remember { mutableStateOf<String?>(null) }
    androidx.compose.runtime.LaunchedEffect(id) {
        runCatching { Repo.locatorChecks(id, 0) }.getOrNull()?.let { r ->
            r.optJSONArray("checks")?.let { a -> Repo.prefs.checkHistory = a; Repo.prefs.lastCheckSeq = maxOf(Repo.prefs.lastCheckSeq, r.optInt("seq")); rows = a; Loc.checkCount.value = a.length() }
        } ?: run { msg = "Can't reach the server - showing what was saved" }
    }
    val fmt = remember { java.text.SimpleDateFormat("EEE d MMM HH:mm", java.util.Locale.getDefault()) }
    Screen {
        item { ListHeader { Text("Who looked") } }
        msg?.let { m -> item { Text(m, fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center) } }
        if (rows.length() == 0) item { Text("Nobody has looked yet", fontSize = 12.sp, color = Dim, textAlign = TextAlign.Center) }
        for (i in 0 until rows.length()) {
            val c = rows.getJSONObject(i)
            item {
                Chip(
                    onClick = { },
                    label = { Text(c.optString("name").ifBlank { "Someone" }) },
                    secondaryLabel = { Text(fmt.format(java.util.Date(c.optLong("ts") * 1000))) },
                    colors = ChipDefaults.secondaryChipColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
        if (rows.length() > 0) item {
            Chip(
                onClick = { scope.launch { runCatching { Repo.locatorChecksClear(id) }; Repo.prefs.checkHistory = org.json.JSONArray(); rows = org.json.JSONArray(); Loc.checkCount.value = 0 } },
                label = { Text("Clear history") },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}

private fun ago(tsSec: Long): String {
    if (tsSec <= 0) return "no fix yet"
    val s = (System.currentTimeMillis() / 1000 - tsSec).coerceAtLeast(0)
    return when {
        s < 60 -> "${s}s ago"
        s < 3600 -> "${s / 60} min ago"
        s < 86400 -> "${s / 3600} h ago"
        else -> "${s / 86400} d ago"
    }
}

/**
 * Find my phone (F60): pick a paired phone, start an escalating ring (optionally with its flash),
 * and see its last-known position. No flashlight on the watch - the flash runs on the phone.
 */
@Composable
fun FindPhoneScreen(id: String, nav: androidx.navigation.NavHostController) {
    val scope = rememberCoroutineScope()
    var phones by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var msg by remember { mutableStateOf<String?>(null) }
    var picked by remember { mutableStateOf<Pair<String, String>?>(null) } // device id to name

    suspend fun refresh() {
        runCatching { Repo.phonePlaces(id) }
            .onSuccess {
                phones = it
                msg = if (it.isEmpty()) "No phones paired with this server" else null
            }
            .onFailure { e -> msg = "Can't reach the server (${e.message ?: "error"})" }
    }
    LaunchedEffect(id) { refresh() }

    fun ring(flash: Boolean) {
        val target = picked
        if (target == null) { msg = "Pick a phone above first"; return }
        scope.launch {
            val body = JSONObject().put("mode", "escalate").put("flash", flash).put("duration", 60)
            val res = runCatching { Repo.ringWith(id, target.first, body) }
            val response = res.getOrNull()
            msg = when {
                response == null -> "Couldn't ring ${target.second}: ${res.exceptionOrNull()?.message ?: "error"}"
                response.optBoolean("pushed") -> "Ringing ${target.second} — louder and faster…"
                else -> "Queued — it rings when the phone next checks in"
            }
        }
    }

    Screen {
        item { ListHeader { Text("Find my phone") } }
        item {
            Text(
                "Location is last known and may be stale. Ringing needs the phone to check in; a push wakes it at once.",
                fontSize = 11.sp, color = Dim, textAlign = TextAlign.Center,
            )
        }
        msg?.let { m -> item { Notice(m, InfoTint) } }
        for (p in phones) {
            val name = p.optString("name").ifBlank { "Phone" }
            val device = p.optString("id")
            val lat = p.optDouble("lat", Double.NaN)
            val lon = p.optDouble("lon", Double.NaN)
            val place = if (lat.isNaN() || lon.isNaN()) "no location shared" else
                String.format(java.util.Locale.US, "%.4f, %.4f", lat, lon)
            item {
                Chip(
                    onClick = { picked = device to name },
                    label = { Text(name) },
                    secondaryLabel = { Text("$place · ${ago(p.optLong("fix_ts"))}") },
                    colors = if (picked?.first == device) ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal)
                    else ChipDefaults.secondaryChipColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
        item { ListHeader { Text("Actions", fontSize = 13.sp) } }
        item {
            Chip(
                onClick = { ring(false) },
                label = { Text("🔊 Ring") },
                secondaryLabel = { Text("Escalating alarm, no flash") },
                colors = ChipDefaults.primaryChipColors(backgroundColor = Teal, contentColor = OnTeal),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        item {
            Chip(
                onClick = { ring(true) },
                label = { Text("💡 Ring + flash") },
                secondaryLabel = { Text("Only if the phone has a flash") },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        item {
            Chip(
                onClick = {
                    val target = picked
                    if (target == null) msg = "Pick a phone above first"
                    else scope.launch {
                        val ok = runCatching { Repo.ringCancel(id, target.first) }
                            .getOrNull()?.optBoolean("ok") == true
                        msg = if (ok) "Stopped the waiting ring"
                        else "Nothing waiting — if it's ringing, press Stop on the phone"
                    }
                },
                label = { Text("⏹ Stop") },
                secondaryLabel = { Text("Cancels a ring not delivered yet") },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        item {
            Chip(
                onClick = { scope.launch { refresh() } },
                label = { Text("↻ Refresh") },
                secondaryLabel = { Text("Fetch phones and their last fix") },
                colors = ChipDefaults.secondaryChipColors(),
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
    DisposableEffect(id) { onDispose { } }
}
