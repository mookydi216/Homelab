package dev.homelab.phone

import androidx.compose.ui.draw.clip
import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import com.jcraft.jsch.ChannelShell
import com.jcraft.jsch.HostKey
import com.jcraft.jsch.HostKeyRepository
import com.jcraft.jsch.JSch
import com.jcraft.jsch.KeyPair
import com.jcraft.jsch.Proxy
import com.jcraft.jsch.Session
import com.jcraft.jsch.SocketFactory
import com.jcraft.jsch.UserInfo
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.io.InputStreamReader
import java.io.OutputStream
import java.net.Socket
import java.security.MessageDigest
import java.util.concurrent.LinkedBlockingQueue

/**
 * SSH from the phone: a real SSH client (JSch) whose connection is tunnelled through the agent's
 * encrypted channel to the PC's own SSH server (agent/terminal.py) — so it works on home Wi-Fi and
 * away from home alike, and port 22 never has to be open to the internet. The phone logs in with
 * its own key, which a manager allows once (it is listed with the other keys under SSH keys).
 */
object SshKey {
    private fun prefs(ctx: Context) = ctx.getSharedPreferences("ssh", Context.MODE_PRIVATE)

    /** This phone's key pair (made on first use): private key PEM, public key line. */
    fun pair(ctx: Context): Pair<ByteArray, String> {
        val p = prefs(ctx)
        val stored = p.getString("prv", null)
        val pub = p.getString("pub", null)
        if (stored != null && pub != null) {
            val prv = SecureStore.open(stored)
            // The private key is kept sealed by the Keystore (I5); one saved in the clear is sealed now.
            if (!SecureStore.isSealed(stored)) p.edit().putString("prv", SecureStore.seal(prv)).apply()
            return prv.toByteArray() to pub
        }
        // ECDSA P-256: JSch needs Bouncy Castle for Ed25519 on Android, not worth its size here.
        val kp = KeyPair.genKeyPair(JSch(), KeyPair.ECDSA, 256)
        val prvOut = ByteArrayOutputStream().also { kp.writePrivateKey(it) }
        val pubOut = ByteArrayOutputStream().also { kp.writePublicKey(it, "${android.os.Build.MODEL ?: "phone"}-homelab") }
        val pubLine = pubOut.toString().trim()
        p.edit().putString("prv", SecureStore.seal(prvOut.toString())).putString("pub", pubLine).apply()
        return prvOut.toByteArray() to pubLine
    }

    /** OpenSSH "SHA256:…" fingerprint, the way the agent lists keys. */
    fun fingerprint(pubLine: String): String {
        val blob = android.util.Base64.decode(pubLine.split(" ")[1], android.util.Base64.DEFAULT)
        val d = MessageDigest.getInstance("SHA-256").digest(blob)
        return "SHA256:" + android.util.Base64.encodeToString(d, android.util.Base64.NO_WRAP).trimEnd('=')
    }

    fun user(ctx: Context, serverId: String): String? = prefs(ctx).getString("user_$serverId", null)
    fun setUser(ctx: Context, serverId: String, user: String) = prefs(ctx).edit().putString("user_$serverId", user).apply()
    fun hostKey(ctx: Context, serverId: String): String? = prefs(ctx).getString("host_$serverId", null)
    fun setHostKey(ctx: Context, serverId: String, key: String?) = prefs(ctx).edit().putString("host_$serverId", key).apply()
}

/** JSch's network connection, carried by the agent's relay instead of a TCP socket. */
private class RelayProxy(private val serverId: String, private var sid: String? = null) : Proxy {
    private val incoming = LinkedBlockingQueue<ByteArray>()
    @Volatile private var closed = false

    private val input = object : InputStream() {
        private var cur = ByteArray(0)
        private var pos = 0
        private fun fill(): Boolean {
            while (pos >= cur.size) {
                cur = incoming.take(); pos = 0
                if (cur.isEmpty()) { incoming.put(cur); return false }  // end marker (kept for later reads)
            }
            return true
        }
        override fun read(): Int = if (fill()) cur[pos++].toInt() and 0xff else -1
        override fun read(b: ByteArray, off: Int, len: Int): Int {
            if (len == 0) return 0
            if (!fill()) return -1
            val n = minOf(len, cur.size - pos)
            System.arraycopy(cur, pos, b, off, n); pos += n
            return n
        }
        override fun available(): Int = cur.size - pos
    }

