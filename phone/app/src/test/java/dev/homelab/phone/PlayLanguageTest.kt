package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Owner 2026-11-30: only Off and English are offered; an old saved "auto" becomes English. */
class PlayLanguageChoiceTest {
    @Test fun onlyOffAndEnglishAreKept() {
        assertEquals(PlayLanguage.SUB_ENGLISH, PlayLanguage.subtitle(null))
        assertEquals(PlayLanguage.SUB_ENGLISH, PlayLanguage.subtitle("auto"))
        assertEquals(PlayLanguage.SUB_OFF, PlayLanguage.subtitle(PlayLanguage.SUB_OFF))
        assertEquals("English dub · Subtitles off", PlayLanguage.summary(
            PlayLanguage.Choice(PlayLanguage.AUDIO_ENGLISH, PlayLanguage.SUB_OFF)))
    }
}

/** Owner 2026-11-30: dub/sub picker + Skip intro on anime and series. Pure helpers, no Android needed. */
class PlayLanguageTest {
    private fun item(type: String = "Episode", intro: JSONObject? = null) = JSONObject()
        .put("type", type)
        .put("audio", JSONArray()
            .put(JSONObject().put("index", 1).put("lang", "jpn").put("title", "Japanese"))
            .put(JSONObject().put("index", 2).put("lang", "eng").put("title", "English dub")))
        .put("subtitles", JSONArray()
            .put(JSONObject().put("index", 3).put("lang", "eng").put("title", "English")))
        .apply { if (intro != null) put("intro", intro) }

    @Test fun dubAndSubtitlesResolveToJellyfinIndices() {
        val t = PlayLanguage.resolve(PlayLanguage.Choice(PlayLanguage.AUDIO_ENGLISH, PlayLanguage.SUB_ENGLISH), item())
        assertEquals(2, t.audio)
        assertEquals(3, t.subtitle)
    }

    @Test fun subtitlesOffUsesMinusOneAndMissingDubLeavesServerDefault() {
        val off = PlayLanguage.resolve(
            PlayLanguage.Choice(audio = PlayLanguage.AUDIO_ORIGINAL, subtitle = PlayLanguage.SUB_OFF), item())
        assertEquals(-1, off.subtitle)
        assertEquals(1, off.audio)   // 2026-12-14: "Original" = the Japanese track, not the file's first one
        // Owner 2026-11-30: English dub is the default choice.
        assertEquals(2, PlayLanguage.resolve(PlayLanguage.Choice(subtitle = PlayLanguage.SUB_OFF), item()).audio)
        val noDub = PlayLanguage.resolve(PlayLanguage.Choice(audio = PlayLanguage.AUDIO_ENGLISH), JSONObject())
        assertNull(noDub.audio)
    }

    /** 2026-12-14 (owner: Wistoria in French, other shows with only Japanese / lyric subtitles). */
    @Test fun aFrenchDubIsNotEnglishAndFullSubtitlesBeatSignsAndSongs() {
        assertEquals(0, PlayLanguage.englishScore("fre", "French Dub"))
        assertEquals(0, PlayLanguage.englishScore("", "VF French dub"))
        assertEquals(3, PlayLanguage.englishScore("eng", "English Dub"))
        assertEquals(3, PlayLanguage.englishScore("en-US", ""))
        val audio = JSONObject().put("type", "Episode").put("audio", JSONArray()
            .put(JSONObject().put("index", 1).put("lang", "fre").put("title", "French Dub"))
            .put(JSONObject().put("index", 2).put("lang", "jpn").put("title", "Japanese")))
            .put("subtitles", JSONArray()
                .put(JSONObject().put("index", 3).put("lang", "eng").put("title", "Signs & Songs"))
                .put(JSONObject().put("index", 4).put("lang", "jpn").put("title", "Japanese"))
                .put(JSONObject().put("index", 5).put("lang", "eng").put("title", "English (Full)")))
        val t = PlayLanguage.resolve(PlayLanguage.Choice(), audio)
        assertEquals(2, t.audio)        // no English dub: Japanese, never French
        assertEquals(5, t.subtitle)     // the full English track, not signs/songs
        assertEquals(0, PlayLanguage.bestEnglish(listOf(Triple("eng", "Signs", false)), subs = true))   // only signs: still better than none
    }

    @Test fun skipIntroUsesServerMarkerThenUsualAnimeOpening() {
        val marked = PlayLanguage.intro(item(intro = JSONObject().put("start", 22.0).put("end", 88.0)))
        assertEquals(22.0 to 88.0, marked)
        assertTrue(PlayLanguage.showSkip(marked, 30.0))
        assertFalse(PlayLanguage.showSkip(marked, 95.0))
        assertEquals(0.0 to 85.0, PlayLanguage.intro(item()))
        assertNull(PlayLanguage.intro(item(type = "Movie")))
    }

    @Test fun noSkipButtonWhenTheFinderFoundNoIntro() {
        assertNull(PlayLanguage.intro(item().put("intro_none", true)))
        val found = item(intro = JSONObject().put("start", 63.0).put("end", 152.0)).put("intro_none", false)
        assertEquals(63.0 to 152.0, PlayLanguage.intro(found))
    }

    @Test fun recapAndCreditsComeFromTheServerFinder() {
        val item = org.json.JSONObject().put("recap", org.json.JSONObject().put("start", 5.0).put("end", 48.0))
            .put("credits", org.json.JSONObject().put("start", 1320.0).put("end", 1400.0))
        assertEquals(5.0 to 48.0, PlayLanguage.recap(item))
        assertEquals(1320.0, PlayLanguage.credits(item)!!, 0.0)
        assertNull(PlayLanguage.recap(org.json.JSONObject())); assertNull(PlayLanguage.credits(null))
        assertNull(PlayLanguage.credits(org.json.JSONObject().put("credits", org.json.JSONObject().put("start", 10.0).put("end", 5.0))))
    }
}
