package dev.homelab

import kotlinx.coroutines.sync.withLock
import android.app.PendingIntent
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import androidx.concurrent.futures.ResolvableFuture
import androidx.wear.protolayout.ActionBuilders
import androidx.wear.protolayout.ColorBuilders.argb
import androidx.wear.protolayout.DimensionBuilders.dp
import androidx.wear.protolayout.LayoutElementBuilders
import androidx.wear.protolayout.ModifiersBuilders
import androidx.wear.protolayout.ResourceBuilders
import androidx.wear.protolayout.TimelineBuilders
import androidx.wear.protolayout.material.ChipColors
import androidx.wear.protolayout.material.CompactChip
import androidx.wear.protolayout.material.Text
import androidx.wear.protolayout.material.Typography
import androidx.wear.protolayout.material.layouts.PrimaryLayout
import androidx.wear.tiles.RequestBuilders
import androidx.wear.tiles.TileBuilders
import androidx.wear.tiles.TileService
import androidx.wear.watchface.complications.data.ComplicationData
import androidx.wear.watchface.complications.data.ComplicationType
import androidx.wear.watchface.complications.data.PlainComplicationText
import androidx.wear.watchface.complications.data.RangedValueComplicationData
import androidx.wear.watchface.complications.data.ShortTextComplicationData
import androidx.wear.watchface.complications.datasource.ComplicationDataSourceUpdateRequester
import androidx.wear.watchface.complications.datasource.ComplicationRequest
import androidx.wear.watchface.complications.datasource.SuspendingComplicationDataSourceService
import com.google.common.util.concurrent.ListenableFuture
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject

/*
 * Watch-face complications and extra tiles (F6): CPU %, alert count and servers online on the watch
 * face; "Wake PC" and "Find my phone" tiles.
 */

private fun plain(s: String) = PlainComplicationText.Builder(s).build()

private fun openApp(ctx: Context): PendingIntent = PendingIntent.getActivity(ctx, 0x484C,
    Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK), PendingIntent.FLAG_IMMUTABLE)

/** Fresh enough numbers for a complication: what the app last saw, or one quick sync if that's old. */
// Review WATCH-09: the three complications used to refresh stale servers each on their own (up to nine
// syncs for one change). One shared refresh at most every 30 s; every complication reads the same result.
private val glanceLock = kotlinx.coroutines.sync.Mutex()
@Volatile private var glanceAt = 0L

private suspend fun freshGlance(): Glance {
    glanceLock.withLock {
        val now = System.currentTimeMillis()
        if (now - glanceAt > 30_000) {
            val stale = Repo.servers.value.filter { (Repo.links.value[it.id]?.seen ?: 0L) < now - 5 * 60_000 }
            for (s in stale.take(3)) withTimeoutOrNull(8_000) { runCatching { Repo.syncOnce(s, quiet = true, waitSeconds = 0) } }
            glanceAt = System.currentTimeMillis()
        }
    }
    return Glance.now()
}

/** The first server's CPU, as a ring (or "CPU 23%"). */
class CpuComplicationService : SuspendingComplicationDataSourceService() {
    override suspend fun onComplicationRequest(request: ComplicationRequest): ComplicationData? {
        freshGlance()
        val first = Repo.servers.value.firstOrNull()
        val ov = first?.let { Repo.overviews.value[it.id] }
        val online = first != null && Repo.links.value[first.id]?.online == true
        val cpu = if (online) ov?.cpu ?: 0 else 0
        val label = if (first == null) "—" else if (!online) "off" else "$cpu%"
        return data(request.complicationType, cpu.toFloat(), label)
    }

    override fun getPreviewData(type: ComplicationType): ComplicationData? = data(type, 23f, "23%")

    private fun data(type: ComplicationType, cpu: Float, label: String): ComplicationData? = when (type) {
        ComplicationType.RANGED_VALUE -> RangedValueComplicationData.Builder(cpu, 0f, 100f, plain("CPU $label"))
            .setText(plain(label)).setTitle(plain("CPU")).setTapAction(openApp(this)).build()
        ComplicationType.SHORT_TEXT -> ShortTextComplicationData.Builder(plain(label), plain("CPU $label"))
            .setTitle(plain("CPU")).setTapAction(openApp(this)).build()
        else -> null
    }
}

/** How many alerts all servers have ("OK" when none). */
class AlertsComplicationService : SuspendingComplicationDataSourceService() {
    override suspend fun onComplicationRequest(request: ComplicationRequest): ComplicationData? {
        val g = freshGlance()
        return data(request.complicationType, if (g.total == 0) "—" else if (g.alerts == 0) "OK" else "${g.alerts}")
    }

    override fun getPreviewData(type: ComplicationType): ComplicationData? = data(type, "OK")

    private fun data(type: ComplicationType, text: String): ComplicationData? =
        if (type != ComplicationType.SHORT_TEXT) null
        else ShortTextComplicationData.Builder(plain(text), plain("Homelab alerts: $text"))
            .setTitle(plain("Alerts")).setTapAction(openApp(this)).build()
}

/** Servers online out of all ("2/3"). */
class OnlineComplicationService : SuspendingComplicationDataSourceService() {
    override suspend fun onComplicationRequest(request: ComplicationRequest): ComplicationData? {
        val g = freshGlance()
        return data(request.complicationType, if (g.total == 0) "—" else "${g.online}/${g.total}")
    }

    override fun getPreviewData(type: ComplicationType): ComplicationData? = data(type, "1/1")