    private val output = object : OutputStream() {
        private val buf = ByteArrayOutputStream()
        override fun write(b: Int) { buf.write(b) }
        override fun write(b: ByteArray, off: Int, len: Int) {
            buf.write(b, off, len)
            if (buf.size() > 256 * 1024) flush()
        }
        @Synchronized override fun flush() {
            if (buf.size() == 0) return
            val data = buf.toByteArray(); buf.reset()
            val s = sid ?: throw java.io.IOException("not connected")
            runBlocking { Repo.terminalSend(serverId, s, data) }
        }
    }

    override fun connect(socketFactory: SocketFactory?, host: String?, port: Int, timeout: Int) {
        if (sid == null) sid = runBlocking { Repo.terminalOpen(serverId) }   // a console's session is open already
        Thread({ pump() }, "ssh-relay").apply { isDaemon = true }.start()
    }

    private fun pump() {
        var failures = 0
        while (!closed) {
            try {
                val (data, eof) = runBlocking { Repo.terminalRecv(serverId, sid!!, 20) }
                failures = 0
                if (data.isNotEmpty()) incoming.put(data)
                if (eof) break
            } catch (e: Exception) {
                if (e is Api.HttpError && e !is Api.NoServer) break   // the session is gone on the PC
                if (++failures > 6) break                    // network gone for ~30 s
                Thread.sleep(1_000L * failures)
            }
        }
        incoming.put(ByteArray(0))
    }

    override fun getInputStream(): InputStream = input
    override fun getOutputStream(): OutputStream = output
    override fun getSocket(): Socket? = null
    override fun close() {
        if (closed) return
        closed = true
        incoming.put(ByteArray(0))
        sid?.let { s -> Thread { runCatching { runBlocking { Repo.terminalClose(serverId, s) } } }.start() }
    }
}

/** Trust the PC's host key the first time, then insist on the same one. */
internal class PinnedHostKeys(private val ctx: Context, private val serverId: String, private val what: String = "PC") : HostKeyRepository {
    override fun check(host: String?, key: ByteArray?): Int {
        val k = android.util.Base64.encodeToString(key, android.util.Base64.NO_WRAP)
        val saved = SshKey.hostKey(ctx, serverId) ?: return HostKeyRepository.NOT_INCLUDED
        if (saved == k) return HostKeyRepository.OK
        throw IllegalStateException("The $what's SSH host key has changed. If you reinstalled SSH on it, " +
            "tap “Forget host key” and connect again.")
    }
    override fun add(hostkey: HostKey?, ui: UserInfo?) { hostkey?.key?.let { SshKey.setHostKey(ctx, serverId, it) } }
    override fun remove(host: String?, type: String?) {}
    override fun remove(host: String?, type: String?, key: ByteArray?) {}
    override fun getKnownHostsRepositoryID() = "homelab"
    override fun getHostKey(): Array<HostKey> = emptyArray()
    override fun getHostKey(host: String?, type: String?): Array<HostKey> = emptyArray()
}

/** One SSH session to one server; lives outside the screen so turning the phone doesn't drop it. */
class TermSession(private val serverId: String, private val console: String = "") {
    /** The terminal grid (I6); read it under `synchronized(vt)`. [frame] ticks on every change. */
    val vt = Vt(80, 24) { answer -> sendRaw(answer) }
    val frame = MutableStateFlow(0)
    val state = MutableStateFlow("")          // "", "connecting", "connected", "closed: …"
    @Volatile private var session: Session? = null
    @Volatile private var channel: ChannelShell? = null
    @Volatile private var input: OutputStream? = null
    var windows = false
        private set
    /** The command this connection started with (e.g. the Claude tmux session), so a second tap doesn't retype it. */
    private var current: String? = null
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    /** One at a time: keys typed quickly must reach the shell in the order they were typed. */
    private val typing = Dispatchers.IO.limitedParallelism(1)
    /** Counts connections, so the end of an old one doesn't close the one that replaced it. */
    @Volatile private var connection = 0

