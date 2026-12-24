package dev.homelab.phone

import android.content.Context
import android.content.pm.PackageManager
import android.location.LocationManager
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import kotlinx.coroutines.delay
import java.util.Calendar
import java.util.TimeZone
import kotlin.math.PI
import kotlin.math.asin
import kotlin.math.cos
import kotlin.math.sin
import kotlin.random.Random

/**
 * 2026-12-07 (owner picks 50 "but with the weather outside instead of the season" and 51): the sky follows the real
 * world. The weather word comes from the server's morning-briefing weather (open-meteo, one tiny request every
 * 30 minutes, allowed while downloads are held); the sun's height is worked out on the phone from the clock and a
 * rough place (the phone's last known position if location is allowed, else Lisbon). Nothing else is downloaded.
 */
object SkyWeather {
    /** "rain", "snow", "storm", "cloud", "fog" or "" (clear / unknown) */
    var kind by mutableStateOf("")
    var word by mutableStateOf("")
    /** degrees above the horizon; negative at night */
    var sunElev by mutableFloatStateOf(30f)
    private var lastFetch = 0L
    private var lat = 38.72
    private var lon = -9.14

    fun classify(sky: String): String {
        val s = sky.lowercase()
        return when {
            "thunder" in s -> "storm"
            "snow" in s -> "snow"
            "rain" in s || "drizzle" in s || "shower" in s -> "rain"
            "fog" in s -> "fog"
            "overcast" in s || "cloud" in s -> "cloud"
            else -> ""
        }
    }

