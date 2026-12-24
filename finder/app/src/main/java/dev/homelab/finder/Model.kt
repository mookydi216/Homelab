package dev.homelab.finder

import org.json.JSONArray
import org.json.JSONObject

/** A paired server (the homelab agent that relays the watch's position). `id` is its key fingerprint. */
data class Server(
    val id: String,
    val name: String,
    val token: String,
    val url: String,   // tunnel (may change; refreshed over Wi-Fi)
    val lanUrl: String, // http://<ip>:8791 on the home Wi-Fi
    val mac: String = "",
    val broadcast: String = "",
) {
    fun toJson(): JSONObject = JSONObject().put("id", id).put("n", name).put("t", token).put("u", url)
        .put("l", lanUrl).put("mac", mac).put("bc", broadcast)

    companion object {
        fun fromJson(o: JSONObject) = Server(
            o.getString("id"), o.optString("n"), o.optString("t"), o.optString("u"), o.optString("l"),
            o.optString("mac"), o.optString("bc"),
        )
    }
}

fun JSONArray?.objects(): List<JSONObject> =
    if (this == null) emptyList() else (0 until length()).map { getJSONObject(it) }
