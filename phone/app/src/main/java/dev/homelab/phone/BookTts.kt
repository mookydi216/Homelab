package dev.homelab.phone

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.speech.tts.Voice
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Slider
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlin.coroutines.resume
import kotlinx.coroutines.CancellableContinuation
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * Read-aloud for the native book reader (owner request, 2026-11-09, from a handwritten note): a
 * phone TTS voice reads the book, skipping front matter/images automatically, optionally giving
 * dialogue a different male/female voice from the narrator, and sharing its place with manual
 * reading through the same `BookState`/`state.setPos()` the page-scrolling reader already uses -
 * `ReaderScreen` just keeps scrolling `LazyListState` to follow the voice, so the *existing*
 * position-save `LaunchedEffect` in `Reader.kt` (every 2s, and on pause/dispose) covers this too,
 * with no separate save path to keep in sync.
 *
 * Deliberately **not** using a network/cloud TTS or an LLM for this part: Android's own
 * `TextToSpeech` already runs on-device, offline, and (on a Samsung S24 Ultra, the owner's phone)
 * has several genuinely good neural voices installed system-wide - no server round-trip needed to
 * read a book aloud. The heuristics below (front-matter skip, dialogue/gender detection) are the
 * "make it work completely stand-alone" half of the owner's note; a server-side AI reading plan
 * (the "small AI model" half, `agent/book_reading_plan.py`) can override `ReadingPlanner`'s guesses
 * with better ones per book, but this works with no server and no plan at all.
 */
enum class VoiceRole { NARRATOR, MALE, FEMALE }

/** How a block should be *delivered*, not who says it - inferred from cue words near the dialogue
 *  ("whispered", "shouted", "cried", "laughed", "nervous") by [ReadingPlanner], or supplied by the
 *  AI plan. Android's TTS has no named emotion controls, so this maps to small rate/pitch/volume
 *  changes in [BookTts.speakAndWait] rather than pretending an engine supports real acting. */
enum class Delivery { NEUTRAL, WHISPER, HAPPY, SAD, ANGRY, TENSE }

/** One piece of text to speak, in order: which source block it came from (so playback can keep the
 *  reading position in sync with that), which voice role should read it, and - when a specific
 *  speaker's name could be told apart from the dialogue tag (e.g. `"...", Tom said`) - that name,
 *  so repeat appearances of the same character consistently get the same voice variant instead of
 *  every male (or every female) character sounding identical. `delivery` has a default so older
 *  call sites/plans that don't know about emotion tags keep compiling and reading unchanged. */
data class SpokenBlock(
    val blockIndex: Int, val text: String, val role: VoiceRole,
    val character: String? = null, val delivery: Delivery = Delivery.NEUTRAL,
)

/** A short natural break between two spoken pieces, from the punctuation the writer actually used.
 *  Used by both live reading and generated audiobooks so they sound the same. */
fun pauseAfter(text: String): Long {
    val t = text.trimEnd().trimEnd('"', '“', '”', '’', '\'', ')', ']', '}')
    if (t.isEmpty()) return 40L
    return when {
        t.endsWith("…") || t.endsWith("...") || t.endsWith("—") || t.endsWith("–") -> 300L
        t.last() in ".!?" -> 220L
        t.last() in ",;:" -> 90L
        else -> 40L
    }
}

/**
 * Turns a parsed book (`TextDoc`, from `BookParsers.kt`) into a flat list of things to say,
 * skipping non-story content and splitting narration from dialogue for per-role voices.
 * Everything here is a heuristic, not a parser - it will misjudge some books. That is the known,
 * accepted trade-off of "stand-alone, no AI" versus the AI-assisted reading plan.
 */
object ReadingPlanner {
    // Chapter titles that mean "not the story" - matched against TextDoc.chapters (from the book's
    // own table of contents), so a false hit skips a whole chapter, not just a word that appears
    // once in a sentence. Deliberately short/high-precision: missing a rare front-matter chapter
    // (user has to skip it by hand) is much better than skipping real story content by mistake.
    private val SKIP_CHAPTER_TITLE = Regex(
        "^(table of )?contents$|^introduction$|^preface$|^foreword$|^prologue note$|acknowledge?ments?|" +
            "^about the author$|^about this book$|^copyright|^dedication$|^also by|^title page$|" +
            "^publisher|^imprint$|^epigraph$|^colophon$|^endnotes?$|^bibliography$|^index$",
        RegexOption.IGNORE_CASE,
    )

    // A quoted span is dialogue; English straight or curly double quotes (most books use one or the
    // other consistently, not both, but matching both costs nothing).
    private val QUOTE = Regex("[\"“]([^\"”]{2,600})[\"”]")
    private val MALE_HINT = Regex(
        "\\b(he|him|his|mr|father|brother|king|lord|sir|boy|man|uncle|husband|son|prince|dad)\\b",
        RegexOption.IGNORE_CASE,
    )
    private val FEMALE_HINT = Regex(
        "\\b(she|her|hers|mrs|ms|mother|sister|queen|lady|madam|girl|woman|aunt|wife|daughter|princess|mom|mum)\\b",
        RegexOption.IGNORE_CASE,
    )
    // A capitalized word right next to a speech verb, either order ("Tom said" / "said Tom") - the
    // same kind of dialogue-tag text MALE_HINT/FEMALE_HINT already read, just pulling out *who*
    // instead of just *which gender*. Deliberately a plain name-shaped heuristic, not real NER -
    // a miss just means that one line falls back to the plain male/female voice, same as today.
    private val SPEECH_VERB = "said|asked|replied|shouted|whispered|muttered|cried|answered|exclaimed|grumbled|snapped|laughed|sighed|added|called|murmured"
    private val SPEAKER_NAME = Regex("\\b([A-Z][a-zA-Z'-]{1,20})\\s+(?:$SPEECH_VERB)\\b|\\b(?:$SPEECH_VERB)\\s+([A-Z][a-zA-Z'-]{1,20})\\b")
    private val NOT_A_NAME = setOf("He", "She", "It", "They", "We", "You", "I", "The", "A", "An", "That", "This", "Then", "But", "And")

    // Delivery cues, deliberately high-precision: a false positive only changes how one line
    // sounds, but "every line sounds whispered" would be obvious. Checked in `inferDelivery` by
    // position, so the cue closest to the start of the snippet wins when several appear.
    private val WHISPER_CUE = Regex("\\b(whisper(?:ed|s|ing)?|softly|murmur(?:ed|s|ing)?|hushed|under (?:his|her|their|the) breath)\\b", RegexOption.IGNORE_CASE)
    private val ANGRY_CUE = Regex("\\b(shout(?:ed|s|ing)?|yell(?:ed|s|ing)?|angry|angrily|snap(?:ped|s|ping)?|growl(?:ed|s|ing)?|roar(?:ed|s|ing)?|scream(?:ed|s|ing)?)\\b", RegexOption.IGNORE_CASE)
    private val SAD_CUE = Regex("\\b(cr(?:y|ied|ies|ying)|tears?|sad(?:ly)?|sob(?:bed|s|bing)?|wept|weep|mourn(?:ed|s|ing)?)\\b", RegexOption.IGNORE_CASE)
    private val HAPPY_CUE = Regex("\\b(laugh(?:ed|s|ing)?|smil(?:ed|es|ing)|cheerfully|happily|grin(?:ned|s|ning)?|chuckl(?:ed|es|ing))\\b", RegexOption.IGNORE_CASE)
    private val TENSE_CUE = Regex("\\b(nervous(?:ly)?|tense|tension|anxious(?:ly)?|trembl(?:ed|es|ing)|quiver(?:ed|s|ing)?|afraid|fearfully|uneasy)\\b", RegexOption.IGNORE_CASE)

    /** Best-effort delivery from the words around a line. No cue (the common case) stays NEUTRAL. */
    fun inferDelivery(text: String): Delivery {
        var first = Int.MAX_VALUE
        var found = Delivery.NEUTRAL
        for ((cue, delivery) in arrayOf(
            WHISPER_CUE to Delivery.WHISPER, ANGRY_CUE to Delivery.ANGRY, SAD_CUE to Delivery.SAD,
            HAPPY_CUE to Delivery.HAPPY, TENSE_CUE to Delivery.TENSE,
        )) {
            val m = cue.find(text) ?: continue
            if (m.range.first < first) { first = m.range.first; found = delivery }
        }
        return found
    }

    private fun speakerName(window: String): String? {
        val m = SPEAKER_NAME.find(window) ?: return null
        val name = m.groupValues[1].ifBlank { m.groupValues[2] }
        return name.takeUnless { it in NOT_A_NAME }
    }

    /** `fromBlock`: resume mid-book instead of planning (and re-skipping) from the very start every time. */
    fun plan(doc: TextDoc, fromBlock: Int = 0, voiceCharacters: Boolean): List<SpokenBlock> {
        val skip = frontMatterRanges(doc)
        val out = ArrayList<SpokenBlock>()
        doc.blocks.forEachIndexed { i, b ->
            if (i < fromBlock || b.kind == 2 || skip.any { i in it }) return@forEachIndexed
            if (b.kind == 1 || !voiceCharacters) {
                // Chapter headings are always plain; narration can still carry a cue ("he whispered").
                out.add(SpokenBlock(i, b.text, VoiceRole.NARRATOR, delivery = if (b.kind == 1) Delivery.NEUTRAL else inferDelivery(b.text)))
            } else {
                out.addAll(splitDialogue(i, b.text))
            }
        }
        return out
    }

    private val SPACES = Regex("\\s+")
    private const val LEAD_KEY = 12
    private fun normLead(s: String) = s.trim().lowercase().replace(SPACES, " ").trimStart('"', '“', '‘', '\'')

    /** The AI-assisted plan from `agent/book_reading_plan.py` (`aiPlan` = its `"plan"` object: `skip`/
     *  `male`/`female` arrays of each flagged paragraph's own leading words). Matches by text prefix,
     *  not index - the on-device parser can split one source paragraph into several blocks
     *  (`BookParsers.breakUp`), which would shift any index the server might have sent instead - then
     *  propagates a match onto every later block that's a continuation of the same original paragraph
     *  (`Block.cont`). Blocks the plan says nothing about default to NARRATOR. Falls back to the
     *  stand-alone heuristic (`plan()` above) entirely when there is no AI plan yet. */
    fun planWithAi(doc: TextDoc, aiPlan: JSONObject?, fromBlock: Int = 0, voiceCharacters: Boolean): List<SpokenBlock> {
        fun strings(key: String) = aiPlan?.optJSONArray(key)?.let { a -> (0 until a.length()).map { a.getString(it) } } ?: emptyList()
        val skipLeads = strings("skip"); val maleLeads = strings("male"); val femaleLeads = strings("female")
        // Optional delivery arrays: an older plan has none of them, but an emotion-only plan is
        // still useful, so it must not fall through to the plain heuristic just because skip/male/
        // female happen to be empty.
        val deliveryLeads = linkedMapOf(
            Delivery.WHISPER to strings("whisper"), Delivery.ANGRY to strings("angry"), Delivery.SAD to strings("sad"),
            Delivery.HAPPY to strings("happy"), Delivery.TENSE to strings("tense"),
        )
        if (aiPlan == null || (skipLeads.isEmpty() && maleLeads.isEmpty() && femaleLeads.isEmpty() && deliveryLeads.values.all { it.isEmpty() })) return plan(doc, fromBlock, voiceCharacters)

        val skip = BooleanArray(doc.blocks.size)
        val role = Array(doc.blocks.size) { VoiceRole.NARRATOR }
        val delivery = Array(doc.blocks.size) { Delivery.NEUTRAL }
        // Normalize each block's lead once, not once per lead being matched against it - a full
        // book's AI plan can carry well over a thousand leads (owner report, 2026-11-10: tapping
        // "listen" on a fully-processed book did nothing for a long time), and re-running normLead's
        // regex on every block for every single lead made this O(leads x blocks) with a real cost
        // per comparison, not just O(leads x blocks) comparisons - slow enough on a phone CPU to look
        // like the button wasn't working at all rather than just taking a while.
        val normalized = doc.blocks.map { if (it.cont) "" else normLead(it.text) }
        // and look only at the blocks that start with the same few letters
        val byStart = normalized.indices.filter { normalized[it].length >= LEAD_KEY }.groupBy { normalized[it].take(LEAD_KEY) }
        fun mark(leads: List<String>, apply: (Int) -> Unit) {
            for (lead in leads) {
                val needle = normLead(lead)
                if (needle.isEmpty()) continue
                val start = if (needle.length < LEAD_KEY) normalized.indexOfFirst { it.startsWith(needle) }
                    else byStart[needle.take(LEAD_KEY)]?.firstOrNull { normalized[it].startsWith(needle) } ?: -1
                if (start < 0) continue
                apply(start)
                var j = start + 1
                while (j < doc.blocks.size && doc.blocks[j].cont) { apply(j); j++ }
            }
        }
        mark(skipLeads) { skip[it] = true }
        mark(maleLeads) { role[it] = VoiceRole.MALE }
        mark(femaleLeads) { role[it] = VoiceRole.FEMALE }
        deliveryLeads.forEach { (d, leads) -> mark(leads) { delivery[it] = d } }

        val out = ArrayList<SpokenBlock>()
        doc.blocks.forEachIndexed { i, b ->
            if (i < fromBlock || b.kind == 2 || skip[i]) return@forEachIndexed
            val r = if (b.kind == 1 || !voiceCharacters) VoiceRole.NARRATOR else role[i]
            // A plan tag wins over the local guess; untagged blocks still get the on-device cue scan.
            val d = if (delivery[i] != Delivery.NEUTRAL) delivery[i] else inferDelivery(b.text)
            out.add(SpokenBlock(i, b.text, r, if (r != VoiceRole.NARRATOR) speakerName(b.text) else null, d))
        }
        return out
    }

    private fun frontMatterRanges(doc: TextDoc): List<IntRange> {
        if (doc.chapters.isEmpty()) return emptyList()
        val sorted = doc.chapters.sortedBy { it.second }
        return sorted.mapIndexed { idx, pair ->
            val end = if (idx + 1 < sorted.size) sorted[idx + 1].second else doc.blocks.size
            pair.first to (pair.second until end)
        }.filter { (title, _) -> SKIP_CHAPTER_TITLE.containsMatchIn(title.trim()) }.map { it.second }
    }

    private fun splitDialogue(blockIndex: Int, text: String): List<SpokenBlock> {
        val spans = QUOTE.findAll(text).toList()
        if (spans.isEmpty()) return listOf(SpokenBlock(blockIndex, text, VoiceRole.NARRATOR, delivery = inferDelivery(text)))
        val out = ArrayList<SpokenBlock>()
        var cursor = 0
        for (m in spans) {
            if (m.range.first > cursor) {
                val before = text.substring(cursor, m.range.first)
                out.add(SpokenBlock(blockIndex, before, VoiceRole.NARRATOR, delivery = inferDelivery(before)))
            }
            // Gender hint from the narration right around this quote only (the same paragraph's
            // attribution, e.g. `"...", she said.` or `He frowned. "..."`) - not the whole book, so
            // an earlier male character's dialogue doesn't bleed a "he" hit onto a later female one.
            // The same window carries the delivery cue: `"Go!" he shouted` / `"...", she whispered`.
            val ws = (m.range.first - 50).coerceAtLeast(0)
            val we = (m.range.last + 50).coerceAtMost(text.length - 1)
            val window = text.substring(ws, we + 1)
            val male = MALE_HINT.containsMatchIn(window)
            val female = FEMALE_HINT.containsMatchIn(window)
            val role = when {
                male && !female -> VoiceRole.MALE
                female && !male -> VoiceRole.FEMALE
                else -> VoiceRole.NARRATOR // ambiguous or no attribution found - safer than guessing wrong
            }
            val delivery = inferDelivery(window)
            out.add(SpokenBlock(blockIndex, m.groupValues[1], role, if (role != VoiceRole.NARRATOR) speakerName(window) else null, delivery))
            cursor = m.range.last + 1
        }
        if (cursor < text.length) {
            val after = text.substring(cursor)
            out.add(SpokenBlock(blockIndex, after, VoiceRole.NARRATOR, delivery = inferDelivery(after)))
        }
        return out.filter { it.text.isNotBlank() }
    }
}

/** Per-role voice choice, kept in `BookState.prefs` (synced to the server like the reading look).
 *  Male/female are now *pools* of voices (owner request, 2026-11-09: "add a way to add more voice
 *  options... at least 5 male and 5 female") - `BookTts.voiceFor` picks a consistent one per
 *  character out of the pool, then the existing pitch filter adds further spread on top. */
data class VoicePrefs(
    val narrator: String = "",
    val males: List<String> = emptyList(),
    val females: List<String> = emptyList(),
    val rate: Float = 1f,
    val characters: Boolean = true, // "try adding different voice to different characters automatically"
    // A separately chosen, explicitly offline set for each role (Voice kit below). Kept apart from
    // the regular pools so "this works without a connection" is a checked claim, not a guess about
    // whatever the system default happens to be. New JSON keys only - old prefs still load.
    val offlineNarrator: String = "",
    val offlineMales: List<String> = emptyList(),
    val offlineFemales: List<String> = emptyList(),
) {
    companion object {
        // Reads the new JSONArray form, falling back to the old single-voice string field so
        // prefs saved before this change still load as a one-voice pool instead of an empty one.
        private fun pool(prefs: org.json.JSONObject, arrayKey: String, legacyKey: String): List<String> {
            val arr = prefs.optJSONArray(arrayKey)
            if (arr != null) return (0 until arr.length()).map { arr.optString(it) }.filter { it.isNotBlank() }
            val legacy = prefs.optString(legacyKey, "")
            return if (legacy.isNotBlank()) listOf(legacy) else emptyList()
        }
        fun from(prefs: org.json.JSONObject) = VoicePrefs(
            prefs.optString("ttsNarrator"), pool(prefs, "ttsMales", "ttsMale"), pool(prefs, "ttsFemales", "ttsFemale"),
            prefs.optDouble("ttsRate", 1.0).toFloat(), prefs.optBoolean("ttsChars", true),
            prefs.optString("ttsOfflineNarrator", ""), pool(prefs, "ttsOfflineMales", "ttsOfflineMale"),
            pool(prefs, "ttsOfflineFemales", "ttsOfflineFemale"),
        )
    }
    fun saveTo(prefs: org.json.JSONObject) {
        prefs.put("ttsNarrator", narrator).put("ttsMales", JSONArray(males)).put("ttsFemales", JSONArray(females))
            .put("ttsRate", rate.toDouble()).put("ttsChars", characters)
            .put("ttsOfflineNarrator", offlineNarrator).put("ttsOfflineMales", JSONArray(offlineMales))
            .put("ttsOfflineFemales", JSONArray(offlineFemales))
    }
}

/** Thin coroutine-friendly wrapper around `android.speech.tts.TextToSpeech` for reading one book
 *  aloud with per-role voices. One instance per `ReaderScreen`; call `shutdown()` on dispose. */
class BookTts(private val ctx: Context) {
    private var tts: TextToSpeech? = null
    var voices: List<Voice> = emptyList(); private set

    suspend fun init(): Boolean = suspendCancellableCoroutine { cont ->
        shutdown()   // "Refresh voice list" starts it again: let go of the first connection
        tts = TextToSpeech(ctx) { status ->
            val ok = status == TextToSpeech.SUCCESS
            // Network (cloud) voices are kept now, not dropped outright - they're often the most
            // natural-sounding ones available (owner request, 2026-11-10: "voice tipes that look
            // more natural... some sound a bit akward or robotic"), but using one means data use and
            // depending on a connection mid-chapter, so pickers hide them by default and offer a
            // toggle to opt in, the same way the English-default language filter works.
            if (ok) voices = tts?.voices
                // Best-sounding first (owner request, 2026-11-09: "nice and better" voices) - Android's
                // own Voice.quality rating, then English voices before other languages, so good English
                // options surface at the top of a long list instead of being buried alphabetically.
                ?.sortedWith(
                    compareByDescending<Voice> { it.quality }
                        .thenBy { if (it.locale?.language == "en") 0 else 1 }
                        .thenBy { (it.locale?.displayName ?: "") + it.name },
                ) ?: emptyList()
            if (cont.isActive) cont.resume(ok)
        }
    }

    fun voiceByName(name: String): Voice? = voices.firstOrNull { it.name == name }

    /** "I only need english voices" / "add... different languages [later]" (owner request,
     *  2026-11-09) - pickers default to English-only and offer a toggle to widen the list, rather
     *  than hard-coding English as the only option forever. */
    fun isEnglish(v: Voice): Boolean = v.locale?.language == "en"
    fun isNetwork(v: Voice): Boolean = v.isNetworkConnectionRequired

    fun qualityLabel(v: Voice): String = (when {
        v.quality >= Voice.QUALITY_VERY_HIGH -> "Very high quality"
        v.quality >= Voice.QUALITY_HIGH -> "High quality"
        v.quality >= Voice.QUALITY_NORMAL -> "Normal quality"
        else -> "Low quality"
    } + if (v.isNetworkConnectionRequired) " · needs internet" else "")

    /** Picks a consistent voice out of the owner's curated pool for one role, per character (the
     *  "add more voice options" request, 2026-11-09) - same character always lands on the same pool
     *  voice, different characters spread across the pool before `pitchFor` adds further variation
     *  on top of whichever real voice they land on. Empty pool = fall back to the system default. */
    fun voiceFor(pool: List<String>, character: String?): Voice? {
        if (pool.isEmpty()) return null
        if (character == null) return voiceByName(pool.first())
        val h = character.lowercase().hashCode()
        return voiceByName(pool[((h % pool.size) + pool.size) % pool.size])
    }

    /** "Set multiple characters, changing the voice to a similar but different one" (owner request,
     *  2026-11-09) - there's no real per-character voice data to assign, so this runs the one
     *  male/female system voice through Android TTS's own pitch control instead: a small, fixed
     *  set of natural-sounding offsets (not cartoonish chipmunk/deep extremes), picked by a stable
     *  hash of the character's name so the same character sounds the same way every time they
     *  speak, and different characters (most of the time) sound different from each other. */
    private val pitchSteps = listOf(0.85f, 1.15f, 0.92f, 1.08f, 0.97f, 1.22f, 0.88f, 1.1f)
    fun pitchFor(character: String?): Float {
        if (character == null) return 1f
        val h = character.lowercase().hashCode()
        return pitchSteps[((h % pitchSteps.size) + pitchSteps.size) % pitchSteps.size]
    }

    fun shutdown() { runCatching { tts?.stop(); tts?.shutdown() }; tts = null }

    fun stop() { tts?.stop() }

    fun speakSample(voice: Voice?, rate: Float, text: String) {
        val t = tts ?: return
        voice?.let { runCatching { t.voice = it } }
        t.setSpeechRate(rate.coerceIn(0.5f, 2f))
        t.speak(text, TextToSpeech.QUEUE_FLUSH, null, "sample")
    }

    /** Rate, pitch and volume multipliers for each delivery tag. Deliberately small: the point is a
     *  subtle difference in how a line is said, not a cartoon voice. Volume goes through the TTS
     *  engine's Bundle hint, which some engines ignore - rate/pitch still carry the delivery there. */
    private fun deliveryAdjust(d: Delivery): Triple<Float, Float, Float> = when (d) {
        Delivery.NEUTRAL -> Triple(1f, 1f, 1f)
        Delivery.WHISPER -> Triple(0.85f, 0.92f, 0.55f) // slower, lower, quieter
        Delivery.HAPPY -> Triple(1.08f, 1.10f, 1f)
        Delivery.SAD -> Triple(0.88f, 0.90f, 0.9f)
        Delivery.ANGRY -> Triple(1.12f, 1.06f, 1f)
        Delivery.TENSE -> Triple(1.06f, 1f, 1f)
    }

    /** Ends the waiting call when utterance [id] is over. A stop (pause) counts too: without it the caller waited out its
     *  whole time limit, so tapping play again stayed silent for up to a minute. */
    private fun finish(id: String, cont: CancellableContinuation<Boolean>, whenStopped: Boolean) = object : UtteranceProgressListener() {
        private fun end(utteranceId: String?, ok: Boolean) { if (utteranceId == id && cont.isActive) cont.resume(ok) }
        override fun onStart(utteranceId: String?) {}
        override fun onDone(utteranceId: String?) = end(utteranceId, true)
        override fun onStop(utteranceId: String?, interrupted: Boolean) = end(utteranceId, whenStopped)
        @Deprecated("deprecated in TextToSpeech, still called on some engines/errors")
        override fun onError(utteranceId: String?) = end(utteranceId, false)
        override fun onError(utteranceId: String?, errorCode: Int) = end(utteranceId, false)
    }

    /** Speaks one piece of text and suspends until it finishes (or the coroutine is cancelled -
     *  e.g. the owner hit pause - which stops the utterance immediately rather than finishing it).
     *  [delivery] defaults to NEUTRAL so existing call sites keep the exact same behaviour. */
    suspend fun speakAndWait(
        text: String, voice: Voice?, rate: Float, pitch: Float = 1f, delivery: Delivery = Delivery.NEUTRAL,
    ): Boolean = suspendCancellableCoroutine { cont ->
        val t = tts
        if (t == null || text.isBlank()) { cont.resume(text.isBlank()); return@suspendCancellableCoroutine }
        voice?.let { runCatching { t.voice = it } }
        val (dr, dp, vol) = deliveryAdjust(delivery)
        t.setSpeechRate((rate * dr).coerceIn(0.5f, 2f))
        t.setPitch((pitch * dp).coerceIn(0.5f, 2f))
        val params = Bundle()
        if (vol != 1f) params.putFloat(TextToSpeech.Engine.KEY_PARAM_VOLUME, vol)
        val id = "b${System.nanoTime()}"
        t.setOnUtteranceProgressListener(finish(id, cont, whenStopped = true))
        cont.invokeOnCancellation { t.stop() }
        val queued = t.speak(text, TextToSpeech.QUEUE_FLUSH, params, id)
        if (queued != TextToSpeech.SUCCESS && cont.isActive) cont.resume(false)
    }

    /** Renders one piece of text to a WAV file instead of speaking it ("generate audio book" - owner
     *  request, 2026-11-10) - same engine call shape as [speakAndWait], Android's own
     *  `synthesizeToFile`, so a real audiobook file can be built once instead of read live every
     *  time. Same timeout caution as live reading (the completion callback can simply never fire). */
    suspend fun synthesizeToFile(
        text: String, voice: Voice?, rate: Float, pitch: Float, out: File, delivery: Delivery = Delivery.NEUTRAL,
    ): Boolean = suspendCancellableCoroutine { cont ->
        val t = tts
        if (t == null || text.isBlank()) { cont.resume(false); return@suspendCancellableCoroutine }
        voice?.let { runCatching { t.voice = it } }
        val (dr, dp, _) = deliveryAdjust(delivery)
        t.setSpeechRate((rate * dr).coerceIn(0.5f, 2f))
        t.setPitch((pitch * dp).coerceIn(0.5f, 2f))
        val id = "f${System.nanoTime()}"
        t.setOnUtteranceProgressListener(finish(id, cont, whenStopped = false))
        cont.invokeOnCancellation { t.stop() }
        val queued = t.synthesizeToFile(text, Bundle(), out, id)
        if (queued != TextToSpeech.SUCCESS && cont.isActive) cont.resume(false)
    }
}

/** Pick + test a voice for each role, and the reading speed - "give voice samples to test and a way
 *  to change the voice to something I want", straight from the owner's note. */
@Composable
fun VoiceSettingsDialog(
    bookTts: BookTts, prefs: VoicePrefs, aiPlanStatus: String = "", aiPlanError: String = "", onStartAiPlan: (() -> Unit)? = null,
    onGenerate: (() -> Unit)? = null, dismiss: () -> Unit, onSave: (VoicePrefs) -> Unit,
) {
    var narrator by remember { mutableStateOf(prefs.narrator) }
    var males by remember { mutableStateOf(prefs.males) }
    var females by remember { mutableStateOf(prefs.females) }
    var rate by remember { mutableStateOf(prefs.rate) }
    var characters by remember { mutableStateOf(prefs.characters) }
    var pickingRole by remember { mutableStateOf<VoiceRole?>(null) }
    // Voice kit: a separately persisted, explicitly offline set, picked only from voices the
    // engine itself reports as not needing a network connection.
    var offlineNarrator by remember { mutableStateOf(prefs.offlineNarrator) }
    var offlineMales by remember { mutableStateOf(prefs.offlineMales) }
    var offlineFemales by remember { mutableStateOf(prefs.offlineFemales) }
    var pickingOffline by remember { mutableStateOf(false) }
    var kitMessage by remember { mutableStateOf("") }

    val roleName = { v: String -> bookTts.voiceByName(v)?.let { "${it.locale?.displayName ?: it.locale} · ${it.name}" } ?: "Default voice" }
    val poolName = { l: List<String> -> if (l.isEmpty()) "Default voice" else "${l.size} voice${if (l.size == 1) "" else "s"} chosen" }
    val offlineVoices = bookTts.voices.filterNot { bookTts.isNetwork(it) }
    fun isOffline(name: String) = bookTts.voiceByName(name)?.let { !bookTts.isNetwork(it) } ?: false
    val offlineRoles = listOf(isOffline(offlineNarrator), offlineMales.any { isOffline(it) }, offlineFemales.any { isOffline(it) })
    val anyNetwork = (listOf(narrator, offlineNarrator) + males + females + offlineMales + offlineFemales).any { n ->
        bookTts.voiceByName(n)?.let { bookTts.isNetwork(it) } == true
    }

    AlertDialog(onDismissRequest = dismiss, title = { Text("Reading voices") }, text = {
        Column(Modifier.heightIn(max = 420.dp).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (onStartAiPlan != null) {
                when (aiPlanStatus) {
                    "done" -> IconText("✓ Using a smart AI reading plan for this book (skips non-story text, better dialogue voices).", style = MaterialTheme.typography.bodySmall)
                    "queued", "running" -> Text("Preparing a smart AI reading plan for this book…", style = MaterialTheme.typography.bodySmall)
                    "error" -> Column {
                        Text(aiPlanError.ifBlank { "Couldn't make a smart reading plan (using the built-in guesses instead)." },
                             style = MaterialTheme.typography.bodySmall)
                        TextButton(onClick = onStartAiPlan) { Text("Try again") }
                    }
                    else -> TextButton(onClick = onStartAiPlan) { IconText("✨ Make a smart AI reading plan for this book") }
                }
            }
            // "generate audio book" (owner request, 2026-11-10): renders the whole book to one real
            // audio file in the background instead of only ever reading it live - runs with
            // whichever voices/rate are set below, so pick those first.
            if (onGenerate != null) {
                val genProgress by AudiobookGen.progress.collectAsState()
                val genError by AudiobookGen.error.collectAsState()
                when {
                    genProgress != null -> Column {
                        Text("Generating audiobook: ${genProgress?.done}/${genProgress?.total} blocks…", style = MaterialTheme.typography.bodySmall)
                        val ctx = androidx.compose.ui.platform.LocalContext.current
                        TextButton(onClick = { AudiobookGen.cancel(ctx) }) { Text("Cancel") }
                    }
                    genError != null -> Column {
                        Text("Couldn't generate the audiobook: ${genError}", style = MaterialTheme.typography.bodySmall)
                        TextButton(onClick = onGenerate) { IconText("🎙 Try again") }
                    }
                    else -> TextButton(onClick = onGenerate) { IconText("🎙 Generate audio book (runs in the background)") }
                }
            }
            // "add an option to add my own voices later" (owner request, 2026-11-09): a newly
            // installed system TTS voice pack is picked up automatically next time this re-queries
            // the engine - this button just makes that immediate, without leaving the book.
            val scope = rememberCoroutineScope()
            var refreshing by remember { mutableStateOf(false) }
            TextButton(onClick = { refreshing = true; scope.launch { bookTts.init(); refreshing = false } }, enabled = !refreshing) {
                Text(if (refreshing) "Refreshing…" else "🔄 Refresh voice list (after installing a new voice in Settings)")
            }
            // Voice kit: Android's good voices are system/installed engine data. This app does NOT
            // bundle any voice model (Google's voices are proprietary and cannot legally be shipped
            // here) - it can only list what is already on the phone and open the system installers.
            Text("Voice kit (offline)", style = MaterialTheme.typography.titleSmall)
            Text("Only voices already installed on this phone are listed as \"Offline ready\". No voice model is bundled with this app.",
                 style = MaterialTheme.typography.bodySmall)
            if (offlineVoices.isEmpty()) {
                Text("No offline voices found yet - install one with the button below, then refresh the list.", style = MaterialTheme.typography.bodySmall)
            } else {
                Text("Offline ready (${offlineVoices.size}):", style = MaterialTheme.typography.labelSmall)
                offlineVoices.take(6).forEach { v ->
                    Text("· ${v.locale?.displayName ?: v.locale} · ${v.name}", style = MaterialTheme.typography.bodySmall)
                }
                if (offlineVoices.size > 6) Text("…and ${offlineVoices.size - 6} more", style = MaterialTheme.typography.labelSmall)
            }
            val kitCtx = androidx.compose.ui.platform.LocalContext.current
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = {
                    runCatching {
                        kitCtx.startActivity(Intent(TextToSpeech.Engine.ACTION_INSTALL_TTS_DATA).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    }.onFailure { kitMessage = "No voice-data installer is available on this phone." }
                }) { Text("Install voice data") }
                OutlinedButton(onClick = {
                    runCatching {
                        kitCtx.startActivity(Intent("com.android.settings.TTS_SETTINGS").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    }.onFailure { kitMessage = "Couldn't open the system TTS settings." }
                }) { Text("TTS settings") }
            }
            OutlinedButton(onClick = { pickingOffline = true; pickingRole = VoiceRole.NARRATOR }) { Text("Offline narrator: ${roleName(offlineNarrator)}") }
            OutlinedButton(onClick = { pickingOffline = true; pickingRole = VoiceRole.MALE }) { Text("Offline male: ${roleName(offlineMales.firstOrNull() ?: "")}") }
            OutlinedButton(onClick = { pickingOffline = true; pickingRole = VoiceRole.FEMALE }) { Text("Offline female: ${roleName(offlineFemales.firstOrNull() ?: "")}") }
            OutlinedButton(onClick = { kitMessage = "Offline check: ${offlineRoles.count { it }} of 3 roles have an explicitly chosen offline voice." }) { Text("Offline check") }
            if (anyNetwork) IconText("⚠ A selected voice needs internet (\"needs internet\" in the picker) - reading will stop working offline.",
                                 style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
            if (kitMessage.isNotBlank()) Text(kitMessage, style = MaterialTheme.typography.bodySmall)
            Text("Narrator: " + roleName(narrator), style = MaterialTheme.typography.bodyMedium)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = { pickingOffline = false; pickingRole = VoiceRole.NARRATOR }) { Text("Choose") }
                OutlinedButton(onClick = { bookTts.speakSample(bookTts.voiceByName(narrator), rate, "This is the narrator's voice, reading the story.") }) { Text("Test") }
            }
            TextButton(onClick = { characters = !characters }) { IconText(if (characters) "✓ Different voices for characters' dialogue" else "Different voices for characters' dialogue") }
            if (characters) {
                Text("Pick several voices per role (5 or more of each gives the most variety) - each named character gets a consistent one from the pool, plus a pitch variation on top so even more characters can still sound distinct from each other.",
                     style = MaterialTheme.typography.bodySmall)
                Text("Male characters: " + poolName(males), style = MaterialTheme.typography.bodyMedium)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { pickingOffline = false; pickingRole = VoiceRole.MALE }) { Text("Choose") }
                    OutlinedButton(onClick = { bookTts.speakSample(bookTts.voiceByName(males.firstOrNull() ?: ""), rate, "He said this is what a male character sounds like.") }) { Text("Test") }
                }
                Text("Female characters: " + poolName(females), style = MaterialTheme.typography.bodyMedium)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { pickingOffline = false; pickingRole = VoiceRole.FEMALE }) { Text("Choose") }
                    OutlinedButton(onClick = { bookTts.speakSample(bookTts.voiceByName(females.firstOrNull() ?: ""), rate, "She said this is what a female character sounds like.") }) { Text("Test") }
                }
            }
            Text("Reading speed: %.2fx".format(rate))
            Slider(value = rate, onValueChange = { rate = it }, valueRange = 0.6f..1.8f)
        }
    }, confirmButton = {
        TextButton(onClick = {
            onSave(VoicePrefs(narrator, males, females, rate, characters, offlineNarrator, offlineMales, offlineFemales)); dismiss()
        }) { Text("Save") }
    }, dismissButton = { TextButton(onClick = dismiss) { Text("Cancel") } })

    when (pickingRole) {
        VoiceRole.NARRATOR -> VoicePickerDialog(bookTts, current = if (pickingOffline) offlineNarrator else narrator,
            offlineOnly = pickingOffline, dismiss = { pickingRole = null }) { chosen ->
            if (pickingOffline) offlineNarrator = chosen else narrator = chosen; pickingRole = null
        }
        VoiceRole.MALE -> VoicePoolDialog(bookTts, current = if (pickingOffline) offlineMales else males,
            offlineOnly = pickingOffline, dismiss = { pickingRole = null }) { chosen ->
            if (pickingOffline) offlineMales = chosen else males = chosen; pickingRole = null
        }
        VoiceRole.FEMALE -> VoicePoolDialog(bookTts, current = if (pickingOffline) offlineFemales else females,
            offlineOnly = pickingOffline, dismiss = { pickingRole = null }) { chosen ->
            if (pickingOffline) offlineFemales = chosen else females = chosen; pickingRole = null
        }
        null -> {}
    }
}

