package dev.homelab.phone

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.print.PrintAttributes
import android.print.PrintManager
import android.view.WindowManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File

/** No screenshots and no Recents preview while a page shows secrets. */
@Composable
internal fun SecretScreen() {
    val ctx = LocalContext.current
    DisposableEffect(Unit) {
        val w = (ctx as? android.app.Activity)?.window
        w?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        onDispose { w?.clearFlags(WindowManager.LayoutParams.FLAG_SECURE) }
    }
}

@Composable
private fun Secret(value: String, label: String, onChange: (String) -> Unit) {
    var show by remember { mutableStateOf(false) }
    OutlinedTextField(value, onChange, singleLine = true, label = { Text(label) }, modifier = Modifier.fillMaxWidth(),
        visualTransformation = if (show) VisualTransformation.None else PasswordVisualTransformation(),
        trailingIcon = { Text(if (show) "Hide" else "Show", fontSize = 12.sp, color = ThemeState.palette.acc, modifier = Modifier.clickable { show = !show }.padding(10.dp)) })
}

/** Opens (or makes) the vault: the same page for Passwords and 2FA codes. */
@Composable
internal fun VaultGate(id: String) {
    SecretScreen()
    val ctx = LocalContext.current
    val r = rememberRunner()
    var blob by remember { mutableStateOf<JSONObject?>(null) }
    var loaded by remember { mutableStateOf(false) }
    var pw by remember { mutableStateOf("") }
    var pw2 by remember { mutableStateOf("") }
    var code by remember { mutableStateOf<String?>(null) }
    var fresh by remember { mutableStateOf(false) }
    fun enter(pass: String) = r.run { VaultSession.unlock(ctx.applicationContext, id, pass); VaultOffer.typed = if (BioLock.supported(ctx) && !BioLock.enabled(ctx, id, "vault")) pass else null }
    fun finger() = BioLock.unlock(ctx, id, "vault") { p, e -> if (p != null) enter(p) else if (e != null) r.error = e }
    LaunchedEffect(id) {
        blob = VaultStore.load(ctx, id); loaded = true
        if (blob?.has("salt") == true && BioLock.enabled(ctx, id, "vault")) finger()
    }
    Column(Modifier.fillMaxWidth().imePadding().padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        when {
            !loaded -> Hint("Opening…")
            blob == null -> Hint("The server does not answer, and this phone has no copy of the vault yet. Try again when it is reachable.")
            blob?.has("salt") != true || fresh -> {
                Hint("Choose a passphrase for your vault. It never leaves this phone; the server only stores what it encrypts. Nobody can reset it, so make the recovery sheet afterwards.")
                Secret(pw, "Passphrase") { pw = it }
                Secret(pw2, "The same passphrase again") { pw2 = it }
                HlButton(if (r.busy) "Making it…" else "Create vault", fill = true, enabled = !r.busy) {
                    val p = pw
                    r.run {
                        check(p.length >= 10) { "Use at least 10 characters. A few random words work well." }
                        check(p == pw2) { "The two passphrases are different." }
                        BioLock.forget(ctx, id, "vault")
                        VaultSession.create(ctx.applicationContext, id, p)
                        if (BioLock.supported(ctx)) VaultOffer.typed = p
                    }
                }
            }
            code != null -> {
                OutlinedTextField(code!!, { code = it }, label = { Text("Recovery code from the printed sheet") }, modifier = Modifier.fillMaxWidth())
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton(if (r.busy) "Opening…" else "Open", fill = true, enabled = !r.busy) { val c = code!!; r.run { VaultSession.unlockWithCode(ctx.applicationContext, id, c) } }
                    HlButton("Back") { code = null; r.error = null }
                }
            }
            else -> {
                if (blob?.optBoolean("offline") == true) Hint("Using the copy on this phone.")
                Secret(pw, "Vault passphrase") { pw = it }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton(if (r.busy) "Opening…" else "Unlock", fill = true, enabled = pw.isNotEmpty() && !r.busy) { enter(pw) }
                    if (BioLock.enabled(ctx, id, "vault")) HlButton("Fingerprint", enabled = !r.busy) { finger() }
                }
                if (blob?.has("recovery") == true) HlButton("I forgot the passphrase", small = true) { code = "" }
                // an encrypted "[]" is always 18 bytes: there is nothing in it to lose
                if (blob?.optString("ciphertext")?.let { runCatching { it.unb64().size }.getOrNull() } == 18) HlButton("This vault is empty: start again with a new passphrase", small = true) { fresh = true; pw = ""; r.error = null }
            }
        }
        r.error?.let { Text(it, fontSize = 13.sp, color = Bad) }
    }
}