    private fun data(type: ComplicationType, text: String): ComplicationData? =
        if (type != ComplicationType.SHORT_TEXT) null
        else ShortTextComplicationData.Builder(plain(text), plain("Servers online: $text"))
            .setTitle(plain("Online")).setTapAction(openApp(this)).build()
}

/** Asks the watch face for new values: at once when alerts or online change, else at most once a minute. */
internal object Complications {
    private var lastKey = ""
    private var lastAt = 0L

    fun changed(ctx: Context, g: Glance) {
        val key = "${g.total}/${g.online}/${g.alerts}"
        val now = System.currentTimeMillis()
        if (key == lastKey && now - lastAt < 60_000) return
        lastKey = key; lastAt = now
        for (c in listOf(CpuComplicationService::class.java, AlertsComplicationService::class.java, OnlineComplicationService::class.java)) {
            runCatching { ComplicationDataSourceUpdateRequester.create(ctx, ComponentName(ctx, c)).requestUpdateAll() }
        }
    }
}

/** A tile with one button that does something (in the background) and then says how it went. */
abstract class ActionTileService : TileService() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    abstract val title: String
    abstract val button: String
    abstract fun idle(): String
    abstract suspend fun act(): String

    override fun onTileRequest(requestParams: RequestBuilders.TileRequest): ListenableFuture<TileBuilders.Tile> {
        val future = ResolvableFuture.create<TileBuilders.Tile>()
        if (requestParams.currentState.lastClickableId == "go") {
            scope.launch {
                val said = runCatching { withTimeoutOrNull(20_000) { act() } ?: "No answer" }.getOrElse { it.message ?: "Failed" }
                future.set(tile(requestParams, said))
            }
        } else {
            future.set(tile(requestParams, idle()))
        }
        return future
    }

    private fun tile(req: RequestBuilders.TileRequest, line: String): TileBuilders.Tile {
        val device = req.deviceConfiguration
        val go = ModifiersBuilders.Clickable.Builder().setId("go").setOnClick(ActionBuilders.LoadAction.Builder().build()).build()
        val layout = PrimaryLayout.Builder(device)
            .setPrimaryLabelTextContent(Text.Builder(this, title).setTypography(Typography.TYPOGRAPHY_CAPTION1)
                .setColor(argb(0xFF9E9E9E.toInt())).build())
            .setContent(LayoutElementBuilders.Column.Builder()
                .setHorizontalAlignment(LayoutElementBuilders.HORIZONTAL_ALIGN_CENTER)
                .addContent(LayoutElementBuilders.Spacer.Builder().setHeight(dp(4f)).build())
                .addContent(Text.Builder(this, line).setTypography(Typography.TYPOGRAPHY_BODY1).setMaxLines(3)
                    .setColor(argb(0xFFFFFFFF.toInt())).build())
                .build())
            .setPrimaryChipContent(CompactChip.Builder(this, button, go, device)
                .setChipColors(ChipColors(argb(0xFF2E8B74.toInt()), argb(0xFFFFFFFF.toInt()))).build())
            .build()
        return TileBuilders.Tile.Builder().setResourcesVersion("1").setFreshnessIntervalMillis(0)
            .setTileTimeline(TimelineBuilders.Timeline.fromLayoutElement(layout)).build()
    }

    override fun onTileResourcesRequest(requestParams: RequestBuilders.ResourcesRequest): ListenableFuture<ResourceBuilders.Resources> =
        ResolvableFuture.create<ResourceBuilders.Resources>().apply { set(ResourceBuilders.Resources.Builder().setVersion("1").build()) }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }
}

/** Wake-on-LAN for the first server that's off (needs the home Wi-Fi). */
class WakeTileService : ActionTileService() {
    override val title = "Wake PC"
    override val button = "Wake"
    override fun idle(): String {
        val off = Repo.servers.value.firstOrNull { Repo.links.value[it.id]?.online != true && it.mac.isNotBlank() }
        return off?.let { "${it.name} is off" } ?: Repo.servers.value.firstOrNull()?.let { "${it.name} is on" } ?: "No servers yet"
    }

    override suspend fun act(): String {
        val s = Repo.servers.value.firstOrNull { Repo.links.value[it.id]?.online != true && it.mac.isNotBlank() }
            ?: Repo.servers.value.firstOrNull { it.mac.isNotBlank() } ?: return "No server to wake"
        return Lan.wake(applicationContext, s)
    }
}

/** Rings the phone (the most recently seen one) through the first server that answers. */
class FindPhoneTileService : ActionTileService() {
    override val title = "Find my phone"
    override val button = "Ring"
    override fun idle() = "Tap Ring: your phone rings, even on silent"

    override suspend fun act(): String {
        var last = "No server answered"
        for (s in Repo.servers.value) {
            val r = runCatching {
                val phone = Repo.ringTargets(s.id).firstOrNull() ?: return@runCatching "No phone paired with ${s.name}"
                val device = phone.optString("id")
                val name = phone.optString("name").ifBlank { "your phone" }
                // Older agents don't know these options: fall back to the plain ring.
                val body = JSONObject().put("mode", "escalate").put("flash", false).put("duration", 60)
                val res = runCatching { Repo.ringWith(s.id, device, body) }.getOrElse { Repo.ring(s.id, device) }
                "Ringing $name (louder, then faster)" + if (res?.optBoolean("pushed") == true) "…" else " (when it next checks in)"
            }
            r.onSuccess { return it }.onFailure { last = it.message ?: last }
        }
        return last
    }
}

internal fun JSONObject?.phones(): List<JSONObject> =
    this?.optJSONArray("phones")?.let { a -> (0 until a.length()).map { a.getJSONObject(it) } } ?: emptyList()
