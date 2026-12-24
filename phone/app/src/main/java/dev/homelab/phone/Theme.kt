package dev.homelab.phone

import kotlinx.coroutines.launch
import android.content.Context
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.sin

/** The looks you can pick in Settings (2.91, owner 2026-11-16: Calm = redesign A, Tonal = redesign C, Forest kept).
 * Every look has a light and a dark version ([ThemeMode]). Previews: claude.ai artifact "Homelab app redesigns". */
enum class AppTheme(val label: String, val blurb: String) {
    // 2026-12-06 (owner pick, preview "Homelab Space Looks"): the main look. Mars Dusk colours, frosted cards, live sky.
    ORBIT("Glass orbit", "Mars Dusk: frosted glass over a live Webb nebula, stars and a turning galaxy"),
    CALM("Calm", "Warm and rounded, big friendly type, one blue accent"),
    TONAL("Tonal tiles", "Each section in its own colour, big tap areas"),
    FOREST("Forest", "Tactical + nature: olive, bone and brass, contour lines"),
    // 2026-11-22: UI review 2 (#21) and the owner's "5 different unique new themes"
    COPPER("Copper Night", "Warm evenings: deep navy, copper and teal, parchment text"),
    AURORA("Aurora", "Night sky: teal-to-violet glow, starry dots, soft glass cards"),
    SAKURA("Sakura", "Blossom pinks and plum, very round, gentle and light"),
    NORDIC("Nordic", "Frost and slate: quiet greys, thin lines, crisp small corners"),
    SUNSET("Sunset", "Every section its own warm colour: coral, amber, magenta"),
    ARCADE("Arcade", "Neon on black: magenta and cyan, grid backdrop, monospace"),
    // 2026-12-07 (owner pick 43, Orbit Picks III): a printed-book look for reading
    INK("Ink and paper", "Warm paper, deep ink, no glass, a faint paper grain"),
    // 2026-12-19 (owner pick 6)
    CONTRAST("High contrast", "Black and white with strong lines: the easiest to read"),
}

/** Light or dark, for every look. */
enum class ThemeMode(val label: String) { SYSTEM("Follow the phone"), LIGHT("Light"), DARK("Dark"), BLACK("Black (OLED)") }

/** What is drawn behind every screen. */
enum class Backdrop { NONE, CONTOURS, GRID, DOTS, SPACE, PAPER }

/** A theme = colours + a few layout traits. */
data class Palette(
    val dark: Boolean,
    val bg: Color, val surf: Color, val surf2: Color, val line: Color,
    val text: Color, val mute: Color, val acc: Color, val acc2: Color,
    val good: Color, val warn: Color, val bad: Color, val deco: Color,
    val round: Boolean,            // rounded (Calm/Tonal) vs squared field kit (Forest)
    val backdrop: Backdrop,
    val brackets: Boolean,         // corner brackets on panels
    val wide: Float,               // extra letter spacing on titles/labels (sp)
    val mono: Boolean = false,     // everything in monospace
    val glow: Boolean = false,     // gradient gauges + glow
    val radius: Int = 14,          // panel corner radius (dp)
    val soft: Boolean = false,     // Calm: borderless white cards on a warm ground
    /** Tonal: the coloured tiles (background, ink) that sections and shortcut boxes cycle through. */
    val tints: List<Pair<Color, Color>> = emptyList(),
    /** Glass orbit: borderless frosted cards, tinted (not outlined) buttons and chips, a floating dock. */
    val glass: Boolean = false,
) {
    /** The quiet fill of chips, boxes and empty covers. Looks with a sky or pattern let it shine through; a solid [surf2] is a dark bar there. */
    val fill: Color get() = if (backdrop == Backdrop.NONE) surf2 else surf2.copy(alpha = if (dark) .5f else .7f)
}

// ---- Glass orbit / Mars Dusk (2026-12-06, owner's slider values accH 14, acc2H 32, bgH 12, bgL 6, frost 58)
private val OrbitDark = Palette(true,
    bg = Color(0xFF140C0A), surf = Color(0xFF241714), surf2 = Color(0xFF30201C), line = Color(0xFF3B2A26),
    text = Color(0xFFF3E6E2), mute = Color(0xFFB6A09A), acc = Color(0xFFE06F4D), acc2 = Color(0xFFDDBA92),
    good = Color(0xFF8FD6A0), warn = Color(0xFFF2B56B), bad = Color(0xFFFF8A80), deco = Color.Transparent,
    round = true, backdrop = Backdrop.SPACE, brackets = false, wide = 0f, radius = 20, soft = true, glass = true)
private val OrbitLight = OrbitDark.copy(dark = false,
    bg = Color(0xFFF8F2EE), surf = Color(0xFFFFFFFF), surf2 = Color(0xFFF1E4DC), line = Color(0xFFE6D4C8),
    text = Color(0xFF2B1A13), mute = Color(0xFF7A655A), acc = Color(0xFFB2482A), acc2 = Color(0xFF8A6A3A),
    good = Color(0xFF3E7A33), warn = Color(0xFF9A6410), bad = Color(0xFFB23A45))

