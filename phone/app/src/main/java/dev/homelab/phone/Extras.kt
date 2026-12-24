package dev.homelab.phone

import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import org.json.JSONArray
import org.json.JSONObject

/*
 * Extras store (2026-12-08, owner: "a mini app store for extras, new UI themes and etc, and easy for other people to build
 * their own"). An extra is one small JSON file (format "homelab-extra/1", docs/EXTRAS.md) - no code, so trying one is
 * safe and removing it leaves nothing behind:
 *   theme      colours for light and dark (+ corners, backdrop, glass) - used instead of the built-in looks
 *   looks      a preset of the Look extras switches and the icon style
 *   shortcuts  command-bar favourites
 * The catalog comes from the server (GET /v1/extras: built-in + shared ones). "Make your own" builds a theme from a few
 * sliders, checks it with the server's rules (POST /v1/extras/check) and shares it (POST /v1/extras) or copies the JSON.
 */

private fun hex(c: Color): String = "#%06X".format(c.toArgb() and 0xFFFFFF)
private fun col(s: String, fallback: Color): Color = runCatching { Color(android.graphics.Color.parseColor(s)) }.getOrDefault(fallback)

/** The installed store theme (if any). ThemeState.palette uses it before the built-in looks. */
object ExtrasTheme {
    var active by mutableStateOf<JSONObject?>(null)
        private set
    private fun sp(ctx: Context) = ctx.getSharedPreferences("ui", Context.MODE_PRIVATE)
    fun load(ctx: Context) { active = runCatching { sp(ctx).getString("store_theme", null)?.let { JSONObject(it) } }.getOrNull() }
    fun use(ctx: Context, extra: JSONObject?) {
        active = extra
        sp(ctx).edit().apply { if (extra == null) remove("store_theme") else putString("store_theme", extra.toString()) }.apply()
    }
    val id get() = active?.optString("id").orEmpty()

    /** The two palettes of one store theme. Every coloured thing on screen asks for the palette, so they are read once. */
    private class Ready(val of: JSONObject, val light: Palette?, val dark: Palette?)
    @Volatile private var ready: Ready? = null

    fun palette(dark: Boolean): Palette? {
        val a = active ?: return null
        val r = ready?.takeIf { it.of === a } ?: a.optJSONObject("theme").let { t ->
            Ready(a, t?.let { paletteOf(it, false) }, t?.let { paletteOf(it, true) }) }.also { ready = it }
        return if (dark) r.dark else r.light
    }

    fun paletteOf(t: JSONObject, dark: Boolean): Palette? {
        val c = t.optJSONObject(if (dark) "dark" else "light") ?: return null
        fun k(n: String) = col(c.optString(n), Color.Magenta)
        val backdrop = Backdrop.entries.firstOrNull { it.name.equals(t.optString("backdrop", "space"), true) } ?: Backdrop.SPACE
        return Palette(dark, bg = k("bg"), surf = k("surf"), surf2 = k("surf2"), line = k("line"), text = k("text"), mute = k("mute"),
            acc = k("acc"), acc2 = k("acc2"), good = k("good"), warn = k("warn"), bad = k("bad"), deco = k("mute"),
            round = t.optBoolean("round", true), backdrop = backdrop, brackets = false, wide = 0f, mono = t.optBoolean("mono", false),
            radius = t.optInt("radius", 16).coerceIn(0, 32), soft = true, glass = t.optBoolean("glass", false))
    }
}