    private fun show(text: String) {
        synchronized(vt) { vt.feed(text) }
        frame.value++
    }

    /** The view's size in character cells changed: resize the grid and tell the PC (window-change). */
    fun resize(cols: Int, rows: Int) {
        synchronized(vt) {
            if (cols == vt.cols && rows == vt.rows) return
            vt.resize(cols, rows)
        }
        frame.value++
        channel?.let { ch -> scope.launch { runCatching { ch.setPtySize(cols, rows, 0, 0) } } }
    }

    fun connect(ctx: Context, user: String, isWindows: Boolean, startup: String? = null) {
        // Never type a command into whatever is open (it could be Claude's own prompt): the same session is already
        // there; a different one drops this SSH link (tmux keeps the old one running) and connects again with it.
        if (state.value == "connected") {
            if (startup.isNullOrBlank() || startup == current) return
            close("switching session (the old one keeps running in tmux)")
        }
        if (state.value == "connecting") return
        val mine = ++connection
        current = startup
        windows = isWindows
        state.value = "connecting"
        show(if (console.isEmpty()) "\r\n— connecting as $user…\r\n" else "\r\n— calling the console…\r\n")
        scope.launch {
            try {
                val (prv, pub) = SshKey.pair(ctx)
                val jsch = JSch()
                jsch.addIdentity("homelab-phone", prv, pub.toByteArray(), null)
                val line = if (console.isEmpty()) null else Repo.consoleOpen(serverId, console, pub.split(" ").take(2).joinToString(" "))
                jsch.setHostKeyRepository(if (line == null) PinnedHostKeys(ctx, serverId) else PinnedHostKeys(ctx, "$serverId/$console", "console"))
                val s = jsch.getSession(line?.second ?: user, "127.0.0.1", 22)
                s.setProxy(RelayProxy(serverId, line?.first))
                s.setConfig("StrictHostKeyChecking", "yes")     // pinned by PinnedHostKeys; never auto-accept a new host key
                s.setConfig("PreferredAuthentications", "publickey")
                s.setServerAliveInterval(30_000)
                s.connect(30_000)
                val ch = s.openChannel("shell") as ChannelShell
                // A real terminal on Linux and Windows alike (Windows' OpenSSH answers with ConPTY).
                ch.setPty(true)
                ch.setPtyType("xterm-256color")
                synchronized(vt) { ch.setPtySize(vt.cols, vt.rows, 0, 0) }
                val out = ch.inputStream
                ch.connect(15_000)
                session = s; channel = ch; input = ch.outputStream
                state.value = "connected"
                show("— connected.\r\n")
                if (isWindows) send("chcp 65001 >nul")      // UTF-8, so accents show right
                if (!startup.isNullOrBlank()) send(startup)   // e.g. the Claude Code tmux session (Command > Claude)
                InputStreamReader(out, Charsets.UTF_8).use { r ->
                    val buf = CharArray(8192)
                    while (true) {
                        val n = r.read(buf)
                        if (n < 0) break
                        show(String(buf, 0, n))
                    }
                }
                if (mine == connection) close("the shell ended")
            } catch (e: Exception) {
                if (mine != connection) return@launch
                val msg = when {
                    console.isNotEmpty() && e.message?.contains("Auth fail", true) == true -> "the console refused this phone's key"
                    e.message?.contains("Auth fail", true) == true ->
                        "the PC refused this phone's key for “$user” — check the user name, and that this phone is allowed under SSH keys"
                    else -> e.message ?: e.javaClass.simpleName
                }
                close(msg)
            }
        }
    }

    /** One line typed in line mode. */
    fun send(line: String) = sendRaw(line + "\r")

    fun sendRaw(text: String) {
        val o = input ?: return
        scope.launch(typing) { runCatching { o.write(text.toByteArray()); o.flush() }.onFailure { if (input === o) close(it.message ?: "send failed") } }
    }

    fun close(reason: String = "disconnected") {
        if (state.value.startsWith("closed")) return
        val ch = channel; val s = session
        channel = null; session = null; input = null
        scope.launch { runCatching { ch?.disconnect() }; runCatching { s?.disconnect() } }   // both talk to the PC: never on the UI thread
        state.value = "closed: $reason"
        show("\r\n— $reason\r\n")
    }
}

