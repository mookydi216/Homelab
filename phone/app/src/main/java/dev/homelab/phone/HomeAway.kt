package dev.homelab.phone

import android.Manifest
import android.annotation.SuppressLint
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.delay
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume

/**
 * Home & away (2.68): this phone tells the server whether it is home, the server runs the owner's rules on arrive / leave
 * (agent/routes_presence.py). Battery-friendly: no GPS in the background - a network (cell / Wi-Fi) fix every 15 minutes
 * plus one when the phone joins a Wi-Fi network; a change needs a second reading ~1 minute later (the server asks for it).
 * The server also counts "talking to it over the home network" as home, so no Wi-Fi name permission is needed.
 */
object HomeAway {
    private fun sp(ctx: Context) = ctx.getSharedPreferences("homeaway", Context.MODE_PRIVATE)
    fun on(ctx: Context, id: String) = sp(ctx).getBoolean(id, false)
    fun anyOn(ctx: Context) = Repo.servers.value.any { on(ctx, it.id) }

    fun allowed(ctx: Context) = ctx.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED ||
        ctx.checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED

    suspend fun set(ctx: Context, id: String, value: Boolean) {
        sp(ctx).edit().putBoolean(id, value).apply()
        PresenceWorker.schedule(ctx)
        if (value) Repo.server(id)?.let { runCatching { report(ctx, it) } }
    }

    /** The Wi-Fi name, when Android lets the app read it (needs location permission; otherwise "" - the LAN check covers it). */
    @Suppress("DEPRECATION")
    fun ssid(ctx: Context): String = runCatching {
        val wm = ctx.applicationContext.getSystemService(WifiManager::class.java) ?: return ""
        wm.connectionInfo?.ssid.orEmpty().trim('"').takeUnless { it == "<unknown ssid>" } ?: ""
    }.getOrDefault("")

    /** A cheap fix: network location (cell / Wi-Fi), or a recent last-known one. `precise` (the Set Home button) tries GPS first. */
    @SuppressLint("MissingPermission")
    suspend fun fix(ctx: Context, precise: Boolean = false): Location? {
        if (!allowed(ctx)) return null
        val lm = ctx.getSystemService(LocationManager::class.java) ?: return null
        val enabled = { p: String -> runCatching { lm.isProviderEnabled(p) }.getOrDefault(false) }
        val recent = listOf(LocationManager.NETWORK_PROVIDER, LocationManager.PASSIVE_PROVIDER, LocationManager.GPS_PROVIDER)
            .mapNotNull { runCatching { lm.getLastKnownLocation(it) }.getOrNull() }.maxByOrNull { it.time }
        if (!precise && recent != null && System.currentTimeMillis() - recent.time < 120_000) return recent
        val order = if (precise) listOf(LocationManager.GPS_PROVIDER, LocationManager.NETWORK_PROVIDER) else listOf(LocationManager.NETWORK_PROVIDER)
        if (Build.VERSION.SDK_INT >= 30) {
            for (p in order.filter(enabled)) {
                val loc = withTimeoutOrNull(if (precise) 30_000L else 15_000L) {
                    suspendCancellableCoroutine<Location?> { k ->
                        val cancel = android.os.CancellationSignal()
                        k.invokeOnCancellation { cancel.cancel() }
                        runCatching { lm.getCurrentLocation(p, cancel, ctx.mainExecutor) { k.resume(it) } }.onFailure { k.resume(null) }
                    }
                }
                if (loc != null) return loc
            }
        }
        return recent
    }

    /** Send one reading and act on the answer (a second reading soon / photo sync now). */
    suspend fun report(ctx: Context, s: Server): JSONObject? {
        if (!on(ctx, s.id)) return null
        val body = JSONObject().put("name", Build.MODEL ?: "Phone")
        ssid(ctx).takeIf { it.isNotBlank() }?.let { body.put("ssid", it) }
        fix(ctx)?.let { body.put("lat", it.latitude).put("lon", it.longitude).put("acc", it.accuracy.toDouble()) }
        val r = Repo.api.call(s, "POST", "/v1/presence/report", body) ?: return null
        val again = r.optInt("recheck_s", 0)
        if (again > 0) PresenceWorker.soon(ctx, again.toLong())
        if (r.optBoolean("sync_now") && SyncStore.settings(ctx, s.id).enabled) SyncWorker.now(ctx, s.id)
        return r
    }