/** "Make your own": a whole light + dark palette from a few hues, readable by construction (pure, so testable). */
internal object ThemeMaker {
    private fun hsl(h: Float, s: Float, l: Float) = Color(androidx.core.graphics.ColorUtils.HSLToColor(floatArrayOf(((h % 360f) + 360f) % 360f, s, l)))
    fun build(id: String, name: String, author: String, accH: Float, acc2H: Float, bgH: Float, bgL: Float, radius: Int,
              backdrop: String, glass: Boolean): JSONObject {
        val dark = JSONObject()
            .put("bg", hex(hsl(bgH, .35f, bgL / 100f))).put("surf", hex(hsl(bgH, .3f, bgL / 100f + .06f)))
            .put("surf2", hex(hsl(bgH, .28f, bgL / 100f + .10f))).put("line", hex(hsl(bgH, .22f, bgL / 100f + .16f)))
            .put("text", hex(hsl(bgH, .25f, .93f))).put("mute", hex(hsl(bgH, .12f, .68f)))
            .put("acc", hex(hsl(accH, .7f, .64f))).put("acc2", hex(hsl(acc2H, .55f, .74f)))
            .put("good", "#8FD6A0").put("warn", "#F2B56B").put("bad", "#FF8A80")
        val light = JSONObject()
            .put("bg", hex(hsl(bgH, .35f, .96f))).put("surf", hex(hsl(bgH, .3f, .995f)))
            .put("surf2", hex(hsl(bgH, .3f, .91f))).put("line", hex(hsl(bgH, .25f, .84f)))
            .put("text", hex(hsl(bgH, .35f, .11f))).put("mute", hex(hsl(bgH, .14f, .36f)))
            .put("acc", hex(hsl(accH, .65f, .38f))).put("acc2", hex(hsl(acc2H, .5f, .33f)))
            .put("good", "#3E7A33").put("warn", "#8A5A0C").put("bad", "#B23A45")
        return JSONObject().put("format", "homelab-extra/1").put("id", id).put("type", "theme").put("name", name)
            .put("author", author.ifBlank { "Me" }).put("version", "1.0").put("about", "Made with the theme maker")
            .put("theme", JSONObject().put("round", radius >= 8).put("radius", radius).put("backdrop", backdrop).put("glass", glass)
                .put("light", light).put("dark", dark))
    }
    fun slug(name: String) = name.lowercase().replace(Regex("[^a-z0-9]+"), "-").trim('-').take(36).let { if (it.length < 3) "my-theme" else it }
}

/** Apply a looks or shortcuts extra (themes go through [ExtrasTheme]). Returns a line to show. */
internal fun applyExtra(ctx: Context, x: JSONObject): String = when (x.optString("type")) {
    "looks" -> {
        val lk = x.optJSONObject("looks") ?: JSONObject()
        lk.optJSONObject("switches")?.let { sw -> sw.keys().forEach { k -> LookPrefs.set(ctx, k, sw.optBoolean(k)) } }
        lk.optString("icons").takeIf { it.isNotBlank() }?.let { LookPrefs.setIcons(ctx, it) }
        "${x.optString("name")} applied. Settings › Sky and effects shows every switch."
    }
    "shortcuts" -> {
        val names = x.optJSONArray("shortcuts") ?: JSONArray()
        val known = FEATURES.map { it.name }.toSet()
        var n = 0
        for (i in 0 until names.length()) {
            val name = names.optString(i)
            if (name in known) { CmdFavs.used("f:$name", 40); n++ }
        }
        "$n shortcut(s) added to the top of the command bar (pull down or tap search)."
    }
    else -> "Nothing to apply"
}

@Composable
private fun Swatches(p: Palette?, modifier: Modifier = Modifier) {
    if (p == null) return
    Row(modifier.clip(RoundedCornerShape(10.dp)).background(p.bg).padding(8.dp), horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.clip(RoundedCornerShape(p.radius.coerceAtMost(12).dp)).background(p.surf).padding(horizontal = 8.dp, vertical = 6.dp)) {   // solid: a sample of another look
            Text("Aa", color = p.text, fontSize = 14.sp, lineHeight = 17.sp, fontWeight = FontWeight.Bold)
            Text("quiet", color = p.mute, fontSize = 10.sp, lineHeight = 12.sp)
        }
        listOf(p.acc, p.acc2, p.good, p.warn, p.bad).forEach { c -> Box(Modifier.size(14.dp).clip(RoundedCornerShape(7.dp)).background(c)) }
    }
}

