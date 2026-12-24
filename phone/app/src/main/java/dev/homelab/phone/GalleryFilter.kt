package dev.homelab.phone

import android.content.Context
import org.json.JSONObject

/**
 * The gallery's All / Photos / Videos / Screenshots filter.
 *
 * The server (agent 2.4.29+) sorts every item into a category from its path (`cat` = photo | video | screenshot) and sends `counts` for the
 * badges. An older server has neither: then the chips are All / Photos / Videos using the old `kind` filter (image | video), where a
 * screenshot is just an image, and the Screenshots chip is hidden. The request always carries both `kind` and `cat`, so either server
 * answers the way it understands.
 */
object GalleryFilter {
    const val ALL = ""
    const val PHOTO = "photo"
    const val VIDEO = "video"
    const val SCREENSHOT = "screenshot"

    private val CHIPS = listOf(ALL to "All", PHOTO to "Photos", VIDEO to "Videos", SCREENSHOT to "Screenshots")

    /** The chips to show: Screenshots needs a server that classifies them. */
    fun chips(serverClassifies: Boolean): List<Pair<String, String>> = if (serverClassifies) CHIPS else CHIPS.filter { it.first != SCREENSHOT }

    /** What an older server understands for the same choice. */
    fun legacyKind(cat: String): String = when (cat) { PHOTO, SCREENSHOT -> "image"; VIDEO -> "video"; else -> "" }

    fun query(offset: Int, cat: String, limit: Int = 300): String =
        "offset=$offset&limit=$limit&kind=${legacyKind(cat)}&cat=$cat"

    /** "Photos 1234" when the server gave counts, else just the label. */
    fun chipLabel(label: String, counts: Map<String, Int>?, key: String): String {
        val n = counts?.get(if (key == ALL) "all" else key) ?: return label
        return "$label $n"
    }

    fun parseCounts(o: JSONObject?): Map<String, Int>? =
        o?.let { c -> listOf("all", PHOTO, VIDEO, SCREENSHOT).associateWith { c.optInt(it) } }

    /** A saved choice that makes no sense (unknown value, or Screenshots on a server that cannot classify them) falls back to All. */
    fun normalize(saved: String?, serverClassifies: Boolean): String = when (saved) {
        PHOTO, VIDEO -> saved
        SCREENSHOT -> if (serverClassifies) SCREENSHOT else ALL
        else -> ALL
    }

    private const val PREFS = "gallery"
    private const val KEY = "filter"

    /** Remembered on this phone across app starts (one choice for all servers). */
    fun saved(ctx: Context): String = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY, ALL) ?: ALL

    fun save(ctx: Context, cat: String) {
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString(KEY, cat).apply()
    }
}
