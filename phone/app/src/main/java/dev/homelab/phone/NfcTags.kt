package dev.homelab.phone

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.nfc.NdefMessage
import android.nfc.NdefRecord
import android.nfc.NfcAdapter
import android.nfc.Tag
import android.nfc.tech.Ndef
import android.nfc.tech.NdefFormatable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import org.json.JSONObject

/*
 * 2026-12-19 (owner's pick 12): NFC tags that start something. The tag holds only a random number ("homelab://tag/<number>");
 * what it does is kept on this phone. So a lost tag, another phone or a web page can start nothing: an unknown number is ignored.
 */
object NfcTags {
    data class Entry(val token: String, val name: String, val server: String, val key: String, val label: String)

    /** The number of a tag that was just held to the phone; MainActivity runs it. */
    var pending by mutableStateOf<String?>(null)
        private set
    /** Counts the taps: the same tag held again counts again, turning the phone (which rebuilds the screen) does not. */
    internal var taps by mutableIntStateOf(0)
        private set
    internal var ranTap = 0

    fun tapped(token: String) { pending = token; taps++ }
    internal fun done(token: String) { if (pending == token) pending = null }

    private fun sp(ctx: Context) = ctx.getSharedPreferences("nfc_tags", Context.MODE_PRIVATE)
    fun all(ctx: Context): List<Entry> = sp(ctx).all.mapNotNull { (k, v) -> runCatching { JSONObject(v as String).let { Entry(k, it.getString("name"), it.getString("server"), it.getString("key"), it.getString("label")) } }.getOrNull() }.sortedBy { it.name }
    fun save(ctx: Context, e: Entry) = sp(ctx).edit().putString(e.token, JSONObject().put("name", e.name).put("server", e.server).put("key", e.key).put("label", e.label).toString()).apply()
    fun remove(ctx: Context, token: String) = sp(ctx).edit().remove(token).apply()
    fun newToken() = randomBytes(16).joinToString("") { "%02x".format(it) }

    /** The number on a Homelab tag; null for everything else. Only tag reads count, never an ordinary link. */
    fun token(i: Intent?): String? = if (i?.action != NfcAdapter.ACTION_NDEF_DISCOVERED) null else tokenOf(i.dataString)
    internal fun tokenOf(uri: String?): String? = uri?.let { Regex("homelab://tag/([0-9a-f]{32})").matchEntire(it)?.groupValues?.get(1) }

    /** Writes the tag; the answer is what to tell the person. */
    fun write(tag: Tag, token: String): String {
        val msg = NdefMessage(arrayOf(NdefRecord.createUri("homelab://tag/$token")))
        val n = Ndef.get(tag)
        if (n != null) {
            n.use {
                it.connect()
                check(it.isWritable) { "This tag is locked; take another one." }
                check(it.maxSize >= msg.toByteArray().size) { "This tag is too small." }
                it.writeNdefMessage(msg)
            }
            return "Done. Hold the phone to the tag to try it."
        }
        val f = NdefFormatable.get(tag) ?: error("This kind of tag can't be written.")
        f.use { it.connect(); it.format(msg) }
        return "Done. Hold the phone to the tag to try it."
    }
}

/** Runs the pending tag: asks first when the action itself wants that. */
@Composable
fun NfcRunner(nav: NavHostController) {
    val ctx = LocalContext.current
    val token = NfcTags.pending ?: return
    val e = remember(token) { NfcTags.all(ctx).firstOrNull { it.token == token } }
    val servers by Repo.servers.collectAsState(); val ovs by Repo.overviews.collectAsState()
    fun toast(t: String) = android.widget.Toast.makeText(ctx, Lang.tr(t), android.widget.Toast.LENGTH_LONG).show()
    val s = servers.firstOrNull { it.id == e?.server }
    if (e == null || s == null) { LaunchedEffect(token) { NfcTags.done(token); toast("This tag was not set up on this phone.") }; return }
    val defs = rememberQuickDefs(s, ovs[s.id]?.actions.orEmpty(), nav) { toast(it) }
    val def = defs.firstOrNull { it.key == e.key }
    val tap = NfcTags.taps
    LaunchedEffect(token, tap, def != null) {
        if (def == null) kotlinx.coroutines.delay(8_000)      // the server's own actions arrive with its first answer
        // the action may open a question that lives in this composition: run first, let go of the tag later
        if (def != null) {
            if (NfcTags.ranTap != tap) { NfcTags.ranTap = tap; def.go() }
            kotlinx.coroutines.delay(60_000)
        } else toast("The server does not know this action (any more).")
        NfcTags.done(token)
    }
}

