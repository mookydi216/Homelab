package dev.homelab.phone

import android.content.Context
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.FilterChip
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.Player
import androidx.media3.common.TrackSelectionOverride
import org.json.JSONObject

/** 2026-11-30 (owner): choose dub or sub, and subtitles off/English, once for every player.
 *  Stored on the phone so one tap on Play/Continue/Next keeps the choice; no account or server setting needed. */
internal object PlayLanguage {
    const val PREF = "play_language"
    const val AUDIO_ORIGINAL = "original"
    const val AUDIO_ENGLISH = "english"
    const val SUB_ENGLISH = "english"
    const val SUB_OFF = "off"

    // Owner 2026-11-30: the picker has exactly two subtitle choices — Off and English.
    data class Choice(val audio: String = AUDIO_ENGLISH,   // 2026-11-30 owner: English dub by default
                       val subtitle: String = SUB_ENGLISH)
    data class Tracks(val audio: Int?, val subtitle: Int?)

    /** Older phones may have saved "auto"; the new two-button picker treats that as English. */
    fun subtitle(value: String?): String = if (value == SUB_OFF) SUB_OFF else SUB_ENGLISH

    /** [show]: 2026-12-17 (pick 13) - a choice made for one show is kept for that show; others use the last choice. */
    fun load(ctx: Context, show: String? = null): Choice = runCatching {
        val p = ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE)
        val k = show?.trim()?.lowercase()?.takeIf { it.isNotBlank() }
        if (k != null && p.contains("show_audio_$k"))
            return@runCatching Choice(p.getString("show_audio_$k", AUDIO_ENGLISH) ?: AUDIO_ENGLISH, subtitle(p.getString("show_sub_$k", null)))
        Choice(p.getString("audio", AUDIO_ENGLISH) ?: AUDIO_ENGLISH, subtitle(p.getString("subtitle", null)))
    }.getOrDefault(Choice())

    fun save(ctx: Context, choice: Choice, show: String? = null) {
        runCatching {
            val e = ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE).edit()
                .putString("audio", choice.audio).putString("subtitle", choice.subtitle)
            show?.trim()?.lowercase()?.takeIf { it.isNotBlank() }?.let { k ->
                e.putString("show_audio_$k", choice.audio).putString("show_sub_$k", choice.subtitle)
            }
            e.apply()
        }
    }

    /** "Series · Episode" -> "Series"; a film (no " · ") has no show. */
    fun showOf(title: String?): String? = title?.takeIf { " · " in it }?.substringBefore(" · ")

    // 2026-12-14 (owner: "fix the dub and sub problems in my downloaded anime"): the old rule took any track whose title
    // had "dub" in it, so a "French Dub" counted as English (Wistoria in French), and the first English subtitle track,
    // which is often "Signs & Songs" (only the song lyrics), so the dialogue had no English. Now every track is scored.
    private val OTHER_LANGS = listOf("fre", "fra", "fr", "ger", "deu", "de", "spa", "es", "ita", "it", "por", "pt", "rus", "ru",
        "ara", "ar", "chi", "zho", "zh", "kor", "ko", "jpn", "ja", "pol", "pl", "tur", "tr", "hin", "hi", "ind", "id", "tha", "th", "vie", "vi")
    private val OTHER_WORDS = listOf("french", "français", "francais", "german", "deutsch", "spanish", "español", "castellano", "latino",
        "italian", "portuguese", "português", "brazil", "russian", "arabic", "chinese", "korean", "japanese", "polish", "turkish", "hindi",
        "indonesian", "thai", "vietnamese")
    private fun langTag(l: String) = l.lowercase(java.util.Locale.ROOT).substringBefore('-').substringBefore('_')

    /** How English a track is: 3 = tagged English, 2 = titled English, 1 = untagged "dub", 0 = not English. */
    internal fun englishScore(lang: String?, label: String?): Int {
        val l = langTag(lang ?: "")
        val t = (label ?: "").lowercase(java.util.Locale.ROOT)
        if (l in OTHER_LANGS) return 0
        if (OTHER_WORDS.any { it in t } && "english" !in t) return 0
        return when {
            l == "en" || l == "eng" -> 3
            "english" in t || Regex("\\beng\\b").containsMatchIn(t) -> 2
            (l.isBlank() || l == "und") && "dub" in t -> 1
            else -> 0
        }
    }
    internal fun japanese(lang: String?, label: String?): Boolean =
        langTag(lang ?: "") in setOf("ja", "jpn") || "japanese" in (label ?: "").lowercase(java.util.Locale.ROOT)
    /** Signs / songs / forced subtitle tracks only show on-screen text and lyrics, not the dialogue. */
    internal fun partialSubs(label: String?, forced: Boolean = false): Boolean =
        forced || Regex("sign|song|forced|karaoke|lyrics|commentary").containsMatchIn((label ?: "").lowercase(java.util.Locale.ROOT))

    /** The best English track among (lang, label, forced) rows, by score; subtitles prefer full dialogue over signs/songs. */
    internal fun bestEnglish(rows: List<Triple<String?, String?, Boolean>>, subs: Boolean): Int? = rows.indices
        .filter { englishScore(rows[it].first, rows[it].second) > 0 }
        .maxByOrNull { i -> englishScore(rows[i].first, rows[i].second) + (if (subs && !partialSubs(rows[i].second, rows[i].third)) 10 else 0) }

    private fun english(row: JSONObject): Boolean = englishScore(row.optString("lang"), row.optString("title")) > 0

    private fun index(rows: List<JSONObject>, subs: Boolean = false): Int? =
        bestEnglish(rows.map { Triple(it.optString("lang"), it.optString("title"), it.optBoolean("forced")) }, subs)
            ?.let { rows[it] }?.takeIf { it.has("index") }?.optInt("index")

    /** 2026-12-13 (owner: offline Wistoria played in French; "I made friends with the second prettiest girl" and Scum of
     *  the Brave showed only Japanese/French subtitles): a copy kept on the phone holds every track of the original file
     *  and there is no server to pick one, so the player picks here, once per episode, with the same rule as [english]:
     *  language tag "en", else a track title with "English" or "dub". English subtitles chosen but the file has none:
     *  subtitles stay off instead of showing another language. Original audio = leave the file's own audio default. */
    fun pickLocal(player: Player, choice: Choice): Boolean {
        val groups = player.currentTracks.groups
        if (groups.isEmpty()) return false
        // every supported track of a type, flattened: (group, index in group, format)
        fun tracks(type: Int) = groups.filter { it.type == type }.flatMap { g -> (0 until g.length).filter { g.isTrackSupported(it) }.map { Triple(g, it, g.getTrackFormat(it)) } }
        fun override(t: Triple<androidx.media3.common.Tracks.Group, Int, Format>) = TrackSelectionOverride(t.first.mediaTrackGroup, t.second)
        fun best(type: Int, subs: Boolean) = tracks(type).let { all ->
            bestEnglish(all.map { Triple(it.third.language, it.third.label, it.third.selectionFlags and C.SELECTION_FLAG_FORCED != 0) }, subs)?.let { all[it] }
        }
        var p = player.trackSelectionParameters.buildUpon()
        val audio = tracks(C.TRACK_TYPE_AUDIO)
        // English dub when there is one; otherwise (and for "Original") the Japanese track, never a third language the
        // file happens to list first (Wistoria: French by default)
        val pickA = (if (choice.audio == AUDIO_ENGLISH) best(C.TRACK_TYPE_AUDIO, false) else null)
            ?: audio.firstOrNull { japanese(it.third.language, it.third.label) }
        pickA?.let { p = p.setOverrideForType(override(it)) }
        val sub = if (choice.subtitle == SUB_OFF) null else best(C.TRACK_TYPE_TEXT, true)
        p = if (sub == null) p.setTrackTypeDisabled(C.TRACK_TYPE_TEXT, true)
            else p.setTrackTypeDisabled(C.TRACK_TYPE_TEXT, false).setOverrideForType(override(sub))
        player.trackSelectionParameters = p.build()
        return true
    }

    /** Numbers Jellyfin understands: -1 turns subtitles off, null leaves the server's own default alone. */
    fun resolve(choice: Choice, item: JSONObject?): Tracks {
        val rows = item?.optJSONArray("audio").objects()
        // no English dub (or "Original"): the Japanese track, not whatever the file lists first (2026-12-14)
        val audio = (if (choice.audio == AUDIO_ENGLISH) index(rows) else null)
            ?: rows.firstOrNull { japanese(it.optString("lang"), it.optString("title")) }?.takeIf { it.has("index") }?.optInt("index")
        val subtitle = when (choice.subtitle) {
            SUB_OFF -> -1
            else -> index(item?.optJSONArray("subtitles").objects(), subs = true)
        }
        return Tracks(audio, subtitle)
    }

    /** Jellyfin's Intro chapter or the server's intro finder when it has one; no button when the finder checked the
     *  season and found no intro (`intro_none`); otherwise the usual anime opening window for episodes. */
    fun intro(item: JSONObject?): Pair<Double, Double>? {
        val marker = item?.optJSONObject("intro")
        if (marker != null) {
            val s = marker.optDouble("start", -1.0)
            val e = marker.optDouble("end", -1.0)
            if (s >= 0.0 && e > s) return s to e
        }
        if (item?.optBoolean("intro_none", false) == true) return null
        return if (item?.optString("type").equals("Episode", ignoreCase = true)) 0.0 to 85.0 else null
    }

    /** 2026-12-02 (B2): the "previously on" recap the server's finder found at the start of this episode, if any. */
    fun recap(item: JSONObject?): Pair<Double, Double>? = range(item?.optJSONObject("recap"))

    /** 2026-12-02 (B1): when the ending song starts (episode seconds); null when the finder has none. */
    fun credits(item: JSONObject?): Double? = range(item?.optJSONObject("credits"))?.first

    private fun range(o: JSONObject?): Pair<Double, Double>? {
        val s = o?.optDouble("start", -1.0) ?: return null
        val e = o.optDouble("end", -1.0)
        return if (s >= 0.0 && e > s) s to e else null
    }

    /** 2026-12-08 (improvement 9 "auto-skip intros"): skip found intros and recaps by themselves (on by default). Only
     *  real markers (Jellyfin's Intro chapter or the server's finder) are skipped, never the 1:25 guess. */
    fun autoSkip(ctx: android.content.Context) = ctx.getSharedPreferences("ui", android.content.Context.MODE_PRIVATE).getBoolean("auto_skip_intro", true)
    fun setAutoSkip(ctx: android.content.Context, on: Boolean) = ctx.getSharedPreferences("ui", android.content.Context.MODE_PRIVATE).edit().putBoolean("auto_skip_intro", on).apply()
    fun realIntro(item: JSONObject?): Pair<Double, Double>? = range(item?.optJSONObject("intro"))

    fun showSkip(intro: Pair<Double, Double>?, pos: Double): Boolean =
        intro != null && pos >= intro.first - 2.0 && pos <= intro.second + 2.0

    fun summary(choice: Choice): String = (if (choice.audio == AUDIO_ENGLISH) "English dub" else "Original audio") +
        " · " + if (choice.subtitle == SUB_OFF) "Subtitles off" else "English subtitles"
}

