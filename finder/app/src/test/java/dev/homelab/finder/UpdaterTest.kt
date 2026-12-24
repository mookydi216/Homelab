package dev.homelab.finder

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class UpdaterTest {
    private val upd = JSONObject().put("phone", JSONArray().put(7).put("2.3")).put("watch", JSONArray().put(5).put("2.3"))

    @Test
    fun aNewerVersionIsOffered() = assertEquals(7L to "2.3", Updater.offered(upd, "phone", 4))

    @Test
    fun theSameOrAnOlderOneIsNot() {
        assertNull(Updater.offered(upd, "phone", 7))
        assertNull(Updater.offered(upd, "watch", 9))
    }

    @Test
    fun nothingWhenTheServerOffersNothingForThisApp() {
        assertNull(Updater.offered(upd, "finder", 1))
        assertNull(Updater.offered(null, "phone", 1))
    }
}