@Composable
fun NfcScreen(id: String, nav: NavHostController) {
    val confirm = rememberConfirm()   // 2026-12-22 (QoL 9)
    val ctx = LocalContext.current
    val act = ctx as? Activity
    val nfc = remember { NfcAdapter.getDefaultAdapter(ctx) }
    val servers by Repo.servers.collectAsState(); val ovs by Repo.overviews.collectAsState()
    var rows by remember { mutableStateOf(NfcTags.all(ctx)) }
    var picked by remember { mutableStateOf<QuickDef?>(null) }
    var find by remember { mutableStateOf("") }
    var note by remember { mutableStateOf<String?>(null) }
    val s = servers.firstOrNull { it.id == id }
    val defs = if (s == null) emptyList() else rememberQuickDefs(s, ovs[id]?.actions.orEmpty(), nav) { note = it }
    AdminScaffold("NFC tags", nav) {
        Hint("Stick a tag somewhere and hold the phone to it: it opens a page or starts an action. The phone must be unlocked. The tag itself only holds a number, so nobody else can use it.")
        when {
            nfc == null -> Text("This phone has no NFC.", color = Warn)
            !nfc.isEnabled -> HlButton("Turn on NFC") { runCatching { ctx.startActivity(Intent(android.provider.Settings.ACTION_NFC_SETTINGS)) } }
        }
        note?.let { Text(it, color = ThemeState.palette.acc) }
        rows.forEach { e -> ListRow(e.name, e.label, trailing = { HlButton("Remove", small = true) { confirm.ask("Remove the tag “${e.name}”?") { NfcTags.remove(ctx, e.token); rows = NfcTags.all(ctx) } } }) }
        val p = picked
        if (p != null && nfc != null && s != null) {
            SectionTitle(p.label)
            Text("Now hold a tag to the back of the phone.")
            HlButton("Cancel", small = true) { picked = null }
            DisposableEffect(p.key) {
                val token = NfcTags.newToken()
                act?.let { a ->
                    nfc.enableReaderMode(a, { tag ->
                        val said = runCatching { NfcTags.write(tag, token) }
                        a.runOnUiThread {
                            note = said.getOrElse { it.message?.takeIf { m -> m.isNotBlank() } ?: "The tag moved away too soon. Try again." }
                            if (said.isSuccess) { NfcTags.save(ctx, NfcTags.Entry(token, p.label, s.id, p.key, s.name)); rows = NfcTags.all(ctx); picked = null }
                        }
                    }, NfcAdapter.FLAG_READER_NFC_A or NfcAdapter.FLAG_READER_NFC_B or NfcAdapter.FLAG_READER_NFC_F or NfcAdapter.FLAG_READER_NFC_V, null)
                }
                onDispose { act?.let { runCatching { nfc.disableReaderMode(it) } } }
            }
        } else if (nfc != null) {
            SectionTitle("New tag")
            OutlinedTextField(find, { find = it }, singleLine = true, label = { Text("What should it do?") })
            defs.filter { find.isBlank() || it.label.contains(find, true) || Lang.tr(it.label).contains(find, true) }.take(if (find.isBlank()) 14 else 30).forEach { d -> ListRow(d.label, onClick = { picked = d; note = null }) }
        }
    }
}
