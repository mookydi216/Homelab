package dev.homelab.phone

/**
 * Typo-tolerant matching for every list the app filters itself (owner request 2026-11-23: "error tolerant search
 * for local searches"). A query matches when each of its words is found in the text, or is close to one of the
 * text's words: one typo allowed from 4 letters, two from 7, as a whole word or as the start of a word while
 * typing ("morti" finds "Morty", "chlidren" finds "Children", "spiderman" finds "Spider-Man"). Accents ignored.
 */
object Fuzzy {
    private val nonWord = Regex("[^\\p{L}\\p{N}]+")
    private val marks = Regex("\\p{Mn}+")

    /** Lower case, no accents, everything that is not a letter or digit as one space. */
    fun norm(s: String): String = if (s.all { it.code < 128 }) plain(s) else
        marks.replace(java.text.Normalizer.normalize(s, java.text.Normalizer.Form.NFD), "").lowercase().replace(nonWord, " ").trim()

    /** The same for plain ASCII (most titles and log lines) without the expressions, which are slow on a long list. */
    private fun plain(s: String): String {
        val out = StringBuilder(s.length)
        for (c in s) when (c) {
            in 'a'..'z', in '0'..'9' -> out.append(c)
            in 'A'..'Z' -> out.append(c + 32)
            else -> if (out.isNotEmpty() && out.last() != ' ') out.append(' ')
        }
        if (out.isNotEmpty() && out.last() == ' ') out.setLength(out.length - 1)
        return out.toString()
    }

    private class Query(val text: String, val norm: String) { val words = norm.split(' ').filter { it.isNotEmpty() } }
    @Volatile private var last = Query("", "")
    /** One query is matched against a whole list, so the last one is kept. */
    private fun parsed(q: String): Query = last.takeIf { it.text == q } ?: Query(q, norm(q)).also { last = it }

    private fun allowed(w: String) = when { w.length >= 7 -> 2; w.length >= 4 -> 1; else -> 0 }

    /** Edit distance, giving up early once it is past [max]. */
    private fun dist(a: String, b: String, max: Int): Int {
        if (kotlin.math.abs(a.length - b.length) > max) return max + 1
        var prev = IntArray(b.length + 1) { it }
        for (i in 1..a.length) {
            val cur = IntArray(b.length + 1); cur[0] = i
            var best = cur[0]
            for (j in 1..b.length) {
                cur[j] = minOf(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + if (a[i - 1] == b[j - 1]) 0 else 1)
                best = minOf(best, cur[j])
            }
            if (best > max) return max + 1
            prev = cur
        }
        return prev[b.length]
    }

    private fun close(w: String, t: String): Boolean {
        val k = allowed(w)
        if (k == 0) return t.startsWith(w)
        return dist(w, t, k) <= k || (t.length > w.length && dist(w, t.take(w.length), k) <= k)
    }

    /** True when every word of [query] is in [text] or close to one of its words. A blank query matches all. */
    fun matches(query: String, text: String): Boolean {
        val q = parsed(query).words
        return q.isEmpty() || matches(q, norm(text))
    }

    private fun matches(q: List<String>, t: String): Boolean {
        if (q.all { it in t }) return true
        val words = t.split(' ').filter { it.isNotEmpty() }
        val glued = t.replace(" ", "")
        return q.all { w -> t.contains(w) || glued.contains(w) || words.any { close(w, it) } }
    }

    /** 2 = every word found as typed, 1 = found with typos, 0 = no match (for sorting the exact hits first). */
    fun score(query: String, text: String): Int {
        val q = parsed(query)
        val t = norm(text)
        return if (q.norm in t) 2 else if (q.words.isEmpty() || matches(q.words, t)) 1 else 0
    }
}
