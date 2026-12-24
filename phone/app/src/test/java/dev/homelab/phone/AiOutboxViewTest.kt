package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test

class AiOutboxViewTest {
    @Test fun outboxRowBecomesADownloadCard() {
        val v = aiOutboxView(JSONObject().put("aid", "a".repeat(24)).put("name", "app.apk").put("size", 42L)
            .put("mime", "application/vnd.android.package-archive"))
        assertEquals("app.apk", v.name)
        assertEquals(42L, v.size)
        assertEquals("/v1/ai/chat/attachment/${"a".repeat(24)}/download", v.downloadPath)
    }

    @Test fun missingIdHasNoDownload() = assertEquals("", aiOutboxView(JSONObject().put("name", "x")).downloadPath)
}
