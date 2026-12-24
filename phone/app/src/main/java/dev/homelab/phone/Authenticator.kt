package dev.homelab.phone

import android.content.ClipData
import android.content.ClipDescription
import android.content.ClipboardManager
import android.os.Build
import android.os.PersistableBundle
import androidx.compose.foundation.clickable
import androidx.compose.foundation.background
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay

/** A setup link that arrived from outside (a QR scanned with the phone camera opens otpauth://...). */
internal object OtpIntake { @Volatile var pending: String? = null }

/**
 * 2026-12-07 (owner: "make the homelab app work as a 2FA authenticator app"). Codes for every account that has a 2FA
 * key in the password vault (same encrypted vault, synced through the server, kept on this phone too so it works
 * offline). Add one by scanning the site's QR with the phone's camera (it opens here), pasting its setup link, or
 * typing the key. Tap a code to copy it (marked sensitive, cleared from the clipboard after 30 s).
 */
@Composable
fun AuthenticatorScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val open = VaultSession.get(id)
    val entries = open?.entries.orEmpty()
    var q by remember { mutableStateOf("") }
    var adding by remember { mutableStateOf(OtpIntake.pending) }
    var msg by remember { mutableStateOf<String?>(null) }
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    fun save(done: String?, edit: (List<VaultEntry>) -> List<VaultEntry>) = r.run {
        val sent = VaultSession.change(ctx, id, edit = edit)
        msg = if (sent) done else "Saved on this phone; it goes to the server when it is reachable."
    }

    LaunchedEffect(open != null) { while (VaultSession.get(id) != null) { now = System.currentTimeMillis(); delay(1000) } }   // only ticks while open

    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Authenticator", { nav.popBackStack() }, kicker = "Vault // 2FA codes")
        if (open == null) { VaultGate(id); return@Column }
        SecretScreen()
        Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            FingerOffer(id)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton("＋ Add account", small = true) { adding = adding ?: "" }
                HlButton("🔒 Lock", small = true) { VaultSession.lock() }
            }
            if (entries.count { it.totpSecret.isNotBlank() } > 6)
                SearchField(q, { q = it }, singleLine = true, label = { Text("Find an account") }, modifier = Modifier.fillMaxWidth())
            msg?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.mute) }
            r.error?.let { ErrorFix(it) }
        }
        if (adding != null) AddOtp(adding!!, entries, onCancel = { adding = null; OtpIntake.pending = null }) { new ->
            adding = null; OtpIntake.pending = null
            save(if (new.size == 1) "Added ${new[0].title}." else "Added ${new.size} accounts.") { addCodes(it, new) }
        }
        run {
            val shown = entries.filter { it.totpSecret.isNotBlank() }
                .filter { q.isBlank() || (it.title + " " + it.username + " " + it.domain).contains(q, true) }
                .sortedBy { it.title.lowercase() }
            if (shown.isEmpty() && adding == null) Hint("No 2FA accounts yet. On the site, choose \"authenticator app\", then tap Add account and scan its QR code.")
            LazyColumn(Modifier.fillMaxSize(), contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)) {
                items(shown, key = { it.id }) { e ->
                    val sec = now / 1000
                    val left = e.totpPeriod - (sec % e.totpPeriod)
                    val code = runCatching { e.code(sec) }.getOrDefault("------")
                    Panel(onClick = {
                        SecretClip.copy(ctx, "2FA code", code)
                        msg = "Copied ${e.title} code"
                    }) {
                        // 2026-12-08 (owner: "the 2FA code text is in the corner and clipping"): the 30 sp code sat in the
                        // body text's short line height. Now laid out like an authenticator app, with room for the digits.
                        val p = ThemeState.palette
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                            Box(Modifier.size(40.dp).clip(androidx.compose.foundation.shape.CircleShape).background(p.acc.copy(alpha = .18f)), contentAlignment = Alignment.Center) {
                                Text(e.title.trim().take(1).uppercase().ifBlank { "?" }, fontSize = 18.sp, lineHeight = 22.sp, fontWeight = FontWeight.Bold, color = p.acc)
                            }
                            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                Text(e.title, fontSize = 15.sp, lineHeight = 19.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis)
                                if (e.username.isNotBlank()) Text(e.username, fontSize = 12.sp, lineHeight = 15.sp, color = p.mute, maxLines = 1, overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis)
                                Text(code.chunked(if (code.length == 8) 4 else 3).joinToString(" "), fontSize = 32.sp, lineHeight = 40.sp,
                                    letterSpacing = 2.sp, fontWeight = FontWeight.Medium, fontFamily = FontFamily.Monospace,
                                    color = if (left <= 5) Warn else p.text, maxLines = 1, softWrap = false,
                                    modifier = Modifier.padding(top = 2.dp))
                            }
                            Box(contentAlignment = Alignment.Center) {
                                CircularProgressIndicator(progress = { left.toFloat() / e.totpPeriod }, modifier = Modifier.size(38.dp), strokeWidth = 3.dp,
                                    color = if (left <= 5) Warn else p.acc, trackColor = p.line)
                                Text("$left", fontSize = 12.sp, lineHeight = 14.sp, color = p.mute)
                            }
                        }
                        var confirm by remember { mutableStateOf(false) }
                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            if (!confirm) Text("Remove", fontSize = 12.sp, color = ThemeState.palette.mute, modifier = Modifier.clickable { confirm = true })
                            else {
                                Text("Remove ${e.title}? Make sure 2FA is off on the site first.", fontSize = 12.sp, color = Bad, modifier = Modifier.weight(1f))
                                Text("Yes", fontSize = 12.sp, color = Bad, modifier = Modifier.clickable {
                                    save(null) { l -> if (e.password.isBlank()) l.filterNot { it.id == e.id } else l.map { if (it.id == e.id) it.copy(totpSecret = "") else it } }
                                })
                                Text("No", fontSize = 12.sp, modifier = Modifier.clickable { confirm = false })
                            }
                        }
                    }
                }
            }
        }
    }
}

