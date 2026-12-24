package dev.homelab.phone

import android.content.Context

/** Made-up servers for screenshots and design checks — never touches real data or the network.
 *  Start with:  adb shell am start -n dev.homelab.phone/.MainActivity --ez demo true [--es look forest] */
object Demo {
    @Volatile var on = false
        private set

    const val HOME = "demo-home"
    const val PI = "demo-pi"

    fun start(ctx: Context, look: String?) {
        on = true
        AppTheme.entries.firstOrNull { it.name.equals(look, true) }?.let { ThemeState.set(ctx, it) }
        val now = System.currentTimeMillis()
        Repo.servers.value = listOf(
            Server(HOME, "HOMESERVER", "", "https://example.trycloudflare.com", "http://192.168.1.50:8791", "00:11:22:33:44:55", ""),
            Server(PI, "MEDIA-PI", "", "", "http://192.168.1.60:8791", "", ""),
        )
        Repo.links.value = mapOf(HOME to Link(true, null, now), PI to Link(false, "Not reachable", now - (2 * 60 + 14) * 60_000L))
        Repo.api.routes.value = mapOf(HOME to "Wi-Fi")
        Repo.overviews.value = mapOf(HOME to Overview(
            name = "HOMESERVER", cpu = 23, load = listOf(0.4, 0.5, 0.6), mem = 61,
            disks = listOf(Disk("C:", 91), Disk("D:", 40)), temp = 54, uptime = (3 * 24 + 4) * 3600L,
            rx = 120_000, tx = 40_000, gpu = null,
            containers = listOf(Container("jellyfin", "jellyfin/jellyfin", "running", "Up 3 days", "", listOf(8096))),
            dockerError = "", apps = emptyList(), actions = listOf(Action("backup", "Back up photos", true, true)),
            jobs = emptyList(), alerts = listOf(Alert("disk:C:", "Disk C: low — 9.6 GB free")),
            pendingAccess = emptyList(), claudeOn = true, claudeStatus = "idle", claudePending = false, gaming = null,
        ))
        Focus.id = HOME
        // Auto-sync in the middle of an upload, like the design.
        SyncStore.setKey(ctx, HOME, "demo-key", "ALEX")
        SyncStore.save(ctx, HOME, SyncSettings(enabled = true, camera = true, screenshots = false, wifiOnly = true,
            chargingOnly = false, everyMinutes = 60, folders = listOf(SyncFolder("content://demo/Documents", "Documents"))))
        SyncStore.setStatus(HOME, SyncStatus(running = true, done = 141, total = 371, current = "IMG_20261012_0931.jpg"))
    }

    /** Where the demo watch is (Yosemite Valley). */
    fun watch(): org.json.JSONObject = org.json.JSONObject()
        .put("watch", org.json.JSONObject().put("name", "Galaxy Watch").put("lat", 37.7456).put("lon", -119.5936)
            .put("acc", 8).put("batt", 64).put("chg", false).put("age", 120).put("stale", false))
        .put("settings", org.json.JSONObject().put("interval_s", 300).put("silenced", false))
}