// ---- Ink and paper (2026-12-07, pick 43): no glass, warm paper and deep ink; dark = lamp-lit paper
private val InkLight = Palette(false,
    bg = Color(0xFFF3EBDD), surf = Color(0xFFFAF5EC), surf2 = Color(0xFFEDE3D2), line = Color(0xFFD9CCB6),
    text = Color(0xFF221B14), mute = Color(0xFF6E6152), acc = Color(0xFF7A2E1E), acc2 = Color(0xFF34506B),
    good = Color(0xFF3F6B35), warn = Color(0xFF8E5E12), bad = Color(0xFF9E2A2A), deco = Color(0xFF6E6152),
    round = true, backdrop = Backdrop.PAPER, brackets = false, wide = 0f, radius = 10, soft = true)
private val InkDark = InkLight.copy(dark = true,
    bg = Color(0xFF1D1914), surf = Color(0xFF27221B), surf2 = Color(0xFF312A21), line = Color(0xFF3D352A),
    text = Color(0xFFEDE3D0), mute = Color(0xFFAA9C86), acc = Color(0xFFD9876A), acc2 = Color(0xFF9DB6CF),
    good = Color(0xFFA3C48F), warn = Color(0xFFE2B66B), bad = Color(0xFFE38D7E), deco = Color(0xFFAA9C86))

// ---- High contrast (2026-12-19): every text at least 7:1 on its ground, lines you can see, no pictures behind text
private val ContrastDark = Palette(true,
    bg = Color(0xFF000000), surf = Color(0xFF0E0E0E), surf2 = Color(0xFF242424), line = Color(0xFFB0B0B0),
    text = Color(0xFFFFFFFF), mute = Color(0xFFE0E0E0), acc = Color(0xFFFFD60A), acc2 = Color(0xFF7FD4FF),
    good = Color(0xFF6BF08A), warn = Color(0xFFFFC04D), bad = Color(0xFFFF9C94), deco = Color.Transparent,
    round = true, backdrop = Backdrop.NONE, brackets = false, wide = 0f, radius = 12)
private val ContrastLight = ContrastDark.copy(dark = false,
    bg = Color(0xFFFFFFFF), surf = Color(0xFFFFFFFF), surf2 = Color(0xFFE8E8E8), line = Color(0xFF3A3A3A),
    text = Color(0xFF000000), mute = Color(0xFF303030), acc = Color(0xFF0033A0), acc2 = Color(0xFF6A1B7A),
    good = Color(0xFF00541C), warn = Color(0xFF6B3F00), bad = Color(0xFF8F0010))

/** Good / check / bad told apart without red and green: blue, yellow, orange-red (Okabe-Ito), and different in brightness too. */
internal fun Palette.safeSignals() = if (dark) copy(good = Color(0xFF6CC5F5), warn = Color(0xFFF0E442), bad = Color(0xFFFF8040))
    else copy(good = Color(0xFF005F96), warn = Color(0xFF6E5A00), bad = Color(0xFFA83800))

// ---- Calm (redesign A)
private val CalmLight = Palette(false,
    bg = Color(0xFFF6F4EF), surf = Color(0xFFFFFFFF), surf2 = Color(0xFFEEF1FB), line = Color(0xFFE6E2D9),
    text = Color(0xFF1F2328), mute = Color(0xFF5C6168), acc = Color(0xFF3B5BDB), acc2 = Color(0xFFB84A00),
    good = Color(0xFF2F9E44), warn = Color(0xFFB35C00), bad = Color(0xFFC92A2A), deco = Color.Transparent,
    round = true, backdrop = Backdrop.NONE, brackets = false, wide = 0f, radius = 20, soft = true)

private val CalmDark = CalmLight.copy(dark = true,
    bg = Color(0xFF16181B), surf = Color(0xFF212429), surf2 = Color(0xFF2B3038), line = Color(0xFF30353D),
    text = Color(0xFFECEEF1), mute = Color(0xFFA3A9B1), acc = Color(0xFF8DA6FF), acc2 = Color(0xFFFFA94D),
    good = Color(0xFF69DB7C), warn = Color(0xFFFFA94D), bad = Color(0xFFFF8787))

// ---- Tonal tiles (redesign C)
private val TonalDark = Palette(true,
    bg = Color(0xFF111418), surf = Color(0xFF1D2129), surf2 = Color(0xFF262B33), line = Color(0xFF2A303A),
    text = Color(0xFFE3E6EC), mute = Color(0xFF9AA3B2), acc = Color(0xFFA5C8FF), acc2 = Color(0xFF8FE0C1),
    good = Color(0xFF8FE0C1), warn = Color(0xFFFFD479), bad = Color(0xFFFFB4A8), deco = Color.Transparent,
    round = true, backdrop = Backdrop.NONE, brackets = false, wide = 0f, radius = 26,
    tints = listOf(Color(0xFF1D2A3D) to Color(0xFFA5C8FF), Color(0xFF17312A) to Color(0xFF8FE0C1), Color(0xFF2C1F3D) to Color(0xFFD3B4FF),
        Color(0xFF33201F) to Color(0xFFFFB4A8), Color(0xFF1F2B33) to Color(0xFF9FD4F5), Color(0xFF3A2D14) to Color(0xFFFFD479)))

