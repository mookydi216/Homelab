package dev.homelab.finder

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONObject

/** Minimal store: the paired servers plus the three find-my-watch calls. Nothing else. */
object Repo {
    lateinit var app: Context
    lateinit var prefs: Prefs
    lateinit var api: Api

    val servers = MutableStateFlow<List<Server>>(emptyList())
    @Volatile var foreground = false

    fun init(ctx: Context) {
        app = ctx.applicationContext
        prefs = Prefs(app)
        api = Api(app, prefs)
        servers.value = prefs.servers
    }

    fun server(id: String) = servers.value.firstOrNull { it.id == id }

    fun saveServer(s: Server) {
        servers.update { list -> if (list.any { it.id == s.id }) list.map { if (it.id == s.id) s else it } else list + s }
        prefs.servers = servers.value
    }

    fun removeServer(id: String) {
        servers.update { list -> list.filterNot { it.id == id } }
        prefs.servers = servers.value
    }

    private suspend fun call(id: String, method: String, path: String, body: JSONObject? = null, timeout: Int = 30_000): JSONObject? {
        val s = server(id) ?: throw IllegalStateException("Unknown server")
        return api.call(s, method, path, body, timeout)
    }

    private fun enc(s: String) = android.net.Uri.encode(s)

    /** Reading registers this phone as a viewer (so the watch can warn its wearer). */
    suspend fun locatorView(id: String) = call(id, "GET", "/v1/locator?name=${enc(android.os.Build.MODEL ?: "Phone")}")
    suspend fun locatorSettings(id: String, body: JSONObject) = call(id, "POST", "/v1/locator/settings", body)
    suspend fun locatorBoost(id: String, seconds: Int) = call(id, "POST", "/v1/locator/boost", JSONObject().put("seconds", seconds))
    /** One fresh high-accuracy fix right now (the watch is woken through its long-poll). */
    suspend fun locatorLocate(id: String) = call(id, "POST", "/v1/locator/locate", JSONObject())

    /** "Refresh connection": re-find the PC on Wi-Fi, or ask the saved tunnel for its newest address. */
    suspend fun refreshConnection(id: String): String {
        val s = server(id) ?: return "Unknown server"
        api.resetRoute(id)
        if (Net.onWifi(app)) {
            Lan.refresh(app, s)?.let { fresh ->
                if (fresh != s) saveServer(fresh)
                return "Found ${s.name} on Wi-Fi" + if (fresh.url != s.url) " · tunnel updated" else ""
            }
        }
        if (s.url.isBlank()) return "Not found on this Wi-Fi, and no tunnel address is saved"
        val url = runCatching {
            kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                api.send(s, s.url, "GET", "/v1/tunnel", ByteArray(0), 15_000)?.optString("url")
            }
        }.getOrNull() ?: return "The saved tunnel isn't answering. Connect to the home Wi-Fi, or edit the tunnel address."
        if (url.isNotBlank() && url != s.url) {
            saveServer(s.copy(url = url))
            return "Tunnel moved — updated"
        }
        return "Tunnel OK"
    }

    fun setTunnel(id: String, url: String) {
        val s = server(id) ?: return
        var u = url.trim().trimEnd('/')
        if (u.isNotBlank() && !u.startsWith("http")) u = "https://$u"
        saveServer(s.copy(url = u))
        api.resetRoute(id)
    }

    /** If the tunnel address changed (server restarted) and we're home, pick up the new one. */
    suspend fun recover(id: String) {
        val s = server(id) ?: return
        val fresh = Lan.refresh(app, s)
        if (fresh != null && fresh != s) saveServer(fresh)
    }
}
