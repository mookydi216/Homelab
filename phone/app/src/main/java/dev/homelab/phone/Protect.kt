package dev.homelab.phone

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.net.VpnService
import android.os.ParcelFileDescriptor
import kotlinx.coroutines.withTimeoutOrNull
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.material3.Button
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.padding
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.io.FileInputStream
import java.io.FileOutputStream
import java.nio.ByteBuffer

/**
 * Protection (R14): a VPN that carries only DNS. Every name lookup on this phone goes to the server over the
 * encrypted channel, where the block list (ads, trackers, malware domains) answers or lets it through - a
 * Pi-hole that follows the phone anywhere. Other traffic does not touch the VPN.
 */
class DnsVpnService : VpnService() {
    private var tun: ParcelFileDescriptor? = null
    private var scope: CoroutineScope? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        val id = intent?.getStringExtra("server") ?: Repo.app.getSharedPreferences("protect", MODE_PRIVATE).getString("server", null)
        if (id == null) {
            stopSelf()
            return START_NOT_STICKY
        }
        open(id)
        return START_STICKY
    }

    private fun open(id: String) {
        close()
        // The app's own traffic stays OUT of the VPN: its DNS lookups (to find the tunnel) must not be answered by itself,
        // or it waits for the server, which it can only reach after the lookup - and never connects.
        val b = Builder().setSession("Homelab protection").addAddress(CLIENT, 32).addDnsServer(DNS).addRoute(DNS, 32).setBlocking(true)
        runCatching { b.addDisallowedApplication(packageName) }
        val pfd = b.establish() ?: return
        tun = pfd
        val job = SupervisorJob()
        val sc = CoroutineScope(Dispatchers.IO + job)
        scope = sc
        running = true
        sc.launch {
            val input = FileInputStream(pfd.fileDescriptor)
            val output = FileOutputStream(pfd.fileDescriptor)
            val buf = ByteArray(32_767)
            while (true) {
                val n = runCatching { input.read(buf) }.getOrDefault(-1)
                if (n < 0) break
                if (n == 0) continue
                val packet = buf.copyOf(n)
                sc.launch {
                    val reply = runCatching { answer(id, packet) }.getOrNull() ?: return@launch
                    synchronized(output) { runCatching { output.write(reply) } }
                }
            }
        }
    }

    /**
     * The server blocks and answers; if it is slow or not there, the lookup goes straight to a public resolver instead
     * (through a socket that bypasses this VPN), so a bad connection never turns into "no internet" for the other apps.
     */
    private suspend fun answer(id: String, p: ByteArray): ByteArray? {
        val q = DnsPacket.parse(p) ?: return null
        val key = String(q.payload, 2, q.payload.size - 2, Charsets.ISO_8859_1)
        cache[key]?.let { (until, reply) ->
            if (until > System.currentTimeMillis()) return DnsPacket.reply(p, q, reply.copyOf().also { it[0] = q.payload[0]; it[1] = q.payload[1] })
        }
        val viaServer = if (Repo.links.value[id]?.online == false) null
            else withTimeoutOrNull(2_500) { runCatching { Repo.dnsQuery(id, q.payload) }.getOrNull() }
        val answer = viaServer?.takeIf { it.size > 12 } ?: direct(q.payload) ?: return null
        if (answer.size > 12 && (answer[3].toInt() and 0x0F) == 0) {
            if (cache.size > 2000) cache.clear()
            cache[key] = (System.currentTimeMillis() + (if (viaServer != null) 60_000L else 20_000L)) to answer
        }
        return DnsPacket.reply(p, q, answer)
    }

    private val cache = java.util.concurrent.ConcurrentHashMap<String, Pair<Long, ByteArray>>()

    /** Fail-open: ask a public resolver directly, over a socket that is kept out of this VPN. */
    private fun direct(query: ByteArray): ByteArray? {
        for (server in listOf("1.1.1.1", "8.8.8.8")) {
            val ok = runCatching {
                java.net.DatagramSocket().use { s ->
                    protect(s)
                    s.soTimeout = 2_000
                    s.send(java.net.DatagramPacket(query, query.size, java.net.InetAddress.getByName(server), 53))
                    val buf = ByteArray(4096)
                    val pk = java.net.DatagramPacket(buf, buf.size)
                    s.receive(pk)
                    buf.copyOf(pk.length)
                }
            }.getOrNull()
            if (ok != null) return ok
        }
        return null
    }

    private fun close() {
        running = false
        scope?.cancel()
        scope = null
        runCatching { tun?.close() }
        tun = null
    }

    override fun onDestroy() {
        close()
        super.onDestroy()
    }

    override fun onRevoke() {
        close()
        super.onRevoke()
    }

    companion object {
        const val DNS = "10.111.0.1"
        const val CLIENT = "10.111.0.2"
        const val STOP = "dev.homelab.phone.STOP_PROTECT"
        @Volatile var running = false

        fun start(ctx: Context, serverId: String) {
            ctx.getSharedPreferences("protect", Context.MODE_PRIVATE).edit().putString("server", serverId).apply()
            ctx.startService(Intent(ctx, DnsVpnService::class.java).putExtra("server", serverId))
        }

        fun stop(ctx: Context) {
            ctx.startService(Intent(ctx, DnsVpnService::class.java).setAction(STOP))
        }
    }
}

/** IPv4/UDP framing for the DNS-only VPN: take the question out of a packet, wrap the answer in a reply packet. */
object DnsPacket {
    class Query(val payload: ByteArray, val ihl: Int)