private val TonalLight = TonalDark.copy(dark = false,
    bg = Color(0xFFF6F7FA), surf = Color(0xFFFFFFFF), surf2 = Color(0xFFE9EDF3), line = Color(0xFFDDE2EA),
    text = Color(0xFF15181C), mute = Color(0xFF5B6472), acc = Color(0xFF2F5FD0), acc2 = Color(0xFF0F6B4C),
    good = Color(0xFF1C7C54), warn = Color(0xFF8A5D00), bad = Color(0xFFB23A26),
    tints = listOf(Color(0xFFDCE8FF) to Color(0xFF1F4FB5), Color(0xFFD5F2E7) to Color(0xFF0F6B4C), Color(0xFFECDFFF) to Color(0xFF6B3FB5),
        Color(0xFFFFE1DC) to Color(0xFFB23A26), Color(0xFFD8EEFA) to Color(0xFF1C6E99), Color(0xFFFFF0C7) to Color(0xFF7A5200)))

// ---- Forest (kept; its light version is the old "Sand" daylight palette)
private val ForestDark = Palette(true,
    bg = Color(0xFF161A13), surf = Color(0xFF20251B), surf2 = Color(0xFF2A3022), line = Color(0xFF3D4632),
    text = Color(0xFFE6E1CC), mute = Color(0xFF9B9A80), acc = Color(0xFFA8B86A), acc2 = Color(0xFFC9A54E),
    good = Color(0xFF8FB35A), warn = Color(0xFFD9A441), bad = Color(0xFFC8553D), deco = Color(0xFF262D20),
    round = false, backdrop = Backdrop.CONTOURS, brackets = true, wide = 1.6f)

private val ForestLight = Palette(false,
    bg = Color(0xFFE6DFCB), surf = Color(0xFFF1ECDD), surf2 = Color(0xFFDDD4BB), line = Color(0xFFB9AD8A),
    text = Color(0xFF2B2A1F), mute = Color(0xFF5E5A44), acc = Color(0xFF4A5A22), acc2 = Color(0xFF8A4420),
    good = Color(0xFF3F6A1E), warn = Color(0xFF8F6208), bad = Color(0xFFA3361F), deco = Color(0xFFD3C9AB),
    round = false, backdrop = Backdrop.CONTOURS, brackets = true, wide = 1.6f)

// ---- Copper Night (review 2, #21)
private val CopperDark = Palette(true,
    bg = Color(0xFF0F1115), surf = Color(0xFF1A1D24), surf2 = Color(0xFF242832), line = Color(0xFF2E333D),
    text = Color(0xFFEDE6DC), mute = Color(0xFF9A9488), acc = Color(0xFFD08A54), acc2 = Color(0xFF4FB3A9),
    good = Color(0xFF7BC47F), warn = Color(0xFFE0A84F), bad = Color(0xFFE5707A), deco = Color.Transparent,
    round = true, backdrop = Backdrop.NONE, brackets = false, wide = 0f, radius = 18, soft = true)
private val CopperLight = CopperDark.copy(dark = false,
    bg = Color(0xFFF7F2EA), surf = Color(0xFFFFFFFF), surf2 = Color(0xFFEFE7DA), line = Color(0xFFE2D7C6),
    text = Color(0xFF23201C), mute = Color(0xFF6E665B), acc = Color(0xFFA85E2B), acc2 = Color(0xFF2D8077),
    good = Color(0xFF3E7D42), warn = Color(0xFF9A6410), bad = Color(0xFFB23A45))

// ---- Aurora: night-sky glass, gradient buttons and gauges
private val AuroraDark = Palette(true,
    bg = Color(0xFF070B17), surf = Color(0xFF101830), surf2 = Color(0xFF18223F), line = Color(0xFF243058),
    text = Color(0xFFE6ECFF), mute = Color(0xFF8E9AC2), acc = Color(0xFF3EE0C4), acc2 = Color(0xFFA77BFF),
    good = Color(0xFF3EE0C4), warn = Color(0xFFFFC66E), bad = Color(0xFFFF7A9C), deco = Color(0xFF1B2550),
    round = true, backdrop = Backdrop.DOTS, brackets = false, wide = 0.2f, glow = true, radius = 22)
private val AuroraLight = AuroraDark.copy(dark = false,
    bg = Color(0xFFEFF3FF), surf = Color(0xFFFFFFFF), surf2 = Color(0xFFE2E8FB), line = Color(0xFFD2DAF2),
    text = Color(0xFF141A33), mute = Color(0xFF5A6488), acc = Color(0xFF0E9C86), acc2 = Color(0xFF6A3FD8),
    good = Color(0xFF0E9C86), warn = Color(0xFF9A6410), bad = Color(0xFFC03A5E), deco = Color(0xFFDCE3FA))

