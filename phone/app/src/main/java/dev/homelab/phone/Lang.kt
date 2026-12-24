package dev.homelab.phone

import android.content.Context
import androidx.compose.foundation.text.InlineTextContent
import androidx.compose.material3.LocalTextStyle
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.TextUnit
import org.json.JSONObject
import java.util.concurrent.ConcurrentHashMap

/*
 * 2026-12-19 (owner's pick 5): the app in other languages. A language is one file, assets/lang/<code>.json:
 * {"_name": "Português", "Home": "Início", "Version {0}": "Versão {0}", …}. To add one, put a new file there; it shows up in
 * Settings by itself. A text with no translation stays English. {0}, {1}… stand for the changing parts.
 *
 * The app's own [Text] below hands every plain text to [Lang]; that is why no file imports Material's Text by name.
 */
object Lang {
    /** [lits]: the fixed pieces, looked for first because that is much quicker than the expression. [weak]: so little fixed text
     *  ("{0} in {1}") that a book title could match it; then a changing part must be a number or a word we know. */
    private class Pattern(val to: String, val lits: List<String>, val weak: Boolean) {
        val re by lazy { Regex(lits.joinToString("(.+?)") { Regex.escape(it) }, RegexOption.DOT_MATCHES_ALL) }   // made when first needed: there are a thousand
    }
    private val SLOT = Regex("\\{(\\d)\\}")   // {0}, {1}: a changing part
    private class Table(val exact: Map<String, String>, val patterns: List<Pattern>)

    /** "" = follow the phone, "en" = English, or a file's code. */
    var choice by mutableStateOf("")
        private set
    private var table by mutableStateOf<Table?>(null)
    private val seen = ConcurrentHashMap<String, String>()      // also remembers "no translation"

    fun load(ctx: Context) { choice = ctx.getSharedPreferences("ui", Context.MODE_PRIVATE).getString("lang", "").orEmpty(); apply(ctx) }
    fun set(ctx: Context, code: String) { choice = code; ctx.getSharedPreferences("ui", Context.MODE_PRIVATE).edit().putString("lang", code).apply(); apply(ctx) }

    private fun apply(ctx: Context) {
        val code = choice.ifBlank { java.util.Locale.getDefault().language }
        val t = if (code == "en") null else runCatching { parse(ctx.assets.open("lang/$code.json").use { it.readBytes().toString(Charsets.UTF_8) }) }.getOrNull()
        seen.clear(); table = t; seen.clear()
    }

    /** code to its own name, from the files that are there. */
    fun available(ctx: Context): List<Pair<String, String>> = ctx.assets.list("lang").orEmpty().filter { it.endsWith(".json") }.sorted().map { f ->
        f.removeSuffix(".json") to runCatching { JSONObject(ctx.assets.open("lang/$f").use { it.readBytes().toString(Charsets.UTF_8) }).getString("_name") }.getOrDefault(f) }

    private fun parse(json: String): Table {
        val o = JSONObject(json); val exact = HashMap<String, String>(); val pats = ArrayList<Pattern>()
        for (k in o.keys()) {
            val v = o.getString(k)
            if (k.startsWith("_") || v.isBlank()) continue
            if ("{0}" in k) {
                val lits = SLOT.split(k); val letters = lits.sumOf { l -> l.count { it.isLetter() } }
                pats += Pattern(v, lits, if (lits[0].isBlank()) letters < 12 else lits.size > 2 && letters < 5)
            } else exact[k] = v
        }
        return Table(exact, pats.sortedByDescending { p -> p.lits.sumOf { it.length } })   // the most exact one wins
    }

    internal fun useForTest(json: String?) { table = json?.let(::parse); seen.clear() }

    fun tr(s: String): String {
        val t = table ?: return s
        if ('\n' in s && s.length <= 1500) return t.exact[s] ?: s.split('\n').joinToString("\n") { tr(it) }   // several lines: each on its own
        if (s.length > 400 || s.isBlank()) return t.exact[s] ?: s
        return seen[s] ?: find(t, s).also { if (seen.size > 4000) seen.clear(); seen[s] = it }
    }

