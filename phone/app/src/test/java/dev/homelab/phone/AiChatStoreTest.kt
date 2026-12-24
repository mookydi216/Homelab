package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/** The saved AI conversations: the list is kept in memory, and what is on the phone must still be the truth. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class AiChatStoreTest {
    private val ctx get() = RuntimeEnvironment.getApplication()
    private fun chat(id: String, at: Long, pin: Boolean = false) = JSONObject().put("id", id).put("title", "t$id").put("at", at).put("pin", pin)

    @Test fun savesChangesAndForgets() {
        val sp = ctx.getSharedPreferences("aichat", 0)
        sp.edit().putString("list", "[" + chat("old", 1) + "]").commit()          // written by an earlier version
        assertEquals("told", AiChats.get(ctx, "old")?.optString("title"))
        AiChats.save(ctx, chat("b", 5)); AiChats.save(ctx, chat("c", 3))
        AiChats.save(ctx, chat("b", 5).put("title", "changed"))
        assertEquals(setOf("old", "b", "c"), AiChats.all(ctx).map { it.optString("id") }.toSet())
        assertEquals("changed", AiChats.get(ctx, "b")?.optString("title"))
        AiChats.get(ctx, "b")!!.put("title", "only in this copy")
        assertEquals("changed", AiChats.get(ctx, "b")?.optString("title"))        // a caller's copy is its own
        AiChats.delete(ctx, "c")
        assertNull(AiChats.get(ctx, "c"))
        sp.edit().putString("list", "[" + chat("x", 9) + "]").commit()            // a moved phone puts the whole list back
        assertEquals(listOf("x"), AiChats.all(ctx).map { it.optString("id") })
    }

    @Test fun aFullListKeepsPinnedAndNewest() {
        ctx.getSharedPreferences("aichat", 0).edit().clear().commit()
        AiChats.save(ctx, chat("pinned", 0, pin = true))
        for (i in 1..230) AiChats.save(ctx, chat("$i", i.toLong()))
        val left = AiChats.all(ctx).map { it.optString("id") }
        assertEquals(200, left.size)
        assertTrue("pinned" in left && "230" in left)
        assertFalse("1" in left)
    }
}
