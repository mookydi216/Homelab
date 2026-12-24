package dev.homelab.phone

/**
 * A tiny view of the book metadata sidecar. Deliberately free of Android and JSON types so the
 * ranking in [BookRecommend] can be unit tested with plain lists and maps.
 */
data class BookMetaView(
    val title: String = "",
    val author: String = "",
    val series: String = "",
    val number: Float = 0f,
)

/**
 * "If you liked this". Everything here is a heuristic over what is already on the device
 * (titles, folders, saved metadata and reading places) - there is deliberately no network lookup.
 */
object BookRecommend {
    private const val DAY = 24L * 60 * 60 * 1000L
    private val WORDS = Regex("[a-z0-9]+")
    // Series markers and filler words carry no taste signal, so they are ignored in the title overlap.
    private val STOP = setOf(
        "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "at", "by", "from",
        "is", "it", "as", "de", "la", "le", "el", "book", "bk", "vol", "volume", "part", "series",
        "novel", "ebook",
    )

    private data class Scored(val item: LibItem, val score: Int, val reason: String)

    /**
     * [history] is id -> last reading time (epoch ms). [progress] is id -> read fraction (0..1) and
     * is optional so a caller that only knows timestamps still gets useful results; when it is
     * supplied, books at 80% or more are excluded. The seed itself is always excluded.
     */
    fun suggest(
        seed: LibItem,
        all: List<LibItem>,
        meta: Map<String, BookMetaView>,
        history: Map<String, Long>,
        progress: Map<String, Float> = emptyMap(),
    ): List<Pair<LibItem, String>> {
        val seedSeries = seriesOf(seed, meta)
        val seedNumber = numberOf(seed, meta)
        val seedAuthor = authorOf(seed, meta)
        val seedWords = wordsOf(seed.title)
        val seedAt = history[seed.id] ?: 0L
        // "Heavily read" cannot be measured from a single timestamp, so this is approximated by
        // "the seed has a reading place, or is well into the book". Honest, but only a proxy.
        val seedActive = seedAt > 0L || (progress[seed.id] ?: 0f) >= 0.5f

        return all.filter { it.id != seed.id && (progress[it.id] ?: 0f) < 0.8f }
            .mapNotNull { b ->
                val nextInSeries = seedSeries != null && seedSeries == seriesOf(b, meta) &&
                    seedNumber != null && numberOf(b, meta) == seedNumber + 1f
                val sameAuthor = seedAuthor.isNotBlank() && seedAuthor == authorOf(b, meta)
                val sameFolder = seed.folder.isNotBlank() && seed.folder == b.folder
                val overlap = seedWords.intersect(wordsOf(b.title)).size
                val at = history[b.id] ?: 0L
                val nearTime = seedActive && seedAt > 0L && at > 0L && kotlin.math.abs(at - seedAt) <= 30L * DAY
                if (!nextInSeries && !sameAuthor && !sameFolder && overlap == 0 && !nearTime) return@mapNotNull null
                // The reason follows the strength of the signal, not the size of the total score.
                val reason = when {
                    nextInSeries -> "Next in series"
                    sameAuthor -> "Same author"
                    sameFolder -> "Same collection"
                    overlap > 0 -> "Similar title"
                    else -> "Read around the same time"
                }
                val score = (if (nextInSeries) 100 else 0) + (if (sameAuthor) 60 else 0) +
                    (if (sameFolder) 30 else 0) + (overlap.coerceAtMost(4) * 12) + (if (nearTime) 8 else 0)
                Scored(b, score, reason)
            }
            .sortedWith(compareByDescending<Scored> { it.score }.thenBy { it.item.title.lowercase() })
            .take(8)
            .map { it.item to it.reason }
    }

    private fun authorOf(i: LibItem, meta: Map<String, BookMetaView>): String =
        meta[i.id]?.author?.trim()?.lowercase().orEmpty()

    private fun seriesOf(i: LibItem, meta: Map<String, BookMetaView>): String? =
        meta[i.id]?.series?.trim()?.lowercase()?.takeIf { it.isNotBlank() } ?: BookSeries.name(i.title)

    /** Saved metadata wins; otherwise use the number BookSeries can read out of the title. */
    private fun numberOf(i: LibItem, meta: Map<String, BookMetaView>): Float? =
        meta[i.id]?.number?.takeIf { it > 0f } ?: BookSeries.number(i.title)

    private fun wordsOf(title: String): Set<String> =
        WORDS.findAll(title.lowercase()).map { it.value }.filter { it !in STOP && it.length > 1 }.toSet()
}
