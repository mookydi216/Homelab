package dev.homelab.phone

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.IntentSender
import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import android.view.autofill.AutofillId
import android.view.autofill.AutofillManager
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch

/**
 * The small window over another app: fingerprint (or passphrase), then it fills the login, lets you pick another one, or
 * saves a new one. Not reachable from other apps; nothing secret is in its intent.
 */
class VaultFillActivity : ComponentActivity() {
    companion object {
        private var next = 100
        /** Android adds its own data to this intent, so it has to be changeable; it always opens this class of this app. */
        fun sender(ctx: Context, i: Intent): IntentSender = PendingIntent.getActivity(ctx, synchronized(this) { next++ }, i,
            PendingIntent.FLAG_CANCEL_CURRENT or PendingIntent.FLAG_ONE_SHOT.takeIf { i.getStringExtra("do") == "save" }.let { it ?: 0 } or
                (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)).intentSender
    }

    private var server = ""
    private var what by mutableStateOf("")            // "" = waiting for the fingerprint, "ask" = passphrase, "pick"
    private var problem by mutableStateOf<String?>(null)
    private var busy by mutableStateOf(false)
    private var login: PendingLogin.Login? = null
    @Suppress("DEPRECATION")
    private fun ids(k: String): List<AutofillId> = intent.getParcelableArrayListExtra<AutofillId>(k).orEmpty()

    override fun onCreate(saved: Bundle?) {
        super.onCreate(saved)
        window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        setResult(RESULT_CANCELED)
        server = AutofillIndex.server(this) ?: run { finish(); return }
        if (intent.getStringExtra("do") == "save") login = PendingLogin.take() ?: run { finish(); return }
        setContent { HomelabTheme { Sheet() } }
        if (BioLock.enabled(this, server, "vault")) finger() else what = "ask"
    }

    private fun finger() {
        what = ""
        BioLock.unlock(this, server, "vault") { pass, err ->
            if (pass != null) open(pass) else if (err == null) what = "ask" else { problem = err; what = "ask" }
        }
    }

    private fun open(pass: String) {
        busy = true
        lifecycleScope.launch {
            try { VaultSession.unlock(applicationContext, server, pass); problem = null; opened() }
            catch (e: kotlinx.coroutines.CancellationException) { throw e }
            catch (e: Exception) { problem = e.message ?: "The vault could not be opened."; what = "ask" }
            finally { busy = false }
        }
    }

    private suspend fun opened() {
        val all = VaultSession.get(server)?.entries.orEmpty()
        when (intent.getStringExtra("do")) {
            "save" -> save(all)
            "fill" -> all.firstOrNull { it.id == intent.getStringExtra("entry") }?.let { done(it) } ?: run { what = "pick" }
            else -> what = "pick"
        }
    }

    private fun done(e: VaultEntry) {
        val kind = intent.getStringExtra("what") ?: "login"
        val d = AutofillAnswer.dataset(this, e, kind, ids("user"), ids("pass"))
        if (d == null) { problem = if (kind == "code") "${e.title} has no 2FA code." else "${e.title} has nothing for this form."; what = "pick"; return }
        setResult(RESULT_OK, Intent().putExtra(AutofillManager.EXTRA_AUTHENTICATION_RESULT, d))
        if (kind == "login" && ids("pass").isNotEmpty() && e.totpSecret.isNotEmpty()) {
            SecretClip.copy(applicationContext, "2FA code", e.code())
            Toast.makeText(applicationContext, "2FA code copied", Toast.LENGTH_SHORT).show()
        }
        finish()
    }

    private suspend fun save(all: List<VaultEntry>) {
        val l = login ?: return finish()
        val now = System.currentTimeMillis() / 1000
        val text = try {
            val (edit, words) = saveLogin(all, l.domain, l.app, l.appName, l.username, l.password, now)
            if (edit == null) words else { val sent = VaultSession.change(applicationContext, server, edit = edit); if (sent) words else "$words on this phone; it goes to the server later" }
        } catch (e: java.io.IOException) { "Not saved: ${e.message}" } catch (e: IllegalStateException) { "Not saved: ${e.message}" }
        login = null
        Toast.makeText(applicationContext, text, Toast.LENGTH_LONG).show()
        finish()
    }

