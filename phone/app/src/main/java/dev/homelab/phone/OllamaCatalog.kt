package dev.homelab.phone

/**
 * Owner 2026-12-07: "make the pull model an automatic search with correction, like the manga and book search".
 * A built-in list of well-known Ollama models (no internet needed to search it), matched as you type:
 * family prefix first, then "contains", then names a typo or two away ("deepsek" -> deepseek-r1).
 */
internal object OllamaCatalog {
    private val families: Map<String, List<String>> = linkedMapOf(
        "qwen3" to listOf("0.6b", "1.7b", "4b", "8b", "14b", "30b", "32b"),
        "qwen3-coder" to listOf("30b"),
        "qwen2.5" to listOf("3b", "7b", "14b", "32b"),
        "qwen2.5-coder" to listOf("1.5b", "7b", "14b", "32b"),
        "qwen2.5vl" to listOf("3b", "7b", "32b"),
        "gemma3" to listOf("1b", "4b", "12b", "27b"),
        "gemma3n" to listOf("e2b", "e4b"),
        "gemma4" to listOf("12b"),
        "llama3.2" to listOf("1b", "3b"),
        "llama3.2-vision" to listOf("11b"),
        "llama3.1" to listOf("8b", "70b"),
        "llama3.3" to listOf("70b"),
        "deepseek-r1" to listOf("1.5b", "7b", "8b", "14b", "32b", "70b"),
        "deepseek-coder-v2" to listOf("16b"),
        "gpt-oss" to listOf("20b", "120b"),
        "mistral" to listOf("7b"),
        "mistral-nemo" to listOf("12b"),
        "mistral-small" to listOf("24b"),
        "devstral" to listOf("24b"),
        "magistral" to listOf("24b"),
        "phi4" to listOf("14b"),
        "phi4-mini" to listOf("3.8b"),
        "phi3" to listOf("3.8b", "14b"),
        "granite3.3" to listOf("2b", "8b"),
        "llava" to listOf("7b", "13b"),
        "codellama" to listOf("7b", "13b", "34b"),
        "starcoder2" to listOf("3b", "7b", "15b"),
        "smollm2" to listOf("360m", "1.7b"),
        "tinyllama" to listOf("1.1b"),
        "command-r" to listOf("35b"),
        "olmo2" to listOf("7b", "13b"),
        "nomic-embed-text" to listOf("latest"),
        "mxbai-embed-large" to listOf("latest"),
        "bge-m3" to listOf("latest"),
    )

    val all: List<String> = families.flatMap { (f, sizes) -> sizes.map { "$f:$it" } }

    private fun norm(s: String) = s.lowercase().filter { it.isLetterOrDigit() || it == '.' }

    private fun distance(a: String, b: String): Int {
        val d = IntArray(b.length + 1) { it }
        for (i in 1..a.length) {
            var prev = d[0]; d[0] = i
            for (j in 1..b.length) {
                val cur = d[j]
                d[j] = minOf(d[j] + 1, d[j - 1] + 1, prev + if (a[i - 1] == b[j - 1]) 0 else 1)
                prev = cur
            }
        }
        return d[b.length]
    }

    /** Up to [max] full tags for what was typed ("deepsek 14" -> deepseek-r1:14b first). */
    fun search(typed: String, max: Int = 8): List<String> {
        val raw = typed.trim().lowercase()
        if (raw.isBlank()) return listOf("qwen3:14b", "gemma3:12b", "llama3.2:3b", "deepseek-r1:14b")
        val fam = norm(raw.substringBefore(':').substringBefore(' '))
        val size = raw.substringAfter(':', raw.substringAfter(' ', "")).trim().let { norm(it) }
        val scored = families.mapNotNull { (f, _) ->
            val nf = norm(f)
            val score = when {
                nf == fam -> 0
                nf.startsWith(fam) -> 1
                fam.length >= 3 && nf.contains(fam) -> 2
                fam.length >= 4 && distance(fam, nf.take(fam.length)) <= (if (fam.length >= 7) 2 else 1) -> 3
                fam.length >= 4 && distance(fam, nf) <= 2 -> 3
                else -> null
            }
            score?.let { f to it }
        }.sortedWith(compareBy({ it.second }, { it.first.length }))
        return scored.flatMap { (f, _) ->
            val sizes = families[f].orEmpty()
            val picked = if (size.isNotBlank()) sizes.filter { norm(it).startsWith(size) }.ifEmpty { sizes } else sizes
            picked.map { "$f:$it" }
        }.take(max)
    }

    /** "Did you mean": the best catalog tag when the typed one is not a known tag. */
    fun correction(typed: String): String? {
        val t = typed.trim().lowercase()
        if (t.isBlank() || t in all) return null
        return search(t, 1).firstOrNull()?.takeIf { it != t }
    }
}
