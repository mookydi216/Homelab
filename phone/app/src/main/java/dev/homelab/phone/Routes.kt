package dev.homelab.phone

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.net.Inet4Address
import java.net.Inet6Address
import java.net.InetAddress
import java.util.concurrent.ConcurrentHashMap

/*
 * Smart route for big files (2.66, owner ask): movies / Jellyfin, music, photo originals and downloads go
 *   home LAN (on the home Wi-Fi)  ->  Tailscale (when its VPN is running on this phone)  ->  Cloudflare tunnel.
 * Api.routed() (Core.kt) already tries them in that order for every call; this file adds what it could not know:
 * whether Tailscale is running on the phone at all (so a phone without it never waits for a timeout), the server's
 * Tailscale address from the overview (`tailscale` field), a small "via …" label and a one-tap "Turn on Tailscale".
 */
object BigRoute {
    const val LAN = "Wi-Fi"
    const val TS = "Tailscale"
    const val TUNNEL = "Tunnel"

    /** The way a big file goes, the same order Api.routed() tries ("" = none of them). */
    fun choose(homeLan: Boolean, tsAddress: Boolean, tsUp: Boolean, tunnel: Boolean): String = when {
        homeLan -> LAN
        tsAddress && tsUp -> TS
        tunnel -> TUNNEL
        else -> ""
    }

    /** Offer "Turn on Tailscale" when a big file would otherwise use the tunnel (or nothing) and turning it on would help. */
    fun offerTailscale(route: String?, tsAddress: Boolean, installed: Boolean, up: Boolean): Boolean =
        route != LAN && route != TS && tsAddress && installed && !up

    fun label(route: String?): String = when (route) {
        LAN -> "home Wi-Fi"
        TS -> "Tailscale"
        TUNNEL -> "Cloudflare tunnel"
        else -> "…"
    }

    /**
     * The server's Tailscale address from its overview (`tailscale`, or `net.tailscale` / `network.tailscale`), as a base
     * URL for the agent, or null when the overview doesn't say (keep what is saved). Accepts a URL, a MagicDNS name or an
     * IP, an object ({url | dns | name | host | ip | ips, online/running}) or a list of addresses. An object that says it
     * is offline gives null too: a Tailscale that is down for a moment must not wipe the saved address.
     * (Only `tailscale` is read here: `ts` means a timestamp in some replies; the tunnel / pairing replies' `ts` is read where they are.)
     */
    fun tsFromOverview(o: JSONObject?): String? {
        if (o == null) return null
        val v = when {
            o.has("tailscale") -> o.opt("tailscale")
            o.optJSONObject("net")?.has("tailscale") == true -> o.getJSONObject("net").opt("tailscale")
            o.optJSONObject("network")?.has("tailscale") == true -> o.getJSONObject("network").opt("tailscale")
            else -> return null
        }
        return normalize(v)?.takeIf { it.isNotBlank() }
    }

    fun normalize(v: Any?, port: Int = Lan.PORT): String? = when (v) {
        null, JSONObject.NULL -> null
        is String -> v.trim().trimEnd('/').takeIf { it.isNotBlank() && it.lowercase() !in setOf("none", "off", "false") }?.let { s ->
            when {
                s.startsWith("http://") || s.startsWith("https://") -> s
                s.contains(':') && !s.contains('.') -> "http://[$s]:$port"                          // a bare IPv6
                Regex(":\\d+$").containsMatchIn(s) -> "http://$s"
                else -> "http://$s:$port"
            }
        }
        is JSONArray -> (0 until v.length()).map { v.opt(it) }.let { all ->
            all.firstOrNull { it is String && !it.contains(':') }?.let { normalize(it, port) } ?: all.firstNotNullOfOrNull { normalize(it, port) }
        }
        is JSONObject -> {
            val off = (v.has("online") && !v.optBoolean("online", true)) || (v.has("running") && !v.optBoolean("running", true)) ||
                v.optString("state").lowercase().let { it.isNotBlank() && it != "running" }
            if (off) null
            else {
                val p = v.optInt("port", port)
                listOf("url", "dns", "dns_name", "magicdns", "name", "host", "hostname", "ip", "ipv4", "address", "ips", "addresses")
                    .firstNotNullOfOrNull { k -> if (v.has(k)) normalize(v.opt(k), p) else null }
            }
        }
        else -> null
    }