object Terminals {
    private val sessions = HashMap<String, TermSession>()
    fun get(serverId: String, console: String = "") = sessions.getOrPut("$serverId/$console") { TermSession(serverId, console) }
}

/** The same terminal, on a retro handheld that waits for it (Handhelds > Terminal). */
@Composable
fun ConsoleTerminalScreen(id: String, console: String, name: String, nav: NavHostController) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val term = remember(id, console) { Terminals.get(id, console) }
    val state by term.state.collectAsState()
    LaunchedEffect(term) { if (!state.startsWith("closed")) term.connect(ctx, "", false) }
    Column(Modifier.fillMaxSize().imePadding()) {
        HlBackHeader(name, { nav.popBackStack() }, kicker = "Handheld // SSH") {
            if (state == "connected") androidx.compose.material3.TextButton(onClick = { term.close() }) { Text("Disconnect") }
        }
        if (state.startsWith("closed")) Column(Modifier.padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Lbl(state.removePrefix("closed: ").replaceFirstChar { it.uppercase() })
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                HlButton("Connect again", fill = true) { term.connect(ctx, "", false) }
                if (state.contains("host key")) HlButton("Forget host key") { SshKey.setHostKey(ctx, "$id/$console", null) }
            }
        }
        TermPad(term, Modifier.weight(1f))
    }
}

@Composable
fun TerminalScreen(id: String, nav: NavHostController, run: String = "") {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val r = rememberRunner()
    val term = remember(id) { Terminals.get(id) }
    val state by term.state.collectAsState()
    var info by remember { mutableStateOf<JSONObject?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    var user by remember { mutableStateOf(SshKey.user(ctx, id) ?: "") }
    val pub = remember { runCatching { SshKey.pair(ctx).second }.getOrNull() }

    LaunchedEffect(id, tick) {
        r.run {
            do {
                info = Repo.ssh(id)
                val installing = info?.optJSONObject("server")?.optBoolean("installing") == true
                if (installing) kotlinx.coroutines.delay(10_000)
            } while (installing)
            // Linux user names are lower case: a name saved with a capital is put right
            val linux = info?.optString("os") != "windows"
            val names = info?.optJSONArray("users").strings()
            if (user.isBlank()) user = names.firstOrNull { it == it.lowercase() } ?: names.firstOrNull().orEmpty()
            if (linux && user != user.lowercase()) { user = user.lowercase(); SshKey.setUser(ctx, id, user) }
        }
    }

    val server = info?.optJSONObject("server")
    val running = server?.optBoolean("running") == true
    val isWindows = info?.optString("os") == "windows"
    val myKey = pub?.let { p -> info?.optJSONArray("keys").objects().firstOrNull { it.optString("fp") == SshKey.fingerprint(p) } }
    val connected = state == "connected"
    var ran by remember(run) { mutableStateOf(false) }
    LaunchedEffect(run, myKey, running, user) {
        if (run.isNotBlank() && !ran && running && myKey != null && myKey.optBoolean("enabled", true) && user.isNotBlank()) {
            ran = true
            SshKey.setUser(ctx, id, user)
            term.connect(ctx, user, isWindows, run)
        }
    }

    Column(Modifier.fillMaxSize().imePadding()) {
        HlBackHeader(if (run.contains("claude")) "Claude Code" else "Terminal", { nav.popBackStack() }, kicker = "Server // SSH") {
            if (connected) androidx.compose.material3.TextButton(onClick = { term.close() }) { Text("Disconnect") }
        }
        Column(Modifier.padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            if (run.contains("tmux")) Lbl(CLAUDE_STAYS)
            r.error?.let { ErrorFix(it) }
            when {
                info == null -> Lbl(if (r.busy) "Checking the PC's SSH server…" else "")
                !running -> {
                    Lbl(if (server?.optBoolean("installing") == true) "Installing the SSH server on the PC (can take minutes)…"
                        else "The PC's SSH server is off.")
                    if (server?.optBoolean("installing") != true) HlButton("Turn on the SSH server", fill = true) {
                        r.run { Repo.sshServerEnable(id); tick++ }
                    }
                }
                myKey == null -> {
                    Lbl("Allow this phone to log in: its own SSH key is added to the PC (you can switch it off later under SSH keys).")
                    HlButton("Allow this phone", fill = true, enabled = pub != null) {
                        r.run { Repo.sshAdd(id, "${android.os.Build.MODEL ?: "Phone"} (Homelab app)", pub!!); tick++ }
                    }
                }
                !myKey.optBoolean("enabled", true) -> Lbl("This phone's key is switched off under SSH keys.", Bad)
                !connected -> Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(user, { user = it.trim() }, label = { Text("PC user name") }, singleLine = true,
                        modifier = Modifier.weight(1f),
                        keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.None, autoCorrect = false))
                    HlButton(if (state == "connecting") "…" else "Connect", fill = true, enabled = user.isNotBlank() && state != "connecting") {
                        SshKey.setUser(ctx, id, user)
                        term.connect(ctx, user, isWindows, run.takeIf { !ran }?.also { ran = true })
                    }
                }
            }
            if (!connected && info != null) {
                val names = info?.optJSONArray("users").strings()
                if (names.size > 1) ChipRow { names.forEach { n -> HlChip(n, user == n) { user = n } } }
                if (state.startsWith("closed") && state.contains("host key")) HlButton("Forget host key") { SshKey.setHostKey(ctx, id, null) }
            }
        }
        TermPad(term, Modifier.weight(1f))
    }
}