    private fun find(t: Table, s: String): String {
        t.exact[s]?.let { return it }
        // "▶  Play", "Delete…", "Saved: ", "HOME": the same word with a sign, dots or capitals around it
        val a = s.indexOfFirst { it.isLetterOrDigit() }; val b = s.indexOfLast { it.isLetterOrDigit() || it == ')' || it == '?' || it == '.' || it == '!' }
        if (a >= 0 && b >= a && (a > 0 || b < s.length - 1)) t.exact[s.substring(a, b + 1)]?.let { return s.substring(0, a) + it + s.substring(b + 1) }
        if (s.length in 2..40 && s == s.uppercase() && s.any { it.isLetter() }) t.exact[s.lowercase().replaceFirstChar { it.uppercase() }]?.let { return it.uppercase() }
        // a place: "Server › Security", also in capitals
        if (" › " in s && s.length <= 80) s.split(" › ").let { parts -> parts.map { find(t, it) }.let { if (it != parts) return it.joinToString(" › ") } }
        for (p in t.patterns) if (s.startsWith(p.lits.first()) && s.endsWith(p.lits.last()) && p.lits.all { it in s }) p.re.matchEntire(s)?.let { m ->
            if (p.weak && m.groupValues.drop(1).none { g -> g.any(Char::isDigit) || g in t.exact }) return@let
            return SLOT.replace(p.to) { g -> m.groupValues.getOrElse(g.groupValues[1].toInt() + 1) { "" }.let { x -> t.exact[x] ?: x } } }
        // "3 chapters · paused": each piece on its own
        if (" · " in s && s.length <= 300) return s.split(" · ").joinToString(" · ") { find(t, it) }
        return s
    }
}

/** Material's Text, in the chosen language. */
@Composable
fun Text(
    text: String, modifier: Modifier = Modifier, color: Color = Color.Unspecified, fontSize: TextUnit = TextUnit.Unspecified, fontStyle: FontStyle? = null,
    fontWeight: FontWeight? = null, fontFamily: FontFamily? = null, letterSpacing: TextUnit = TextUnit.Unspecified, textDecoration: TextDecoration? = null,
    textAlign: TextAlign? = null, lineHeight: TextUnit = TextUnit.Unspecified, overflow: TextOverflow = TextOverflow.Clip, softWrap: Boolean = true,
    maxLines: Int = Int.MAX_VALUE, minLines: Int = 1, onTextLayout: ((TextLayoutResult) -> Unit)? = null, style: TextStyle = LocalTextStyle.current,
) = androidx.compose.material3.Text(Lang.tr(text), modifier, color, fontSize, fontStyle, fontWeight, fontFamily, letterSpacing, textDecoration, textAlign, lineHeight, overflow,
    softWrap, maxLines, minLines, onTextLayout, style)

@Composable
fun Text(
    text: AnnotatedString, modifier: Modifier = Modifier, color: Color = Color.Unspecified, fontSize: TextUnit = TextUnit.Unspecified, fontStyle: FontStyle? = null,
    fontWeight: FontWeight? = null, fontFamily: FontFamily? = null, letterSpacing: TextUnit = TextUnit.Unspecified, textDecoration: TextDecoration? = null,
    textAlign: TextAlign? = null, lineHeight: TextUnit = TextUnit.Unspecified, overflow: TextOverflow = TextOverflow.Clip, softWrap: Boolean = true,
    maxLines: Int = Int.MAX_VALUE, minLines: Int = 1, inlineContent: Map<String, InlineTextContent> = mapOf(), onTextLayout: (TextLayoutResult) -> Unit = {},
    style: TextStyle = LocalTextStyle.current,
) = androidx.compose.material3.Text(text, modifier, color, fontSize, fontStyle, fontWeight, fontFamily, letterSpacing, textDecoration, textAlign, lineHeight, overflow,
    softWrap, maxLines, minLines, inlineContent, onTextLayout, style)
