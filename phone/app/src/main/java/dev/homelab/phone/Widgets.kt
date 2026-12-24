package dev.homelab.phone

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.widget.RemoteViews
import android.widget.Toast
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/*
 * Home screen widgets (2.63): server status, quick actions (pick them in Settings) and an alert-count badge. Plain
 * RemoteViews (no extra library). They are refreshed by the app's own sync - in the app and by the background alert
 * check - and never wake the phone on a timer of their own, so they cost no extra battery.
 */

object Widgets {
    private const val PREFS = "widgets"
    private var lastPush = 0L
    private var lastText = ""

    /** id to label of every quick action. */
    val ACTIONS = listOf("wake" to "Wake", "sleep" to "Sleep", "files" to "Files", "claude" to "Claude",
        "claudemain" to "Claude last", "downloads" to "Downloads", "terminal" to "Terminal", "library" to "Library", "locate" to "Locate")
    private val DEFAULT = listOf("wake", "sleep", "files", "claude")

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    fun quick(ctx: Context): List<String> =
        prefs(ctx).getString("quick", null)?.split(',')?.filter { a -> ACTIONS.any { it.first == a } }?.takeIf { it.size == 4 } ?: DEFAULT
    fun setQuick(ctx: Context, list: List<String>) { prefs(ctx).edit().putString("quick", list.joinToString(",")).apply(); push(ctx, force = true) }

    /** What the widgets show, from the app's current state, kept so a fresh widget can draw with no app running. */
    private fun snapshot(ctx: Context): JSONObject {
        val servers = runCatching { Repo.servers.value }.getOrDefault(emptyList())
        if (servers.isEmpty()) return runCatching { JSONObject(prefs(ctx).getString("snap", "{}")!!) }.getOrDefault(JSONObject())
        val links = Repo.links.value
        val s = Focus.resolve(servers, links) ?: servers.first()
        val ov = Repo.overviews.value[s.id]
        val online = links[s.id]?.online == true && ov != null
        val disk = ov?.mainDisk?.percent ?: -1
        val alerts = servers.sumOf { x -> Repo.overviews.value[x.id]?.let { AlertHides.visible(x.id, it.alerts).size + it.pendingAccess.size } ?: 0 }
        return JSONObject().put("server", s.id).put("name", s.name).put("online", online).put("alerts", alerts)
            .put("meters", if (online) "CPU ${ov!!.cpu}%  RAM ${ov.mem}%" + (ov.mainDisk?.let { "\n${it.label} ${it.percent}%" } ?: "") else
                links[s.id]?.seen?.takeIf { it > 0 }?.let { "Last seen ${agoShort(it)} ago" } ?: "")
            .put("at", System.currentTimeMillis()).put("disk", disk).put("mem", ov?.mem ?: -1)
            .put("cont", prefs(ctx).getString("cont", "")).put("cont_line", prefs(ctx).getString("cont_line", ""))
            .put("cont_pct", prefs(ctx).getInt("cont_pct", 0)).put("dl", prefs(ctx).getInt("dl", -1))
    }

    /** Called after every sync; redraws only when something changed, or at most once a minute. */
    fun push(ctx: Context, force: Boolean = false) {
        val snap = runCatching { snapshot(ctx) }.getOrNull() ?: return
        val text = snap.toString().replace(Regex("\"at\":\\d+"), "")
        val now = System.currentTimeMillis()
        if (!force && text == lastText && now - lastPush < 60_000) return
        lastText = text; lastPush = now
        prefs(ctx).edit().putString("snap", snap.toString()).apply()
        val wm = AppWidgetManager.getInstance(ctx)
        fun ids(c: Class<*>) = runCatching { wm.getAppWidgetIds(ComponentName(ctx, c)) }.getOrDefault(IntArray(0))
        ids(StatusWidget::class.java).takeIf { it.isNotEmpty() }?.let { wm.updateAppWidget(it, status(ctx, snap)) }
        ids(QuickWidget::class.java).takeIf { it.isNotEmpty() }?.let { wm.updateAppWidget(it, quickViews(ctx, snap)) }
        ids(ContinueWidget::class.java).takeIf { it.isNotEmpty() }?.let { wm.updateAppWidget(it, card(ctx, "continue", snap)) }
        ids(DownloadsWidget::class.java).takeIf { it.isNotEmpty() }?.let { wm.updateAppWidget(it, card(ctx, "downloads", snap)) }
        ids(HealthWidget::class.java).takeIf { it.isNotEmpty() }?.let { wm.updateAppWidget(it, card(ctx, "health", snap)) }
        ids(AlertWidget::class.java).takeIf { it.isNotEmpty() }?.let { wm.updateAppWidget(it, alerts(ctx, snap)) }
    }