/** The passphrase that was just typed, only until "open with your fingerprint?" is answered. */
internal object VaultOffer { var typed by mutableStateOf<String?>(null) }

@Composable
internal fun FingerOffer(id: String) {
    val ctx = LocalContext.current
    val typed = VaultOffer.typed ?: return
    Panel {
        Text("Open the vault with your fingerprint from now on? Suggestions in other apps use it too.", fontSize = 13.sp)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton("Yes", small = true, fill = true) { BioLock.enroll(ctx, id, typed, "vault") { VaultOffer.typed = null } }
            HlButton("No", small = true) { VaultOffer.typed = null }
        }
    }
}

@Composable
fun VaultScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val scope = rememberCoroutineScope()
    val open = VaultSession.get(id)
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Passwords", { nav.popBackStack() }, kicker = "Vault // Passwords")
        if (open == null) { VaultGate(id); return@Column }
        SecretScreen()
        var q by remember { mutableStateOf("") }
        var edit by remember { mutableStateOf<VaultEntry?>(null) }
        var shown by remember { mutableStateOf<String?>(null) }
        var more by rememberSaveable { mutableStateOf(false) }
        var msg by remember { mutableStateOf<String?>(null) }
        var leaks by remember { mutableStateOf<Map<String, Int>>(emptyMap()) }
        var onlyBad by remember { mutableStateOf(false) }
        LaunchedEffect(id) { runCatching { VaultSession.sync(ctx.applicationContext, id) } }
        fun save(done: String, e: (List<VaultEntry>) -> List<VaultEntry>) = r.run {
            msg = if (VaultSession.change(ctx.applicationContext, id, edit = e)) done else "$done It goes to the server when it is reachable."
        }
        val all = open.entries
        val audit = remember(all) { securityAudit(all.filter { it.kind == "login" }) }
        val bad = all.filter { it.id in audit.reused || it.id in audit.weak || (leaks[it.id] ?: 0) > 0 }
        val e0 = edit
        if (e0 != null) {
            EntryForm(e0, isNew = all.none { it.id == e0.id }, onCancel = { edit = null }, onDelete = { save("Deleted ${e0.title}.") { l -> l.filterNot { it.id == e0.id } }; edit = null }) { n ->
                save("Saved ${n.title}.") { l -> if (l.any { it.id == n.id }) l.map { if (it.id == n.id) n else it } else l + n }; edit = null
            }
            return@Column
        }
        LazyColumn(Modifier.fillMaxSize(), contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            item("top") {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    FingerOffer(id)
                    AutofillCard()
                    ChipRow {
                        HlButton("＋ Login", small = true, fill = true) { edit = VaultEntry(newId(), "", "", "") }
                        HlButton("＋ Card", small = true) { edit = VaultEntry(newId(), "", "", "", kind = "card") }
                        HlButton("＋ Note", small = true) { edit = VaultEntry(newId(), "", "", "", kind = "note") }
                        HlButton("🔒 Lock", small = true) { VaultSession.lock() }
                    }
                    msg?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.mute) }
                    r.error?.let { ErrorFix(it) }
                    if (all.isNotEmpty()) Panel(onClick = { onlyBad = !onlyBad }) {
                        Text(if (bad.isEmpty()) "No problems found" else "${bad.size} to fix", fontWeight = FontWeight.SemiBold, color = if (bad.isEmpty()) ThemeState.palette.text else Warn)
                        Text(listOf("${leaks.count { it.value > 0 }} leaked", "${audit.reused.size} reused", "${audit.weak.size} weak").joinToString(", ") + if (bad.isEmpty()) "" else if (onlyBad) " · showing only these" else " · tap to see them", fontSize = 12.sp, color = ThemeState.palette.mute)
                        HlButton(if (r.busy) "Working…" else "Check for leaked passwords", small = true, enabled = !r.busy) {
                            r.run { leaks = LeakCheck.run(all); msg = "Leak check done: ${leaks.count { it.value > 0 }} of ${leaks.size} found in known leaks." }
                        }
                    }
                    if (all.size > 5) SearchField(q, { q = it }, singleLine = true, label = { Text("Find") }, modifier = Modifier.fillMaxWidth())
                }
            }
            val list = (if (onlyBad) bad else all).filter { q.isBlank() || "${it.title} ${it.username} ${it.domain}".contains(q, true) }.sortedBy { it.title.lowercase() }
            items(list, key = { it.id }) { e ->
                Panel(onClick = { shown = if (shown == e.id) null else e.id }) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(e.title, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            val sub = when (e.kind) { "card" -> "Card •••• " + e.cardNumber.filter { it.isDigit() }.takeLast(4); "note" -> "Private note"; else -> e.username.ifBlank { e.domain } }
                            Text(sub, fontSize = 12.sp, color = ThemeState.palette.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            val w = listOfNotNull(leaks[e.id]?.takeIf { it > 0 }?.let { "leaked" }, "reused".takeIf { e.id in audit.reused }, "weak".takeIf { e.id in audit.weak })
                            if (w.isNotEmpty()) Text(w.joinToString(", "), fontSize = 12.sp, color = Warn)
                        }
                        if (e.kind == "login" && e.password.isNotEmpty()) HlButton("Copy", small = true) { SecretClip.copy(ctx, "Password", e.password); msg = "Password copied. It leaves the clipboard after 30 seconds." }
                    }
                    if (shown == e.id) {
                        fun line(l: String, v: String) = l to v
                        val lines = if (e.kind == "card") listOf(line("Number", e.cardNumber), line("Expires", e.cardExpiry), line("Code", e.cardCode), line("Name", e.username), line("Note", e.note))
                            else listOf(line("Account", e.username), line("Password", e.password), line("Website", e.domain), line("Apps", e.apps.joinToString { it.substringBefore('|') }), line("Note", e.note))
                        lines.filter { it.second.isNotBlank() }.forEach { (l, v) ->
                            Row(Modifier.fillMaxWidth().clickable { SecretClip.copy(ctx, l, v); msg = "$l copied." }.padding(vertical = 4.dp)) {
                                Text(l, fontSize = 12.sp, color = ThemeState.palette.mute, modifier = Modifier.weight(.3f))
                                Text(v, fontSize = 13.sp, fontFamily = if (l in setOf("Password", "Number", "Code")) FontFamily.Monospace else FontFamily.Default, modifier = Modifier.weight(.7f))
                            }
                        }
                        HlButton("Edit", small = true) { edit = e }
                    }
                }
            }
            if (all.isEmpty()) item("none") { Hint("Nothing saved yet. Add a login, or bring your passwords in from another app below.") }
            item("more") {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton(if (more || all.isEmpty()) "Import and recovery" else "Import and recovery ▾", small = true) { more = !more }
                    if (more || all.isEmpty()) {
                        ImportPanel { new -> val add = onlyNew(all, new)
                            if (add.isEmpty()) msg = "Nothing new in that file: all ${new.size} logins are already here." else save("Added ${add.size} logins" + (if (new.size > add.size) ", ${new.size - add.size} were already here." else ".") + " Delete the export file now: anyone can read it.") { l -> l + onlyNew(l, add) } }
                        Panel {
                            Text("Recovery sheet", fontWeight = FontWeight.SemiBold)
                            Text("A page to print and keep safe. Its code opens the vault when you forget the passphrase. A new sheet makes the old one useless.", fontSize = 12.sp, color = ThemeState.palette.mute)
                            HlButton(if (r.busy) "Working…" else "Make and print it", small = true, enabled = !r.busy) {
                                val act = ctx
                                scope.launch {
                                    runCatching { val c = VaultSession.newCode(); val sent = VaultSession.makeRecovery(ctx.applicationContext, id, c); RecoverySheet.print(act, c); sent }
                                        .onSuccess { msg = if (it) "Print it, or save it as a PDF somewhere safe." else "The sheet works once the server has been reached again." }.onFailure { r.error = it.message }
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
private fun AutofillCard() {
    val ctx = LocalContext.current
    if (!AutofillSetup.supported(ctx)) return
    var on by remember { mutableStateOf(AutofillSetup.on(ctx)) }
    val owner = androidx.lifecycle.compose.LocalLifecycleOwner.current
    DisposableEffect(owner) {      // coming back from the phone's settings
        val o = androidx.lifecycle.LifecycleEventObserver { _, ev -> if (ev == androidx.lifecycle.Lifecycle.Event.ON_RESUME) on = AutofillSetup.on(ctx) }
        owner.lifecycle.addObserver(o); onDispose { owner.lifecycle.removeObserver(o) }
    }
    if (on) { Lbl("Suggestions are on in apps and browsers"); return }
    Panel {
        Text("Suggest passwords in apps and websites", fontWeight = FontWeight.SemiBold)
        Text("Choose Homelab as the phone's password service, in place of Samsung Pass or Google. In Chrome, also turn on Settings > Autofill services > Autofill using another service.", fontSize = 12.sp, color = ThemeState.palette.mute)
        HlButton("Turn on", small = true, fill = true) { AutofillSetup.choose(ctx) }
    }
}

@Composable
private fun EntryForm(e: VaultEntry, isNew: Boolean, onCancel: () -> Unit, onDelete: () -> Unit, onSave: (VaultEntry) -> Unit) {
    var title by remember { mutableStateOf(e.title) }; var user by remember { mutableStateOf(e.username) }
    var pw by remember { mutableStateOf(e.password) }; var site by remember { mutableStateOf(e.domain) }; var note by remember { mutableStateOf(e.note) }
    var num by remember { mutableStateOf(e.cardNumber) }; var exp by remember { mutableStateOf(e.cardExpiry) }; var cvc by remember { mutableStateOf(e.cardCode) }
    var apps by remember { mutableStateOf(e.apps) }
    var err by remember { mutableStateOf<String?>(null) }; var sure by remember { mutableStateOf(false) }
    @Composable fun field(v: String, l: String, one: Boolean = true, set: (String) -> Unit) = OutlinedTextField(v, set, singleLine = one, label = { Text(l) }, modifier = Modifier.fillMaxWidth())
    androidx.activity.compose.BackHandler { onCancel() }
    LazyColumn(Modifier.fillMaxSize().imePadding(), contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp)) {
        item {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                field(title, "Name") { title = it }
                when (e.kind) {
                    "card" -> { Secret(num, "Card number") { num = it }; field(exp, "Expires (MM/YY)") { exp = it }; Secret(cvc, "Security code") { cvc = it }; field(user, "Name on the card") { user = it } }
                    "note" -> {}
                    else -> {
                        field(site, "Website (e.g. github.com)") { site = it }; field(user, "Account or e-mail") { user = it }; AliasRow(site) { user = it }; Secret(pw, "Password") { pw = it }
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            HlButton("Make a strong one", small = true) { pw = generatePassword() }
                            if (pw.isNotEmpty()) Lbl(passwordStrength(pw))
                        }
                        apps.forEach { a -> Row(verticalAlignment = Alignment.CenterVertically) { Text("App: " + a.substringBefore('|'), fontSize = 12.sp, modifier = Modifier.weight(1f)); HlButton("Unlink", small = true) { apps = apps - a } } }
                    }
                }
                field(note, if (e.kind == "note") "Text" else "Note", one = false) { note = it }
                err?.let { Text(it, fontSize = 12.sp, color = Bad) }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    HlButton("Save", fill = true) {
                        val now = System.currentTimeMillis() / 1000
                        val domain = cleanDomain(site)
                        if (title.isBlank() && domain.isBlank()) { err = "Give it a name."; return@HlButton }
                        if (e.kind == "login" && pw.isEmpty() && e.totpSecret.isEmpty()) { err = "Type a password."; return@HlButton }
                        onSave(e.copy(title = title.trim().ifBlank { domain }, username = user.trim(), password = pw, domain = domain, note = note, cardNumber = num.trim(), cardExpiry = exp.trim(), cardCode = cvc.trim(), apps = apps,
                            created = if (e.created == 0L) now else e.created, passwordChanged = if (pw != e.password || e.passwordChanged == 0L) now else e.passwordChanged))
                    }
                    HlButton("Cancel") { onCancel() }
                    if (!isNew) HlButton(if (sure) "Really delete" else "Delete", color = Bad) { if (sure) onDelete() else sure = true }
                }
                if (sure && e.totpSecret.isNotEmpty()) Text("This login also holds its 2FA key. Turn 2FA off on the site first.", fontSize = 12.sp, color = Bad)
            }
        }
    }
}

/** 2026-12-19 (owner's pick): another e-mail address for every site, so a leak shows who leaked it. Off until an address is given. */
@Composable
private fun AliasRow(site: String, use: (String) -> Unit) {
    val sp = LocalContext.current.getSharedPreferences("vault_alias", android.content.Context.MODE_PRIVATE)
    var base by remember { mutableStateOf(sp.getString("base", "").orEmpty()) }
    var setting by remember { mutableStateOf(false) }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        HlButton("Make an alias for this site", small = true) { val a = makeAlias(base, site); if (a == null) setting = true else use(a) }
        if (base.isNotBlank()) HlButton("Change", small = true) { setting = !setting }
    }
    if (setting) {
        OutlinedTextField(base, { base = it.trim(); sp.edit().putString("base", base).apply() }, singleLine = true, label = { Text("Your address, or @yourdomain") }, modifier = Modifier.fillMaxWidth())
        Text("you@gmail.com makes you+github-x7k2@gmail.com (Gmail, Outlook, Proton, iCloud and Fastmail deliver that to you). With a domain of your own type @yourdomain and turn on its catch-all first.", fontSize = 12.sp)
        if (site.isBlank()) Text("Type the website first.", fontSize = 12.sp)
    }
}

