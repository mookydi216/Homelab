package dev.homelab.phone

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONArray
import org.json.JSONObject

/*
 * Review 2, #16 (2026-11-22): ask for an account, and a three-screen welcome for a new account.
 * Asking: name + password + what you would like; a manager approves it (with the access they choose) or turns it down.
 */

private val P get() = ThemeState.palette

private val WANT = listOf("watch" to "Films & series", "music" to "Music", "books" to "Books & manga", "photos" to "Photos & files",
    "ai" to "AI chat", "notes" to "Notes")

@Composable
fun AskAccountScreen(id: String, nav: NavHostController) {
    val r = rememberRunner()
    var name by remember { mutableStateOf("") }
    var pw by remember { mutableStateOf("") }
    var want by remember { mutableStateOf(setOf("watch", "music", "books")) }
    var note by remember { mutableStateOf("") }
    var done by remember { mutableStateOf<String?>(null) }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Ask for an account", { nav.popBackStack() }, kicker = "A manager approves it")
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (done != null) {
                EmptyState("Asked", done!!, "Back to sign in") { nav.popBackStack() }
                return@Column
            }
            Lbl("Choose a name and a password. You can sign in as soon as a manager says yes.")
            OutlinedTextField(name, { name = it }, label = { Text("Account name") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(pw, { pw = it }, label = { Text("Password (6+ characters)") }, singleLine = true,
                visualTransformation = PasswordVisualTransformation(), modifier = Modifier.fillMaxWidth())
            GroupLbl("I would like")
            WANT.chunked(2).forEach { pair ->
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    pair.forEach { (k, l) -> HlChip((if (k in want) "✓ " else "") + l, k in want) { want = if (k in want) want - k else want + k } }
                }
            }
            OutlinedTextField(note, { note = it }, label = { Text("A note for the manager (optional)") }, modifier = Modifier.fillMaxWidth())
            HlButton(if (r.busy) "Sending…" else "Ask", Modifier.fillMaxWidth(), fill = true, enabled = !r.busy && name.isNotBlank() && pw.length >= 6) {
                r.run {
                    val res = Repo.profileRequest(id, JSONObject().put("name", name.trim()).put("password", pw)
                        .put("want", JSONArray(want.toList())).put("note", note))
                    done = res?.optString("message").orEmpty().ifBlank { "A manager will look at it soon." }
                }
            }
            r.error?.let { ErrorFix(it, 13.sp) }
        }
    }
}

/** Manager › Accounts: requests waiting for a yes or no (shown above the accounts). */
@Composable
fun AccountRequests(id: String, onChanged: () -> Unit) {
    val r = rememberRunner()
    var items by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var tick by remember { mutableIntStateOf(0) }
    androidx.compose.runtime.LaunchedEffect(id, tick) { runCatching { items = Repo.profileRequests(id)?.optJSONArray("items").objects() } }
    if (items.isEmpty()) return
    GroupLbl("Waiting for you")
    items.forEach { q ->
        var want by remember(q.optString("name")) { mutableStateOf(q.optJSONArray("want").strings().toSet()) }
        Panel {
            PanelHead(q.optString("name"), "ASKS", Warn, small = true)
            q.optString("note").takeIf { it.isNotBlank() }?.let { Text("“$it”", fontSize = 13.sp, color = P.text) }
            Lbl("Tap to change what they get:")
            Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                WANT.forEach { (k, l) -> HlChip((if (k in want) "✓ " else "") + l, k in want) { want = if (k in want) want - k else want + k } }
            }
            Spacer(Modifier.height(6.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton("Approve", fill = true) {
                    r.run {
                        val perms = (setOf("view") + want.flatMap { w -> when (w) { "watch", "music" -> listOf("stream"); "books" -> listOf("books")
                            "photos" -> listOf("cloud", "media"); "ai" -> listOf("ai_local"); "notes" -> listOf("notes"); else -> emptyList() } }).toList()
                        val off = buildList { if ("watch" !in want) addAll(listOf("movies", "series", "anime")); if ("music" !in want) add("music") }
                        Repo.profileRequestDecide(id, q.optString("name"), JSONObject().put("approve", true).put("perms", JSONArray(perms)).put("media_off", JSONArray(off)))
                        tick++; onChanged()
                    }
                }
                HlButton("Turn down", color = Bad) { r.run { Repo.profileRequestDecide(id, q.optString("name"), JSONObject().put("approve", false)); tick++ } }
            }
        }
    }
    r.error?.let { ErrorFix(it) }
}

/** Three cards after an account's first sign-in: what Watch, Read and Files hold for THIS account. */
object Welcome {
    private fun sp() = Repo.app.getSharedPreferences("welcome", android.content.Context.MODE_PRIVATE)
    fun seen(id: String, name: String) = sp().getBoolean("$id|$name", false)
    fun mark(id: String, name: String) = sp().edit().putBoolean("$id|$name", true).apply()
}

@Composable
fun WelcomeScreen(id: String, nav: NavHostController) {
    val perms = Access.perms(id) ?: emptySet()
    val cards = buildList {
        if ("movies" in perms || "series" in perms) add(Triple(PIco.MOVIES, "Watch", "Films and series from the family server - pick up where you stopped, on the phone or the TV."))
        if ("books" in perms) add(Triple(PIco.BOOKS, "Read", "Books, audiobooks and manga. Your place is remembered on every device."))
        if ("music" in perms) add(Triple(PIco.MUSIC, "Music", "Your music and your own playlists."))
        if ("cloud" in perms) add(Triple(PIco.FOLDER, "Files", "Your private cloud: photos and files, backed up at home."))
        if (isEmpty()) add(Triple(PIco.BASE, "Welcome", "A manager can switch on more for this account any time."))
    }.take(3)
    var page by remember { mutableIntStateOf(0) }
    val (icon, title, text) = cards[page.coerceAtMost(cards.size - 1)]
    fun finish() { Welcome.mark(id, Repo.profileName[id].orEmpty()); nav.popBackStack() }
    Column(Modifier.fillMaxSize().padding(24.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
        Box(Modifier.size(110.dp).clip(RoundedCornerShape(34.dp)).background(P.acc.copy(alpha = 0.18f)), contentAlignment = Alignment.Center) {
            LineIcon(icon, P.acc, 52.dp, box = 24f)
        }
        Spacer(Modifier.height(24.dp))
        Text(title, fontSize = 28.sp, lineHeight = 34.sp, fontWeight = FontWeight.Bold, color = P.text)
        Spacer(Modifier.height(10.dp))
        Text(text, fontSize = 15.sp, color = P.mute, textAlign = TextAlign.Center)
        Spacer(Modifier.height(24.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            cards.indices.forEach { i -> Box(Modifier.size(if (i == page) 10.dp else 8.dp).clip(RoundedCornerShape(50)).background(if (i == page) P.acc else P.fill)) }
        }
        Spacer(Modifier.height(28.dp))
        HlButton(if (page < cards.size - 1) "Next" else "Start", fill = true) { if (page < cards.size - 1) page++ else finish() }
        androidx.compose.material3.TextButton(onClick = { finish() }) { Text("Skip") }
    }
}
