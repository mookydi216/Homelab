package dev.homelab.phone

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONArray
import org.json.JSONObject

/*
 * AdGuard Home on the server (2.60, owner request: "AdGuard settings, controls and data on the same page as the app's
 * own ad blocker"). Everything goes through /v1/adguard/...; every field is optional, so a different AdGuard version or
 * a partial answer still shows what it can. A server without it answers 404 and the section stays hidden.
 */

private val P get() = ThemeState.palette

private fun JSONObject?.num(vararg keys: String): Long? = this?.let { o -> keys.firstOrNull { o.has(it) && !o.isNull(it) }?.let { o.optLong(it) } }

/** AdGuard's "top" lists come as [{"domain": count}, ...] or [{"name":..,"count":..}]. */
private fun topList(a: JSONArray?): List<Pair<String, Long>> = if (a == null) emptyList() else (0 until a.length()).mapNotNull { i ->
    val o = a.optJSONObject(i) ?: return@mapNotNull null
    when {
        o.has("name") || o.has("domain") -> (o.optString("name").ifBlank { o.optString("domain") }) to o.optLong("count", o.optLong("n"))
        o.length() == 1 -> o.keys().next().let { k -> k to o.optLong(k) }
        else -> null
    }
}

@Composable
fun AdGuardSection(id: String) {
    val confirm = rememberConfirm()   // 2026-12-22 (QoL 9)
    val r = rememberRunner()
    var status by remember(id) { mutableStateOf<JSONObject?>(null) }
    var stats by remember(id) { mutableStateOf<JSONObject?>(null) }
    var log by remember(id) { mutableStateOf<List<JSONObject>>(emptyList()) }
    var filters by remember(id) { mutableStateOf<JSONObject?>(null) }
    var rules by remember(id) { mutableStateOf<List<String>>(emptyList()) }
    var clients by remember(id) { mutableStateOf<List<JSONObject>>(emptyList()) }
    var missing by remember(id) { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    var showLog by remember { mutableStateOf(false) }
    var rule by remember { mutableStateOf("") }
    LaunchedEffect(id, tick) {
        val st = attempt { Features.probe(id, "adguard") { Repo.adguard(id, "status") } }.getOrElse { r.error = friendlyError(it); return@LaunchedEffect }
        if (st == null) { missing = true; return@LaunchedEffect }
        status = st as? JSONObject
        // numbers: GET /v1/adblock -> {adguard: {queries, blocked, percent, top_blocked, cache.avg_ms}}
        runCatching { stats = (Repo.callAny(id, "GET", "/v1/adblock") as? JSONObject)?.optJSONObject("adguard") }
        runCatching { log = rowsIn(Repo.adguard(id, "querylog?limit=60"), "entries", "data", "queries", "log") }
        runCatching { filters = Repo.adguard(id, "filters") as? JSONObject }
        runCatching {
            val got = Repo.adguard(id, "rules")
            rules = when (got) {
                is JSONArray -> got.strings()
                is JSONObject -> (got.optJSONArray("rules") ?: got.optJSONArray("user_rules")).strings()
                else -> emptyList()
            }.filter { it.isNotBlank() }
        }
        runCatching { clients = (Repo.adguard(id, "clients") as? JSONObject).let { c -> rowsIn(c, "clients") + rowsIn(c, "auto", "auto_clients") } }
    }
    if (missing) return
    /** allow | block | clear one domain (the server writes the @@||d^ / ||d^ rule). */
    fun domain(d: String, action: String) = r.run {
        val got = Repo.adguardSet(id, "domain", JSONObject().put("domain", d).put("action", action)) as? JSONObject
        got?.optJSONArray("rules")?.let { rules = it.strings().filter { x -> x.isNotBlank() } } ?: run { tick++ }
    }
    fun removeRule(rule: String) = r.run {
        val got = Repo.adguardSet(id, "rules/remove", JSONObject().put("rule", rule)) as? JSONObject
        rules = got?.optJSONArray("rules")?.strings() ?: (rules - rule)
    }

    SectionTitle("AdGuard Home on the server")
    Hint("Blocks ads for every device that uses the server as its DNS (the router, TVs, consoles), not just this phone.")
    val st = status
    if (st == null) { Lbl(r.error ?: "Loading…"); return }
    val running = st.optBoolean("running", st.optBoolean("up", true))
    val protecting = st.optBoolean("protection", st.optBoolean("protection_enabled", st.optBoolean("enabled", false)))
    Panel {
        PanelHead("AdGuard Home", if (!running) "Not running" else if (protecting) "Protecting" else "Paused",
            if (!running) Bad else if (protecting) Good else Warn)
        listOfNotNull(st.optString("version").takeIf { it.isNotBlank() }?.let { "Version $it" },
            st.optJSONArray("dns_addresses")?.strings()?.take(3)?.joinToString(", ")?.takeIf { it.isNotBlank() }?.let { "DNS at $it" })
            .forEach { Lbl(it, mono = true) }
        if (running) {
            SwitchRow("Protection", "Filtering for every device using it", protecting) { on ->
                r.run { status = Repo.adguardSet(id, "protection", JSONObject().put("on", on)) as? JSONObject ?: status; tick++ }
            }
            if (protecting) Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(top = 6.dp)) {
                listOf(10 to "Pause 10 min", 60 to "1 hour").forEach { (m, label) ->
                    HlButton(label, small = true) { r.run { Repo.adguardSet(id, "protection", JSONObject().put("on", false).put("minutes", m)); tick++ } }
                }
            }
        }
    }
    stats?.let { s ->
        val q = s.num("num_dns_queries", "queries", "total") ?: 0
        val b = s.num("num_blocked_filtering", "blocked") ?: 0
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            KvBox("Queries", "$q", Modifier.weight(1f))
            KvBox("Blocked", "$b", Modifier.weight(1f), Bad)
            KvBox("Blocked %", if (q > 0) "${b * 100 / q}%" else "-", Modifier.weight(1f))
        }
        s.optJSONObject("cache")?.optDouble("avg_ms", Double.NaN)?.takeIf { !it.isNaN() }?.let { Lbl("Average answer %.1f ms".format(it), mono = true) }
        val top = topList(s.optJSONArray("top_blocked_domains") ?: s.optJSONArray("top_blocked"))
        if (top.isNotEmpty()) {
            GroupLbl("Most blocked - tap one to never block it")
            top.take(10).forEach { (d, n) ->
                ListRow(d, "$n blocked", onClick = { domain(d, "allow") })
            }
        }
        val topClients = topList(s.optJSONArray("top_clients"))
        if (topClients.isNotEmpty()) { GroupLbl("Busiest devices"); topClients.take(6).forEach { (c, n) -> ListRow(c, "$n queries") } }
    }
    if (log.isNotEmpty()) {
        Row(Modifier.fillMaxWidth().clickable { showLog = !showLog }.padding(vertical = 4.dp)) {
            GroupLbl((if (showLog) "▾ " else "▸ ") + "Recent lookups (${log.size})")
        }
        if (showLog) log.take(40).forEach { e ->
            val name = e.optString("domain").ifBlank { e.optJSONObject("question")?.optString("name").orEmpty() }.trimEnd('.')
            val reason = e.optString("reason")
            val blocked = e.optBoolean("blocked", reason.startsWith("Filtered") && reason != "NotFilteredNotFound")
            Row(Modifier.fillMaxWidth().padding(vertical = 3.dp)) {
                Column(Modifier.weight(1f)) {
                    Text(name, fontSize = 12.5.sp, color = if (blocked) Bad else P.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Lbl(listOf(e.optString("client_name").ifBlank { e.optString("client") }, e.optString("time").substringAfter('T').take(8), if (blocked) "blocked" else "").filter { it.isNotBlank() }.joinToString(" · "), mono = true)
                }
                if (name.isNotBlank()) HlButton(if (blocked) "Allow" else "Block", small = true, color = if (blocked) Good else Bad) {
                    domain(name, if (blocked) "allow" else "block")
                }
            }
        }
    }
    filters?.let { f ->
        val lists = (f.optJSONArray("lists") ?: f.optJSONArray("filters")).objects()
        if (lists.isNotEmpty()) {
            GroupLbl("Block lists")
            lists.forEach { l ->
                SwitchRow(l.optString("name").ifBlank { l.optString("url") } + if (l.optBoolean("allowlist")) " (allow list)" else "",
                    listOfNotNull(l.optLong("rules", l.optLong("rules_count")).takeIf { it > 0 }?.let { "$it rules" },
                    l.optString("updated", l.optString("last_updated")).take(10).takeIf { it.isNotBlank() }?.let { "updated $it" }).joinToString(" · "), l.optBoolean("enabled", true)) { on ->
                    r.run { filters = Repo.adguardSet(id, "filters/enable", JSONObject().put("url", l.optString("url")).put("on", on)) as? JSONObject ?: filters }
                }
            }
            HlButton("Update lists now", small = true) { r.run { Repo.adguardSet(id, "filters/update", JSONObject()); tick++ } }
        }
    }
    GroupLbl("Your own AdGuard rules")
    OutlinedTextField(rule, { rule = it.trim() }, singleLine = true, label = { Text("Domain, e.g. ads.example.com") }, modifier = Modifier.fillMaxWidth())
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        HlButton("Always block", fill = true, enabled = rule.contains('.')) { domain(rule, "block"); rule = "" }
        HlButton("Never block", enabled = rule.contains('.')) { domain(rule, "allow"); rule = "" }
    }
    rules.forEach { ru ->
        ListRow(ru.removePrefix("@@||").removePrefix("||").removeSuffix("^"), if (ru.startsWith("@@")) "never blocked" else if (ru.startsWith("||")) "always blocked" else ru) {
            HlButton("Remove", small = true) { confirm.ask("Remove this rule?") { removeRule(ru) } }
        }
    }
    if (clients.isNotEmpty()) {
        GroupLbl("Devices AdGuard knows")
        clients.take(30).forEach { c ->
            ListRow(c.optString("name").ifBlank { c.optString("ip") }, (c.optJSONArray("ids")?.strings()?.joinToString(", ") ?: c.optString("ip")).ifBlank { c.optString("source") })
        }
    }
    r.error?.let { ErrorFix(it) }
}
