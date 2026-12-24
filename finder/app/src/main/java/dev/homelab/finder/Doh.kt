package dev.homelab.finder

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

    override fun lookup(hostname: String): List<InetAddress> {
        try {
            return Dns.SYSTEM.lookup(hostname)
        } catch (e: UnknownHostException) {
            synchronized(cache) { cache[hostname] }?.let { (until, ips) ->
                if (System.currentTimeMillis() < until) return ips
            }
            for (r in resolvers) {
                val ips = runCatching { query(r + hostname) }.getOrNull()
                if (!ips.isNullOrEmpty()) {
                    synchronized(cache) { cache[hostname] = (System.currentTimeMillis() + 300_000) to ips }
                    return ips
                }
            }
            throw e
        }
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