    /** Ask Android to wake us when a Wi-Fi network comes up (arriving home is noticed within a minute or two). */
    fun watchWifi(ctx: Context) {
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
        val pi = PendingIntent.getBroadcast(ctx, 0x4841, Intent(ctx, WifiJoinReceiver::class.java), flags)
        runCatching { cm.unregisterNetworkCallback(pi) }
        if (!anyOn(ctx)) return
        val req = NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build()
        runCatching { cm.registerNetworkCallback(req, pi) }
    }
}

/** A Wi-Fi network came up: take one reading (deduplicated). */
class WifiJoinReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        if (HomeAway.anyOn(ctx)) PresenceWorker.soon(ctx, 5)
    }
}

class PresenceWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        Repo.servers.value.filter { HomeAway.on(applicationContext, it.id) }
            .forEach { s -> runCatching { HomeAway.report(applicationContext, s) } }
        return Result.success()
    }

    companion object {
        fun schedule(ctx: Context) {
            val wm = WorkManager.getInstance(ctx)
            HomeAway.watchWifi(ctx)
            if (!HomeAway.anyOn(ctx)) { wm.cancelUniqueWork("presence"); return }
            wm.enqueueUniquePeriodicWork(
                "presence", ExistingPeriodicWorkPolicy.UPDATE,
                PeriodicWorkRequestBuilder<PresenceWorker>(15, TimeUnit.MINUTES)
                    .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()).build(),
            )
        }

        /** One extra reading after `seconds` (the second, confirming reading of a change). */
        fun soon(ctx: Context, seconds: Long) {
            val req = OneTimeWorkRequestBuilder<PresenceWorker>().setInitialDelay(seconds, TimeUnit.SECONDS)
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()).build()
            WorkManager.getInstance(ctx).enqueueUniqueWork("presence-soon", ExistingWorkPolicy.REPLACE, req)
        }
    }
}

internal fun hhmm(t: Long): String = if (t <= 0) "—" else {
    val d = Date(t * 1000)
    val today = android.text.format.DateUtils.isToday(t * 1000)   // by the phone's clock, not UTC
    SimpleDateFormat(if (today) "HH:mm" else "EEE d MMM HH:mm", Locale.getDefault()).format(d)
}

private suspend fun presenceCall(id: String, method: String, path: String, body: JSONObject? = null): JSONObject? {
    val s = Repo.server(id) ?: throw IllegalStateException("Unknown server")
    return Repo.api.call(s, method, path, body)
}

/** One line on the Locate tab: "● Home since 18:02 · Home & away ›". Hidden for non-managers / old servers. */
@Composable
fun HomeAwayStrip(id: String, onClick: () -> Unit) {
    var st by remember(id) { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(id) {
        while (true) {
            st = runCatching { presenceCall(id, "GET", "/v1/presence") }.getOrNull()
            delay(60_000)
        }
    }
    val s = st ?: return
    val state = s.optString("state")
    val color = when (state) { "home" -> Good; "away" -> Warn; else -> ThemeState.palette.mute }
    val text = when (state) { "home" -> "Home"; "away" -> "Away"; else -> "Home & away" } +
        (if (state != "unknown" && s.optLong("since") > 0) " since ${hhmm(s.optLong("since"))}" else " · not set up") +
        (if (s.optJSONObject("armed")?.optBoolean("on") == true) " · armed" else "")
    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp).padding(bottom = 8.dp).clickable(onClick = onClick),
        verticalAlignment = Alignment.CenterVertically) {
        Mono("● ", 11.sp, color)
        Mono(caps(text), 11.sp, ThemeState.palette.text, Modifier.weight(1f))
        Mono(caps("Home & away ›"), 10.5.sp, ThemeState.palette.acc)
    }
}