// ---------------------------------------------------------------------------- leak check, import, recovery sheet, QR

/** Have I Been Pwned, "Pwned Passwords": only the first 5 characters of each password's hash leave the phone, padded answers. */
internal object LeakCheck {
    suspend fun run(all: List<VaultEntry>): Map<String, Int> = withContext(Dispatchers.IO) {
        val answers = HashMap<String, String>()
        all.filter { it.kind == "login" && it.password.isNotEmpty() }.associate { e ->
            val (head, rest) = leakKey(e.password)
            e.id to leakCount(answers.getOrPut(head) { ask(head) }, rest)
        }
    }
    private fun ask(head: String): String {
        val c = java.net.URL("https://api.pwnedpasswords.com/range/$head").openConnection() as java.net.HttpURLConnection
        try {
            c.connectTimeout = 10_000; c.readTimeout = 15_000
            c.setRequestProperty("Add-Padding", "true"); c.setRequestProperty("User-Agent", "password-check")
            check(c.responseCode == 200) { "The leak check did not answer (${c.responseCode}). Try again later." }
            return c.inputStream.bufferedReader().use { it.readText() }
        } finally { c.disconnect() }
    }
}

@Composable
private fun ImportPanel(onLogins: (List<VaultEntry>) -> Unit) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var samsung by remember { mutableStateOf<String?>(null) }
    var pw by remember { mutableStateOf("") }
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) r.run {
            val text = withContext(Dispatchers.IO) { ctx.contentResolver.openInputStream(uri)?.use { s -> s.readBytes().also { check(it.size < 20_000_000) { "That file is too big for a password export." } }.toString(Charsets.UTF_8) } } ?: error("The file could not be read.")
            val list = importCsv(text, System.currentTimeMillis() / 1000)
            if (list.isNotEmpty()) onLogins(list)
            else if (Regex("[A-Za-z0-9+/=\\s]{80,}").matches(text.trim())) samsung = text
            else error("No passwords found in that file. Export them as CSV, or as a .spass file from Samsung Pass.")
        }
    }
    Panel {
        Text("Bring passwords in", fontWeight = FontWeight.SemiBold)
        Text("Export them in Google Password Manager, Samsung Pass, Bitwarden, 1Password or Firefox, then open the file here.", fontSize = 12.sp, color = ThemeState.palette.mute)
        if (samsung == null) HlButton(if (r.busy) "Reading…" else "Open the export file", small = true, enabled = !r.busy) { pick.launch(arrayOf("*/*")) }
        else {
            Secret(pw, "The password you chose for the Samsung export") { pw = it }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton(if (r.busy) "Reading…" else "Open", small = true, fill = true, enabled = !r.busy) {
                    val f = samsung!!; val p = pw.toCharArray()
                    r.run { val l = withContext(Dispatchers.Default) { importSamsung(f, p, System.currentTimeMillis() / 1000) }; check(l.isNotEmpty()) { "No logins found in that export." }; samsung = null; pw = ""; onLogins(l) }
                }
                HlButton("Cancel", small = true) { samsung = null; pw = "" }
            }
        }
        r.error?.let { Text(it, fontSize = 12.sp, color = Bad) }
    }
}