/** A code for a login that is already saved (same site, same account) joins that login; a key that is already there replaces its entry. */
internal fun addCodes(all: List<VaultEntry>, new: List<VaultEntry>): List<VaultEntry> = new.fold(all) { l, e ->
    val hit = l.firstOrNull { it.totpSecret == e.totpSecret } ?: l.filter { it.kind == "login" && it.totpSecret.isEmpty() && it.password.isNotEmpty() && e.domain.isNotBlank() &&
        matchScore(it.domain, it.apps, e.domain, "") > 0 }.let { c -> c.firstOrNull { it.username.equals(e.username, true) } ?: c.singleOrNull() }
    if (hit == null) l + e else l.map { if (it.id == hit.id) it.copy(totpSecret = e.totpSecret, totpDigits = e.totpDigits, totpPeriod = e.totpPeriod, totpAlgo = e.totpAlgo) else it }
}

@Composable
private fun AddOtp(start: String, have: List<VaultEntry>, onCancel: () -> Unit, onAdd: (List<VaultEntry>) -> Unit) {
    val ctx = LocalContext.current
    var link by remember { mutableStateOf(start) }
    var name by remember { mutableStateOf("") }
    var account by remember { mutableStateOf("") }
    var site by remember { mutableStateOf("") }
    var err by remember { mutableStateOf<String?>(null) }
    val now = System.currentTimeMillis() / 1000
    val parsed = remember(link) { parseOtpAuth(link) }
    val many = remember(link) { parseOtpMigration(link, now) }
    val scan = rememberQrScan { text, e ->
        if (text != null && (parseOtpAuth(text) != null || parseOtpMigration(text, now).isNotEmpty())) { link = text; err = null }
        else err = e ?: "That QR code is not a 2FA setup code."
    }
    Column(Modifier.padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        GroupLbl("Add a 2FA account")
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton("Scan the QR code", small = true, fill = true) { scan.camera() }
            HlButton("From a picture", small = true) { scan.picture() }
        }
        OutlinedTextField(link, { link = it.trim() }, label = { Text("Or the setup key / otpauth:// link") }, modifier = Modifier.fillMaxWidth())
        if (parsed != null) Lbl("${parsed.title}${if (parsed.username.isNotBlank()) " · " + parsed.username else ""} · ${parsed.totpDigits} digits every ${parsed.totpPeriod} s", mono = true)
        else if (many.isNotEmpty()) Lbl("${many.size} accounts from Google Authenticator: " + many.joinToString { it.title })
        else {
            OutlinedTextField(name, { name = it }, singleLine = true, label = { Text("Name (e.g. GitHub)") }, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(account, { account = it }, singleLine = true, label = { Text("Account (optional)") }, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(site, { site = it }, singleLine = true, label = { Text("Website (optional, e.g. github.com)") }, modifier = Modifier.fillMaxWidth())
        }
        Hint("On GitHub: Settings > Password and authentication > Two-factor authentication > Authenticator app. Scan its QR code here, then type the 6-digit code on GitHub and keep its recovery codes.")
        err?.let { Text(it, fontSize = 12.sp, color = Bad) }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton("Add", small = true) {
                val list = parsed?.let { listOf(it) } ?: many.ifEmpty {
                    val key = link.replace(" ", "").replace("-", "").uppercase()
                    if (name.isBlank() || key.length < 16 || runCatching { totpCode(key) }.isFailure) { err = "Type a name and the key the site shows (letters A-Z and 2-7)."; return@HlButton }
                    listOf(VaultEntry(newId(), name.trim(), account.trim(), "", cleanDomain(site).ifBlank { guessDomain(name) }, key, now, now, 0))
                }
                onAdd(list)
            }
            HlButton("Cancel", small = true) { onCancel() }
        }
    }
}

/** Copies a secret without a preview and takes it off the clipboard after 30 seconds (also after the screen that copied it is gone). */
internal object SecretClip {
    private val main = android.os.Handler(android.os.Looper.getMainLooper())
    fun copy(ctx: android.content.Context, label: String, text: String) {
        val cm = ctx.applicationContext.getSystemService(ClipboardManager::class.java) ?: return
        val clip = ClipData.newPlainText(label, text)
        if (Build.VERSION.SDK_INT >= 33) clip.description.extras = PersistableBundle().apply { putBoolean(ClipDescription.EXTRA_IS_SENSITIVE, true) }
        cm.setPrimaryClip(clip)
        main.postDelayed({
            runCatching {
                // Android hides the clipboard from apps in the background: then only the label says whose text it is
                val mine = cm.primaryClip?.getItemAt(0)?.text?.toString()?.let { it == text } ?: (cm.primaryClipDescription?.label == label)
                if (mine) { if (Build.VERSION.SDK_INT >= 28) cm.clearPrimaryClip() else cm.setPrimaryClip(ClipData.newPlainText("", "")) }
            }
        }, 30_000)
    }
}
