package dev.homelab.phone

import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import org.json.JSONArray
import org.json.JSONObject

/**
 * Email manager (owner 2026-12-07: "add email manager and etc to homelab server"). The server reads your mailboxes over
 * IMAP (agent/mail_manager.py, routes_mail.py): inbox, unread, newsletters, starred, search, read, reply, write,
 * swipe right = archive / left = delete, and Clean up: who fills the inbox, with unsubscribe and archive/delete-all.
 */
@Composable
fun MailScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var accts by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var presets by remember { mutableStateOf(JSONObject()) }
    var loaded by remember { mutableStateOf(false) }
    var acct by rememberSaveable { mutableStateOf("") }
    var tab by rememberSaveable { mutableStateOf("inbox") }
    var folder by rememberSaveable { mutableStateOf("INBOX") }
    var q by rememberSaveable { mutableStateOf("") }
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var senders by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var open by remember { mutableStateOf<JSONObject?>(null) }
    var compose by remember { mutableStateOf<JSONObject?>(null) }
    var adding by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    /** The mailbox and folder of the messages on screen; [acct] is already the next one while its list loads. */
    var shown by remember { mutableStateOf("" to "INBOX") }

    LaunchedEffect(id, tick) {
        r.run {
            try {
                val o = Repo.callAny(id, "GET", "/v1/mail/accounts") as? JSONObject
                accts = o?.optJSONArray("accounts").objects(); presets = o?.optJSONObject("presets") ?: JSONObject()
                if (acct.isBlank() || accts.none { it.optString("id") == acct }) acct = accts.firstOrNull()?.optString("id").orEmpty()
            } finally { loaded = true }
        }
    }
    LaunchedEffect(acct, tab, folder, q, tick) {
        if (acct.isBlank()) return@LaunchedEffect
        if (q.isNotBlank()) delay(400)   // each search goes to the mail provider: not one per letter
        val a = Uri.encode(acct)
        val asked = listOf(acct, tab, folder, q)
        fun current() = asked == listOf(acct, tab, folder, q)   // a slow answer may arrive after a newer one
        r.run {
            if (tab == "cleanup") {
                val found = (Repo.callAny(id, "GET", "/v1/mail/$a/senders?folder=${Uri.encode(folder)}", timeout = 90_000) as? JSONObject)?.optJSONArray("senders").objects()
                if (current()) { senders = found; shown = asked[0] to asked[2] }
            } else {
                val only = if (tab == "unread") "&only=unread" else ""
                val got = (Repo.callAny(id, "GET", "/v1/mail/$a/list?folder=${Uri.encode(folder)}&q=${Uri.encode(q)}&limit=60$only", timeout = 60_000) as? JSONObject)
                    ?.optJSONArray("items").objects()
                if (current()) { shown = asked[0] to asked[2]; items = when (tab) {
                    "news" -> got.filter { it.optString("kind") == "newsletter" }
                    "starred" -> got.filter { it.optBoolean("starred") }
                    "people" -> got.filter { it.optString("kind") == "person" }
                    else -> got
                } }
            }
        }
    }
    fun act(uids: List<Int>, action: String, done: String) {
        val (box, dir) = shown   // message numbers only mean something in their own mailbox
        r.run {
            Repo.callAny(id, "POST", "/v1/mail/${Uri.encode(box)}/act", JSONObject().put("folder", dir).put("uids", JSONArray(uids)).put("action", action), timeout = 90_000)
            msg = done; items = items.filterNot { it.optInt("uid") in uids && action in listOf("archive", "delete") }
            if (open != null && action in listOf("archive", "delete")) open = null
            if (tab == "cleanup") tick++
        }
    }
    fun unsubscribe(u: JSONObject?) {
        if (u == null || u.length() == 0) { msg = "This sender gives no unsubscribe link."; return }
        r.run {
            val res = (Repo.callAny(id, "POST", "/v1/mail/${Uri.encode(shown.first)}/unsubscribe", u, timeout = 40_000) as? JSONObject)?.optString("result").orEmpty()
            if (res.startsWith("open:")) { openUrl(ctx, res.removePrefix("open:")); msg = "Finish on the sender's page." } else msg = "Done: $res."
        }
    }
    BackHandler(enabled = open != null || compose != null || adding) { open = null; compose = null; adding = false }

    Column(Modifier.fillMaxSize()) {
        HlBackHeader(open?.optString("subject")?.ifBlank { null } ?: if (compose != null) "Write" else "Email", {
            when { open != null -> open = null; compose != null -> compose = null; adding -> adding = false; else -> nav.popBackStack() }
        }, kicker = "Server // Email")
        Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            msg?.let { Lbl(it) }
            r.error?.let { ErrorFix(it) }
        }
        when {
            !loaded -> Hint("Opening…")
            adding || accts.isEmpty() -> MailAccountForm(id, presets, r) { ok -> adding = false; if (ok) tick++ }
            compose != null -> MailCompose(compose!!, r) { to, subject, text ->
                r.run {
                    Repo.callAny(id, "POST", "/v1/mail/${Uri.encode(acct)}/send", JSONObject().put("to", to).put("subject", subject).put("text", text)
                        .put("in_reply_to", compose?.optString("message_id").orEmpty()), timeout = 60_000)
                    compose = null; msg = "Sent."
                }
            }
            open != null -> {
                val m = open!!
                Column(Modifier.fillMaxSize().padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Lbl("${m.optString("from")} <${m.optString("addr")}> · ${m.optString("date")}")
                    if (m.optString("to").isNotBlank()) Lbl("To: ${m.optString("to")}")
                    ChipRow {
                        HlChip("↩ Reply", false) {
                            compose = JSONObject().put("to", m.optString("addr")).put("subject", "Re: " + m.optString("subject").removePrefix("Re: "))
                                .put("message_id", m.optString("message_id"))
                                .put("text", "\n\n— ${m.optString("from")} wrote:\n" + m.optString("text").take(3000).lines().joinToString("\n") { "> $it" })
                        }
                        HlChip("Archive", false) { act(listOf(m.optInt("uid")), "archive", "Archived.") }
                        HlChip("Delete", false) { act(listOf(m.optInt("uid")), "delete", "Moved to the bin.") }
                        HlChip("☆ Star", false) { act(listOf(m.optInt("uid")), "star", "Starred.") }
                        HlChip("Mark unread", false) { act(listOf(m.optInt("uid")), "unread", "Marked unread."); open = null }
                        if ((m.optJSONObject("unsubscribe")?.length() ?: 0) > 0) HlChip("Unsubscribe", false) { unsubscribe(m.optJSONObject("unsubscribe")) }
                    }
                    m.optJSONArray("attachments").objects().takeIf { it.isNotEmpty() }?.let { a ->
                        Lbl("📎 " + a.joinToString(", ") { it.optString("name") + " (" + (it.optLong("size") / 1024) + " KB)" })
                    }
                    LazyColumn(Modifier.fillMaxSize()) {
                        item { SelectionContainer { Text(m.optString("text").ifBlank { "(no text in this message)" }, fontSize = 14.sp, lineHeight = 21.sp) } }
                    }
                }
            }
            else -> {
                Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    if (accts.size > 1) ChipRow { accts.forEach { a -> HlChip(a.optString("address"), a.optString("id") == acct) { acct = a.optString("id") } } }
                    ChipRow {
                        listOf("inbox" to "Inbox", "unread" to "Unread", "people" to "People", "news" to "Newsletters", "starred" to "Starred", "cleanup" to "Clean up")
                            .forEach { (k, l) -> HlChip(l, tab == k) { tab = k } }
                        HlButton("✎ Write", small = true) { compose = JSONObject() }
                        HlButton("⟳", small = true) { tick++ }
                        HlButton("＋ Account", small = true) { adding = true }
                    }
                    if (tab != "cleanup") SearchField(q, { q = it }, singleLine = true, label = { Text("Search mail") }, modifier = Modifier.fillMaxWidth())
                    if (r.busy) Lbl("Loading…")
                }
                if (tab == "cleanup") {
                    LazyColumn(contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        item { Hint("Who fills your inbox (last 400 messages). Unsubscribe uses the sender's own link.") }
                        items(senders, key = { it.optString("addr") }) { s ->
                            val uids = (0 until (s.optJSONArray("uids")?.length() ?: 0)).map { s.optJSONArray("uids")!!.optInt(it) }
                            Panel {
                                Text("${s.optString("from")} · ${s.optInt("count")}", fontSize = 14.sp, fontWeight = FontWeight.SemiBold)
                                Lbl(s.optString("addr") + (if (s.optInt("unread") > 0) " · ${s.optInt("unread")} unread" else "") + " · " + s.optString("kind"))
                                ChipRow {
                                    if ((s.optJSONObject("unsubscribe")?.length() ?: 0) > 0) HlChip("Unsubscribe", false) { unsubscribe(s.optJSONObject("unsubscribe")) }
                                    HlChip("Archive all ${uids.size}", false) { act(uids, "archive", "Archived ${uids.size} from ${s.optString("from")}.") }
                                    HlChip("Delete all", false) { act(uids, "delete", "Deleted ${uids.size} from ${s.optString("from")}.") }
                                    HlChip("Mark read", false) { act(uids, "read", "Marked read.") }
                                }
                            }
                        }
                    }
                } else {
                    LazyColumn(contentPadding = PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        if (items.isEmpty() && !r.busy) item { EmptyArt(EmptyKind.MAIL, if (q.isBlank()) "Nothing here" else "No mail matches that") }
                        items(items, key = { it.optInt("uid") }) { m ->
                            val uid = m.optInt("uid")
                            SwipeRow(right = "Archive" to { act(listOf(uid), "archive", "Archived.") }, left = "Delete" to { act(listOf(uid), "delete", "Moved to the bin.") }) {
                                Panel(onClick = {
                                    r.run { open = Repo.callAny(id, "GET", "/v1/mail/${Uri.encode(shown.first)}/msg/$uid?folder=${Uri.encode(shown.second)}", timeout = 60_000) as? JSONObject
                                        items = items.map { if (it.optInt("uid") == uid) JSONObject(it.toString()).put("unread", false) else it } }
                                }) {
                                    Row(verticalAlignment = Alignment.CenterVertically) {
                                        Text((if (m.optBoolean("starred")) "★ " else "") + m.optString("from"), Modifier.weight(1f), fontSize = 14.sp,
                                            fontWeight = if (m.optBoolean("unread")) FontWeight.Bold else FontWeight.Normal, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                        Lbl(AssistantUi.ago(m.optDouble("ts")))
                                    }
                                    Text(m.optString("subject"), fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis,
                                        fontWeight = if (m.optBoolean("unread")) FontWeight.SemiBold else FontWeight.Normal)
                                    if (m.optString("kind") != "person") Lbl(m.optString("kind"))
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun MailAccountForm(id: String, presets: JSONObject, r: Runner, done: (Boolean) -> Unit) {
    var address by remember { mutableStateOf("") }
    var pw by remember { mutableStateOf("") }
    var provider by remember { mutableStateOf("") }
    var imap by remember { mutableStateOf("") }
    var smtp by remember { mutableStateOf("") }
    val guessed = provider.ifBlank {
        val d = address.substringAfter('@', "").lowercase()
        when {
            d in listOf("gmail.com", "googlemail.com") -> "gmail"
            d.startsWith("outlook.") || d.startsWith("hotmail.") || d.startsWith("live.") -> "outlook"
            d in listOf("icloud.com", "me.com", "mac.com") -> "icloud"
            d.startsWith("yahoo.") -> "yahoo"
            d == "sapo.pt" -> "sapo"
            d.isBlank() -> ""
            else -> "other"
        }
    }
    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        GroupLbl("Add a mailbox")
        Hint("The server reads your mail for you (IMAP). Use an app password, not your normal one.")
        OutlinedTextField(address, { address = it.trim() }, singleLine = true, label = { Text("Email address") }, modifier = Modifier.fillMaxWidth())
        ChipRow { listOf("gmail", "outlook", "icloud", "yahoo", "sapo", "other").forEach { p -> HlChip(p, guessed == p) { provider = p } } }
        presets.optJSONObject(guessed)?.optString("help")?.takeIf { it.isNotBlank() }?.let { Lbl("App password: $it") }
        OutlinedTextField(pw, { pw = it }, singleLine = true, visualTransformation = PasswordVisualTransformation(),
            label = { Text("App password") }, modifier = Modifier.fillMaxWidth())
        if (guessed == "other") {
            OutlinedTextField(imap, { imap = it.trim() }, singleLine = true, label = { Text("IMAP server (imap.example.com)") }, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(smtp, { smtp = it.trim() }, singleLine = true, label = { Text("SMTP server (to send)") }, modifier = Modifier.fillMaxWidth())
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton(if (r.busy) "Checking…" else "Connect", enabled = address.contains('@') && pw.isNotBlank() && !r.busy) {
                r.run {
                    Repo.callAny(id, "POST", "/v1/mail/accounts", JSONObject().put("address", address).put("password", pw).put("provider", guessed)
                        .put("imap", imap).put("smtp", smtp), timeout = 60_000)
                    done(true)
                }
            }
            HlButton("Cancel", small = true) { done(false) }
        }
    }
}

@Composable
private fun MailCompose(start: JSONObject, r: Runner, send: (String, String, String) -> Unit) {
    var to by remember { mutableStateOf(start.optString("to")) }
    var subject by remember { mutableStateOf(start.optString("subject")) }
    var text by remember { mutableStateOf(start.optString("text")) }
    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedTextField(to, { to = it }, singleLine = true, label = { Text("To") }, modifier = Modifier.fillMaxWidth())
        OutlinedTextField(subject, { subject = it }, singleLine = true, label = { Text("Subject") }, modifier = Modifier.fillMaxWidth())
        OutlinedTextField(text, { text = it }, label = { Text("Message") }, modifier = Modifier.fillMaxWidth().heightIn(min = 220.dp))
        HlButton(if (r.busy) "Sending…" else "Send", enabled = to.contains('@') && !r.busy) { send(to.trim(), subject, text) }
    }
}
