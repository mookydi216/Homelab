package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test

class EpisodeStripTest {
    @Test fun badgesFollowTheEpisodeData() {
        val e = JSONObject().put("skip_intro", true).put("has_file", true)
        assertEquals(listOf("Skip intro", "Dub"), episodeBadges(e, true))
        assertEquals(listOf("Skip intro"), episodeBadges(e, false))
        assertEquals(emptyList<String>(), episodeBadges(JSONObject().put("has_file", false), true))
    }
}
