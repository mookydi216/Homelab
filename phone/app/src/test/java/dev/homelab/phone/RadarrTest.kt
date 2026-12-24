package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RadarrTest {
    @Test
    fun lookupHitNotInLibrary() {
        val m = ArrParse.movies(JSONObject("""{"items":[{"id":null,"tmdbId":78,"title":"Blade Runner","year":1982,
            "overview":"A blade runner...","poster":"https://image.tmdb.org/t/p/original/abc.jpg","monitored":null,
            "has_file":false,"added":null,"size":0,"status":"released","in_library":false}]}""")).single()
        assertNull(m.id)
        assertEquals(78, m.tmdbId)
        assertEquals(1982, m.year)
        assertFalse(m.inLibrary)
        assertFalse(m.hasFile)
        assertEquals("", m.added)
        assertEquals("https://image.tmdb.org/t/p/w342/abc.jpg", ArrParse.posterUrl(m.poster))
        assertEquals("https://image.tmdb.org/t/p/w185/abc.jpg", ArrParse.posterUrl(m.poster, 100))
    }

    @Test
    fun libraryItemAndBadPoster() {
        val m = ArrParse.movie(JSONObject("""{"id":5,"tmdbId":1,"title":"X","year":0,"poster":"/MediaCover/5/poster.jpg","has_file":true,"size":1234}"""))
        assertEquals(5, m.id)
        assertTrue(m.inLibrary)   // no in_library field: id decides
        assertTrue(m.hasFile)
        assertNull(m.year)
        assertNull(ArrParse.posterUrl(m.poster))
        assertNull(ArrParse.posterUrl(""))
    }

    @Test
    fun queue() {
        val q = ArrParse.queue(JSONObject("""{"queue":[{"id":9,"title":"Dune","release":"Dune.2021.1080p","detail":"","status":"downloading",
            "state":"downloading","progress":42.5,"size":1000,"timeleft":"00:12:34","eta":"2026-11-13T12:00:00Z","client":"qBittorrent",
            "messages":["slow"]},{"id":10,"title":null,"release":"Other.mkv","status":"completed","state":"importPending","progress":100}]}"""))
        assertEquals(2, q.size)
        assertEquals(0.425f, q[0].progress, 0.0001f)
        assertEquals("12m left", ArrParse.timeLeft(q[0].timeleft))
        assertEquals(listOf("slow"), q[0].messages)
        assertEquals("Downloading", ArrParse.queueLabel(q[0]))
        assertEquals("Other.mkv", q[1].title)
        assertEquals("Importing", ArrParse.queueLabel(q[1]))
        assertEquals(emptyList<ArrQueueItem>(), ArrParse.queue(null))
    }

    @Test
    fun timeLeft() {
        assertEquals("1d 2h left", ArrParse.timeLeft("1.02:03:04"))
        assertEquals("3h 5m left", ArrParse.timeLeft("03:05:00"))
        assertEquals("40s left", ArrParse.timeLeft("00:00:40"))
        assertEquals("", ArrParse.timeLeft(""))
        assertEquals("", ArrParse.timeLeft("00:00:00"))
    }

    @Test
    fun statusNoIndexers() {
        val st = ArrParse.status(JSONObject("""{"apps":{"radarr":{"connected":true,"ok":true,"app":"radarr","version":"5.14.0",
            "issues":[{"type":"warning","message":"No indexers available with Automatic Search enabled"}],"queue":1},
            "sonarr":{"connected":false,"ok":false},
            "prowlarr":{"connected":true,"ok":true,"indexers":1,"indexers_enabled":0}}}"""))
        assertTrue(st.ok)
        assertTrue(st.noIndexers)
        assertEquals("Radarr 5.14.0 running · 1 in the queue", st.headline())
        assertEquals("http://192.168.1.50:9696", ArrParse.prowlarrUrl("http://192.168.1.50:8791"))
        assertEquals("http://<server>:9696", ArrParse.prowlarrUrl(""))
    }

    @Test
    fun statusDownOrMissing() {
        val down = ArrParse.status(JSONObject("""{"apps":{"radarr":{"connected":true,"ok":false,"error":"Radarr: connection refused"},"prowlarr":{"connected":false,"ok":false}}}"""))
        assertFalse(down.ok)
        assertFalse(down.noIndexers)
        assertEquals("Radarr isn't answering: Radarr: connection refused", down.headline())
        val none = ArrParse.status(null)
        assertFalse(none.connected)
        assertTrue(none.headline().contains("not connected"))
    }
}