internal object RecoverySheet {
    fun html(code: String, date: String) = """<html><head><meta charset="utf-8"><style>body{font-family:sans-serif;margin:40px;color:#111}h1{font-size:24px}
.c{font:700 26px monospace;border:2px solid #111;padding:18px;text-align:center;margin:24px 0;letter-spacing:1px}li{margin:8px 0}.l{border-bottom:1px solid #111;height:34px;margin:10px 0 24px}</style></head><body>
<h1>Homelab vault: recovery sheet</h1><p>Made on $date. Anyone with this page and your server or phone can open your passwords: keep it like a passport.</p>
<div class="c">$code</div><ol><li>In the Homelab app open Server &gt; Manager &gt; Vault.</li><li>Tap "I forgot the passphrase" and type the code above. Dashes don't matter.</li><li>Your passwords open. Copy or export what you need.</li></ol>
<p>Passphrase, only if you want to write it down by hand:</p><div class="l"></div><p>Where the backup of the vault is (server, disk):</p><div class="l"></div></body></html>"""

    fun print(ctx: Context, code: String) {
        val web = android.webkit.WebView(ctx)
        web.webViewClient = object : android.webkit.WebViewClient() {
            override fun onPageFinished(view: android.webkit.WebView, url: String?) {
                val pm = ctx.getSystemService(Context.PRINT_SERVICE) as PrintManager
                pm.print("Homelab recovery sheet", view.createPrintDocumentAdapter("homelab-recovery-sheet"), PrintAttributes.Builder().build())
                keep = null
            }
        }
        keep = web
        web.loadDataWithBaseURL(null, html(code, java.text.SimpleDateFormat("d MMMM yyyy", java.util.Locale.getDefault()).format(java.util.Date())), "text/html", "utf-8", null)
    }
    private var keep: android.webkit.WebView? = null      // until the page has been handed to the printer
}