// English-only unless there are none (then show everything so the list is never a dead end), or
// the owner explicitly asks to see other languages too. Network (cloud) voices stay hidden unless
// asked for too - often the most natural-sounding ones available, but cost data and a connection.
private fun shownVoices(bookTts: BookTts, showAll: Boolean, showNetwork: Boolean, offlineOnly: Boolean = false): List<Voice> {
    if (offlineOnly) return bookTts.voices.filterNot { bookTts.isNetwork(it) }
    val english = bookTts.voices.filter { bookTts.isEnglish(it) }
    val base = if (showAll || english.isEmpty()) bookTts.voices else english
    return if (showNetwork) base else base.filterNot { bookTts.isNetwork(it) }
}

@Composable
private fun LanguageToggle(bookTts: BookTts, showAll: Boolean, onChange: (Boolean) -> Unit) {
    if (bookTts.voices.any { !bookTts.isEnglish(it) }) {
        Row(Modifier.clickable { onChange(!showAll) }, verticalAlignment = Alignment.CenterVertically) {
            Checkbox(checked = showAll, onCheckedChange = onChange)
            Text("Show voices in other languages too", style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
private fun NetworkToggle(bookTts: BookTts, showNetwork: Boolean, onChange: (Boolean) -> Unit) {
    if (bookTts.voices.any { bookTts.isNetwork(it) }) {
        Row(Modifier.clickable { onChange(!showNetwork) }, verticalAlignment = Alignment.CenterVertically) {
            Checkbox(checked = showNetwork, onCheckedChange = onChange)
            Text("Show voices that need internet too (often sound more natural)", style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
private fun VoicePickerDialog(bookTts: BookTts, current: String, offlineOnly: Boolean = false, dismiss: () -> Unit, pick: (String) -> Unit) {
    // Tapping a voice only previews it (and keeps the dialog open, so several can be tried in a
    // row) - "Done" is what actually commits the pick, so trying voices doesn't need reopening
    // this menu each time.
    var selected by remember { mutableStateOf(current) }
    var showAll by remember { mutableStateOf(false) }
    var showNetwork by remember { mutableStateOf(false) }
    val voices = shownVoices(bookTts, showAll, showNetwork, offlineOnly)
    AlertDialog(onDismissRequest = dismiss, title = { Text(if (offlineOnly) "Choose an offline voice" else "Choose a voice") }, text = {
        Column {
        if (!offlineOnly) {
            LanguageToggle(bookTts, showAll) { showAll = it }
            NetworkToggle(bookTts, showNetwork) { showNetwork = it }
        }
        if (voices.isEmpty()) Text(if (offlineOnly) "No offline voices found - install voice data first, then refresh the list."
                                   else "No voices found - check Settings → Accessibility → Text-to-speech on this phone.")
        else LazyColumn {
            items(voices) { v ->
                Row(Modifier.fillMaxWidth().padding(vertical = 6.dp).clickable {
                    selected = v.name
                    bookTts.speakSample(v, 1f, "This is how this voice sounds.")
                }) {
                    RadioButton(selected = v.name == selected, onClick = {
                        selected = v.name
                        bookTts.speakSample(v, 1f, "This is how this voice sounds.")
                    })
                    Column(Modifier.padding(start = 4.dp)) {
                        Text("${v.locale?.displayName ?: v.locale} · ${v.name}")
                        Text(bookTts.qualityLabel(v), style = MaterialTheme.typography.labelSmall)
                    }
                }
            }
        }
        }
    }, confirmButton = { TextButton(onClick = { pick(selected); dismiss() }) { Text("Done") } },
       dismissButton = { TextButton(onClick = dismiss) { Text("Cancel") } })
}

/** Multi-select version of `VoicePickerDialog`, for building a pool of several voices for one role
 *  (owner request, 2026-11-09: "add a way to add more voice options... at least 5 male and 5
 *  female"). Same tap-to-preview-without-closing behavior; "Done" commits the whole set. */
@Composable
private fun VoicePoolDialog(bookTts: BookTts, current: List<String>, offlineOnly: Boolean = false, dismiss: () -> Unit, pick: (List<String>) -> Unit) {
    var selected by remember { mutableStateOf(current.toSet()) }
    var showAll by remember { mutableStateOf(false) }
    var showNetwork by remember { mutableStateOf(false) }
    val voices = shownVoices(bookTts, showAll, showNetwork, offlineOnly)
    fun toggle(v: Voice) {
        selected = if (v.name in selected) selected - v.name else selected + v.name
        bookTts.speakSample(v, 1f, "This is how this voice sounds.")
    }
    AlertDialog(onDismissRequest = dismiss, title = { Text(if (offlineOnly) "Choose offline voices" else "Choose voices") }, text = {
        Column {
            Text(if (offlineOnly) "Only voices the engine says work without a connection are listed here."
                 else "The best-sounding voices are listed first. Pick as many as you like (5+ gives the most character variety).", style = MaterialTheme.typography.bodySmall)
            if (!offlineOnly) {
                LanguageToggle(bookTts, showAll) { showAll = it }
                NetworkToggle(bookTts, showNetwork) { showNetwork = it }
            }
            if (voices.isEmpty()) Text(if (offlineOnly) "No offline voices found - install voice data first, then refresh the list."
                                       else "No voices found - check Settings → Accessibility → Text-to-speech on this phone.")
            else LazyColumn(Modifier.heightIn(max = 420.dp)) {
                items(voices) { v ->
                    Row(Modifier.fillMaxWidth().padding(vertical = 6.dp).clickable { toggle(v) }, verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(checked = v.name in selected, onCheckedChange = { toggle(v) })
                        Column(Modifier.padding(start = 4.dp)) {
                            Text("${v.locale?.displayName ?: v.locale} · ${v.name}")
                            Text(bookTts.qualityLabel(v), style = MaterialTheme.typography.labelSmall)
                        }
                    }
                }
            }
        }
    }, confirmButton = { TextButton(onClick = { pick(selected.toList()); dismiss() }) { Text("Done (${selected.size} chosen)") } },
       dismissButton = { TextButton(onClick = dismiss) { Text("Cancel") } })
}