// ---- Sakura: blossom pink and plum, extra round
private val SakuraLight = Palette(false,
    bg = Color(0xFFFFF5F7), surf = Color(0xFFFFFFFF), surf2 = Color(0xFFFCE4EA), line = Color(0xFFF4D3DC),
    text = Color(0xFF3A2230), mute = Color(0xFF8A6878), acc = Color(0xFFD9487A), acc2 = Color(0xFF7A4BA0),
    good = Color(0xFF3F8F5F), warn = Color(0xFFB87510), bad = Color(0xFFC62F4A), deco = Color.Transparent,
    round = true, backdrop = Backdrop.NONE, brackets = false, wide = 0f, radius = 28, soft = true)
private val SakuraDark = SakuraLight.copy(dark = true,
    bg = Color(0xFF1C1218), surf = Color(0xFF2A1B24), surf2 = Color(0xFF36232F), line = Color(0xFF442C3A),
    text = Color(0xFFF7E8EE), mute = Color(0xFFBFA1AF), acc = Color(0xFFFF8FB4), acc2 = Color(0xFFC8A4FF),
    good = Color(0xFF8ED6A8), warn = Color(0xFFFFC27A), bad = Color(0xFFFF8A9E))

// ---- Nordic: frost and slate, bordered cards, small corners
private val NordicLight = Palette(false,
    bg = Color(0xFFF2F4F7), surf = Color(0xFFFBFCFD), surf2 = Color(0xFFE6EAEF), line = Color(0xFFD3D9E1),
    text = Color(0xFF1E2732), mute = Color(0xFF627080), acc = Color(0xFF3E6A8C), acc2 = Color(0xFF6B8F71),
    good = Color(0xFF4D7A55), warn = Color(0xFF9A7413), bad = Color(0xFFA9443C), deco = Color.Transparent,
    round = true, backdrop = Backdrop.NONE, brackets = false, wide = 0.4f, radius = 8)
private val NordicDark = NordicLight.copy(dark = true,
    bg = Color(0xFF15191F), surf = Color(0xFF1C222A), surf2 = Color(0xFF242B35), line = Color(0xFF323B47),
    text = Color(0xFFE3E8EE), mute = Color(0xFF96A2B0), acc = Color(0xFF88B4D6), acc2 = Color(0xFFA3C4A8),
    good = Color(0xFFA3C4A8), warn = Color(0xFFE5C07B), bad = Color(0xFFE08A80))

// ---- Sunset: each section its own warm colour (like Tonal, but warm)
private val SunsetDark = Palette(true,
    bg = Color(0xFF160F12), surf = Color(0xFF231920), surf2 = Color(0xFF2E2129), line = Color(0xFF3A2A33),
    text = Color(0xFFF6E9E4), mute = Color(0xFFB59C98), acc = Color(0xFFFF8A5B), acc2 = Color(0xFFFF5C93),
    good = Color(0xFF9BD88E), warn = Color(0xFFFFC857), bad = Color(0xFFFF6B6B), deco = Color.Transparent,
    round = true, backdrop = Backdrop.NONE, brackets = false, wide = 0f, radius = 24,
    tints = listOf(Color(0xFF3A1F1A) to Color(0xFFFF8A5B), Color(0xFF3A2A12) to Color(0xFFFFC857), Color(0xFF3A1729) to Color(0xFFFF5C93),
        Color(0xFF2E1F3A) to Color(0xFFC79BFF), Color(0xFF3A2219) to Color(0xFFFFA26B), Color(0xFF1E2E2A) to Color(0xFF8ED1B9)))
private val SunsetLight = SunsetDark.copy(dark = false,
    bg = Color(0xFFFFF6F0), surf = Color(0xFFFFFFFF), surf2 = Color(0xFFFBE6DC), line = Color(0xFFF1D6C8),
    text = Color(0xFF2E1A16), mute = Color(0xFF7D605A), acc = Color(0xFFD9542A), acc2 = Color(0xFFC72A68),
    good = Color(0xFF2F7D3E), warn = Color(0xFF9A6A00), bad = Color(0xFFB8302F),
    tints = listOf(Color(0xFFFFE0D3) to Color(0xFFB8431C), Color(0xFFFFEFC7) to Color(0xFF8A5B00), Color(0xFFFFDCE9) to Color(0xFFA8235A),
        Color(0xFFEEDFFF) to Color(0xFF6B3FB5), Color(0xFFFFE6D6) to Color(0xFFB85A1C), Color(0xFFD9F1E8) to Color(0xFF1F6B55)))

// ---- Arcade: neon on black, grid, monospace, squared
private val ArcadeDark = Palette(true,
    bg = Color(0xFF07060B), surf = Color(0xFF110E1A), surf2 = Color(0xFF1A1526), line = Color(0xFF2E2448),
    text = Color(0xFFF1ECFF), mute = Color(0xFF9C8FC4), acc = Color(0xFFFF3FD2), acc2 = Color(0xFF2FF3FF),
    good = Color(0xFF5CFF9D), warn = Color(0xFFFFE14D), bad = Color(0xFFFF4D6D), deco = Color(0xFF1C1430),
    round = false, backdrop = Backdrop.GRID, brackets = true, wide = 1.2f, mono = true, glow = true, radius = 6)