/** The same small picker on the episode page, Jellyfin's page and inside the player. */
@Composable
internal fun PlayLanguageDialog(choice: PlayLanguage.Choice, onSave: (PlayLanguage.Choice) -> Unit, onClose: () -> Unit) {
    var picked by remember(choice) { mutableStateOf(choice) }
    AlertDialog(onDismissRequest = onClose, title = { Text("Audio and subtitles") },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState())) {
                Text("Audio", fontSize = 13.sp)
                Row {
                    FilterChip(picked.audio == PlayLanguage.AUDIO_ORIGINAL,
                        { picked = picked.copy(audio = PlayLanguage.AUDIO_ORIGINAL) },
                        label = { Text("Sub / original") })
                    Spacer(Modifier.width(6.dp))
                    FilterChip(picked.audio == PlayLanguage.AUDIO_ENGLISH,
                        { picked = picked.copy(audio = PlayLanguage.AUDIO_ENGLISH) },
                        label = { Text("English dub") })
                }
                Spacer(Modifier.width(8.dp))
                Text("Subtitles", fontSize = 13.sp)
                Row {
                    FilterChip(picked.subtitle == PlayLanguage.SUB_OFF,
                        { picked = picked.copy(subtitle = PlayLanguage.SUB_OFF) }, label = { Text("Off") })
                    Spacer(Modifier.width(6.dp))
                    FilterChip(picked.subtitle == PlayLanguage.SUB_ENGLISH,
                        { picked = picked.copy(subtitle = PlayLanguage.SUB_ENGLISH) }, label = { Text("English") })
                }
                Spacer(Modifier.width(8.dp))
                Text("English dub plays when the file has one. Use “Find English dub” to add a dubbed release.",
                    fontSize = 12.sp)
            }
        },
        confirmButton = { TextButton(onClick = { onSave(picked) }) { Text("Save") } },
        dismissButton = { TextButton(onClick = onClose) { Text("Cancel") } })
}
