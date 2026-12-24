package dev.homelab.phone

import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import org.json.JSONArray
import org.json.JSONObject

/**
 * Security center (2.68, Server tab): agent/routes_security_center.py's GET /v1/security/center - every check with a
 * severity and a place to go, unknown network devices (mark as known), the weekly report (Sunday 09:00 by default, it
 * arrives as an alert on the phone and watch) and the weekly ClamAV scan. Manager devices.
 */
private val DAYS = listOf("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

private fun sevColor(sev: String): Color = when (sev) {
    "bad" -> Bad
    "warn" -> Warn
    "ok" -> Good
    else -> ThemeState.palette.mute
}

private suspend fun secCall(id: String, method: String, path: String, body: JSONObject? = null, timeout: Int = 60_000): JSONObject? {
    val s = Repo.server(id) ?: throw IllegalStateException("Unknown server")
    return Repo.api.call(s, method, path, body, timeout)
}

@Composable
fun SecurityCenterScreen(id: String, nav: NavHostController, focusMac: String = "") {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var data by remember { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    var fresh by remember { mutableStateOf(false) }
    var naming by remember { mutableStateOf<JSONObject?>(null) }
    var showKnown by remember { mutableStateOf(false) }
    var editReport by remember { mutableStateOf(false) }
    var editScan by remember { mutableStateOf(false) }
    val enc = Uri.encode(id)
    LaunchedEffect(id, tick) {
        r.run { data = secCall(id, "GET", "/v1/security/center" + if (fresh) "?fresh=1" else "", timeout = 120_000); fresh = false }
    }
    LaunchedEffect(data) {   // every answer, not only the first one that says "scanning"
        if (data?.optBoolean("scanning") == true) { delay(15_000); tick++ }
    }
    // "View" on an unknown-device alert routes here with its MAC: open that device's dialog as soon as
    // the device list arrives, instead of leaving the owner hunting on the Overview tab.
    var focused by remember(focusMac) { mutableStateOf(focusMac.isBlank()) }   // once: a reload must not open it again
    LaunchedEffect(data, focusMac) {
        if (focused) return@LaunchedEffect
        data?.optJSONObject("devices")?.optJSONArray("unknown").objects()
            .firstOrNull { it.optString("mac").equals(focusMac, true) }?.let { naming = it; focused = true }
    }

    fun go(to: String) {
        when {
            to.startsWith("url:") -> openUrl(ctx, to.removePrefix("url:"))
            to.startsWith("security:known:") -> naming = data?.optJSONObject("devices")?.optJSONArray("unknown").objects()
                .firstOrNull { it.optString("mac") == to.removePrefix("security:known:") }
            to == "security:devices" -> showKnown = false
            to == "security:scan" -> r.run { secCall(id, "POST", "/v1/security/scan", JSONObject()); tick++ }
            to == "network" -> nav.navigate("srv/$enc/network")
            to == "status" -> nav.navigate("srv/$enc/status")
            to == "storage" -> nav.navigate("storage/$enc")
            to == "backups" -> nav.navigate("backups/$enc")
            to == "sentinel" -> nav.navigate("panel/$enc/sentinel")
            to == "manager" -> nav.navigate("manager/$enc")
            to == "homeaway" -> nav.navigate("homeaway/$enc")
            to == "alerts" -> nav.navigate("alertrules/$enc")
        }
    }

    AdminScaffold("Security center", nav) {
        val d = data
        val items = d.list("items")
        val counts = d?.optJSONObject("counts")
        val problems = (counts?.optInt("bad") ?: 0) + (counts?.optInt("warn") ?: 0)
        Panel {
            PanelHead(when {
                d == null -> "Checking…"
                problems == 0 -> "Everything OK"
                else -> "$problems thing${if (problems == 1) "" else "s"} to look at"
            }, d?.optString("worst")?.let { w -> if (w == "ok" || w == "info") "OK" else if (w == "bad") "Act now" else "Check" },
                sevColor(d?.optString("worst") ?: "info"))
            Lbl(if (d != null) "checked ${hhmm(d.optLong("t"))} · ${items.size} checks" else "…", mono = true)
            Row(Modifier.padding(top = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton(if (r.busy) "Checking…" else "Check again", small = true, enabled = !r.busy) { fresh = true; tick++ }
                HlButton("Home & away", small = true) { nav.navigate("homeaway/$enc") }
            }
        }
        r.error?.let { ErrorFix(it) }

        items.forEach { it ->
            val sev = it.optString("sev")
            val action = it.optJSONObject("action")
            Row(Modifier.padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
                Mono("● ", 12.sp, sevColor(sev))
                Column(Modifier.weight(1f)) {
                    Lbl(it.optString("area"))
                    Text(it.optString("text"), fontSize = 13.sp, color = ThemeState.palette.text)
                }
                if (action != null && action.optString("to").isNotBlank())
                    TextButton(onClick = { go(action.optString("to")) }) { Text(action.optString("label").ifBlank { "Open" }, fontSize = 12.sp) }
            }
        }

        // ---- devices on the network
        val dev = d?.optJSONObject("devices")
        val unknown = dev?.optJSONArray("unknown").objects()
        val known = dev?.optJSONArray("known").objects()
        GroupLbl("Devices on the network")
        if (unknown.isEmpty()) Hint("Every device seen on the network is marked as known.")
        unknown.forEach { u ->
            ListRow((if (u.optBoolean("new")) "NEW · " else "") + (u.optString("name").ifBlank { u.optString("ip") }),
                "${u.optString("ip")} · ${u.optString("mac")} · first seen ${hhmm(u.optLong("first"))}") {
                TextButton(onClick = { naming = u }) { Text("Known") }
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (unknown.isNotEmpty()) HlButton("Mark all as known", small = true) {
                confirm.ask("Mark all ${unknown.size} devices as known? Only do this if you recognise them.") {
                    r.run { secCall(id, "POST", "/v1/security/devices/known-all", JSONObject()); tick++ }
                }
            }
            if (known.isNotEmpty()) HlButton(if (showKnown) "Hide known (${known.size})" else "Known devices (${known.size})", small = true) { showKnown = !showKnown }
        }
        if (showKnown) known.forEach { k ->
            ListRow(k.optString("name").ifBlank { k.optString("ip") }, "${k.optString("ip")} · ${k.optString("mac")} · last ${hhmm(k.optLong("last"))}") {
                TextButton(onClick = { confirm.ask("Forget ${k.optString("name").ifBlank { k.optString("ip") }}? It counts as a new device again.") { r.run { secCall(id, "DELETE", "/v1/security/devices/${Uri.encode(k.optString("mac"))}/known"); tick++ } } }) { Text("Forget") }
            }
        }
        dev?.optJSONArray("dns_only").objects().takeIf { it.isNotEmpty() }?.let { dns ->
            Hint("Also asking AdGuard for addresses (not seen in the network scan): " + dns.take(8).joinToString(", ") { it.optString("name").ifBlank { it.optString("ip") } })
        }

        // ---- arrival alarms: switch one on for a device, get a phone/watch warning when it gets home
        GroupLbl("Arrival alarms")
        val armed = d?.optJSONObject("arrivals")
        val alarmDevices = (known + unknown).distinctBy { it.optString("mac") }
        if (alarmDevices.isEmpty()) Hint("No devices seen on the network yet. Turn an alarm on as soon as one appears.")
        alarmDevices.forEach { one ->
            val mac = one.optString("mac")
            if (mac.isBlank()) return@forEach
            SwitchRow(one.optString("name").ifBlank { one.optString("ip") },
                "$mac · warns your phone and watch when it connects at home",
                armed?.optBoolean(mac) == true) { on ->
                r.run {
                    secCall(id, "POST", "/v1/security/devices/${Uri.encode(mac)}/arrival", JSONObject().put("on", on))
                    tick++
                }
            }
        }
        Hint("An alarm only fires when the device comes back after being away, not while it is already home.")

        // ---- weekly report
        val st = d?.optJSONObject("settings")
        GroupLbl("Weekly report")
        ListRow(if (st?.optBoolean("report_on") != false) "${DAYS.getOrElse(st?.optInt("report_day", 6) ?: 6) { "Sunday" }} %02d:00".format(st?.optInt("report_hour", 9) ?: 9) else "Off",
            "\"Everything OK\" or the problems, as an alert on the phone and watch", onClick = { editReport = true }) { Mono(caps("Edit ›"), 10.5.sp, ThemeState.palette.acc) }
        HlButton("Send the report now", small = true) { r.run { secCall(id, "POST", "/v1/security/report", JSONObject(), 120_000); tick++ } }
        d.list("reports").take(4).forEach { rep ->
            Row(Modifier.padding(vertical = 2.dp)) {
                Mono(rep.optString("day") + " ", 11.sp, ThemeState.palette.mute)
                Text(rep.optString("text"), fontSize = 12.sp, color = sevColor(rep.optString("worst")))
            }
        }

        // ---- virus scan
        GroupLbl("Virus scan (ClamAV)")
        val clam = d?.optJSONObject("clam")
        ListRow(if (st?.optBoolean("clam_on") != false) "Every ${DAYS.getOrElse(st?.optInt("clam_day", 5) ?: 5) { "Saturday" }} %02d:00".format(st?.optInt("clam_hour", 3) ?: 3) else "Weekly scan off",
            st?.optJSONArray("clam_paths").strings().joinToString(", ").ifBlank { "no folders" }, onClick = { editScan = true }) { Mono(caps("Edit ›"), 10.5.sp, ThemeState.palette.acc) }
        if (clam != null) Hint("Last scan ${hhmm(clam.optLong("t"))}: " + when {
            clam.optInt("infected") > 0 -> "${clam.optInt("infected")} infected - " + clam.optJSONArray("found").objects().take(5).joinToString("; ") { it.optString("path") + " (" + it.optString("sig") + ")" }
            clam.optString("error").isNotBlank() -> clam.optString("error")
            else -> "nothing found" + (if (!clam.isNull("files")) " in ${clam.optInt("files")} files" else "") + ", ${clam.optInt("secs")} s"
        } + " · ClamAV only reports, it never deletes.")
        HlButton(if (d?.optBoolean("scanning") == true) "Scanning…" else "Scan now", small = true, enabled = d?.optBoolean("scanning") != true) {
            r.run { secCall(id, "POST", "/v1/security/scan", JSONObject()); tick++ }
        }
    }

    naming?.let { u ->
        var name by remember(u) { mutableStateOf(u.optString("name")) }
        AlertDialog(onDismissRequest = { naming = null }, title = { Text("A device you know") },
            text = { Column { Hint("${u.optString("ip")} · ${u.optString("mac")}"); OutlinedTextField(name, { name = it.take(40) }, singleLine = true, label = { Text("Name (e.g. Living room TV)") }) } },
            confirmButton = { TextButton(onClick = {
                naming = null
                r.run { secCall(id, "POST", "/v1/security/devices/${Uri.encode(u.optString("mac"))}/known", JSONObject().put("name", name.trim())); tick++ }
            }) { Text("Mark as known") } },
            dismissButton = { TextButton(onClick = { naming = null }) { Text("Cancel") } })
    }
    if (editReport) {
        val st = data?.optJSONObject("settings")
        var on by remember { mutableStateOf(st?.optBoolean("report_on") != false) }
        var day by remember { mutableIntStateOf(st?.optInt("report_day", 6) ?: 6) }
        var hour by remember { mutableStateOf((st?.optInt("report_hour", 9) ?: 9).toString()) }
        AlertDialog(onDismissRequest = { editReport = false }, title = { Text("Weekly report") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) { Checkbox(on, { on = it }); Text("Send it every week") }
                    ChipRow { DAYS.forEachIndexed { i, n -> HlChip(n.take(3), day == i) { day = i } } }
                    OutlinedTextField(hour, { hour = it.filter(Char::isDigit).take(2) }, singleLine = true, label = { Text("Hour (0-23)") })
                }
            },
            confirmButton = { TextButton(onClick = {
                editReport = false
                r.run { secCall(id, "POST", "/v1/security/settings", JSONObject().put("report_on", on).put("report_day", day).put("report_hour", (hour.toIntOrNull() ?: 9).coerceIn(0, 23))); tick++ }
            }) { Text("Save") } },
            dismissButton = { TextButton(onClick = { editReport = false }) { Text("Cancel") } })
    }
    if (editScan) {
        val st = data?.optJSONObject("settings")
        var on by remember { mutableStateOf(st?.optBoolean("clam_on") != false) }
        var day by remember { mutableIntStateOf(st?.optInt("clam_day", 5) ?: 5) }
        var hour by remember { mutableStateOf((st?.optInt("clam_hour", 3) ?: 3).toString()) }
        var paths by remember { mutableStateOf(st?.optJSONArray("clam_paths").strings().joinToString("\n")) }
        AlertDialog(onDismissRequest = { editScan = false }, title = { Text("Weekly virus scan") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) { Checkbox(on, { on = it }); Text("Scan every week") }
                    ChipRow { DAYS.forEachIndexed { i, n -> HlChip(n.take(3), day == i) { day = i } } }
                    OutlinedTextField(hour, { hour = it.filter(Char::isDigit).take(2) }, singleLine = true, label = { Text("Hour (0-23)") })
                    OutlinedTextField(paths, { paths = it }, label = { Text("Folders on the server, one per line") })
                    Hint("Big photo folders take hours on this disk; Downloads and the drop folder are the useful ones.")
                }
            },
            confirmButton = { TextButton(onClick = {
                editScan = false
                val list = JSONArray(paths.lines().map { it.trim() }.filter { it.isNotBlank() })
                r.run { secCall(id, "POST", "/v1/security/settings", JSONObject().put("clam_on", on).put("clam_day", day).put("clam_hour", (hour.toIntOrNull() ?: 3).coerceIn(0, 23)).put("clam_paths", list)); tick++ }
            }) { Text("Save") } },
            dismissButton = { TextButton(onClick = { editScan = false }) { Text("Cancel") } })
    }
}