private val ArcadeLight = ArcadeDark.copy(dark = false,
    bg = Color(0xFFF4F1FF), surf = Color(0xFFFFFFFF), surf2 = Color(0xFFE8E2FA), line = Color(0xFFCFC4F0),
    text = Color(0xFF17112B), mute = Color(0xFF5E5488), acc = Color(0xFFC2189C), acc2 = Color(0xFF00879A),
    good = Color(0xFF1D8A4E), warn = Color(0xFF8A7200), bad = Color(0xFFC21F45), deco = Color(0xFFE2DAF8))

/** True black for OLED phones (review 2, #18): any dark look on pure black, cards a hair lighter so edges show. */
private fun Palette.black() = copy(bg = Color(0xFF000000), surf = Color(0xFF0B0B0D), surf2 = Color(0xFF141417), line = Color(0xFF1F1F24))

object ThemeState {
    /** Snapshot state: anything reading [Good]/[Bad]/… recomposes when the theme changes. */
    var theme by mutableStateOf(AppTheme.ORBIT)
        private set
    var mode by mutableStateOf(ThemeMode.SYSTEM)
        private set
    /** The phone's own dark setting (used when [mode] is SYSTEM). */
    var systemDark by mutableStateOf(true)

    /** 2026-12-02 (J9, owner pick): the accent can follow the artwork of what is playing / being read (Settings > Look). */
    var followCover by mutableStateOf(false)
        private set
    var coverAccent by mutableStateOf<Color?>(null)
        private set

    /** 2026-12-19: signal colours for colour-blind eyes, on every look. */
    var safe by mutableStateOf(false)
        private set
    fun setSafe(ctx: Context, on: Boolean) { safe = on; ctx.getSharedPreferences("ui", Context.MODE_PRIVATE).edit().putBoolean("safe_signals", on).apply() }

    fun setFollowCover(ctx: Context, on: Boolean) {
        followCover = on
        if (!on) coverAccent = null
        ctx.getSharedPreferences("ui", Context.MODE_PRIVATE).edit().putBoolean("cover_accent", on).apply()
    }

    fun updateCoverAccent(c: Color?) { SkyTint.color = c; if (followCover) coverAccent = c }   // idea 10: the sky follows the cover too

    fun load(ctx: Context) {
        val sp = ctx.getSharedPreferences("ui", Context.MODE_PRIVATE)
        followCover = sp.getBoolean("cover_accent", false)
        safe = sp.getBoolean("safe_signals", false)
        Lang.load(ctx)
        val name = sp.getString("theme", null)
        // the looks before 2.91: Basic / High-tech -> Calm, Tactical -> Forest, Sand -> Forest light
        theme = when (name) { "FOREST", "TACTICAL", "SAND" -> AppTheme.FOREST; "TONAL" -> AppTheme.TONAL
            else -> AppTheme.entries.firstOrNull { it.name == name } ?: AppTheme.ORBIT }
        // 2026-12-06 (owner: "make it the main scheme"): every phone moves to Glass orbit once; other looks stay pickable.
        if (!sp.getBoolean("orbit_main_v1", false)) {
            theme = AppTheme.ORBIT
            sp.edit().putBoolean("orbit_main_v1", true).putString("theme", AppTheme.ORBIT.name).apply()
        }
        SkyPrefs.load(ctx)
        OrbitColors.load(ctx)
        NightColours.load(ctx)
        PageTurn.load(ctx)
        LookPrefs.load(ctx)
        ExtrasTheme.load(ctx)
        mode = ThemeMode.entries.firstOrNull { it.name == sp.getString("mode", null) } ?: if (name == "SAND") ThemeMode.LIGHT else ThemeMode.SYSTEM
    }

    fun set(ctx: Context, t: AppTheme) {
        theme = t
        if (ExtrasTheme.active != null) ExtrasTheme.use(ctx, null)   // picking a built-in look leaves the store theme
        ctx.getSharedPreferences("ui", Context.MODE_PRIVATE).edit().putString("theme", t.name).apply()
    }

    fun setMode(ctx: Context, m: ThemeMode) {
        mode = m
        ctx.getSharedPreferences("ui", Context.MODE_PRIVATE).edit().putString("mode", m.name).apply()
    }

    val isDark: Boolean get() = when (mode) { ThemeMode.SYSTEM -> systemDark; ThemeMode.DARK, ThemeMode.BLACK -> true; ThemeMode.LIGHT -> false }

    /** A look's own colours, light or dark as the phone is now. */
    fun paletteOf(look: AppTheme): Palette = when (look) {
        AppTheme.ORBIT -> if (isDark) OrbitColors.dark(OrbitDark) else OrbitColors.light(OrbitLight)
        AppTheme.CALM -> if (isDark) CalmDark else CalmLight
        AppTheme.TONAL -> if (isDark) TonalDark else TonalLight
        AppTheme.FOREST -> if (isDark) ForestDark else ForestLight
        AppTheme.COPPER -> if (isDark) CopperDark else CopperLight
        AppTheme.AURORA -> if (isDark) AuroraDark else AuroraLight
        AppTheme.SAKURA -> if (isDark) SakuraDark else SakuraLight
        AppTheme.NORDIC -> if (isDark) NordicDark else NordicLight
        AppTheme.SUNSET -> if (isDark) SunsetDark else SunsetLight
        AppTheme.ARCADE -> if (isDark) ArcadeDark else ArcadeLight
        AppTheme.INK -> if (isDark) InkDark else InkLight
        AppTheme.CONTRAST -> if (isDark) ContrastDark else ContrastLight
    }

