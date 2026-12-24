package dev.homelab

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AudiobookShelfSafetyTest {
    @Test
    fun corruptIndexIsNotAnEmptyLibrary() {
        assertNull(parseBookIndex("{not json"))
        assertNull(parseBookIndex(""))
        assertEquals(emptyList<LocalBook>(), parseBookIndex("[]"))
        assertEquals(1, parseBookIndex("""[{"key":"abc","title":"T"}]""")?.size)
    }

    @Test
    fun completionForcePushesPastTheThrottle() {
        val now = 1_000_000L
        assertTrue(!shouldPushPlace(now, now - 1_000L, false))
        assertTrue(shouldPushPlace(now, now - 1_000L, true))
        assertTrue(shouldPushPlace(now, now - 31_000L, false))
    }

    @Test
    fun cleanupKeepsSavedFilesAndActiveParts() {
        val b = LocalBook("abc", "s", "a", "Title", "m4a", 1L)
        val names = protectedBookFiles(listOf(b), listOf("queued", "abc"))
        assertTrue("abc.m4a" in names)
        assertTrue("abc.part" in names)
        assertTrue("queued.part" in names)
        assertEquals(3, names.size)
    }
}
