package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.json.JSONArray
import org.json.JSONObject

/**
 * Item #8: the "/" menu, agent-sent attachment state, and registry search calls are all plain functions, so the
 * behaviour can be checked without launching Compose or the agent.
 */
class AiChatCommandTest {
    @Test
    fun slashMenuFiltersAsYouType() {
        assertEquals(CHAT_SLASH_COMMANDS.map { it.name }, listOf("help", "clear", "model", "files", "image"))
        assertEquals(listOf("files"), chatSlashSuggestions("/fi").map { it.name })
        assertEquals(listOf("model"), chatSlashSuggestions("/MO").map { it.name })
        assertEquals(emptyList<String>(), chatSlashSuggestions("/nope").map { it.name })
        assertTrue(chatSlashSuggestions("/").size == CHAT_SLASH_COMMANDS.size)
        // A space means the command is already chosen: stop covering the input with the popup.
        assertTrue(chatSlashSuggestions("/model ").isEmpty())
        assertTrue(chatSlashSuggestions("tell me about /model").isEmpty())
    }

    @Test
    fun slashSelectionInsertsACommandWithRoomForArguments() {
        val command = chatSlashCommand("/CLEAR") ?: error("exact command not found")
        assertEquals("clear", command.name)
        assertEquals("/clear ", chatSlashText(command))
        assertEquals(null, chatSlashCommand("/cl"))
        assertEquals("image", chatSlashCommand("/image ")?.name)
    }

    @Test
    fun agentImagesAndFilesBecomeInlineViews() {
        val msg = JSONObject()
            .put("images", JSONArray().put("QUJD").put(JSONObject().put("data", "data:image/png;base64,UE5H")
                .put("name", "shot").put("size", 2048L)))
            .put("files", JSONArray().put(JSONObject().put("name", "report.pdf").put("aid", "abc123")
                .put("size", 4096L).put("mime", "application/pdf"))
                .put(JSONObject().put("name", "notes.txt").put("path", "/v1/files/read?root=notes&path=a.txt")))
        val views = chatAttachmentViews(msg)
        assertEquals(4, views.size)
        assertEquals("QUJD", views[0].imageData)
        assertEquals("image/jpeg", views[0].mime)
        assertEquals("UE5H", views[1].imageData)
        assertEquals("image/jpeg", views[1].mime)   // inline image data is rendered from base64; MIME defaults to jpeg
        assertEquals("/v1/ai/chat/attachment/abc123/download", views[2].downloadPath)
        assertEquals("/v1/files/read?root=notes&path=a.txt", views[3].downloadPath)
        assertEquals("Photo 1.jpg", chatAttachmentFileName(views[0]))
        assertEquals("shot.jpg", chatAttachmentFileName(views[1]))
        assertEquals("report.pdf", chatAttachmentFileName(views[2]))
        assertEquals("notes.txt", chatAttachmentFileName(views[3]))
        assertTrue(chatAttachmentLabel(views[2]).contains("4 KB"))
    }

    @Test
    fun duplicateAgentAttachmentsAreNotPaintedTwice() {
        val msg = JSONObject().put("attachments", JSONArray()
            .put(JSONObject().put("name", "chart.png").put("aid", "same"))
            .put(JSONObject().put("name", "chart.png").put("aid", "same")))
        assertEquals(1, chatAttachmentViews(msg).size)
    }

    @Test
    fun registrySearchUsesTheNamedRoutesAndParsesEitherReplyShape() {
        assertEquals("/v1/ai/models/search?q=qwen3%3A14b", registrySearchPath("model", "qwen3:14b"))
        assertEquals("/v1/docker-images/search?q=hello-world", registrySearchPath("docker", "hello-world"))
        assertEquals("/v1/ai/models/search?q=all", registrySearchPath("other", "all"))

        val items = JSONArray().put(JSONObject().put("name", "qwen3:14b").put("pulls", "1M"))
        assertEquals("qwen3:14b", registryRows(items).first().optString("name"))
        val wrapped = JSONObject().put("items", items)
        val row = registryRows(wrapped).single()
        assertEquals("qwen3:14b", registryRowName(row))
        assertTrue(registryRowDetail(row).contains("1M pulls"))
        assertTrue(registryRows(JSONObject().put("unexpected", items)).isEmpty())
        assertTrue(registryRows(null).isEmpty())
    }
}