@Composable
fun HomeAwayScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var data by keptState<JSONObject?>("HomeAway.HomeAwayScreen.data:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var mine by remember { mutableStateOf(HomeAway.on(ctx, id)) }
    var editRadius by remember { mutableStateOf(false) }
    var editRule by remember { mutableStateOf<JSONObject?>(null) }
    var ssidAdd by remember { mutableStateOf(false) }
    LaunchedEffect(id, tick) { r.run { data = presenceCall(id, "GET", "/v1/presence") } }
    LaunchedEffect(id) { while (true) { delay(30_000); tick++ } }
    val perm = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { got ->
        if (got.values.any { it }) r.run { HomeAway.set(ctx, id, true); mine = true; tick++ }
        else r.error = "Without location the phone can still count as home on the home Wi-Fi (it talks to the server over the LAN)."
    }
    fun setHomeHere() = r.run {
        val loc = HomeAway.fix(ctx, precise = true) ?: throw IllegalStateException("No position - turn location on and try again")
        val body = JSONObject().put("lat", loc.latitude).put("lon", loc.longitude)
        if (!(data?.optJSONObject("home")?.has("radius_m") ?: false)) body.put("radius_m", 150)
        HomeAway.ssid(ctx).takeIf { it.isNotBlank() }?.let { body.put("add_ssid", it) }
        presenceCall(id, "POST", "/v1/presence/home", body)
        tick++
    }

    AdminScaffold("Home & away", nav) {
        val d = data
        val state = d?.optString("state") ?: "unknown"
        val home = d?.optJSONObject("home") ?: JSONObject()
        val armed = d?.optJSONObject("armed")
        Panel {
            PanelHead(when (state) { "home" -> "Home"; "away" -> "Away"; else -> "Not known yet" },
                if (armed?.optBoolean("on") == true) "Armed" else null, Bad)
            Lbl(if (state != "unknown") "since ${hhmm(d?.optLong("since") ?: 0)}" else "waiting for this phone's first readings", mono = true)
            Row(Modifier.padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton(if (armed?.optBoolean("on") == true) "Disarm" else "Arm", small = true) {
                    r.run { presenceCall(id, "POST", "/v1/presence/arm", JSONObject().put("on", armed?.optBoolean("on") != true)); tick++ }
                }
                HlButton("Try arrive", small = true) { confirm.ask("Run the arrival rules now?") { r.run { presenceCall(id, "POST", "/v1/presence/run/arrive"); tick++ } } }
                HlButton("Try leave", small = true) { confirm.ask("Run the leaving rules now (lights off…)?") { r.run { presenceCall(id, "POST", "/v1/presence/run/leave"); tick++ } } }
            }
        }
        r.error?.let { ErrorFix(it) }

        GroupLbl("This phone")
        SwitchRow("Use this phone for home & away", "A rough position every 15 min + when Wi-Fi connects; no GPS in the background", mine) { v ->
            if (v && !HomeAway.allowed(ctx)) perm.launch(arrayOf(Manifest.permission.ACCESS_COARSE_LOCATION, Manifest.permission.ACCESS_FINE_LOCATION))
            else r.run { HomeAway.set(ctx, id, v); mine = v; tick++ }
        }
        if (mine && Build.VERSION.SDK_INT >= 29 && ctx.checkSelfPermission(Manifest.permission.ACCESS_BACKGROUND_LOCATION) != PackageManager.PERMISSION_GRANTED)
            Hint("For readings while the app is closed, allow location \"All the time\" (Android settings > Apps > Homelab > Location). Without it the phone still counts as home whenever it is on the home Wi-Fi.")

        GroupLbl("Home")
        if (home.has("lat")) {
            ListRow("Home point", "%.5f, %.5f · %d m radius".format(Locale.US, home.optDouble("lat"), home.optDouble("lon"), home.optInt("radius_m", 150)),
                onClick = { editRadius = true }) { Mono(caps("Radius ›"), 10.5.sp, ThemeState.palette.acc) }
        } else Hint("Stand at home and tap the button: the phone's position becomes Home (150 m around it).")
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton(if (home.has("lat")) "Set Home here again" else "Set Home here", fill = !home.has("lat"), enabled = !r.busy) {
                if (!HomeAway.allowed(ctx)) perm.launch(arrayOf(Manifest.permission.ACCESS_COARSE_LOCATION, Manifest.permission.ACCESS_FINE_LOCATION))
                else setHomeHere()
            }
            if (home.has("lat")) HlButton("Map", small = false) { openUrl(ctx, "https://www.openstreetmap.org/?mlat=${home.optDouble("lat")}&mlon=${home.optDouble("lon")}#map=17/${home.optDouble("lat")}/${home.optDouble("lon")}") }
        }
        val ssids = home.optJSONArray("ssids").strings()
        ListRow("Home Wi-Fi", if (ssids.isEmpty()) "On this Wi-Fi the phone is home, wherever the position says" else ssids.joinToString(", "),
            onClick = { ssidAdd = true }) { Mono(caps("Edit ›"), 10.5.sp, ThemeState.palette.acc) }

        listOf("arrive" to "When I arrive", "leave" to "When I leave").forEach { (ev, label) ->
            GroupLbl(label)
            d.list("rules").filter { it.optString("when") == ev }.forEach { rule ->
                val what = rule.optString("what")
                val sub = buildList {
                    rule.optString("sub").takeIf { it.isNotBlank() }?.let { add(it) }
                    if (what.startsWith("lights")) {
                        val n = rule.optJSONArray("entities")?.length() ?: 0
                        add(if (n == 0) "every light" else "$n chosen light${if (n == 1) "" else "s"}")
                        if (rule.has("after_sunset")) add(if (rule.optBoolean("after_sunset")) "after sunset only" else "any time")
                        if (d?.optBoolean("hass") == false) add("Home Assistant not connected")
                    }
                    if (what.startsWith("ring") && d?.optBoolean("ring") == false) add("Ring not set up")
                    if (what == "gaming_pc_sleep" && d?.optBoolean("gaming_pc") == false) add("no gaming PC set up yet")
                }.joinToString(" · ")
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        SwitchRow(rule.optString("title"), sub, rule.optBoolean("on")) { v ->
                            r.run { presenceCall(id, "POST", "/v1/presence/rules/${rule.optString("id")}", JSONObject().put("on", v)); tick++ }
                        }
                    }
                    if (what.startsWith("lights")) TextButton(onClick = { editRule = rule }) { Text("Edit") }
                }
            }
        }

        val devs = d.list("devices")
        if (devs.isNotEmpty()) {
            GroupLbl("Phones counted")
            devs.forEach { p ->
                ListRow(p.optString("name") + if (!p.optBoolean("fresh")) " (silent)" else "",
                    "${p.optString("state")} · ${p.optString("why")} · last ${hhmm(p.optLong("last"))}" +
                        (if (p.optString("pending").isNotBlank()) " · checking: ${p.optString("pending")}" else "")) {
                    TextButton(onClick = { confirm.ask("Stop counting ${p.optString("name")}?") { r.run { presenceCall(id, "DELETE", "/v1/presence/devices/${Uri.encode(p.optString("id"))}"); tick++ } } }) { Text("Remove") }
                }
            }
        }

        GroupLbl("Last events")
        val hist = d.list("history")
        if (hist.isEmpty()) Hint("Nothing yet.")
        hist.take(25).forEach { h ->
            val ok = if (h.has("ok")) h.optBoolean("ok") else null
            Row(Modifier.padding(vertical = 2.dp)) {
                Mono(hhmm(h.optLong("t")).padEnd(6) + " ", 11.sp, ThemeState.palette.mute)
                Text(h.optString("text"), fontSize = 12.sp, color = when {
                    h.optString("kind") in setOf("arrive", "leave") -> ThemeState.palette.acc
                    ok == false -> Bad
                    else -> ThemeState.palette.text
                })
            }
        }
    }

    if (editRadius) {
        var v by remember { mutableStateOf((data?.optJSONObject("home")?.optInt("radius_m", 150) ?: 150).toString()) }
        AlertDialog(onDismissRequest = { editRadius = false }, title = { Text("Home radius") },
            text = { Column { OutlinedTextField(v, { v = it.filter(Char::isDigit).take(4) }, singleLine = true, label = { Text("Metres (50 - 2000)") })
                Hint("Bigger = fewer false \"left home\" events, but arriving is noticed later.") } },
            confirmButton = { TextButton(onClick = { editRadius = false; r.run { presenceCall(id, "POST", "/v1/presence/home", JSONObject().put("radius_m", v.toIntOrNull() ?: 150)); tick++ } }) { Text("Save") } },
            dismissButton = { TextButton(onClick = { editRadius = false }) { Text("Cancel") } })
    }
    if (ssidAdd) {
        val cur = HomeAway.ssid(ctx)
        val list = remember { (data?.optJSONObject("home")?.optJSONArray("ssids").strings()).toMutableList() }
        var names by remember { mutableStateOf(list.toList()) }
        var typed by remember { mutableStateOf("") }
        AlertDialog(onDismissRequest = { ssidAdd = false }, title = { Text("Home Wi-Fi names") },
            text = {
                Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    names.forEach { n -> Row(verticalAlignment = Alignment.CenterVertically) { Text(n, Modifier.weight(1f)); TextButton(onClick = { names = names - n }) { Text("Remove") } } }
                    if (cur.isNotBlank() && cur !in names) TextButton(onClick = { names = names + cur }) { Text("+ This Wi-Fi ($cur)") }
                    OutlinedTextField(typed, { typed = it.take(32) }, singleLine = true, label = { Text("Add a name") })
                }
            },
            confirmButton = { TextButton(onClick = {
                val all = (names + typed.trim()).filter { it.isNotBlank() }.distinct()
                ssidAdd = false
                r.run { presenceCall(id, "POST", "/v1/presence/home", JSONObject().put("ssids", JSONArray(all))); tick++ }
            }) { Text("Save") } },
            dismissButton = { TextButton(onClick = { ssidAdd = false }) { Text("Cancel") } })
    }
    editRule?.let { rule -> LightsRuleDialog(id, rule, r, onDone = { editRule = null }, onSaved = { tick++ }) }
}

