package dev.homelab.phone

import org.json.JSONObject

/**
 * The phone side of the Series/Anime split (owner 2026-11-26). Sonarr's `anime` tag is the only authority:
 * the agent sends normalised title sets via `/v1/media/split`, and every media list hides titles that belong
 * to the other page. An empty set always means "no authority available" — show the list rather than hide it.
 */
internal data class MediaTitles(val anime: Set<String> = emptySet(), val series: Set<String> = emptySet()) {
    val available get() = anime.isNotEmpty() || series.isNotEmpty()
    // asked once per row of every list, so worked out once per answer from the server
    internal val animeCores by lazy { anime.map { it.replace(MediaSplit.YEAR, "") }.toSet() }
    internal val seriesCores by lazy { series.map { it.replace(MediaSplit.YEAR, "") }.toSet() }
}

internal object MediaSplit {
    private val NON_ALNUM = Regex("[^a-z0-9]+")
    internal val YEAR = Regex("\\s+(?:19|20)\\d{2}$")

    /** Exactly the agent's `_norm`, so a title sent by Sonarr and a Jellyfin/Prowlarr row compare the same. */
    fun norm(value: String?): String = NON_ALNUM.replace((value ?: "").lowercase(), " ").trim()

    /** Sonarr may store "Vinland Saga (2019)" while Jellyfin says "Vinland Saga"; compare without the year too. */
    private fun core(value: String?): String = norm(value).replace(YEAR, "")

    fun parse(root: JSONObject?): MediaTitles {
        if (root == null) return MediaTitles()
        val anime = root.optJSONArray("anime").strings().toSet()
        val series = root.optJSONArray("series").strings().toSet()
        // Older agents only exposed the anime half as `titles`; keep working with those too.
        return MediaTitles(if (anime.isEmpty()) root.optJSONArray("titles").strings().toSet() else anime, series)
    }

    private fun matches(name: String?, known: Set<String>, cores: Set<String>): Boolean {
        val candidate = norm(name)
        val short = candidate.replace(YEAR, "")
        if (candidate.isBlank()) return false
        if (candidate in known || short in known) return true
        if (short in cores) return true
        // Jellyfin/Prowlarr rows often append a year, season or release tag ("Attack on Titan (2013) 1080p").
        // Accept a full-title prefix only, never a loose substring, so "Lost" cannot swallow every "Lost in…".
        return cores.any { k -> k.length >= 6 && k != short && short.startsWith("$k ") }
    }

    fun isAnime(name: String?, titles: MediaTitles) = titles.anime.isNotEmpty() && matches(name, titles.anime, titles.animeCores)
    fun isSeries(name: String?, titles: MediaTitles) = titles.series.isNotEmpty() && matches(name, titles.series, titles.seriesCores)

    /** Jellyfin episodes have `seriesName` plus a short `name` like "S01E02"; prefer the show. */
    internal fun rowTitle(row: JSONObject): String =
        row.optString("seriesName").takeIf { it.isNotBlank() }
            ?: row.optString("name").takeIf { it.isNotBlank() }
            ?: row.optString("title")

    fun withinSeries(rows: List<JSONObject>, titles: MediaTitles): List<JSONObject> =
        if (titles.anime.isEmpty()) rows else rows.filterNot { isAnime(rowTitle(it), titles) }

    fun withinAnime(rows: List<JSONObject>, titles: MediaTitles): List<JSONObject> =
        if (titles.series.isEmpty()) rows else rows.filterNot { isSeries(rowTitle(it), titles) }

    /** For plain title lists (Sonarr catalogue / Prowlarr hits) where we only have the title string. */
    fun withinSeriesTitles(names: List<String>, titles: MediaTitles): List<String> =
        if (titles.anime.isEmpty()) names else names.filterNot { isAnime(it, titles) }

    fun withoutSeriesTitles(names: List<String>, titles: MediaTitles): List<String> =
        if (titles.series.isEmpty()) names else names.filterNot { isSeries(it, titles) }
}

/**
 * Main media shelves show only finished files (owner request 2026-11-28). A torrent still hashing,
 * downloading or waiting in qBittorrent is not a library item yet; it lives behind the small Downloads
 * button. Matching is deliberately conservative: a full normalised title or a clear title prefix only.
 */
internal object PartialDownloads {
    private val MEDIA_CATEGORIES = setOf("movies", "series", "tv", "anime")
    private val ACTIVE_STATES = setOf("downloading", "forceddl", "metadl", "stalleddl", "checkingdl", "allocating", "queueddl")

    fun active(torrents: List<JSONObject>): List<String> = torrents.mapNotNull { t ->
        val name = t.optString("name").takeIf { it.isNotBlank() } ?: return@mapNotNull null
        val category = t.optString("category").lowercase()
        val state = t.optString("state").lowercase().replace(" ", "")
        val busy = t.optDouble("progress", 100.0) < 99.5 &&
            (state in ACTIVE_STATES || t.optDouble("dlspeed", 0.0) > 0)
        if (busy && (category.isEmpty() || category in MEDIA_CATEGORIES)) name else null
    }

    private fun core(name: String) = MediaSplit.norm(name).replace(MediaSplit.YEAR, "")

    private fun matches(name: String, active: List<String>): Boolean {
        val candidate = core(name)
        return candidate.length >= 5 &&
            active.any { other -> candidate == other || candidate.startsWith("$other ") || other.startsWith("$candidate ") }
    }

    /** Hide rows whose file is still arriving; keep everything else (including offline/failed torrents). */
    fun completeOnly(rows: List<JSONObject>, active: List<String>): List<JSONObject> {
        val busy = active.map(::core).filter { it.length >= 5 }
        return if (busy.isEmpty()) rows else rows.filterNot { matches(MediaSplit.rowTitle(it), busy) }
    }
}
