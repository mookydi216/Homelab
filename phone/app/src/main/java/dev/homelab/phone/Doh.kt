package dev.homelab.phone

import okhttp3.Dns
import okhttp3.OkHttpClient
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.URL
import java.net.UnknownHostException
import java.util.concurrent.TimeUnit

/**
 * System DNS first, DNS-over-HTTPS when it fails.
 *
 * A quick tunnel gets a brand-new *.trycloudflare.com name on every restart, and mobile-carrier
 * resolvers often cache the "doesn't exist" answer for that name (or are just slow to see it) —
 * so the app said "Unable to resolve host" while Chrome, which does its own secure DNS, opened the
 * same address fine. On failure we ask Cloudflare / Google over HTTPS, addressed by IP so the
 * fallback itself never needs DNS.
 */
object FallbackDns : Dns {
    private val cache = HashMap<String, Pair<Long, List<InetAddress>>>()
    private val resolvers = listOf(
        "https://1.1.1.1/dns-query?type=A&name=",
        "https://8.8.8.8/resolve?type=A&name=",
    )

    // 3.24 (review C21): names the system resolver could not find go straight to the saved secure answer (no
    // waiting for the system lookup to fail again); both secure resolvers are asked at once; a name neither knows
    // fails at once for 30 s instead of re-asking on every call.
    private val needsDoh = HashSet<String>()
    private val missing = HashMap<String, Long>()
    private val pool = java.util.concurrent.Executors.newCachedThreadPool { r -> Thread(r, "doh").apply { isDaemon = true } }

    override fun lookup(hostname: String): List<InetAddress> {
        val now = System.currentTimeMillis()
        if (synchronized(cache) { hostname in needsDoh }) {
            synchronized(cache) { cache[hostname] }?.let { (until, ips) -> if (now < until) return ips }
        }
        try {
            return Dns.SYSTEM.lookup(hostname)
        } catch (e: UnknownHostException) {
            synchronized(cache) { cache[hostname] }?.let { (until, ips) ->
                if (now < until) return ips.also { synchronized(cache) { needsDoh += hostname } }
            }
            if ((synchronized(cache) { missing[hostname] } ?: 0L) > now) throw e
            val ips = firstAnswer(hostname)
            if (ips.isNotEmpty()) {
                synchronized(cache) {
                    cache[hostname] = (System.currentTimeMillis() + 300_000) to ips
                    needsDoh += hostname
                    missing.remove(hostname)
                }
                return ips
            }
            synchronized(cache) { missing[hostname] = System.currentTimeMillis() + 30_000 }
            throw e
        }
    }

    /** Both resolvers at the same time; the first non-empty answer wins (each has its own 4 s timeouts). */
    private fun firstAnswer(hostname: String): List<InetAddress> {
        val cs = java.util.concurrent.ExecutorCompletionService<List<InetAddress>>(pool)
        resolvers.forEach { r -> cs.submit { runCatching { query(r + hostname) }.getOrDefault(emptyList()) } }
        repeat(resolvers.size) {
            val got = runCatching { cs.poll(9, TimeUnit.SECONDS)?.get() }.getOrNull()
            if (!got.isNullOrEmpty()) return got
        }
        return emptyList()
    }

    private fun query(url: String): List<InetAddress> {
        val c = URL(url).openConnection() as HttpURLConnection
        c.connectTimeout = 4_000
        c.readTimeout = 4_000
        c.setRequestProperty("Accept", "application/dns-json")
        try {
            val answers = JSONObject(c.inputStream.use { String(it.readBytes()) }).optJSONArray("Answer")
                ?: return emptyList()
            return (0 until answers.length()).map { answers.getJSONObject(it) }
                .filter { it.optInt("type") == 1 }
                .map { InetAddress.getByName(it.getString("data")) }  // a literal IP: no lookup
        } finally {
            c.disconnect()
        }
    }

    /** Client for tunnel calls; per-call timeouts come from [OkHttpClient.newBuilder]. */
    val client: OkHttpClient = OkHttpClient.Builder()
        .dns(this)
        .connectTimeout(10, TimeUnit.SECONDS)
        .build()
}
