package dev.homelab.phone

import android.app.PendingIntent
import android.content.Intent
import android.graphics.drawable.Icon
import android.os.Build
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService
import kotlinx.coroutines.launch

/**
 * 2026-12-08 (owner pick, improvement 11 "Quick Settings tiles"): Hush, Focus and No-server mode in the phone's pull-down.
 * Hush and No-server switch in place; Focus opens the app with Focus mode on (it is a screen of the app).
 */
abstract class HomelabTile : TileService() {
    abstract val label: String
    abstract val icon: Int
    abstract fun isOn(): Boolean
    abstract fun flip()
    override fun onStartListening() { refresh() }
    override fun onClick() {
        if (!Repo.ready()) Repo.init(applicationContext)
        flip(); refresh()
    }
    protected fun refresh() {
        val t = qsTile ?: return
        t.label = label
        t.state = if (isOn()) Tile.STATE_ACTIVE else Tile.STATE_INACTIVE
        t.icon = Icon.createWithResource(this, icon)
        t.updateTile()
    }
    protected fun openApp(go: String) {
        val i = Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP).putExtra("go", go)
        if (Build.VERSION.SDK_INT >= 34) startActivityAndCollapse(PendingIntent.getActivity(this, 9100, i, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT))
        else @Suppress("DEPRECATION") startActivityAndCollapse(i)
    }
}

class HushTile : HomelabTile() {
    override val label = "Hush 1 h"
    override val icon = R.drawable.ic_tile_hush
    override fun isOn() = Hush.active(this)
    override fun flip() { if (Hush.active(this)) Hush.stop(this) else Hush.start(this) }
}

class NoServerTile : HomelabTile() {
    override val label = "No server"
    override val icon = R.drawable.ic_tile_noserver
    override fun isOn() = PhoneOnly.noServer
    override fun flip() { PhoneOnly.setNoServer(!PhoneOnly.noServer) }
}

class FocusTile : HomelabTile() {
    override val label = "Focus"
    override val icon = R.drawable.ic_tile_focus
    override fun isOn() = FocusMode.on
    override fun flip() { openApp("focus") }
}

/** 2026-12-22 (QoL 8): wake the gaming PC from the pull-down or by holding the app icon. The phone must be unlocked. */
object WakePc {
    fun run(ctx: android.content.Context) {
        val app = ctx.applicationContext
        if (!Repo.ready()) Repo.init(app)
        val s = Focus.resolve(Repo.servers.value, Repo.links.value)
        kotlinx.coroutines.MainScope().launch {
            val say = if (s == null) "No server is paired" else runCatching { Repo.gpcWake(s.id) }.fold(
                { "Waking the gaming PC…" }, { "Could not wake the gaming PC: ${it.message ?: "the server did not answer"}" })
            android.widget.Toast.makeText(app, say, android.widget.Toast.LENGTH_LONG).show()
        }
    }
}

class WakePcTile : HomelabTile() {
    override val label = "Wake PC"
    override val icon = R.drawable.ic_tile_wakepc
    override fun isOn() = false
    override fun flip() { if (isLocked) unlockAndRun { WakePc.run(this) } else WakePc.run(this) }
}
