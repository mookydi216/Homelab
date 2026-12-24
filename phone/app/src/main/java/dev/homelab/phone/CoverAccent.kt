package dev.homelab.phone

import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import android.graphics.Bitmap
import androidx.compose.ui.graphics.Color
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin

/**
 * 2026-12-02 (J9, owner pick): an accent colour taken from cover art, so the app's accent follows what is playing or being read.
 * Pure on pixels (tested in CoverAccentTest): the hue is the weighted circular mean of the colourful, not-too-dark, not-too-bright
 * pixels; saturation and brightness are then set so the accent stays readable on the current light or dark surface.
 */
object CoverAccent {
    /** [pixels] = ARGB ints. Returns null for a grey / empty cover (keep the normal accent). */
    fun pick(pixels: IntArray, dark: Boolean): Color? {
        var sx = 0.0; var sy = 0.0; var sw = 0.0; var ss = 0.0
        for (p in pixels) {
            if ((p ushr 24) < 200) continue
            val r = ((p shr 16) and 255) / 255.0; val g = ((p shr 8) and 255) / 255.0; val b = (p and 255) / 255.0
            val mx = max(r, max(g, b)); val mn = min(r, min(g, b)); val d = mx - mn
            val s = if (mx == 0.0) 0.0 else d / mx
            if (s < 0.25 || mx < 0.25 || mx > 0.97) continue
            val h = when (mx) {
                r -> ((g - b) / d % 6 + 6) % 6
                g -> (b - r) / d + 2
                else -> (r - g) / d + 4
            } * 60.0
            val w = s * mx
            sx += cos(Math.toRadians(h)) * w; sy += sin(Math.toRadians(h)) * w; sw += w; ss += s * w
        }
        if (sw < 1.0) return null
        val hue = ((Math.toDegrees(atan2(sy, sx)) + 360.0) % 360.0).toFloat()
        val sat = (ss / sw).coerceIn(0.45, 0.85).toFloat()
        return Color.hsv(hue, sat, if (dark) 0.88f else 0.55f)
    }

    fun fromBitmap(b: Bitmap, dark: Boolean): Color? {
        val small = Bitmap.createScaledBitmap(b, 24, 24, true)
        val px = IntArray(24 * 24)
        small.getPixels(px, 0, 24, 0, 0, 24, 24)
        return pick(px, dark)
    }

    /** Called when a cover is shown for something being played or read. A no-op unless the setting is on. */
    fun apply(b: Bitmap?) {
        if (!ThemeState.followCover) return
        ThemeState.updateCoverAccent(b?.let { runCatching { fromBitmap(it, ThemeState.isDark) }.getOrNull() })
    }
}


/** Ideas 5 + 18 (2026-12-07): a film / series / manga page takes its accent (and the sky its tint) from its own cover
 *  while it is open; leaving the page gives the look its own colours back. */
object DetailTint {
    private const val ENABLED = false
    var color by androidx.compose.runtime.mutableStateOf<Color?>(null)
        private set

    // 2026-12-08 (owner: "forget the colour change"): pages keep the look's own colours; nothing is tinted by a cover
    suspend fun fromBytes(bytes: ByteArray?) {
        if (!ENABLED) { color = null; SkyTint.color = null; return }
        val c = bytes?.let { b ->
            kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Default) {
                runCatching { android.graphics.BitmapFactory.decodeByteArray(b, 0, b.size)?.let { CoverAccent.fromBitmap(it, ThemeState.isDark) } }.getOrNull()
            }
        }
        color = c; SkyTint.color = c
    }

    fun clear() { color = null; SkyTint.color = null }
}
