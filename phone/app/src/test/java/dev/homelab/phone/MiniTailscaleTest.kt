package dev.homelab.phone

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Owner 2026-11-29: every lite mini app that can use Tailscale must be able to opt in and retry a failed transfer. */
class MiniTailscaleTest {
    private fun screen(name: String): String = listOf(
        File("src/main/java/dev/homelab/phone/$name"),
        File("app/src/main/java/dev/homelab/phone/$name"),
    ).firstOrNull { it.isFile }?.readText()
        ?: error("Could not find $name from ${System.getProperty("user.dir")}")

    @Test fun liteSettingsExposeTheDeviceLocalOptIn() {
        val settings = screen("MiniSettings.kt")
        assertTrue("lite settings have no automatic Tailscale switch", settings.contains("SwitchRow(\"Automatic Tailscale\""))
        assertTrue(settings.contains("Repo.prefs.autoTailscale = on"))
        assertTrue("lite settings have no Tailscale address dialog", settings.contains("TailscaleDialog(current)"))
        assertTrue(settings.contains("BigRoute.label(routes[current.id])"))
        // The Claude web flavor needs the HTTPS tunnel; do not offer it a useless tailnet HTTP setting.
        assertTrue(settings.contains("ctx.packageName == \"dev.homelab.claude\""))
    }

    @Test fun turningOnTailscaleWaitsForTheRealTailnetAddress() {
        val routes = screen("Routes.kt")
        assertTrue(routes.contains("if (asked && state.second)"))
        val manual = routes.substringAfter("scope.launch {\n                Tailscale.turnOn(ctx)")
        assertTrue("manual button clears asked before sign-in can finish",
            !manual.substringBefore("Repo.api.resetRoute(id)").contains("asked = false"))
        val auto = routes.substringAfter("Repo.prefs.noteAutoTailscale(srv.id)")
        assertTrue("auto start does not watch for delayed sign-in", auto.substringBefore("Tailscale.turnOn(ctx)").contains("asked = true"))
    }

    @Test fun galleryAndPlayerRestartAfterTheRouteChanges() {
        val gallery = screen("Gallery.kt")
        assertTrue("gallery video has no Tailscale retry", gallery.contains("RouteBadge(id, onRetry = { fetchVideo() })"))
        assertTrue(gallery.contains("fun fetchVideo()"))

        val library = screen("Library.kt")
        assertTrue("player has no Tailscale retry", library.contains("RouteBadge(id, Modifier.padding(horizontal = 12.dp, vertical = 4.dp), onRetry = {"))
        assertTrue(library.contains("Playback.start(ctx, id, kind, Playback.queue, Playback.index, subUrl, ms)"))
    }

    @Test fun decisionStaysBoundedAcrossFlavors() {
        val first = AutoTailscale.COOLDOWN_MS + 100_000L
        val d = AutoTailscale.decide(
            optIn = true, installed = true, up = false, tsAddress = true,
            route = BigRoute.TUNNEL, now = first, lastAttempt = 0L)
        assertEquals(true, d.start)
        assertEquals("start", d.why)
        assertEquals("cooldown", AutoTailscale.decide(
            optIn = true, installed = true, up = false, tsAddress = true,
            route = BigRoute.TUNNEL, now = first + AutoTailscale.COOLDOWN_MS - 1,
            lastAttempt = first).why)
    }
}