    /** Home's Continue row and the Server page tell the widgets what to show (review 2, #15). */
    // 2026-12-08 (improvement 12 "Continue widget"): the cover of what you were reading / watching and one tap straight back
    // into it (the route), not only the Continue page.
    fun setContinue(ctx: Context, title: String, line: String, pct: Int, route: String = "", cover: android.graphics.Bitmap? = null) {
        val f = java.io.File(ctx.filesDir, "widget-continue.png")
        if (cover != null && (prefs(ctx).getString("cont", "") != title || !f.exists())) runCatching {
            val k = 240f / maxOf(cover.width, cover.height)
            val small = if (k < 1f) android.graphics.Bitmap.createScaledBitmap(cover, (cover.width * k).toInt(), (cover.height * k).toInt(), true) else cover
            f.outputStream().use { small.compress(android.graphics.Bitmap.CompressFormat.PNG, 90, it) }
        } else if (cover == null && prefs(ctx).getString("cont", "") != title) f.delete()
        if (prefs(ctx).getString("cont", "") == title && prefs(ctx).getInt("cont_pct", -1) == pct && prefs(ctx).getString("cont_route", "") == route) return
        prefs(ctx).edit().putString("cont", title).putString("cont_line", line).putInt("cont_pct", pct).putString("cont_route", route).apply(); push(ctx, force = true)
    }
    fun continueRoute(ctx: Context): String = prefs(ctx).getString("cont_route", "").orEmpty()
    fun setDownloads(ctx: Context, pct: Int) {
        if (prefs(ctx).getInt("dl", -2) == pct) return
        prefs(ctx).edit().putInt("dl", pct).apply(); push(ctx, force = true)
    }

    fun card(ctx: Context, kind: String, s: JSONObject): RemoteViews = RemoteViews(ctx.packageName, R.layout.widget_card).apply {
        val (kick, title, line, pct, go) = when (kind) {
            "continue" -> listOf("Continue", s.optString("cont").ifBlank { "Nothing started yet" }, s.optString("cont_line"), s.optInt("cont_pct"), "continue")
            "downloads" -> s.optInt("dl", -1).let { d -> listOf("Downloads", if (d < 0) "Nothing downloading" else "$d% done",
                if (d < 0) "" else "Average of what is still downloading", d.coerceAtLeast(0), "downloads") }
            else -> listOf(s.optString("name", "Health"), if (s.optBoolean("online")) "● Online" else "○ Offline",
                listOfNotNull(s.optInt("disk", -1).takeIf { it >= 0 }?.let { "Disk $it%" }, s.optInt("mem", -1).takeIf { it >= 0 }?.let { "RAM $it%" },
                    s.optInt("alerts").takeIf { it > 0 }?.let { "⚠ $it" }).joinToString("  ·  "), s.optInt("disk", 0).coerceAtLeast(0), "health")
        }
        setTextViewText(R.id.c_kicker, kick as String)
        setTextViewText(R.id.c_title, title as String)
        setTextViewText(R.id.c_line, line as String)
        setProgressBar(R.id.c_bar, 100, pct as Int, false)
        val art = if (kind == "continue") runCatching { android.graphics.BitmapFactory.decodeFile(java.io.File(ctx.filesDir, "widget-continue.png").path) }.getOrNull() else null
        if (art != null) { setImageViewBitmap(R.id.c_cover, art); setViewVisibility(R.id.c_cover, android.view.View.VISIBLE) }
        else setViewVisibility(R.id.c_cover, android.view.View.GONE)
        setOnClickPendingIntent(R.id.c_root, openApp(ctx, go as String, when (kind) { "continue" -> 20; "downloads" -> 21; else -> 22 }))
    }

    fun stored(ctx: Context): JSONObject = runCatching { JSONObject(prefs(ctx).getString("snap", "{}")!!) }.getOrDefault(JSONObject())