    /** Tailscale's own address range: 100.64.0.0/10, fd7a:115c:a1e0::/48. */
    fun isTailnet(a: InetAddress): Boolean = when (a) {
        is Inet4Address -> a.address.let { b -> (b[0].toInt() and 0xff) == 100 && (b[1].toInt() and 0xc0) == 64 }
        is Inet6Address -> a.address.let { b -> (b[0].toInt() and 0xff) == 0xfd && (b[1].toInt() and 0xff) == 0x7a && (b[2].toInt() and 0xff) == 0x11 &&
            (b[3].toInt() and 0xff) == 0x5c && (b[4].toInt() and 0xff) == 0xa1 && (b[5].toInt() and 0xff) == 0xe0 }
        else -> false
    }
}

/**
 * Owner 2026-11-26: "Add automatic tailscale switching and turning on trough and inside the app".
 * Device-local opt-in only. This is a pure decision (no side effects) so it can be tested without Android:
 * at most one attempt per server per cooldown, never on home Wi-Fi or an already working Tailscale route,
 * and never anything that could disconnect a VPN or clear a saved address.
 */
object AutoTailscale {
    const val COOLDOWN_MS = 10 * 60_000L

    data class Decision(val start: Boolean, val why: String = "")

    /** In-process claim so the route badge and an actual heavy request cannot both start Tailscale for one server. */
    private val claimed = ConcurrentHashMap<String, Long>()

    fun decide(optIn: Boolean, installed: Boolean, up: Boolean, tsAddress: Boolean,
               route: String?, now: Long, lastAttempt: Long): Decision = when {
        !optIn -> Decision(false, "off")
        !installed -> Decision(false, "not installed")
        up || route == BigRoute.TS -> Decision(false, "already up")
        route == BigRoute.LAN -> Decision(false, "home Wi-Fi works")
        !tsAddress -> Decision(false, "no server Tailscale address")
        now - lastAttempt < COOLDOWN_MS -> Decision(false, "cooldown")
        else -> Decision(true, "start")
    }

    /** Heavy files only. Claims one attempt per server per cooldown even before SharedPreferences flushes. */
    fun claimHeavy(sid: String, heavy: Int, optIn: Boolean, installed: Boolean, up: Boolean,
                   tsAddress: Boolean, route: String?, now: Long, storedAttempt: Long): Decision {
        if (heavy == TunnelRule.OK) return Decision(false, "not heavy")
        val last = maxOf(storedAttempt, claimed[sid] ?: 0L)
        val d = decide(optIn, installed, up, tsAddress, route, now, last)
        if (d.start) claimed[sid] = now
        return d
    }

    internal fun resetClaimsForTest() = claimed.clear()
}

/** Tailscale on this phone: installed? running? turn it on. */
object Tailscale {
    const val PKG = "com.tailscale.ipn"

    fun installed(ctx: Context): Boolean = runCatching { ctx.packageManager.getLaunchIntentForPackage(PKG) != null }.getOrDefault(false)

    /** Any VPN up on this phone (Tailscale on Android is always one). No VPN at all = Tailscale is certainly off.
     *  Fail closed: if we cannot even ask ConnectivityManager, assume there is no VPN rather than claiming one. */
    fun anyVpn(ctx: Context): Boolean = runCatching {
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return false
        cm.allNetworks.any { cm.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true }
    }.getOrDefault(false)

    /** Tailscale's VPN is running: a VPN network (or interface) holds a tailnet address. */
    fun up(ctx: Context): Boolean = runCatching {
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return false
        val viaCm = cm.allNetworks.any { n ->
            cm.getNetworkCapabilities(n)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true &&
                cm.getLinkProperties(n)?.linkAddresses?.any { BigRoute.isTailnet(it.address) } == true
        }
        viaCm || (anyVpn(ctx) && java.net.NetworkInterface.getNetworkInterfaces()?.toList().orEmpty()
            .any { i -> i.isUp && i.inetAddresses.toList().any(BigRoute::isTailnet) })
    }.getOrDefault(false)