    /** Every colour on screen asks for this, so it is worked out once per change of anything it reads. */
    val palette: Palette get() = shown.value
    private val shown = derivedStateOf {
        (ExtrasTheme.palette(isDark) ?: paletteOf(theme)).let { if (mode == ThemeMode.BLACK) it.black() else it }
            .let { p -> val s = ServerAccent.current; if (s != null && theme != AppTheme.CONTRAST) p.copy(acc = if (p.dark) s.dark else s.light) else p }   // QoL 5
            .let { p -> val c = coverAccent; if (followCover && c != null) p.copy(acc = c, acc2 = c) else p }
            .let { p -> DetailTint.color?.let { c -> p.copy(acc = c) } ?: p }
            .let { p -> if (NightColours.active && p.dark && theme != AppTheme.CONTRAST) NightColours.apply(p) else p }
            .let { p -> if (safe) p.safeSignals() else p }
    }

    /** The map page's tint (assets/map.html ?t=…). */
    val mapTheme get() = when (theme) { AppTheme.FOREST -> if (isDark) "forest" else "sand"; else -> if (isDark) "hightech" else "basic" }

    /** Tonal: the n-th section colour (background, ink); other looks: the plain surface and accent. */
    fun tint(n: Int): Pair<Color, Color> = palette.tints.takeIf { it.isNotEmpty() }?.let { it[Math.floorMod(n, it.size)] } ?: (palette.surf to palette.acc)
}

val Good: Color get() = ThemeState.palette.good
val Warn: Color get() = ThemeState.palette.warn
val Bad: Color get() = ThemeState.palette.bad

private fun Palette.scheme(): ColorScheme {
    // background is Transparent so the contour backdrop drawn behind every screen shows through
    // the Scaffolds; contentColorFor(Transparent) still resolves to onBackground.
    val base = if (dark) darkColorScheme() else lightColorScheme()
    return base.copy(
        primary = acc, onPrimary = bg, primaryContainer = surf2, onPrimaryContainer = text,
        secondary = acc2, onSecondary = bg, secondaryContainer = surf2, onSecondaryContainer = text,
        tertiary = acc2, onTertiary = bg,
        background = Color.Transparent, onBackground = text,
        surface = bg, onSurface = text, surfaceVariant = surf2, onSurfaceVariant = mute,
        surfaceContainerLowest = bg, surfaceContainerLow = surf, surfaceContainer = surf,
        surfaceContainerHigh = surf, surfaceContainerHighest = surf, surfaceBright = surf2, surfaceDim = bg,
        outline = line, outlineVariant = line, error = bad, onError = bg,
        inverseSurface = text, inverseOnSurface = bg, inversePrimary = acc,
    )
}

private fun shapes(round: Boolean) = if (round) Shapes(
    extraSmall = RoundedCornerShape(18.dp), small = RoundedCornerShape(14.dp), medium = RoundedCornerShape(20.dp),
    large = RoundedCornerShape(24.dp), extraLarge = RoundedCornerShape(32.dp),
) else Shapes(
    extraSmall = RoundedCornerShape(2.dp), small = RoundedCornerShape(2.dp), medium = RoundedCornerShape(3.dp),
    large = RoundedCornerShape(4.dp), extraLarge = RoundedCornerShape(6.dp),
)

/** Lettering: spaced-out titles/labels on the field themes, all-monospace on Tactical. */
private fun typography(p: Palette): Typography {
    val t = Typography()
    val w = p.wide.sp
    fun androidx.compose.ui.text.TextStyle.f(extra: Float = 1f) =
        copy(letterSpacing = if (p.wide > 0f) w * extra else letterSpacing, fontFamily = if (p.mono) FontFamily.Monospace else fontFamily)
    return t.copy(
        displaySmall = t.displaySmall.f(), headlineLarge = t.headlineLarge.f(), headlineMedium = t.headlineMedium.f(),
        headlineSmall = t.headlineSmall.f(), titleLarge = t.titleLarge.f(), titleMedium = t.titleMedium.f(),
        titleSmall = t.titleSmall.f(1.4f),
        bodyLarge = if (p.mono) t.bodyLarge.copy(fontFamily = FontFamily.Monospace) else t.bodyLarge,
        bodyMedium = if (p.mono) t.bodyMedium.copy(fontFamily = FontFamily.Monospace) else t.bodyMedium,
        bodySmall = if (p.mono) t.bodySmall.copy(fontFamily = FontFamily.Monospace) else t.bodySmall,
        labelLarge = t.labelLarge.f(), labelMedium = t.labelMedium.f(),
        labelSmall = t.labelSmall.copy(letterSpacing = if (p.wide > 0f) w else t.labelSmall.letterSpacing, fontFamily = FontFamily.Monospace),
    ).let { ty ->
        if (!p.round) ty else ty.copy(   // 2.92 Calm / Tonal: a size up everywhere, plain labels (no monospace)
            bodyLarge = ty.bodyLarge.copy(fontSize = 17.sp, lineHeight = 24.sp), bodyMedium = ty.bodyMedium.copy(fontSize = 15.sp, lineHeight = 21.sp),
            bodySmall = ty.bodySmall.copy(fontSize = 13.sp, lineHeight = 18.sp), labelSmall = ty.labelSmall.copy(fontFamily = FontFamily.Default, fontSize = 12.sp),
            titleLarge = ty.titleLarge.copy(fontWeight = androidx.compose.ui.text.font.FontWeight.Bold),
            titleMedium = ty.titleMedium.copy(fontWeight = androidx.compose.ui.text.font.FontWeight.SemiBold))
    }
}