    private fun openApp(ctx: Context, go: String? = null, code: Int = 0): PendingIntent {
        val i = Intent(ctx, Class.forName("dev.homelab.phone.MainActivity")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        if (go != null) i.putExtra("go", go)
        return PendingIntent.getActivity(ctx, 9000 + code, i, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }

    fun status(ctx: Context, s: JSONObject): RemoteViews = RemoteViews(ctx.packageName, R.layout.widget_status).apply {
        val online = s.optBoolean("online")
        setTextViewText(R.id.w_title, s.optString("name", "Homelab"))
        setTextViewText(R.id.w_state, if (s.has("name")) (if (online) "● Online" else "○ Offline") else "Open the app to connect")
        setTextColor(R.id.w_state, if (online) 0xFF3ECF8E.toInt() else 0xFFF0605D.toInt())
        setTextViewText(R.id.w_meters, s.optString("meters"))
        val n = s.optInt("alerts")
        setTextViewText(R.id.w_alerts, if (n > 0) "⚠ $n alert" + (if (n == 1) "" else "s") else "")
        val at = s.optLong("at")
        setTextViewText(R.id.w_updated, if (at > 0) "Updated " + java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault()).format(java.util.Date(at)) else "")
        setOnClickPendingIntent(R.id.w_root, openApp(ctx, "server"))
    }

    fun alerts(ctx: Context, s: JSONObject): RemoteViews = RemoteViews(ctx.packageName, R.layout.widget_alerts).apply {
        val n = s.optInt("alerts")
        setTextViewText(R.id.a_count, n.toString())
        setTextColor(R.id.a_count, if (n > 0) 0xFFF5A524.toInt() else 0xFFECEEF1.toInt())
        setTextViewText(R.id.a_label, if (n == 1) "alert" else "alerts")
        setOnClickPendingIntent(R.id.a_root, openApp(ctx, "server", 1))
    }

    fun quickViews(ctx: Context, s: JSONObject): RemoteViews = RemoteViews(ctx.packageName, R.layout.widget_quick).apply {
        val slots = listOf(R.id.q1, R.id.q2, R.id.q3, R.id.q4)
        quick(ctx).forEachIndexed { i, a ->
            setTextViewText(slots[i], ACTIONS.firstOrNull { it.first == a }?.second ?: a)
            val pi = if (a == "wake" || a == "sleep")
                PendingIntent.getBroadcast(ctx, 9100 + i, Intent(ctx, WidgetActionReceiver::class.java).putExtra("act", a).putExtra("server", s.optString("server")),
                    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            else openApp(ctx, a, 10 + i)
            setOnClickPendingIntent(slots[i], pi)
        }
    }

    /** The screen a widget tap opens (MainActivity's "go" extra). */
    fun route(go: String, serverId: String): String? {
        val enc = android.net.Uri.encode(serverId)
        return when (go) {
            "files" -> "files/$enc"
            "authenticator" -> "authenticator/$enc"
            "mail" -> "mail/$enc"
            "claude" -> "terminal/$enc?run=" + android.net.Uri.encode(CLAUDE_NEW)
            "claudemain" -> "terminal/$enc?run=" + android.net.Uri.encode(CLAUDE_RESUME)
            "downloads" -> "downloads/$enc"
            "terminal" -> "terminal/$enc"
            "library" -> Hub.WATCH.route
            "locate" -> "locate"
            "server" -> Hub.SERVER.route
            "continue" -> continueRoute(Repo.app).ifBlank { "servers" }   // 2026-12-08: straight back into it
            "health" -> "health/$enc"
            "phonestorage" -> "phonestorage/$enc"   // 2026-12-17: weekly clean-up / phone almost full
            "downloaded" -> "downloaded"            // 2026-12-17: "<series> is on your phone"
            // 2026-11-30 launcher shortcuts (res/xml/shortcuts.xml): ask the assistant by voice, the phone Tor browser
            "ask" -> { AssistantUi.listenOnOpen = true; "assistant/$enc" }
            "tor" -> "torbrowser/$enc"
            else -> null
        }
    }
}

class StatusWidget : AppWidgetProvider() {
    override fun onUpdate(ctx: Context, wm: AppWidgetManager, ids: IntArray) = wm.updateAppWidget(ids, Widgets.status(ctx, Widgets.stored(ctx)))
}

class QuickWidget : AppWidgetProvider() {
    override fun onUpdate(ctx: Context, wm: AppWidgetManager, ids: IntArray) = wm.updateAppWidget(ids, Widgets.quickViews(ctx, Widgets.stored(ctx)))
}

class AlertWidget : AppWidgetProvider() {
    override fun onUpdate(ctx: Context, wm: AppWidgetManager, ids: IntArray) = wm.updateAppWidget(ids, Widgets.alerts(ctx, Widgets.stored(ctx)))
}

/** Wake and Sleep straight from the widget (no app screen). */
class WidgetActionReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        val act = intent.getStringExtra("act") ?: return
        val pending = goAsync()
        CoroutineScope(SupervisorJob() + Dispatchers.IO).launch {
            val msg = runCatching {
                val s = Repo.server(intent.getStringExtra("server").orEmpty()) ?: Repo.servers.value.firstOrNull() ?: throw IllegalStateException("No server paired")
                when (act) {
                    "wake" -> Lan.wake(ctx, s)
                    else -> { Repo.power(s.id, "sleep"); "Putting ${s.name} to sleep" }
                }
            }.getOrElse { friendlyError(it) }
            withContext(Dispatchers.Main) { Toast.makeText(ctx, msg, Toast.LENGTH_LONG).show() }
            pending.finish()
        }
    }
}

class ContinueWidget : AppWidgetProvider() {
    override fun onUpdate(ctx: Context, wm: AppWidgetManager, ids: IntArray) = wm.updateAppWidget(ids, Widgets.card(ctx, "continue", Widgets.stored(ctx)))
}
class DownloadsWidget : AppWidgetProvider() {
    override fun onUpdate(ctx: Context, wm: AppWidgetManager, ids: IntArray) = wm.updateAppWidget(ids, Widgets.card(ctx, "downloads", Widgets.stored(ctx)))
}
class HealthWidget : AppWidgetProvider() {
    override fun onUpdate(ctx: Context, wm: AppWidgetManager, ids: IntArray) = wm.updateAppWidget(ids, Widgets.card(ctx, "health", Widgets.stored(ctx)))
}
