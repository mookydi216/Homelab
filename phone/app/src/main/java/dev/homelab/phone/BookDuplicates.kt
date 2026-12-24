package dev.homelab.phone

/**
 * Duplicate finder. This compares titles and authors, NOT file contents: different editions of one
 * book (or unrelated books with the same title) can land in a group, and the same book under a
 * different title will not. Check a group by eye before deleting anything.
 */
object BookDuplicates {
    data class Group(val key: String, val items: List<LibItem>)

    private val EXT = Regex("\\.(epub|mobi|azw3?|pdf|txt|cbz|cbr|djvu|fb2|html?|rtf|docx?)$", RegexOption.IGNORE_CASE)
    private val SCRUB = Regex("[^a-z0-9]+")
    private val R_HASHNUM = Regex("#\\s*\\d+")
    private val R_BOOKNUM = Regex("\\b(?:book|bk|vol|volume|part)[\\s_.]*\\d+")
    private val R_PARENNUM = Regex("\\(\\s*\\d+\\s*\\)")
    private val R_COMMANUM = Regex(",\\s*\\d+\\s*\\)")
    private val R_SPACES = Regex("\\s+")   // 3.24 (review B3): compiled once
    private val COMMON = Regex("\\b(the|a|an|of|and|to|in|on|is|de|la|le|el)\\b")

    fun find(all: List<LibItem>, meta: Map<String, BookMetaView>): List<Group> {
        val byTitle = HashMap<String, MutableList<LibItem>>()
        for (b in all) {
            val t = normalizeTitle(b.title)
            if (t.isBlank()) continue
            byTitle.getOrPut(t) { mutableListOf() } += b
        }
        val out = mutableListOf<Group>()
        byTitle.forEach { (title, list) ->
            val known = list.map { authorOf(it, meta) }.filter { it.isNotBlank() }.distinct().sorted()
            list.groupBy { authorOf(it, meta) }.forEach { (author, items) ->
                // An unknown author is a wildcard: it joins a single known author for this title,
                // or stays on its own when the title genuinely belongs to more than one author.
                val merged = if (author.isBlank() && known.size == 1) {
                    (items + list.filter { authorOf(it, meta) == known.first() }).distinctBy { it.id }
                } else items
                if (merged.size > 1) {
                    val key = "$title|${author.ifBlank { known.firstOrNull().orEmpty() }}"
                    out += Group(key, merged.sortedBy { it.title.lowercase() })
                }
            }
        }
        return out.sortedWith(compareByDescending<Group> { it.items.size }.thenBy { it.key })
    }

    /**
     * Which copy to keep. Priority order: newest reading place, then a copy kept offline/pinned on
     * this phone, then one with a sibling audiobook, then the newest file. A stand-in for "most
     * useful copy", not a quality check on the file itself. Groups always contain at least two.
     */
    fun suggestKeep(group: Group, history: Map<String, Long>, offline: Set<String>): LibItem =
        group.items.maxWith(
            compareBy<LibItem> { history[it.id] ?: 0L }
                .thenBy { it.id in offline }
                .thenBy { it.hasAudio }
                .thenBy { it.mtime }
        )

    /**
     * Lowercase, drop a trailing ebook extension and the series number BookSeries recognises,
     * drop punctuation and common words ("the", "a", "of" ...), then collapse whitespace.
     */
    private fun normalizeTitle(raw: String): String {
        var s = raw.trim().lowercase()
        s = s.replace(EXT, "")
        if (BookSeries.number(s) != null) {
            s = s.replace(R_HASHNUM, " ")
            s = s.replace(R_BOOKNUM, " ")
            s = s.replace(R_PARENNUM, " ")
            s = s.replace(R_COMMANUM, " )")
        }
        s = s.replace(SCRUB, " ")
        s = s.replace(COMMON, " ")
        return s.replace(R_SPACES, " ").trim()
    }

    /** Saved author when there is one; otherwise the first path segment of the folder as a stand-in. */
    private fun authorOf(i: LibItem, meta: Map<String, BookMetaView>): String =
        meta[i.id]?.author?.trim()?.lowercase()?.takeIf { it.isNotBlank() }
            ?: i.folder.split('/').map { it.trim() }.firstOrNull { it.isNotBlank() }?.lowercase()
            ?: ""
}