@Composable
private fun LightsRuleDialog(id: String, rule: JSONObject, r: Runner, onDone: () -> Unit, onSaved: () -> Unit) {
    var lights by remember { mutableStateOf<List<JSONObject>?>(null) }
    var chosen by remember { mutableStateOf(rule.optJSONArray("entities").strings().toSet()) }
    var sunset by remember { mutableStateOf(rule.optBoolean("after_sunset", false)) }
    LaunchedEffect(rule) { lights = runCatching { presenceCall(id, "GET", "/v1/home/entities?domain=light").list("entities") }.getOrDefault(emptyList()) }
    AlertDialog(onDismissRequest = onDone, title = { Text(rule.optString("title")) },
        text = {
            Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(2.dp)) {
                if (rule.has("after_sunset")) Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(sunset, { sunset = it }); Text("Only after sunset", style = MaterialTheme.typography.bodySmall)
                }
                Hint("Lights (none ticked = every light):")
                when {
                    lights == null -> Text("…")
                    lights!!.isEmpty() -> Hint("Home Assistant has no lights (or isn't connected).")
                    else -> lights!!.forEach { l ->
                        val eid = l.optString("id")
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Checkbox(eid in chosen, { v -> chosen = if (v) chosen + eid else chosen - eid })
                            Text(l.optString("name"), style = MaterialTheme.typography.bodySmall)
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = {
            val body = JSONObject().put("entities", JSONArray(chosen.toList()))
            if (rule.has("after_sunset")) body.put("after_sunset", sunset)
            onDone()
            r.run { presenceCall(id, "POST", "/v1/presence/rules/${rule.optString("id")}", body); onSaved() }
        }) { Text("Save") } },
        dismissButton = { TextButton(onClick = onDone) { Text("Cancel") } })
}