/** The grid with its keys underneath, for a PC and a handheld alike. */
@Composable
private fun TermPad(term: TermSession, modifier: Modifier) {
    val frame by term.frame.collectAsState()
    val state by term.state.collectAsState()
    val connected = state == "connected"
    var lineMode by remember { mutableStateOf(false) }   // the old "type a line, press Send" input
    var ctrl by remember { mutableStateOf(false) }       // sticky Ctrl: the next key is sent as Ctrl+key
    var line by remember { mutableStateOf("") }
    val history = remember { ArrayList<String>() }
    var hpos by remember { mutableIntStateOf(0) }
    val list = rememberLazyListState()
    Column(modifier) {
        val keys = remember { FocusRequester() }
        TermGrid(term, frame, list, Modifier.weight(1f).fillMaxWidth().padding(8.dp)) {
            if (connected && !lineMode) runCatching { keys.requestFocus() }
        }
        if (connected) {
            fun key(k: Vt.Key) = term.sendRaw(synchronized(term.vt) { term.vt.key(k) })
            ChipRow {
                HlChip("Ctrl", ctrl) { ctrl = !ctrl }
                HlChip("Esc", false) { key(Vt.Key.ESC) }
                HlChip("Tab", false) { key(Vt.Key.TAB) }
                HlChip("←", false) { key(Vt.Key.LEFT) }
                HlChip("↑", false) {
                    if (lineMode) { if (history.isNotEmpty()) { hpos = (hpos - 1).coerceAtLeast(0); line = history[hpos] } }
                    else key(Vt.Key.UP)
                }
                HlChip("↓", false) {
                    if (lineMode) { if (hpos < history.size - 1) { hpos++; line = history[hpos] } else { hpos = history.size; line = "" } }
                    else key(Vt.Key.DOWN)
                }
                HlChip("→", false) { key(Vt.Key.RIGHT) }
                HlChip("Home", false) { key(Vt.Key.HOME) }
                HlChip("End", false) { key(Vt.Key.END) }
                HlChip("PgUp", false) { key(Vt.Key.PAGE_UP) }
                HlChip("PgDn", false) { key(Vt.Key.PAGE_DOWN) }
                HlChip("Ctrl-C", false) { term.sendRaw("\u0003") }
                HlChip(if (lineMode) "Keys mode" else "Line mode", false) { lineMode = !lineMode }
            }
            if (!lineMode) DirectKeys(keys, ctrl = ctrl, onCtrlUsed = { ctrl = false }) { term.sendRaw(it) }
            else Row(Modifier.padding(horizontal = 8.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                fun submit() {
                    term.send(if (ctrl && line.length == 1) Vt.ctrl(line[0]).also { ctrl = false } else line)
                    if (line.isNotBlank() && history.lastOrNull() != line) history += line
                    hpos = history.size; line = ""
                }
                OutlinedTextField(line, { line = it }, singleLine = true, modifier = Modifier.weight(1f),
                    textStyle = androidx.compose.ui.text.TextStyle(fontFamily = FontFamily.Monospace, fontSize = 13.sp),
                    placeholder = { Text("command") },
                    keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.None, autoCorrect = false, imeAction = ImeAction.Send),
                    keyboardActions = KeyboardActions(onSend = { submit() }))
                HlButton("Send", fill = true) { submit() }
            }
        }
    }
}