    private fun place(ctx: Context) {
        runCatching {
            val ok = ctx.checkSelfPermission(android.Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED ||
                ctx.checkSelfPermission(android.Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED
            if (!ok) return
            val lm = ctx.getSystemService(LocationManager::class.java) ?: return
            val loc = lm.getProviders(true).mapNotNull { runCatching { lm.getLastKnownLocation(it) }.getOrNull() }.maxByOrNull { it.time } ?: return
            lat = loc.latitude; lon = loc.longitude
        }
    }

    /** Solar elevation (degrees), NOAA's short formula; good to about a degree, which is all the sky needs. */
    fun elevation(lat: Double, lon: Double, now: Long = System.currentTimeMillis()): Double {
        val c = Calendar.getInstance(TimeZone.getTimeZone("UTC")).apply { timeInMillis = now }
        val doy = c.get(Calendar.DAY_OF_YEAR)
        val hours = c.get(Calendar.HOUR_OF_DAY) + c.get(Calendar.MINUTE) / 60.0
        val g = 2 * PI / 365 * (doy - 1 + (hours - 12) / 24)
        val decl = .006918 - .399912 * cos(g) + .070257 * sin(g) - .006758 * cos(2 * g) + .000907 * sin(2 * g) - .002697 * cos(3 * g) + .00148 * sin(3 * g)
        val eqt = 229.18 * (.000075 + .001868 * cos(g) - .032077 * sin(g) - .014615 * cos(2 * g) - .040849 * sin(2 * g))
        val tst = hours * 60 + eqt + 4 * lon
        val ha = Math.toRadians(tst / 4 - 180)
        val la = Math.toRadians(lat)
        return Math.toDegrees(asin(sin(la) * sin(decl) + cos(la) * cos(decl) * cos(ha)))
    }

    suspend fun refresh(ctx: Context) {
        place(ctx)
        sunElev = elevation(lat, lon).toFloat()
        val now = System.currentTimeMillis()
        if (!LookPrefs.weatherSky || now - lastFetch < 30 * 60_000L) return
        val id = Focus.id ?: Repo.servers.value.firstOrNull()?.id ?: return
        // 2026-12-08: the weather right now (not the day's forecast); with no answer the sky shows no weather at all
        val w = runCatching { Repo.briefingWeather(id)?.optJSONObject("weather") }.getOrNull()
        lastFetch = now
        if (w == null || !w.has("now_sky")) { word = ""; kind = ""; return }
        word = w.optString("now_sky")
        kind = classify(word)
    }
}

private class Drop(val x: Float, val y: Float, val len: Float, val speed: Float, val ph: Float)

private val STORM_GLOW = Color(0xFF8E86C8)

/** Where the far lightning glows (fractions of the screen) and how strongly; alpha 0 = nothing to draw. */
internal class StormGlow(val x: Float, val y: Float, val alpha: Float)

internal const val STORM_EVERY = 11f   // seconds between two glows
internal const val STORM_LASTS = 3.2f
internal const val STORM_MAX = .16f

/** 2026-12-19 (owner: no white thunder flash): a dim violet glow that swells and fades in one spot behind the clouds. */
internal fun stormGlow(time: Float): StormGlow {
    val n = kotlin.math.floor(time / STORM_EVERY)
    val t = (time - n * STORM_EVERY) / STORM_LASTS
    if (t !in 0f..1f) return StormGlow(0f, 0f, 0f)
    val r = Random(n.toInt())
    val swell = sin(t * PI.toFloat())
    return StormGlow(.1f + .8f * r.nextFloat(), .04f + .24f * r.nextFloat(), STORM_MAX * (.6f + .4f * r.nextFloat()) * swell * swell)
}

/** Drawn over the sky, under everything else. `time` is the sky's own clock (it stops when the sky is still). */
@Composable
fun WeatherLayer(timeOf: () -> Float) {
    val ctx = LocalContext.current
    LaunchedEffect(Unit) {
        while (true) { runCatching { SkyWeather.refresh(ctx) }; delay(5 * 60_000L) }
    }
    val drops = remember { val r = Random(11); List(110) { Drop(r.nextFloat(), r.nextFloat(), .5f + r.nextFloat(), .7f + r.nextFloat() * .6f, r.nextFloat() * 6.28f) } }
    val weather = if (LookPrefs.weatherSky) SkyWeather.kind else ""
    val real = LookPrefs.realSky
    val e = SkyWeather.sunElev
    if (weather.isEmpty() && !real) return
    Canvas(Modifier.fillMaxSize()) {
        val time = timeOf()   // read while drawing, so only this layer redraws each frame
        val w = size.width
        val h = size.height
        // 51: the light of the hour
        if (real) when {
            e < -8f -> drawRect(Color(0xFF02040F).copy(alpha = .32f))
            e < 8f -> {   // dawn / dusk: a warm band low in the sky that fades as the sun climbs or sets
                val k = 1f - kotlin.math.abs(e) / 8f
                drawRect(Brush.verticalGradient(0f to Color.Transparent, .55f to Color(0xFFFF8A4C).copy(alpha = .10f * k), 1f to Color(0xFFFFB36B).copy(alpha = .22f * k)))
                if (e < 0f) drawRect(Color(0xFF02040F).copy(alpha = .16f * (-e / 8f)))
            }
            else -> drawRect(Brush.verticalGradient(0f to Color(0xFF9CC8FF).copy(alpha = .08f), 1f to Color.Transparent))
        }
        // 50: the weather outside
        when (weather) {
            "rain", "storm" -> {
                val c = Color(0xFFCFE0FF)
                for (d in drops) {
                    val y = ((d.y + time * .35f * d.speed) % 1f) * (h + 60f) - 30f
                    val x = ((d.x + time * .04f * d.speed) % 1f) * w
                    val l = 14f + d.len * 18f
                    drawLine(c.copy(alpha = .18f + .14f * d.len), Offset(x, y), Offset(x - l * .25f, y + l), 1.3f)
                }
                if (weather == "storm") {
                    val g = stormGlow(time)
                    if (g.alpha > 0f) {
                        val at = Offset(g.x * w, g.y * h)
                        val r = w * .75f
                        drawCircle(Brush.radialGradient(0f to STORM_GLOW.copy(alpha = g.alpha), .45f to STORM_GLOW.copy(alpha = g.alpha * .4f),
                            1f to Color.Transparent, center = at, radius = r), radius = r, center = at)
                    }
                }
            }
            "snow" -> for (d in drops.take(80)) {
                val y = ((d.y + time * .05f * d.speed) % 1f) * (h + 20f) - 10f
                val x = d.x * w + sin(time * .8f + d.ph) * 18f
                drawCircle(Color.White.copy(alpha = .35f + .3f * d.len), 1.4f + d.len * 1.8f, Offset(x, y))
            }
            "cloud", "fog" -> {
                val a = if (weather == "fog") .16f else .11f
                for (i in 0 until 4) {
                    val cx = ((i * .31f + time * .006f * (1 + i * .3f)) % 1.4f - .2f) * w
                    val cy = h * (.12f + i * .17f)
                    drawCircle(Brush.radialGradient(listOf(Color(0xFFD9DEE8).copy(alpha = a), Color.Transparent), center = Offset(cx, cy), radius = w * .55f),
                        radius = w * .55f, center = Offset(cx, cy))
                }
                if (weather == "fog") drawRect(Color(0xFFD9DEE8).copy(alpha = .07f))
            }
        }
    }
}
