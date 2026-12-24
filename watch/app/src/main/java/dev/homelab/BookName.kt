package dev.homelab

/**
 * Readable audiobook names on a small screen (owner request 2026-11-23: "support the new type of audiobooks").
 * Audiobooks now sit next to their e-book with the e-book's long download name
 *   "Ancillary Mercy (Imperial Radch Book 3) -- Leckie, Ann -- Imperial Radch, #3, 2015 -- Orbit ... -- Anna's Archive"
 * and AI-read copies are "<name> - AI narration". This turns those into "Ancillary Mercy (Imperial Radch Book 3) · Ann Leckie"
 * and "All These Worlds (3) · AI voice". Plain names ("Heavens river(4)") stay as they are.
 */
object BookName {
    private val AI = Regex("""\s*-\s*AI narration\s*$""", RegexOption.IGNORE_CASE)
    private val AUTHOR_TITLE = Regex("""^(.+?) - (.+)$""")

    fun clean(raw: String): String {
        var t = raw.trim()
        val ai = AI.containsMatchIn(t)
        t = t.replace(AI, "")
        val parts = t.split(" -- ").map { it.trim() }.filter { it.isNotEmpty() }
        var title = parts.firstOrNull() ?: t
        var author = parts.getOrNull(1)?.takeIf { !it.first().isDigit() }
        if (parts.size == 1) {   // "Author - Title" (a folder named by the uploader)
            AUTHOR_TITLE.find(t)?.let { m ->
                if (m.groupValues[1].split(" ").size in 2..4 && m.groupValues[1].none { it.isDigit() }) {
                    author = m.groupValues[1]; title = m.groupValues[2]
                }
            }
        }
        title = title.replace("_ ", ": ").replace('_', ' ').trim()
        author = author?.substringBefore(';')?.trim()?.let { a ->
            if (a.count { it == ',' } == 1) a.split(',').let { "${it[1].trim()} ${it[0].trim()}" } else a   // "Leckie, Ann"
        }?.takeIf { it.isNotBlank() && it.length < 40 }
        return listOfNotNull(title, author, if (ai) "AI voice" else null).joinToString(" · ")
    }
}