internal class QrScan(val camera: () -> Unit, val picture: () -> Unit)

/** Reads a QR code from a photo taken now, or from a picture / screenshot. The photo is deleted right after reading. */
@Composable
internal fun rememberQrScan(onResult: (String?, String?) -> Unit): QrScan {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val shot = remember { File(File(ctx.cacheDir, "open").apply { mkdirs() }, "qr-scan.jpg") }
    fun read(uri: Uri, delete: Boolean) = scope.launch {
        val t = withContext(Dispatchers.IO) { runCatching { QrRead.from(ctx, uri) }.getOrNull().also { if (delete) shot.delete() } }
        onResult(t, if (t == null) "No QR code found in that picture. Hold the phone closer and keep it sharp." else null)
    }
    val take = rememberLauncherForActivityResult(ActivityResultContracts.TakePicture()) { ok -> if (ok) read(Uri.fromFile(shot), true) else shot.delete() }
    fun shoot() = runCatching { take.launch(androidx.core.content.FileProvider.getUriForFile(ctx, ctx.packageName + ".files", shot)) }.onFailure { onResult(null, "No camera app answered.") }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok -> if (ok) shoot() else onResult(null, "Allow the camera to scan, or choose a picture.") }
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { u -> if (u != null) read(u, false) }
    return QrScan({ if (ctx.checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) shoot() else ask.launch(Manifest.permission.CAMERA) }, { pick.launch("image/*") })
}