@Composable
fun HomelabTheme(content: @Composable () -> Unit) {
    ThemeState.systemDark = isSystemInDarkTheme()
    val p = ThemeState.palette
    ThemeColours(p) {
        Box(Modifier.fillMaxSize().background(p.bg)) {
            when (p.backdrop) {
                Backdrop.CONTOURS -> Contours(p.deco, Modifier.fillMaxSize())
                Backdrop.GRID -> HudGrid(p.deco, p.acc, Modifier.fillMaxSize())
                Backdrop.DOTS -> DotGlow(p.deco, p.acc, p.acc2, Modifier.fillMaxSize())
                Backdrop.SPACE -> SpaceSky(p.bg, p.acc, p.acc2, Modifier.fillMaxSize())   // 2026-12-08: no scroll-blur modifier (it re-read scroll state in composition)
                Backdrop.PAPER -> PaperGrain(p.deco, Modifier.fillMaxSize())
                Backdrop.NONE -> {}
            }
            // 2026-12-07 (picks 45, 56): scrolling softens the sky; touching it moves the stars
            Box(Modifier.fillMaxSize().skyWatchers()) {
                CompositionLocalProvider(LocalContentColor provides p.text) { content() }
            }
        }
    }
}

/** The colours, corners and letters of a look, without its sky. */
@Composable
fun ThemeColours(p: Palette = ThemeState.palette, content: @Composable () -> Unit) =
    MaterialTheme(colorScheme = p.scheme(), shapes = shapes(p.round), typography = typography(p), content = content)

/** Tactical: a map-grid with faint scanlines. */
@Composable
fun HudGrid(line: Color, scan: Color, modifier: Modifier = Modifier) {
    Canvas(modifier) {
        val step = 34.dp.toPx()
        var x = 0f
        while (x < size.width) { drawLine(line, Offset(x, 0f), Offset(x, size.height), 1f); x += step }
        var y = 0f
        while (y < size.height) { drawLine(line, Offset(0f, y), Offset(size.width, y), 1f); y += step }
        val s = scan.copy(alpha = 0.035f)
        var sy = 0f
        while (sy < size.height) { drawLine(s, Offset(0f, sy), Offset(size.width, sy), 1f); sy += 3.dp.toPx() }
    }
}

/** High-tech: a dot grid under two soft colour glows. */
@Composable
fun DotGlow(dot: Color, a: Color, b: Color, modifier: Modifier = Modifier) {
    Canvas(modifier) {
        drawRect(androidx.compose.ui.graphics.Brush.radialGradient(listOf(a.copy(alpha = 0.16f), Color.Transparent),
            center = Offset(size.width * 0.85f, 0f), radius = size.width * 1.1f))
        drawRect(androidx.compose.ui.graphics.Brush.radialGradient(listOf(b.copy(alpha = 0.14f), Color.Transparent),
            center = Offset(0f, size.height), radius = size.width * 1.0f))
        val step = 18.dp.toPx(); val r = 1.dp.toPx()
        var y = step / 2
        while (y < size.height) {
            var x = step / 2
            while (x < size.width) { drawCircle(dot, r, Offset(x, y)); x += step }
            y += step
        }
    }
}

/** Faint topographic contour lines: a few "hills", each a stack of wobbly closed rings. */
@Composable
fun Contours(color: Color, modifier: Modifier = Modifier) {
    Canvas(modifier) {
        val hills = listOf(Triple(0.78f, 0.58f, 1.0f), Triple(0.12f, 0.42f, 0.6f), Triple(0.55f, 0.06f, 0.8f), Triple(0.3f, 0.95f, 0.9f))
        val stroke = Stroke(width = 1.2.dp.toPx())
        hills.forEachIndexed { h, (cx, cy, scale) ->
            val c = Offset(size.width * cx, size.height * cy)
            for (ring in 1..6) {
                val r = size.minDimension * 0.07f * ring * scale
                val path = Path()
                val steps = 72
                for (i in 0..steps) {
                    val a = 2 * PI * i / steps
                    val wobble = 1 + 0.12 * sin(3 * a + h + ring * 0.4) + 0.06 * cos(5 * a + h * 2)
                    val x = c.x + (r * wobble * cos(a) * 1.35).toFloat()
                    val y = c.y + (r * wobble * sin(a)).toFloat()
                    if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
                }
                drawPath(path, color, style = stroke)
            }
        }
    }
}

/** Bracket corners (the "field panel" mark) — tactical themes only. */
fun Modifier.brackets(): Modifier = drawBracketsIfTactical()