    fun parse(p: ByteArray): Query? {
        if (p.size < 28 || (p[0].toInt() shr 4) != 4 || p[9].toInt() != 17) return null
        val ihl = (p[0].toInt() and 0x0F) * 4
        if (p.size < ihl + 8) return null
        val dport = ((p[ihl + 2].toInt() and 0xFF) shl 8) or (p[ihl + 3].toInt() and 0xFF)
        if (dport != 53) return null
        return Query(p.copyOfRange(ihl + 8, p.size), ihl)
    }

    fun reply(orig: ByteArray, q: Query, dns: ByteArray): ByteArray {
        val ihl = q.ihl
        val total = 20 + 8 + dns.size
        val out = ByteBuffer.allocate(total)
        out.put(0x45.toByte()).put(0).putShort(total.toShort()).putShort(0).putShort(0x4000.toShort())
            .put(64).put(17).putShort(0)
        out.put(orig, 16, 4).put(orig, 12, 4)                      // swap source and destination
        out.put(orig, ihl + 2, 2).put(orig, ihl, 2)                 // swap ports
        out.putShort((8 + dns.size).toShort()).putShort(0).put(dns) // UDP checksum 0 = none (allowed for IPv4)
        val a = out.array()
        var sum = 0
        for (i in 0 until 20 step 2) sum += ((a[i].toInt() and 0xFF) shl 8) or (a[i + 1].toInt() and 0xFF)
        while (sum shr 16 != 0) sum = (sum and 0xFFFF) + (sum shr 16)
        val c = sum.inv() and 0xFFFF
        a[10] = (c shr 8).toByte()
        a[11] = c.toByte()
        return a
    }
}

@Composable
fun ProtectScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var on by remember { mutableStateOf(DnsVpnService.running) }
    var st by keptState<JSONObject?>("Protect.ProtectScreen.st:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var domain by remember { mutableStateOf("") }
    val consent = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { res ->
        if (res.resultCode == Activity.RESULT_OK) { DnsVpnService.start(ctx, id); on = true }
    }
    LaunchedEffect(id, tick) { runCatching { st = Repo.dnsState(id) } }
    AdminScaffold("Ad blocking", nav) {
        SectionTitle("This phone")
        Hint("Blocks ads, trackers and malware domains on this phone, on any network, using the server's block list. Only name lookups go through the server - nothing else on the phone is changed.")
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Text(if (on) "On - this phone is protected" else "Off")
            Switch(on, { want ->
                if (want) {
                    val ask = VpnService.prepare(ctx)
                    if (ask == null) { DnsVpnService.start(ctx, id); on = true } else consent.launch(ask)
                } else { DnsVpnService.stop(ctx); on = false }
            })
        }
        val s = st
        if (s != null) {
            SectionTitle("Server")
            Text("${s.optInt("domains")} blocked domains · ${s.optInt("blocked")} of ${s.optInt("queries")} lookups blocked since it started" +
                if (s.optBoolean("updating")) " · updating the list…" else "")
            if (s.optJSONArray("top").objects().isNotEmpty()) Hint("Something not working? Tap a blocked name to never block it.")
            s.optJSONArray("top").objects().take(12).forEach { Text("${it.optInt("n")}×  ${it.optString("d")}   — tap to allow", style = androidx.compose.material3.MaterialTheme.typography.bodySmall,
                modifier = Modifier.clickable { r.run { st = Repo.dnsChange(id, JSONObject().put("allow", JSONObject().put("domain", it.optString("d")).put("add", true))) } }.padding(vertical = 6.dp)) }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = { r.run { st = Repo.dnsChange(id, JSONObject().put("update", true)) } }) { Text("Update lists") }
                OutlinedButton(onClick = { r.run { st = Repo.dnsChange(id, JSONObject().put("enabled", !s.optBoolean("enabled"))) } }) {
                    Text(if (s.optBoolean("enabled")) "Pause blocking" else "Resume blocking")
                }
            }
            SectionTitle("Your own rules")
            OutlinedTextField(domain, { domain = it.trim() }, singleLine = true, label = { Text("Domain, e.g. ads.example.com") })
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(enabled = domain.contains('.'), onClick = { r.run { st = Repo.dnsChange(id, JSONObject().put("deny", JSONObject().put("domain", domain).put("add", true))); domain = "" } }) { Text("Always block") }
                OutlinedButton(enabled = domain.contains('.'), onClick = { r.run { st = Repo.dnsChange(id, JSONObject().put("allow", JSONObject().put("domain", domain).put("add", true))); domain = "" } }) { Text("Never block") }
            }
            val deny = s.optJSONArray("deny"); val allow = s.optJSONArray("allow")
            if (deny != null && deny.length() > 0) Text("Always blocked: " + (0 until deny.length()).joinToString(", ") { deny.getString(it) }, style = androidx.compose.material3.MaterialTheme.typography.bodySmall)
            if (allow != null && allow.length() > 0) Text("Never blocked: " + (0 until allow.length()).joinToString(", ") { allow.getString(it) }, style = androidx.compose.material3.MaterialTheme.typography.bodySmall)
        } else {
            var lite by keptState<JSONObject?>("Protect.ProtectScreen.lite:$id", null)
            LaunchedEffect(id) { lite = runCatching { Repo.dnsStats(id) as? JSONObject }.getOrNull() }
            lite?.let { l -> Text("${l.optInt("blocked")} of ${l.optInt("queries")} lookups blocked since it started") }
            Hint("Rules and numbers are for manager phones.")
        }
        r.error?.let { Text(it, color = Bad, style = androidx.compose.material3.MaterialTheme.typography.bodySmall) }
        AdGuardSection(id)
        Column {}
    }
}
