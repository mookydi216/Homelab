package dev.homelab.phone

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import org.json.JSONArray
import org.json.JSONObject

/**
 * Manager → Alert rules (F8): when disks and the temperature count as a problem, which containers to
 * watch, quiet hours, and sending new alerts by email, Telegram or WhatsApp (with a Test button). The PC keeps
 * the email password and the bot token; the phone only sends new ones.
 */
@Composable
fun AlertRulesScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var data by keptState<JSONObject?>("AlertRules.AlertRulesScreen.data:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var note by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(id, tick) { r.run { data = Repo.alertRules(id) } }
    AdminScaffold("Alert rules", nav) {
        val d = data ?: run { r.error?.let { Text(it, color = Bad) } ?: Text("Loading…"); return@AdminScaffold }
        RulesForm(d, r.busy, onSave = { rules ->
            r.run { Repo.alertRulesSave(id, rules); note = "Saved"; tick++ }
        }, onTest = { channel ->
            r.run {
                val res = Repo.alertTest(id, channel)
                note = if (res?.optBoolean("ok") == true) "Test sent by $channel — check it arrived" else "Test failed: ${res?.optString("error")}"
                tick++
            }
        })
        note?.let { Text(it, color = if (it.startsWith("Test failed")) Bad else Good, style = MaterialTheme.typography.bodySmall) }
        r.error?.let { ErrorFix(it) }
        val sent = d.list("sent")
        if (sent.isNotEmpty()) {
            SectionTitle("Last sends")
            sent.take(8).forEach { s ->
                Hint("${ago(s.optLong("t"))} · ${s.optString("via")} · " + if (s.optBoolean("ok")) "sent" else "failed: ${s.optString("detail")}")
            }
        }
    }
}