    /** Ask Tailscale to connect (its own CONNECT_VPN intent, used by automation apps); open the app when that didn't do it. */
    suspend fun turnOn(ctx: Context) {
        runCatching {
            ctx.sendBroadcast(Intent("$PKG.CONNECT_VPN").setComponent(ComponentName(PKG, "$PKG.IPNReceiver")))
        }
        repeat(8) { if (withContext(Dispatchers.Default) { up(ctx) }) return; delay(500) }
        runCatching { ctx.packageManager.getLaunchIntentForPackage(PKG)?.let { ctx.startActivity(it.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } }
    }

    /** 2026-12-06 (P8, owner: "auto-turn Tailscale off when on the home network"). Opt-in (Settings switch). Called when
     *  the server's HOME address just answered on Wi-Fi in its own subnet, so nothing needs Tailscale. At most once per
     *  30 minutes, and never when another VPN than Tailscale is up. Tailscale turns itself back on through [turnOn]
     *  for big transfers away from home (existing rule), so remote access keeps working. */
    @Volatile private var lastOff = 0L
    fun autoOffAtHome(ctx: Context) {
        val on = runCatching { ctx.getSharedPreferences("prefs", Context.MODE_PRIVATE).getBoolean("ts_auto_off_home", false) }.getOrDefault(false)
        if (!on || System.currentTimeMillis() - lastOff < 30 * 60_000L || !up(ctx)) return
        lastOff = System.currentTimeMillis()
        runCatching { ctx.sendBroadcast(Intent("$PKG.DISCONNECT_VPN").setComponent(ComponentName(PKG, "$PKG.IPNReceiver"))) }
    }
}

/** PHONE-12: PackageManager / ConnectivityManager enumeration is expensive; cache it for a few seconds. */
private object TailscaleState {
    const val TTL_MS = 5_000L
    @Volatile private var cached: Pair<Boolean, Boolean>? = null
    @Volatile private var at = 0L