private fun Modifier.drawBracketsIfTactical(): Modifier {
    val p = ThemeState.palette
    if (!p.brackets) return this
    return this.drawWithContent {
        drawContent()
        val l = 12.dp.toPx(); val w = 2.dp.toPx()
        val col = p.acc
        drawLine(col, Offset(0f, w / 2), Offset(l, w / 2), w); drawLine(col, Offset(w / 2, 0f), Offset(w / 2, l), w)
        val r = size.width; val b = size.height
        drawLine(col, Offset(r - l, b - w / 2), Offset(r, b - w / 2), w); drawLine(col, Offset(r - w / 2, b - l), Offset(r - w / 2, b), w)
    }
}


/**
 * 2026-12-07 (owner: "add the color picker to settings"): the Glass orbit colours from the preview's sliders, now in
 * Settings > Look. Hues in degrees; background lightness and frost in %. Mars Dusk = 14 / 32 / 12 / 6 / 58.
 */
object OrbitColors {
    data class Pick(val accH: Float, val acc2H: Float, val bgH: Float, val bgL: Float, val frost: Float)
    val MARS = Pick(14f, 32f, 12f, 6f, 58f)
    val PRESETS = listOf("Mars Dusk" to MARS, "Deep Space" to Pick(212f, 190f, 225f, 6f, 55f), "Aurora" to Pick(150f, 185f, 170f, 5f, 55f),
        "Nebula" to Pick(285f, 320f, 270f, 7f, 60f), "Rose" to Pick(345f, 20f, 340f, 7f, 60f), "Amber" to Pick(36f, 52f, 30f, 6f, 58f))
    var pick by mutableStateOf(MARS)
        private set

    fun load(ctx: Context) {
        val sp = ctx.getSharedPreferences("ui", Context.MODE_PRIVATE)
        pick = Pick(sp.getFloat("o_acc", MARS.accH), sp.getFloat("o_acc2", MARS.acc2H), sp.getFloat("o_bgh", MARS.bgH),
            sp.getFloat("o_bgl", MARS.bgL), sp.getFloat("o_frost", MARS.frost))
    }

    fun set(ctx: Context, p: Pick) {
        pick = p
        ctx.getSharedPreferences("ui", Context.MODE_PRIVATE).edit().putFloat("o_acc", p.accH).putFloat("o_acc2", p.acc2H)
            .putFloat("o_bgh", p.bgH).putFloat("o_bgl", p.bgL).putFloat("o_frost", p.frost).apply()
    }

    private fun hsl(h: Float, s: Float, l: Float) = Color(androidx.core.graphics.ColorUtils.HSLToColor(floatArrayOf(((h % 360f) + 360f) % 360f, s, l.coerceIn(0f, 1f))))

    fun dark(base: Palette): Palette {
        val p = pick
        if (p == MARS) return base
        val l = p.bgL / 100f
        return base.copy(bg = hsl(p.bgH, .33f, l), surf = hsl(p.bgH, .26f, l + .06f), surf2 = hsl(p.bgH, .22f, l + .10f),
            line = hsl(p.bgH, .18f, l + .14f), text = hsl(p.bgH, .40f, .93f), mute = hsl(p.bgH, .15f, .67f),
            acc = hsl(p.accH, .70f, .59f), acc2 = hsl(p.acc2H, .52f, .72f))
    }

    fun light(base: Palette): Palette {
        val p = pick
        if (p == MARS) return base
        return base.copy(acc = hsl(p.accH, .62f, .43f), acc2 = hsl(p.acc2H, .45f, .38f), surf2 = hsl(p.bgH, .35f, .91f), line = hsl(p.bgH, .30f, .85f))
    }

    /** How see-through the frosted cards are (0.35 - 0.85). */
    val frostAlpha get() = (pick.frost / 100f).coerceIn(.35f, .85f)
}


/** Idea 12 (2026-12-07): from 23:00 to 07:00 the text turns amber and the ground darker (dark looks only); off by default. */
object NightColours {
    var on by mutableStateOf(false)
        private set
    private var hourTick by mutableStateOf(java.util.Calendar.getInstance().get(java.util.Calendar.HOUR_OF_DAY))
    private var ticking = false
    val active: Boolean get() = on && (hourTick >= 23 || hourTick < 7)

    fun load(ctx: Context) {
        on = ctx.getSharedPreferences("ui", Context.MODE_PRIVATE).getBoolean("night_colours", false)
        if (!ticking) {
            ticking = true
            kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.Main).launch {
                while (true) { hourTick = java.util.Calendar.getInstance().get(java.util.Calendar.HOUR_OF_DAY); kotlinx.coroutines.delay(60_000) }
            }
        }
    }

    fun set(ctx: Context, v: Boolean) { on = v; ctx.getSharedPreferences("ui", Context.MODE_PRIVATE).edit().putBoolean("night_colours", v).apply() }

    fun apply(p: Palette): Palette = p.copy(text = Color(0xFFF2C58A), mute = Color(0xFFB08E6A), acc = Color(0xFFE59A5C),
        bg = Color(0xFF0B0605), surf = Color(0xFF1A0F0B), surf2 = Color(0xFF24160F))
}
