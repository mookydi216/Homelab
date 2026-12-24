package dev.homelab.phone

import android.content.Context
import org.json.JSONObject

/** The "Show manga in Home's Continue row" choice must stick. A missing server key means "keep the phone's choice",
 *  never "turn it back on". Kept as small pure helpers so the rule can be unit-tested without Android. */
internal object ContinuePrefs {
    const val KEY = "continue_manga"

    fun resolve(remotePrefs: JSONObject?, stored: Boolean): Boolean =
        if (remotePrefs != null && remotePrefs.has(KEY)) remotePrefs.optBoolean(KEY, stored) else stored

    /** When an older device saves books state without this key, keep the phone's copy of it. */
    fun preserved(remotePrefs: JSONObject?, localPrefs: JSONObject?): JSONObject {
        val out = remotePrefs ?: JSONObject()
        if (localPrefs != null && localPrefs.has(KEY) && !out.has(KEY))
            out.put(KEY, localPrefs.optBoolean(KEY))
        return out
    }

    /** The phone's own saved choice, read once when the Home row is first composed. */
    fun stored(id: String, default: Boolean = true): Boolean = runCatching {
        val raw = Repo.app.getSharedPreferences("books_state", Context.MODE_PRIVATE).getString(id.take(8), "") ?: "{}"
        val prefs = JSONObject(raw).optJSONObject("prefs")
        if (prefs != null && prefs.has(KEY)) prefs.optBoolean(KEY, default) else default
    }.getOrDefault(default)
}

/** A freshly downloaded manga chapter with no reading position yet. It still belongs in Continue. */
internal data class ContinueRecentCard(
    val title: String, val line: String, val iid: String, val mid: String, val at: Long,
)

internal object ContinueManga {
    private fun ms(epoch: Long): Long = if (epoch in 1..99_999_999_999L) epoch * 1000 else epoch

    /** Recent rows come from /v1/manga; the shelf supplies the English title and the series key for Next. */
    fun recent(state: JSONObject?, shelf: List<JSONObject>?, max: Int = 2): List<ContinueRecentCard> {
        val byMid = shelf.orEmpty().associateBy {
            it.optString("mid").ifBlank { it.optString("id") }
        }
        return state?.optJSONArray("recent").objects().asSequence()
            .mapNotNull { r ->
                val iid = r.optString("iid")
                val mid = r.optString("mid")
                if (iid.isBlank()) return@mapNotNull null
                val series = byMid[mid]
                val title = series?.optString("title_en").takeIf { !it.isNullOrBlank() }
                    ?: series?.optString("title").takeIf { !it.isNullOrBlank() }
                    ?: r.optString("title").ifBlank { r.optString("name") }
                val chapter = r.optString("chapter").ifBlank { r.optString("name") }
                ContinueRecentCard(
                    title = title.ifBlank { "Manga" },
                    line = if (chapter.isBlank()) "New manga chapter" else "New manga chapter · Ch $chapter",
                    iid = iid, mid = mid, at = ms(r.optLong("at")),
                )
            }
            .sortedByDescending { it.at }
            // One card per series, like the chapters already opened: keep the newest, not the first row seen.
            .distinctBy { it.mid.ifBlank { it.iid } }
            .take(max)
            .toList()
    }
}