@Composable
fun ExtrasStoreScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var tab by rememberSaveable { mutableStateOf("theme") }
    var list by keptState<List<JSONObject>?>("Extras.ExtrasStoreScreen.list:$id", null)
    var tick by remember { mutableIntStateOf(0) }
    var msg by remember { mutableStateOf<String?>(null) }
    val confirm = rememberConfirm()
    val mgr = ManagerCache.get(id)
    LaunchedEffect(id, tick) {
        list = runCatching { (Repo.callAny(id, "GET", "/v1/extras") as? JSONObject)?.optJSONArray("extras").objects() }.getOrNull() ?: list ?: emptyList()
    }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Extras store", { nav.popBackStack() }, kicker = "Settings // Look")
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            ChipRow { listOf("addon" to "Add-ons", "theme" to "Themes", "looks" to "Look presets", "shortcuts" to "Shortcut packs", "make" to "Make your own").forEach { (k, l) -> HlChip(l, tab == k) { tab = k } } }
            msg?.let { Lbl(it, color = P.acc) }
            r.error?.let { Lbl(it, color = Bad) }
            if (tab == "make") { ThemeMakerPanel(id, mgr) { m -> msg = m; tick++ }; return@Column }
            if (tab == "addon") { AddonsPanel(id, mgr, list.orEmpty().filter { it.optString("type") == "addon" }) { m -> msg = m; tick++ }; return@Column }
            if (tab == "theme" && ExtrasTheme.active != null) Panel {
                PanelHead("Using “${ExtrasTheme.active?.optString("name")}”", "store", P.good, small = true)
                HlButton("Back to the built-in look", small = true) { ExtrasTheme.use(ctx, null); msg = "Back to ${ThemeState.theme.label}." }
            }
            val items = list
            if (items == null) { Skeleton(); return@Column }
            val shown = items.filter { it.optString("type") == tab }
            if (shown.isEmpty()) EmptyArt(EmptyKind.BOX, "Nothing here yet", "Make one in “Make your own”, or put a .json extra in ~/homelab/extras on the server.")
            shown.forEach { x ->
                Panel {
                    PanelHead(x.optString("name"), if (x.optString("source") == "shared") "shared" else "built in",
                        if (x.optString("source") == "shared") P.acc2 else P.mute, small = true)
                    Lbl(listOfNotNull(x.optString("about").takeIf { it.isNotBlank() }, x.optString("author").takeIf { it.isNotBlank() }?.let { "by $it" }).joinToString(" · "))
                    if (tab == "theme") x.optJSONObject("theme")?.let { t ->
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Swatches(ExtrasTheme.paletteOf(t, false)); Swatches(ExtrasTheme.paletteOf(t, true))
                        }
                    }
                    if (tab == "looks") x.optJSONObject("looks")?.optJSONObject("switches")?.let { sw ->
                        Lbl(sw.keys().asSequence().joinToString(", ") { k -> (LookPrefs.ITEMS.firstOrNull { it.first == k }?.second ?: k) + if (sw.optBoolean(k)) " on" else " off" })
                    }
                    if (tab == "shortcuts") Lbl((0 until (x.optJSONArray("shortcuts")?.length() ?: 0)).joinToString(" · ") { x.optJSONArray("shortcuts")!!.optString(it) })
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (tab == "theme") {
                            val using = ExtrasTheme.id == x.optString("id")
                            HlButton(if (using) "✓ Using" else "Use", small = true, fill = !using) { ExtrasTheme.use(ctx, x); msg = "Using ${x.optString("name")}." }
                        } else HlButton("Apply", small = true, fill = true) { msg = applyExtra(ctx, x) }
                        val clip = LocalClipboardManager.current
                        HlButton("Copy file", small = true) {
                            val o = JSONObject(x.toString()); o.remove("source"); o.remove("sha")
                            clip.setText(AnnotatedString(o.toString(2))); msg = "Copied - save it as ${x.optString("id")}.json to share it."
                        }
                        if (mgr && x.optString("source") == "shared") HlButton("Remove", small = true, color = Bad) {
                            confirm.ask("Remove ${x.optString("name")} from the server's store?") { r.run { Repo.callAny(id, "DELETE", "/v1/extras/${x.optString("id")}"); tick++ } }
                        }
                    }
                }
            }
            Hint("Anyone can make an extra: one small JSON file, checked by the server before it is shared. The format and examples are in docs/EXTRAS.md; " +
                "check a file on the server with “python3 extras_format.py check my-theme.json”.")
        }
    }
}

