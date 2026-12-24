package dev.homelab.phone

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Owner 2026-11-28: every Start OpenCode button uses one fixed, tunnel-safe server route. */
class OpenCodeStartTest {
    @Test
    fun startUsesTheFixedServerRoute() {
        assertEquals("/v1/opencode/start", OPENCODE_START_PATH)
        assertTrue(OPENCODE_START_PATH.startsWith("/v1/opencode/"))
        assertEquals("/v1/opencode/start", OPENCODE_START_PATH.substringBefore('?'))
    }

    @Test
    fun startIsNotABigUpload() {
        TunnelRule.allowed = TunnelRule.DEFAULT
        assertEquals(TunnelRule.OK, TunnelRule.kind(OPENCODE_START_PATH, 0))
        assertEquals(TunnelRule.OK, TunnelRule.kind(OPENCODE_START_PATH, 64))
        TunnelRule.allowed = TunnelRule.DEFAULT
    }

    @Test
    fun aiChatScreensExposeThePersistentStartButton() {
        fun screen(name: String): String = listOf(
            File("src/main/java/dev/homelab/phone/$name"),
            File("app/src/main/java/dev/homelab/phone/$name"),
        ).firstOrNull { it.isFile }?.readText()
            ?: error("Could not find $name from ${System.getProperty("user.dir")}")

        val list = screen("AiChat.kt")
        val chat = screen("AiChatRich.kt")
        assertTrue("AI chat list has no OpenCode start button", list.contains("Repo.ocStart(id)"))
        assertTrue("conversation has no OpenCode start button", chat.contains("Repo.ocStart(id)"))
        assertTrue(list.contains("Start OpenCode"))
        assertTrue(chat.contains("else \"OpenCode\""))
    }
}