@Composable
private fun RulesForm(d: JSONObject, busy: Boolean, onSave: (JSONObject) -> Unit, onTest: (String) -> Unit) {
    val rules = d.optJSONObject("rules") ?: JSONObject()
    val q = rules.optJSONObject("quiet") ?: JSONObject()
    val e = rules.optJSONObject("email") ?: JSONObject()
    val t = rules.optJSONObject("telegram") ?: JSONObject()
    val w = rules.optJSONObject("whatsapp") ?: JSONObject()
    var disk by remember(d) { mutableStateOf(rules.optInt("disk_percent", 90).toString()) }
    val perDisk = remember(d) {
        androidx.compose.runtime.mutableStateMapOf<String, String>().apply {
            val o = rules.optJSONObject("disks") ?: JSONObject()
            o.keys().forEach { put(it, o.optInt(it).toString()) }
        }
    }
    var temp by remember(d) { mutableStateOf(rules.optInt("temp_c", 85).toString()) }
    val off = remember(d) {
        androidx.compose.runtime.mutableStateListOf<String>().apply {
            val a = rules.optJSONArray("containers_off") ?: JSONArray()
            for (i in 0 until a.length()) add(a.optString(i))
        }
    }
    var quietOn by remember(d) { mutableStateOf(q.optBoolean("on")) }
    var qFrom by remember(d) { mutableStateOf(q.optString("from", "22:00")) }
    var qTo by remember(d) { mutableStateOf(q.optString("to", "07:00")) }
    var urgent by remember(d) { mutableStateOf(q.optBoolean("urgent", true)) }
    var mailOn by remember(d) { mutableStateOf(e.optBoolean("on")) }
    var host by remember(d) { mutableStateOf(e.optString("host")) }
    var port by remember(d) { mutableStateOf(e.optInt("port", 587).toString()) }
    var tls by remember(d) { mutableStateOf(e.optString("tls", "starttls")) }
    var user by remember(d) { mutableStateOf(e.optString("user")) }
    var pass by remember(d) { mutableStateOf("") }
    var from by remember(d) { mutableStateOf(e.optString("from")) }
    var to by remember(d) { mutableStateOf(e.optString("to")) }
    var tgOn by remember(d) { mutableStateOf(t.optBoolean("on")) }
    var token by remember(d) { mutableStateOf("") }
    var chat by remember(d) { mutableStateOf(t.optString("chat_id")) }
    var waOn by remember(d) { mutableStateOf(w.optBoolean("on")) }
    val num = KeyboardOptions(keyboardType = KeyboardType.Number)

    SectionTitle("Disks")
    OutlinedTextField(disk, { disk = it.filter(Char::isDigit).take(3) }, singleLine = true, keyboardOptions = num,
        label = { Text("Alert when a disk is this full (%)") }, modifier = Modifier.fillMaxWidth())
    d.list("disks").forEach { dk ->
        val m = dk.optString("m")
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("${dk.optString("n").ifBlank { m }} · now ${dk.optInt("p")}%", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
            OutlinedTextField(perDisk[m] ?: "", { v -> if (v.isBlank()) perDisk.remove(m) else perDisk[m] = v.filter(Char::isDigit).take(3) },
                singleLine = true, keyboardOptions = num, placeholder = { Text(disk) }, modifier = Modifier.weight(0.6f))
        }
    }
    Hint("Leave a disk empty to use the limit above.")
    SectionTitle("Temperature")
    OutlinedTextField(temp, { temp = it.filter(Char::isDigit).take(3) }, singleLine = true, keyboardOptions = num,
        label = { Text("Alert at (°C)" + (d.opt("temp")?.takeIf { it != JSONObject.NULL }?.let { " · now $it °C" } ?: "")) },
        modifier = Modifier.fillMaxWidth())
    val containers = d.optJSONArray("containers")?.let { a -> (0 until a.length()).map { a.optString(it) } } ?: emptyList()
    if (containers.isNotEmpty()) {
        SectionTitle("Containers")
        Hint("Alert when a ticked container stops or is unhealthy.")
        containers.forEach { c ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(c !in off, { on -> if (on) off.remove(c) else off.add(c) })
                Text(c, style = MaterialTheme.typography.bodyMedium)
            }
        }
    }
    SectionTitle("Quiet hours")
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text("No email, Telegram or WhatsApp", Modifier.weight(1f)); Switch(quietOn, { quietOn = it })
    }
    if (quietOn) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(qFrom, { qFrom = it.take(5) }, singleLine = true, label = { Text("From") }, modifier = Modifier.weight(1f))
            OutlinedTextField(qTo, { qTo = it.take(5) }, singleLine = true, label = { Text("To") }, modifier = Modifier.weight(1f))
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Checkbox(urgent, { urgent = it }); Text("Failing drives still come through", style = MaterialTheme.typography.bodySmall)
        }
        Hint("Alerts still show in the apps; what came in during quiet hours is sent in one message after.")
    }
    SectionTitle("Email")
    Row(verticalAlignment = Alignment.CenterVertically) { Text("Send new alerts by email", Modifier.weight(1f)); Switch(mailOn, { mailOn = it }) }
    if (mailOn) {
        OutlinedTextField(host, { host = it.trim() }, singleLine = true, label = { Text("SMTP server (smtp.gmail.com)") }, modifier = Modifier.fillMaxWidth())
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(port, { port = it.filter(Char::isDigit).take(5) }, singleLine = true, keyboardOptions = num,
                label = { Text("Port") }, modifier = Modifier.weight(0.7f))
            listOf("starttls", "ssl", "none").forEach { k -> FilterChip(tls == k, { tls = k }, label = { Text(k) }) }
        }
        OutlinedTextField(user, { user = it.trim() }, singleLine = true, label = { Text("User name") }, modifier = Modifier.fillMaxWidth())
        OutlinedTextField(pass, { pass = it }, singleLine = true, visualTransformation = PasswordVisualTransformation(),
            label = { Text(if (e.optString("password").isNotBlank()) "Password (saved — type to change)" else "Password (an app password)") },
            modifier = Modifier.fillMaxWidth())
        OutlinedTextField(from, { from = it.trim() }, singleLine = true, label = { Text("From (optional)") }, modifier = Modifier.fillMaxWidth())
        OutlinedTextField(to, { to = it.trim() }, singleLine = true, label = { Text("Send to") }, modifier = Modifier.fillMaxWidth())
        OutlinedButton(enabled = !busy, onClick = { onTest("email") }) { Text("Test email (saved settings)") }
    }
    SectionTitle("Telegram")
    Row(verticalAlignment = Alignment.CenterVertically) { Text("Send new alerts to Telegram", Modifier.weight(1f)); Switch(tgOn, { tgOn = it }) }
    if (tgOn) {
        Hint("Make a bot with @BotFather, send it a message, then put its token and your chat id here.")
        OutlinedTextField(token, { token = it.trim() }, singleLine = true, visualTransformation = PasswordVisualTransformation(),
            label = { Text(if (t.optString("token").isNotBlank()) "Bot token (saved — type to change)" else "Bot token") },
            modifier = Modifier.fillMaxWidth())
        OutlinedTextField(chat, { chat = it.trim() }, singleLine = true, label = { Text("Chat id") }, modifier = Modifier.fillMaxWidth())
        OutlinedButton(enabled = !busy, onClick = { onTest("telegram") }) { Text("Test Telegram (saved settings)") }
    }
    SectionTitle("WhatsApp")
    Row(verticalAlignment = Alignment.CenterVertically) { Text("Send new alerts to my WhatsApp", Modifier.weight(1f)); Switch(waOn, { waOn = it }) }
    if (waOn) {
        Hint("They arrive in your own \"message yourself\" chat, through the WhatsApp linked under Server › Messages › WhatsApp. " +
            "Write there to ask the assistant; its replies start with 🤖.")
        OutlinedButton(enabled = !busy, onClick = { onTest("whatsapp") }) { Text("Test WhatsApp (saved settings)") }
    }
    Button(enabled = !busy, onClick = {
        onSave(JSONObject()
            .put("disk_percent", disk.toIntOrNull() ?: 90)
            .put("disks", JSONObject().apply { perDisk.forEach { (m, p) -> p.toIntOrNull()?.let { put(m, it) } } })
            .put("temp_c", temp.toIntOrNull() ?: 85)
            .put("containers_off", JSONArray(off.toList()))
            .put("quiet", JSONObject().put("on", quietOn).put("from", qFrom).put("to", qTo).put("urgent", urgent))
            .put("email", JSONObject().put("on", mailOn).put("host", host).put("port", port.toIntOrNull() ?: 587).put("tls", tls)
                .put("user", user).put("password", pass).put("from", from).put("to", to))
            .put("telegram", JSONObject().put("on", tgOn).put("token", token).put("chat_id", chat))
            .put("whatsapp", JSONObject().put("on", waOn)))
    }, modifier = Modifier.fillMaxWidth()) { Text("Save") }
}
