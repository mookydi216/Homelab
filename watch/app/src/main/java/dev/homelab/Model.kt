package dev.homelab

import org.json.JSONArray
import org.json.JSONObject

/** A paired server. `id` is its key fingerprint (stable, reveals nothing). */
data class Server(
    val id: String,
    val name: String,
    val token: String,
    val url: String, // tunnel (may change; refreshed over Wi-Fi)
    val lanUrl: String, // http://<ip>:8791 on the home Wi-Fi
    val mac: String, // for Wake-on-LAN
    val broadcast: String,
    val game: Boolean = false, // a gaming PC with Sunshine (remembered so it shows while off)
) {
    fun toJson(): JSONObject = JSONObject().put("id", id).put("n", name).put("t", token).put("u", url)
        .put("l", lanUrl).put("mac", mac).put("bc", broadcast).put("g", game)

    companion object {
        fun fromJson(o: JSONObject) = Server(
            o.getString("id"), o.optString("n"), o.optString("t"), o.optString("u"), o.optString("l"),
            o.optString("mac"), o.optString("bc"), o.optBoolean("g"),
        )
    }
}

data class Disk(val mount: String, val percent: Int)
data class Container(val name: String, val image: String, val state: String, val status: String, val health: String, val ports: List<Int>) {
    val running get() = state == "running"
    val bad get() = health == "unhealthy" || state in setOf("exited", "dead") && !status.startsWith("Exited (0)")
}
data class WebApp(val name: String, val url: String, val container: String, val ok: Boolean, val code: Int, val ms: Int, val auto: Boolean)
data class Action(val id: String, val name: String, val confirm: Boolean, val background: Boolean)
data class Job(val id: String, val name: String, val done: Boolean, val code: Int?, val out: List<String>)
data class Alert(val id: String, val text: String)

/** A pen asking to connect or enrol, waiting for your Approve/Deny here. */
data class PendingAccess(val aid: String, val text: String)

/** Sunshine on a gaming PC. state: ready (Moonlight can connect) | streaming | down. */
data class Gaming(val service: String, val state: String, val game: String) {
    val ready get() = state == "ready" || state == "streaming"
}

/** Everything one sync returns about a server. */
data class Overview(
    val name: String,
    val cpu: Int,
    val load: List<Double>,
    val mem: Int,
    val disks: List<Disk>,
    val temp: Int?,
    val uptime: Long,
    val rx: Long,
    val tx: Long,
    val gpu: JSONObject?,
    val containers: List<Container>,
    val dockerError: String,
    val apps: List<WebApp>,
    val actions: List<Action>,
    val jobs: List<Job>,
    val alerts: List<Alert>,
    val pendingAccess: List<PendingAccess>,
    val claudeOn: Boolean,
    val claudeStatus: String,
    val claudePending: Boolean,
    val gaming: Gaming?,
    val drives: List<JSONObject> = emptyList(), // SMART: dev, m, ok, t, h, wear, rs
    val backups: List<JSONObject> = emptyList(), // n, age, max, ok
    val services: List<JSONObject> = emptyList(), // u, a (active), s (sub), d, mine
    val lan: JSONObject? = null, // n, new[], wan{ok, ms}, speed{down, at}
    val steam: Boolean = false,
    val schedules: Int = 0,
) {
    val diskMax get() = disks.maxOfOrNull { it.percent } ?: 0

    companion object {
        fun parse(o: JSONObject): Overview {
            val h = o.optJSONObject("h") ?: JSONObject()
            val cl = o.optJSONObject("cl") ?: JSONObject()
            return Overview(
                name = o.optString("n"),
                cpu = h.optInt("cpu"),
                load = h.optJSONArray("load")?.let { a -> (0 until a.length()).map { a.getDouble(it) } } ?: emptyList(),
                mem = h.optInt("mem"),
                disks = h.optJSONArray("disks").objects().map { Disk(it.optString("m"), it.optInt("p")) },
                temp = if (h.isNull("temp") || !h.has("temp")) null else h.optInt("temp"),
                uptime = h.optLong("up"),
                rx = h.optLong("rx"),
                tx = h.optLong("tx"),
                gpu = h.optJSONObject("gpu"),
                containers = o.optJSONArray("k").objects().map {
                    Container(it.optString("n"), it.optString("img"), it.optString("st"), it.optString("s"),
                        it.optString("h"), it.optJSONArray("ports")?.let { a -> (0 until a.length()).map(a::getInt) } ?: emptyList())
                },
                dockerError = o.optString("kerr"),
                apps = o.optJSONArray("a").objects().map {
                    WebApp(it.optString("n"), it.optString("url"), it.optString("c"), it.optInt("ok") == 1,
                        it.optInt("code"), it.optInt("ms"), it.optInt("auto") == 1)
                },
                actions = o.optJSONArray("act").objects().map {
                    Action(it.optString("id"), it.optString("n"), it.optInt("confirm") == 1, it.optInt("bg") == 1)
                },
                jobs = o.optJSONArray("j").objects().map(::parseJob),
                alerts = o.optJSONArray("al").objects()
                    .filterNot { it.optString("id").startsWith("access:") }
                    .map { Alert(it.optString("id"), it.optString("x")) },
                pendingAccess = o.optJSONArray("al").objects()
                    .filter { it.optString("id").startsWith("access:") }
                    .map { PendingAccess(it.optString("aid"), it.optString("x")) },
                claudeOn = cl.optInt("on") == 1,
                claudeStatus = cl.optString("st", "idle"),
                claudePending = cl.optInt("pm") == 1,
                gaming = o.optJSONObject("g")?.let { Gaming(it.optString("svc"), it.optString("st"), it.optString("game")) },
                drives = o.optJSONArray("dk").objects(),
                backups = o.optJSONArray("bk").objects(),
                services = o.optJSONArray("sv").objects(),
                lan = o.optJSONObject("lan"),
                steam = o.optInt("steam") == 1,
                schedules = o.optInt("sch"),
            )
        }

        fun parseJob(o: JSONObject) = Job(
            o.optString("id"), o.optString("n"), o.optInt("done") == 1,
            if (o.isNull("code")) null else o.optInt("code"), o.optJSONArray("out").strings(),
        )
    }
}

fun JSONArray?.objects(): List<JSONObject> =
    if (this == null) emptyList() else (0 until length()).map { getJSONObject(it) }

fun JSONArray?.strings(): List<String> =
    if (this == null) emptyList() else (0 until length()).map { getString(it) }

fun uptimeLabel(seconds: Long): String = when {
    seconds >= 86_400 -> "${seconds / 86_400}d ${seconds % 86_400 / 3600}h"
    seconds >= 3600 -> "${seconds / 3600}h ${seconds % 3600 / 60}m"
    else -> "${seconds / 60}m"
}

fun rateLabel(bytesPerSecond: Long): String = when {
    bytesPerSecond >= 1_000_000 -> "%.1f MB/s".format(bytesPerSecond / 1_000_000.0)
    bytesPerSecond >= 1_000 -> "${bytesPerSecond / 1_000} KB/s"
    else -> "$bytesPerSecond B/s"
}

fun sizeLabel(bytes: Long): String = when {
    bytes >= 1_000_000 -> "%.1f MB".format(bytes / 1_000_000.0)
    bytes >= 1_000 -> "${bytes / 1_000} KB"
    else -> "$bytes B"
}