private val P get() = ThemeState.palette

@Composable
private fun ThemeMakerPanel(id: String, mgr: Boolean, done: (String) -> Unit) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    val clip = LocalClipboardManager.current
    var name by rememberSaveable { mutableStateOf("My theme") }
    var author by rememberSaveable { mutableStateOf("") }
    var accH by rememberSaveable { mutableFloatStateOf(14f) }
    var acc2H by rememberSaveable { mutableFloatStateOf(32f) }
    var bgH by rememberSaveable { mutableFloatStateOf(12f) }
    var bgL by rememberSaveable { mutableFloatStateOf(7f) }
    var radius by rememberSaveable { mutableIntStateOf(18) }
    var backdrop by rememberSaveable { mutableStateOf("space") }
    var glass by rememberSaveable { mutableStateOf(true) }
    var problems by remember { mutableStateOf<List<String>>(emptyList()) }
    var paste by rememberSaveable { mutableStateOf("") }
    val x = remember(name, author, accH, acc2H, bgH, bgL, radius, backdrop, glass) {
        ThemeMaker.build(ThemeMaker.slug(name), name.take(40).ifBlank { "My theme" }, author.take(40), accH, acc2H, bgH, bgL, radius, backdrop, glass)
    }
    Panel {
        PanelHead("Make a theme", null, small = true)
        OutlinedTextField(name, { name = it.take(40) }, singleLine = true, label = { Text("Name") }, modifier = Modifier.fillMaxWidth())
        OutlinedTextField(author, { author = it.take(40) }, singleLine = true, label = { Text("Your name (shown in the store)") }, modifier = Modifier.fillMaxWidth())
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Swatches(ExtrasTheme.paletteOf(x.getJSONObject("theme"), false)); Swatches(ExtrasTheme.paletteOf(x.getJSONObject("theme"), true))
        }
        listOf(Triple("Accent colour", accH, 0f..360f), Triple("Second accent", acc2H, 0f..360f), Triple("Background tint", bgH, 0f..360f),
            Triple("Dark background brightness", bgL, 3f..14f)).forEachIndexed { i, (l, v, range) ->
            Lbl("$l · ${v.toInt()}")
            Slider(v, { nv -> when (i) { 0 -> accH = nv; 1 -> acc2H = nv; 2 -> bgH = nv; else -> bgL = nv } }, valueRange = range)
        }
        Lbl("Corners · $radius")
        Slider(radius.toFloat(), { radius = it.toInt() }, valueRange = 0f..28f)
        Lbl("Behind the pages")
        ChipRow { listOf("space" to "Space sky", "none" to "Plain", "dots" to "Dots", "grid" to "Grid", "contours" to "Contours", "paper" to "Paper").forEach { (k, l) -> HlChip(l, backdrop == k) { backdrop = k } } }
        SwitchRow("Frosted glass cards", null, glass) { glass = it }
        if (problems.isNotEmpty()) problems.forEach { Lbl(it, color = Warn) }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HlButton("Use it", small = true, fill = true) { ExtrasTheme.use(ctx, x); done("Using ${x.optString("name")} on this phone.") }
            HlButton("Copy file", small = true) { clip.setText(AnnotatedString(x.toString(2))); done("Copied - send it to anyone; they paste it below.") }
            if (mgr) HlButton(if (r.busy) "Sharing…" else "Share to the store", small = true, enabled = !r.busy) {
                r.run {
                    val chk = Repo.callAny(id, "POST", "/v1/extras/check", x) as? JSONObject
                    problems = (chk?.optJSONArray("errors").let { a -> (0 until (a?.length() ?: 0)).map { "✗ " + a!!.optString(it) } }) +
                        (chk?.optJSONArray("warnings").let { a -> (0 until (a?.length() ?: 0)).map { "! " + a!!.optString(it) } })
                    if (chk?.optBoolean("ok") == true) { Repo.callAny(id, "POST", "/v1/extras", x); done("Shared - every phone on this server sees it under Themes.") }
                }
            }
        }
        r.error?.let { Lbl(it, color = Bad) }
    }
    Panel {
        PanelHead("Add one someone sent you", null, small = true)
        OutlinedTextField(paste, { paste = it }, label = { Text("Paste the extra's file here") }, minLines = 3, modifier = Modifier.fillMaxWidth())
        HlButton("Check and add", small = true, enabled = paste.isNotBlank() && !r.busy) {
            r.run {
                val o = runCatching { JSONObject(paste.trim()) }.getOrElse { error("That is not an extra file (it must be JSON)") }
                val chk = Repo.callAny(id, "POST", "/v1/extras/check", o) as? JSONObject
                val errs = chk?.optJSONArray("errors")
                if (chk?.optBoolean("ok") != true) { problems = (0 until (errs?.length() ?: 0)).map { "✗ " + errs!!.optString(it) }; return@run }
                if (o.optString("type") == "theme") { ExtrasTheme.use(ctx, o); done("Using ${o.optString("name")}.") } else done(applyExtra(ctx, o))
                if (mgr) Repo.callAny(id, "POST", "/v1/extras", o)
                paste = ""
            }
        }
    }
}