internal object QrRead {
    fun from(ctx: Context, uri: Uri): String? {
        fun open() = ctx.contentResolver.openInputStream(uri)
        val size = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        open()?.use { BitmapFactory.decodeStream(it, null, size) }
        for (side in intArrayOf(1600, 900, 2600)) {        // a small code in a big photo needs detail, a blurry one reads better small
            val o = BitmapFactory.Options(); o.inSampleSize = 1
            while (maxOf(size.outWidth, size.outHeight) / o.inSampleSize > side * 1.5) o.inSampleSize *= 2
            val b = open()?.use { BitmapFactory.decodeStream(it, null, o) } ?: continue
            read(b)?.let { return it }
        }
        return null
    }
    fun read(b: Bitmap): String? {
        val px = IntArray(b.width * b.height).also { b.getPixels(it, 0, b.width, 0, 0, b.width, b.height) }
        return text(b.width, b.height, px)
    }
    fun text(w: Int, h: Int, px: IntArray): String? {
        val src = com.google.zxing.RGBLuminanceSource(w, h, px)
        val hints = mapOf(com.google.zxing.DecodeHintType.TRY_HARDER to true)
        return listOf(src, src.invert()).firstNotNullOfOrNull { s ->
            runCatching { com.google.zxing.qrcode.QRCodeReader().decode(com.google.zxing.BinaryBitmap(com.google.zxing.common.HybridBinarizer(s)), hints).text }.getOrNull()
        }
    }
}