/**
 * Typing goes straight to the shell, key by key (what `nano` and `top` need). A one-character text
 * field keeps the soft keyboard up: what is added to it is sent, what is removed is a Backspace.
 */
@Composable
private fun DirectKeys(focus: FocusRequester, ctrl: Boolean, onCtrlUsed: () -> Unit, send: (String) -> Unit) {
    val anchor = " "
    var value by remember { mutableStateOf(TextFieldValue(anchor, TextRange(1))) }
    // Some keyboards (Gboard, Samsung) report a paste twice before the field's reset reaches them -
    // the same multi-character insert arriving again within a moment is that echo, not a second paste.
    var lastPaste by remember { mutableStateOf("") }
    var lastPasteAt by remember { mutableStateOf(0L) }
    BasicTextField(
        value = value,
        onValueChange = { v ->
            val typed = v.text
            when {
                typed.length < anchor.length -> send("\u007f")
                typed.length > anchor.length -> {
                    val added = typed.substring(anchor.length).replace("\n", "\r")
                    val now = android.os.SystemClock.uptimeMillis()
                    val echo = added.length > 1 && added == lastPaste && now - lastPasteAt < 500
                    if (added.length > 1) { lastPaste = added; lastPasteAt = now }
                    if (echo) Unit
                    else if (ctrl && added.isNotEmpty()) { send(Vt.ctrl(added[0]) + added.substring(1)); onCtrlUsed() } else send(added)
                }
            }
            value = TextFieldValue(anchor, TextRange(1))
        },
        singleLine = true,
        textStyle = androidx.compose.ui.text.TextStyle(color = Color.Transparent),
        keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.None, autoCorrect = false,
            keyboardType = androidx.compose.ui.text.input.KeyboardType.Password, imeAction = ImeAction.Send),
        keyboardActions = KeyboardActions(onSend = { send("\r") }),
        modifier = Modifier.fillMaxWidth().height(1.dp).focusRequester(focus),
    )
    LaunchedEffect(Unit) { runCatching { focus.requestFocus() } }
}

/** The terminal's grid: the scrollback, then the screen, coloured, with the cursor; sized to the view. */
@Composable
private fun TermGrid(term: TermSession, frame: Int, list: androidx.compose.foundation.lazy.LazyListState,
                     modifier: Modifier, onTap: () -> Unit) {
    val measurer = rememberTextMeasurer()
    // 2026-12-07 (owner): see-through background, letters kept easy to read with a soft dark outline
    val style = androidx.compose.ui.text.TextStyle(fontFamily = FontFamily.Monospace, fontSize = 12.sp,
        fontWeight = androidx.compose.ui.text.font.FontWeight.Medium,
        shadow = androidx.compose.ui.graphics.Shadow(Color.Black, androidx.compose.ui.geometry.Offset(0f, 1f), 3f))
    val cell = remember { measurer.measure("M", style).size }
    BoxWithConstraints(modifier.clip(androidx.compose.foundation.shape.RoundedCornerShape(12.dp)).background(TERM_GLASS)
        .clickable(onClick = onTap).padding(6.dp)) {
        val density = androidx.compose.ui.platform.LocalDensity.current
        val cols = with(density) { (maxWidth.toPx() / cell.width).toInt() }.coerceIn(20, 300)
        val rows = with(density) { (maxHeight.toPx() / cell.height).toInt() }.coerceIn(5, 200)
        LaunchedEffect(cols, rows) { term.resize(cols, rows) }
        val history = remember(term) { java.util.WeakHashMap<Array<Vt.Cell>, androidx.compose.ui.text.AnnotatedString>() }
        val lines = remember(frame) { synchronized(term.vt) { renderLines(term.vt, history) } }
        LaunchedEffect(frame) { if (lines.isNotEmpty()) list.scrollToItem(lines.size - 1) }
        SelectionContainer {
            LazyColumn(Modifier.fillMaxSize(), state = list) {
                items(lines.size) { i -> Text(lines[i], style = style, softWrap = false, maxLines = 1) }
            }
        }
    }
}

