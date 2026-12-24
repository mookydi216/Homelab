package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class FindAnythingTest {
    private val reply = JSONObject("""{"q":"lisbon","pending":true,"groups":[
        {"kind":"note","label":"Notes","more":false,"results":[{"kind":"note","id":"n1","title":"Lisbon","snippet":"trip","thumb":"",
          "time":1700000000.5,"open":{"screen":"note","nid":"note 1"}}]},
        {"kind":"file","label":"Files","more":true,"results":[{"kind":"file","id":"data|a/b.jpg","title":"b.jpg","snippet":"data/a",
          "thumb":"/v1/files/thumb?root=data&path=a%2Fb.jpg","time":0,"open":{"screen":"file","root":"data","path":"a/b.jpg","size":5,"kind":"image","dir":false}}]},
        {"kind":"doc","label":"Documents","results":[]}],
      "status":{"file":{"state":"ok"},"claude":{"state":"slow"},"immich-smart":{"state":"slow"},"doc":{"state":"error","error":"x"},"mesh":{"state":"off"}}}""")

    @Test
    fun parsesGroupsAndStatus() {
        val a = FindParse.answer(reply)
        assertEquals(listOf("note", "file"), a.groups.map { it.kind })   // the empty group is dropped
        assertTrue(a.pending)
        assertEquals(listOf("Claude", "Immich"), a.slow)
        assertEquals(listOf("Paperless"), a.failed)
        val n = a.groups[0].hits.single()
        assertEquals(1_700_000_000_500L, n.time)
        assertEquals("note/srv%201/note%201", FindParse.route("srv 1", n.open))
        assertTrue(a.groups[1].more)
    }

    @Test
    fun fileResultsGoToFiles() {
        val f = FindParse.answer(reply).groups[1].hits.single()
        assertNull(FindParse.route("s", f.open))
        val e = FindParse.entry(f.open)
        assertEquals(FEntry("data", "a/b.jpg", "b.jpg", false, 5, 0, "image"), e)
    }

    @Test
    fun mergeKeepsGroupsOfStillSlowSources() {
        val first = FindParse.answer(reply)
        val later = FindParse.answer(JSONObject("""{"pending":true,"groups":[{"kind":"claude","label":"Claude","results":[{"kind":"claude","id":"k","title":"t","open":{"screen":"claude"}}]}],"status":{}}"""))
        assertEquals(listOf("claude", "note", "file"), FindParse.merge(first, later).groups.map { it.kind })
        val done = later.copy(pending = false)
        assertEquals(listOf("claude"), FindParse.merge(first, done).groups.map { it.kind })
    }

    @Test
    fun pathEncodesWords() {
        assertEquals("/v1/find?q=a%20b%26c&limit=8&kinds=photo&fast=1", FindParse.path("a b&c", "photo", true))
        assertEquals("/v1/find?q=x&limit=8", FindParse.path("x", "", false))
    }

    @Test
    fun movieShareTerms() {
        assertEquals(MovieQuery("imdb:tt0083658", exact = true), MovieShare.query("Blade Runner (1982) - IMDb https://www.imdb.com/title/tt0083658/?ref_=x"))
        assertEquals(MovieQuery("imdb:tt0083658", exact = true), MovieShare.query("https://m.imdb.com/pt/title/tt0083658/"))
        assertEquals(MovieQuery("tmdb:78", exact = true), MovieShare.query("https://www.themoviedb.org/movie/78-blade-runner"))
        assertEquals(MovieQuery("dune 2021"), MovieShare.query("https://letterboxd.com/film/dune-2021/"))
        assertEquals(MovieQuery("Dune (2021)"), MovieShare.query("Dune (2021) on Letterboxd https://boxd.it/abc"))
        val jf = MovieShare.query("http://192.168.1.50:8096/web/#/details?id=0123456789abcdef0123456789abcdef&serverId=x")
        assertEquals("0123456789abcdef0123456789abcdef", jf.jellyfinId)
        assertEquals(MovieQuery("The Matrix"), MovieShare.query("  \"The Matrix\"  "))
        assertTrue(MovieShare.looksLikeMovie("look https://www.imdb.com/title/tt0133093/"))
        assertTrue(MovieShare.looksLikeMovie("https://boxd.it/2b0k"))
        assertFalse(MovieShare.looksLikeMovie("https://example.com/article"))
        assertFalse(MovieShare.looksLikeMovie("buy milk"))
    }
}
