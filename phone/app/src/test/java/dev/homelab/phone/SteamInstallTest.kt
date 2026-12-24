package dev.homelab.phone

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Test

class SteamInstallTest {
    @Test fun labels() {
        assertEquals("Checking…", steamInstallLabel(null))
        assertEquals("Installed ✓", steamInstallLabel(JSONObject().put("installed", true).put("pct", 100)))
        assertEquals("Installing 42 %", steamInstallLabel(JSONObject().put("downloading", true).put("pct", 42)))
        assertEquals("Waiting in Steam", steamInstallLabel(JSONObject().put("downloading", true)))
        assertEquals("Not paired", steamInstallLabel(JSONObject().put("note", "Not paired")))
        assertEquals("Not installed", steamInstallLabel(JSONObject()))
    }
}