private val TERM_BG = Color(0xFF0B0E12)
private val TERM_GLASS = Color(0xA60B0E12)   // ~65 % dark glass over the live sky
private val TERM_FG = Color(0xFFD7DCE2)
private val ANSI = longArrayOf(
    0xFF1C1F24, 0xFFE06C75, 0xFF98C379, 0xFFE5C07B, 0xFF61AFEF, 0xFFC678DD, 0xFF56B6C2, 0xFFD7DCE2,
    0xFF5C6370, 0xFFFF7B86, 0xFFB5E890, 0xFFFFD68A, 0xFF82C4FF, 0xFFDE9AF0, 0xFF7FD4DF, 0xFFFFFFFF,
)

private fun cube(x: Int) = if (x == 0) 0 else 55 + x * 40

/** xterm colour numbers: 16 named, a 6x6x6 cube, 24 greys, or 24-bit (0x1000000 + RGB). */
private fun color(c: Int, default: Color): Color = when {
    c < 0 -> default
    c < 16 -> Color(ANSI[c])
    c < 232 -> (c - 16).let { n -> Color(cube(n / 36), cube(n / 6 % 6), cube(n % 6)) }
    c < 256 -> (8 + (c - 232) * 10).let { g -> Color(g, g, g) }
    else -> Color((c shr 16) and 255, (c shr 8) and 255, c and 255)
}

/** Scrollback lines (plain colours kept) and the screen rows, as styled text; the cursor shown inverse.
 *  [history] keeps the scrollback lines made before: they never change again, and there can be 2000 of them per key press. */
private fun renderLines(vt: Vt, history: MutableMap<Array<Vt.Cell>, androidx.compose.ui.text.AnnotatedString>): List<androidx.compose.ui.text.AnnotatedString> {
    fun line(cells: Array<Vt.Cell>, cursor: Int): androidx.compose.ui.text.AnnotatedString {
        var end = cells.indexOfLast { it.ch != ' ' || it.bg >= 0 || it.inverse } + 1
        if (cursor >= end) end = cursor + 1
        return androidx.compose.ui.text.buildAnnotatedString {
            var i = 0
            while (i < end) {
                val c = cells.getOrElse(i) { Vt.Cell() }
                var j = i + 1
                while (j < end && j != cursor && i != cursor && cells.getOrElse(j) { Vt.Cell() }.let {
                        it.fg == c.fg && it.bg == c.bg && it.bold == c.bold && it.inverse == c.inverse && it.underline == c.underline }) j++
                val inv = c.inverse != (i == cursor)
                var fg = color(c.fg, TERM_FG); var bg = color(c.bg, Color.Unspecified)
                if (c.bold && c.fg in 0..7) fg = color(c.fg + 8, TERM_FG)
                if (inv) { val f = fg; fg = if (bg == Color.Unspecified) TERM_BG else bg; bg = f }
                pushStyle(androidx.compose.ui.text.SpanStyle(color = fg, background = bg,
                    fontWeight = if (c.bold) androidx.compose.ui.text.font.FontWeight.Bold else null,
                    textDecoration = if (c.underline) androidx.compose.ui.text.style.TextDecoration.Underline else null))
                for (k in i until j) append(cells.getOrElse(k) { Vt.Cell() }.ch)
                pop()
                i = j
            }
        }
    }
    val out = ArrayList<androidx.compose.ui.text.AnnotatedString>(vt.scrollback.size + vt.rows)
    if (!vt.altScreen) vt.scrollback.forEach { out += history.getOrPut(it) { line(it, -1) } }
    for (r in 0 until vt.rows) out += line(vt.row(r), if (vt.cursorVisible && r == vt.cursorRow) vt.cursorCol else -1)
    return out
}