    fun read(ctx: Context, force: Boolean = false): Pair<Boolean, Boolean> {
        val previous = cached
        if (!force && previous != null && tailscaleStateFresh(System.currentTimeMillis(), at)) return previous
        val fresh = Tailscale.installed(ctx) to Tailscale.up(ctx)
        cached = fresh
        at = System.currentTimeMillis()
        return fresh
    }
}

internal fun tailscaleStateFresh(now: Long, lastAt: Long, ttlMs: Long = TailscaleState.TTL_MS): Boolean =
    lastAt > 0L && now - lastAt < ttlMs

/**
 * Owner 2026-11-28/29: a media request away from home, with no Tailscale route yet, may ask the phone's Tailscale to
 * connect once per server per cooldown. Returns true only when THIS call won the claim; the caller probes the actual
 * server Tailscale address afterwards because Android's VPN flags are not reliable. Never turns Tailscale off or
 * touches the server's Tailscale.
 */
internal suspend fun autoStartTailscaleForHeavy(ctx: Context, prefs: Prefs, s: Server, heavy: Int, wouldUse: String?): Boolean {
    if (heavy == TunnelRule.OK) return false
    val state = TailscaleState.read(ctx)
    val now = System.currentTimeMillis()
    val d = AutoTailscale.claimHeavy(
        sid = s.id, heavy = heavy,
        optIn = runCatching { prefs.autoTailscale }.getOrDefault(false),
        installed = state.first, up = state.second,
        tsAddress = s.tsUrl.isNotBlank(), route = wouldUse,
        now = now, storedAttempt = runCatching { prefs.lastAutoTailscale(s.id) }.getOrDefault(0L))
    if (!d.start) return false
    runCatching { prefs.noteAutoTailscale(s.id, now) }
    Tailscale.turnOn(ctx)
    return true
}

/**
 * Small "via home Wi-Fi / Tailscale / Cloudflare tunnel" label for a big transfer, with a one-tap "Turn on Tailscale"
 * when Tailscale is installed but off and the file would otherwise go through the tunnel (or not at all).
 * [onRetry] runs when Tailscale was turned on (here or in its app, on coming back), to start the transfer again on the new route.
 */
@Composable
fun RouteBadge(id: String, modifier: Modifier = Modifier, onRetry: (() -> Unit)? = null) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val routes by Repo.api.routes.collectAsState()
    var tick by remember { mutableIntStateOf(0) }
    var asked by remember { mutableStateOf(false) }
    // PHONE-12 / PHONE-BUG-08: composition only reads this state; the system queries run on Default,
    // cached for a short TTL and refreshed on resume / after a wake attempt.
    var ts by remember { mutableStateOf(false to false) }
    val owner = LocalLifecycleOwner.current
    DisposableEffect(owner) {
        val ob = LifecycleEventObserver { _, e -> if (e == Lifecycle.Event.ON_RESUME) tick++ }
        owner.lifecycle.addObserver(ob); onDispose { owner.lifecycle.removeObserver(ob) }
    }
    val route = routes[id]
    val s = Repo.server(id)
    LaunchedEffect(id, tick) {
        val state = withContext(Dispatchers.Default) { TailscaleState.read(ctx, force = tick > 0) }
        ts = state
        if (asked && state.second) { asked = false; Repo.api.resetRoute(id); onRetry?.invoke() }
    }
    // Opt-in automatic turn-on, bounded and off the composition hot path: only from this big-file badge,
    // once per server per 10 minutes, and never if Wi-Fi or Tailscale already works.
    LaunchedEffect(id, route) {
        val srv = Repo.server(id) ?: return@LaunchedEffect
        val state = withContext(Dispatchers.Default) { TailscaleState.read(ctx) }
        val d = AutoTailscale.claimHeavy(
            sid = srv.id, heavy = TunnelRule.HEAVY,
            optIn = runCatching { Repo.prefs.autoTailscale }.getOrDefault(false),
            installed = state.first, up = state.second,
            tsAddress = srv.tsUrl?.isNotBlank() == true, route = route,
            now = System.currentTimeMillis(), storedAttempt = runCatching { Repo.prefs.lastAutoTailscale(srv.id) }.getOrDefault(0L))
        if (!d.start) return@LaunchedEffect
        Repo.prefs.noteAutoTailscale(srv.id)
        asked = true   // keep watching: sign-in can finish after this call, on resume
        Tailscale.turnOn(ctx)
        // The route probe, not Android's VPN badge, decides whether Tailscale works; clear the old verdict either way.
        Repo.api.resetRoute(srv.id); tick++; onRetry?.invoke()
    }
    val offer = BigRoute.offerTailscale(route, s?.tsUrl?.isNotBlank() == true, ts.first, ts.second)
    Row(modifier, horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
        // 2026-12-17 (owner): a coloured dot so "via Tailscale" doesn't read as offline - green = home Wi-Fi / Tailscale
        val c = when (route) { BigRoute.LAN, BigRoute.TS -> Good; BigRoute.TUNNEL -> Warn; null -> ThemeState.palette.mute; else -> Good }
        Dot(c)
        androidx.compose.material3.Text("via " + BigRoute.label(route), fontSize = androidx.compose.ui.unit.TextUnit(12f, androidx.compose.ui.unit.TextUnitType.Sp), color = c, fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace)
        if (offer) HlButton("Turn on Tailscale", small = true) {
            asked = true
            scope.launch {
                Tailscale.turnOn(ctx)
                // Do not clear `asked` here: the owner may still need to finish sign-in in Tailscale's own app.
                // The resume/tick check above clears it only once the tailnet address is really observed up.
                Repo.api.resetRoute(id)
                tick++
                onRetry?.invoke()
            }
        }
    }
}

/** " · via Tailscale" for a status line ("Downloading x 40%"). */
fun routeSuffix(id: String): String = Repo.api.routes.value[id]?.let { " · via " + BigRoute.label(it) }.orEmpty()