/**
 * 2026-12-08 (owner: "make it easy to add extra modules and code bundles, with an app store inside the app for things built
 * by other people; make the app very modular"): the Add-ons tab. An add-on brings screens (they appear in Watch / Read /
 * Server / Tools like built-in ones, with no app update) and maybe its own small program on the server. Installing runs
 * nothing; a program runs only after a manager has read its code here and switched it on (server: addons.py).
 */
@Composable
private fun AddonsPanel(id: String, mgr: Boolean, catalog: List<JSONObject>, done: (String) -> Unit) {
    val r = rememberRunner()
    val confirm = rememberConfirm()
    var installed by remember { mutableStateOf<Map<String, JSONObject>>(emptyMap()) }
    var tick by remember { mutableIntStateOf(0) }
    var reading by remember { mutableStateOf<JSONObject?>(null) }
    var paste by rememberSaveable { mutableStateOf("") }
    LaunchedEffect(id, tick) {
        installed = runCatching { (Repo.callAny(id, "GET", "/v1/addons") as? JSONObject)?.optJSONArray("addons").objects().associateBy { it.optString("id") } }.getOrNull() ?: installed
    }
    reading?.let { a ->
        val code = a.optJSONObject("code")
        androidx.compose.material3.AlertDialog(onDismissRequest = { reading = null },
            title = { Text("Code of ${a.optString("name")}") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Lbl("Runs: " + (0 until (code?.optJSONArray("run")?.length() ?: 0)).joinToString(" ") { code!!.optJSONArray("run")!!.optString(it) } +
                        " - as its own program, only on the server itself (127.0.0.1). It can't see your keys or other apps' data through Homelab.")
                    code?.optJSONObject("files")?.let { f -> f.keys().forEach { name ->
                        Text(name, fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold)
                        Text(f.optString(name), fontSize = 11.sp, fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace)
                    } }
                }
            },
            confirmButton = { if (mgr) HlButton("I read it - run it", small = true, fill = true) {
                r.run { Repo.callAny(id, "POST", "/v1/addons/${a.optString("id")}/trust", JSONObject().put("on", true)); reading = null; tick++; done("${a.optString("name")} is running.") } } },
            dismissButton = { HlButton("Close", small = true) { reading = null } })
    }
    r.error?.let { Lbl(it, color = Bad) }
    if (catalog.isEmpty() && installed.isEmpty()) EmptyArt(EmptyKind.BOX, "No add-ons yet", "Add-ons are shared in ~/homelab/extras on the server, or pasted below.")
    (catalog.map { it.optString("id") } + installed.keys).distinct().forEach { xid ->
        val x = catalog.firstOrNull { it.optString("id") == xid }
        val inst = installed[xid]
        Panel {
            PanelHead(inst?.optString("name") ?: x?.optString("name").orEmpty(), when {
                inst == null -> "not installed"; inst.optBoolean("running") -> "running"; inst.optBoolean("has_program") && !inst.optBoolean("trusted") -> "program off"; else -> "installed"
            }, if (inst?.optBoolean("running") == true) P.good else if (inst != null) P.acc else P.mute, small = true)
            Lbl(listOfNotNull((inst ?: x)?.optString("about")?.takeIf { it.isNotBlank() }, (inst ?: x)?.optString("author")?.takeIf { it.isNotBlank() }?.let { "by $it" },
                (inst ?: x)?.optString("version")?.takeIf { it.isNotBlank() }?.let { "v$it" }).joinToString(" · "))
            val screens = inst?.optJSONArray("screens")?.let { a -> (0 until a.length()).map { a.optString(it) } }
                ?: x?.optJSONObject("addon")?.optJSONArray("panels").objects().map { it.optString("title") }
            if (screens.isNotEmpty()) Lbl("Screens: " + screens.joinToString(", "))
            val hasCode = inst?.optBoolean("has_program") ?: (x?.optJSONObject("addon")?.has("service") == true)
            if (hasCode) Lbl("Has its own program on the server - you read it before it runs.", color = Warn)
            Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (mgr && x != null) HlButton(if (inst == null) "Install" else "Update", small = true, fill = inst == null) {
                    r.run { Repo.callAny(id, "POST", "/v1/addons/install", JSONObject().put("id", xid)); tick++
                        done(if (hasCode) "Installed. Its screens are in the app; read its code to run its program." else "Installed - its screens are in the app now.") }
                }
                if (inst != null && inst.optBoolean("has_program")) {
                    if (inst.optBoolean("trusted")) { if (mgr) HlButton("Stop its program", small = true) {
                        r.run { Repo.callAny(id, "POST", "/v1/addons/$xid/trust", JSONObject().put("on", false)); tick++ } } }
                    else HlButton("Read the code", small = true) { reading = inst }
                }
                if (mgr && inst != null) HlButton("Remove", small = true, color = Bad) {
                    confirm.ask("Remove ${inst.optString("name")}? Its screens and program are deleted from the server.") {
                        r.run { Repo.callAny(id, "DELETE", "/v1/addons/$xid"); tick++ } }
                }
            }
        }
    }
    if (mgr) Panel {
        PanelHead("Add one someone made", null, small = true)
        OutlinedTextField(paste, { paste = it }, label = { Text("Paste the add-on file (.json)") }, minLines = 3, modifier = Modifier.fillMaxWidth())
        HlButton("Check and install", small = true, enabled = paste.isNotBlank() && !r.busy) {
            r.run {
                val o = runCatching { JSONObject(paste.trim()) }.getOrElse { error("That is not an add-on file (it must be JSON)") }
                Repo.callAny(id, "POST", "/v1/addons/install", JSONObject().put("extra", o)); paste = ""; tick++; done("Installed ${o.optString("name")}.")
            }
        }
    }
    Hint("Make your own: one JSON file with screens (and optionally a small program in Python, Node or shell). Format and a full example in docs/EXTRAS.md (\"Add-ons\").")
}