    @Composable
    private fun Sheet() {
        val p = ThemeState.palette
        Box(Modifier.fillMaxSize().background(Color.Black.copy(alpha = if (what.isEmpty()) 0f else .45f)).clickable(enabled = what.isNotEmpty() && !busy) { finish() }, contentAlignment = Alignment.BottomCenter) {
            if (what.isEmpty()) return@Box
            Column(Modifier.fillMaxWidth().imePadding().clip(RoundedCornerShape(topStart = 24.dp, topEnd = 24.dp)).background(p.surf).clickable(enabled = false) {}.navigationBarsPadding().padding(18.dp),   // solid: opens over another app
                verticalArrangement = Arrangement.spacedBy(10.dp)) {
                val place = login?.let { it.domain.ifBlank { it.appName } } ?: intent.getStringExtra("name").orEmpty()
                Text(if (login != null) "Save the login for $place" else if (what == "pick") "Choose a login" + (if (place.isBlank()) "" else " for $place") else "Unlock the vault", fontSize = 18.sp, fontWeight = FontWeight.SemiBold, color = p.text)
                problem?.let { Text(it, fontSize = 13.sp, color = Bad) }
                if (what == "ask") Ask() else Pick()
            }
        }
    }

    @Composable
    private fun Ask() {
        var pw by remember { mutableStateOf("") }
        OutlinedTextField(pw, { pw = it }, singleLine = true, label = { Text("Vault passphrase") }, visualTransformation = PasswordVisualTransformation(), modifier = Modifier.fillMaxWidth())
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton(if (busy) "Opening…" else "Unlock", fill = true, enabled = pw.isNotEmpty() && !busy) { open(pw) }
            if (BioLock.enabled(this@VaultFillActivity, server, "vault")) HlButton("Fingerprint", enabled = !busy) { finger() }
        }
    }

    @Composable
    private fun Pick() {
        var q by remember { mutableStateOf("") }
        val domain = intent.getStringExtra("domain").orEmpty(); val app = intent.getStringExtra("app").orEmpty()
        var always by remember { mutableStateOf(true) }
        val code = intent.getStringExtra("what") == "code"
        val all = VaultSession.get(server)?.entries.orEmpty().filter { it.kind == "login" && if (code) it.totpSecret.isNotEmpty() else it.password.isNotEmpty() }
        val shown = all.filter { q.isBlank() || "${it.title} ${it.username} ${it.domain}".contains(q, true) }.sortedByDescending { matchScore(it.domain, it.apps, domain, app) }
        OutlinedTextField(q, { q = it }, singleLine = true, label = { Text("Search") }, modifier = Modifier.fillMaxWidth())
        if (app.isNotBlank()) SwitchRow("Suggest it in this app from now on", null, always) { always = it }
        LazyColumn(Modifier.fillMaxWidth().heightIn(max = 360.dp)) {
            items(shown, key = { it.id }) { e ->
                Column(Modifier.fillMaxWidth().clickable(enabled = !busy) {
                    if (app.isNotBlank() && always && matchScore(e.domain, e.apps, "", app) == 0) {
                        busy = true
                        lifecycleScope.launch {
                            runCatching { VaultSession.change(applicationContext, server) { l -> l.map { if (it.id == e.id) it.copy(apps = it.apps + app) else it } } }
                            busy = false; done(e)
                        }
                    } else done(e)
                }.padding(vertical = 10.dp)) {
                    Text(e.title, fontSize = 15.sp, color = ThemeState.palette.text)
                    Text(listOf(e.username, e.domain).filter { it.isNotBlank() }.joinToString(" · "), fontSize = 12.sp, color = ThemeState.palette.mute)
                }
            }
        }
        if (shown.isEmpty()) Hint("Nothing in the vault matches.")
    }
}

/** What saving a typed login does: (the edit or null when it is already there, what to tell). Tested in VaultCoreTest. */
internal fun saveLogin(all: List<VaultEntry>, domain: String, app: String, name: String, user: String, password: String, now: Long): Pair<((List<VaultEntry>) -> List<VaultEntry>)?, String> {
    val here = all.filter { it.kind == "login" && matchScore(it.domain, it.apps, domain, app) > 0 }
    // the same account; without a typed name only when there is exactly one login here; or a 2FA-only entry waiting for its password
    val same = here.firstOrNull { user.isNotBlank() && it.username.equals(user, true) } ?: here.singleOrNull()?.takeIf { user.isBlank() || (it.password.isEmpty() && it.username.isBlank()) }
    if (same != null && same.password == password) return null to "Already in the vault"
    if (same != null) return { l: List<VaultEntry> -> l.map { if (it.id == same.id) it.copy(password = password, username = it.username.ifBlank { user }, passwordChanged = now) else it } } to "Password updated for ${same.title}"
    val e = VaultEntry(newId(), name.ifBlank { domain }, user, password, cleanDomain(domain), "", now, now, 0, apps = if (app.isBlank()) emptyList() else listOf(app))
    return { l: List<VaultEntry> -> l + e } to "Saved ${e.title} in Homelab"
}
