package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Chat attachments: any file type up to 1 GB, with honest labels and the owner's Tunnel rules. */
class ChatAttachmentTest {
    @Test
    fun sizeLabelsAreReadable() {
        assertEquals("12 B", chatFileSizeLabel(12L))
        assertEquals("2 KB", chatFileSizeLabel(2048L))
        assertEquals("1.5 MB", chatFileSizeLabel(1536L * 1024L))
        assertEquals("1.00 GB", chatFileSizeLabel(CHAT_FILE_MAX_BYTES))
    }

    @Test
    fun onlyKnownTextTypesGetAPreview() {
        assertTrue(isChatTextFile("notes.txt", "text/plain"))
        assertTrue(isChatTextFile("log", "text/plain")) // mime decides when there is no extension
        assertFalse(isChatTextFile("log", "")) // unknown extensionless files are not decoded
        assertTrue(isChatTextFile("data.json", "application/json"))
        assertFalse(isChatTextFile("movie.mkv", "video/x-matroska"))
        assertFalse(isChatTextFile("archive.zip", "application/zip"))
    }

    @Test
    fun recordCarriesTheServerOwnedId() {
        val rec = chatFileRecord("report.pdf", 4096L, "application/pdf", "abc123", "preview")
        assertEquals("report.pdf", rec.optString("name"))
        assertEquals(4096L, rec.optLong("size"))
        assertEquals("abc123", rec.optString("aid"))
        assertEquals("preview", rec.optString("text"))
        assertEquals("application/pdf", rec.optString("mime"))
    }

    @Test
    fun bigChatUploadsNeedTheBigTunnelRule() {
        TunnelRule.allowed = TunnelRule.DEFAULT
        assertEquals(TunnelRule.HEAVY, TunnelRule.kind("/v1/ai/chat/attachment/abc/chunk?offset=0", 900 * 1024))
        TunnelRule.allowed = TunnelRule.KINDS.map { it.first }.toSet()
        assertEquals(TunnelRule.OK, TunnelRule.kind("/v1/ai/chat/attachment/abc/chunk?offset=0", 900 * 1024))
    }
}
