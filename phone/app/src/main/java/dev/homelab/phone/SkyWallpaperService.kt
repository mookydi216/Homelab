package dev.homelab.phone

import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.RuntimeShader
import android.graphics.Shader
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.service.wallpaper.WallpaperService
import android.view.SurfaceHolder
import kotlin.random.Random

/**
 * 2026-12-07 (owner pick 39, "sky as wallpaper"): the app's Glass orbit nebula as the phone's live wallpaper, in the
 * colours picked in Settings > Look. It draws 8 frames a second while visible and stops completely when hidden,
 * so it costs about as much as a still picture. Android 12 and older get the same colours as a still gradient with stars.
 */
class SkyWallpaperService : WallpaperService() {
    override fun onCreateEngine(): Engine = SkyEngine()

    private inner class SkyEngine : Engine() {
        private val handler = Handler(Looper.getMainLooper())
        private var visible = false
        private var t = Random.nextFloat() * 500f
        private val paint = Paint()
        private val shader = if (Build.VERSION.SDK_INT >= 33) runCatching { RuntimeShader(NEBULA) }.getOrNull() else null
        private val stars = List(160) { floatArrayOf(Random.nextFloat(), Random.nextFloat(), .4f + Random.nextFloat() * 1.6f) }
        private val tick = object : Runnable {
            override fun run() { draw(); if (visible) handler.postDelayed(this, 125) }
        }

        override fun onCreate(surfaceHolder: SurfaceHolder) {
            super.onCreate(surfaceHolder)
            runCatching { ThemeState.load(applicationContext) }
        }

        override fun onVisibilityChanged(v: Boolean) {
            visible = v
            handler.removeCallbacks(tick)
            if (v) handler.post(tick)
        }

        override fun onSurfaceDestroyed(holder: SurfaceHolder) { visible = false; handler.removeCallbacks(tick); super.onSurfaceDestroyed(holder) }
        override fun onDestroy() { handler.removeCallbacks(tick); super.onDestroy() }

        private fun argb(c: androidx.compose.ui.graphics.Color) = Color.argb((c.alpha * 255).toInt(), (c.red * 255).toInt(), (c.green * 255).toInt(), (c.blue * 255).toInt())

        private fun draw() {
            val holder = surfaceHolder
            val canvas: Canvas = runCatching { if (Build.VERSION.SDK_INT >= 26) holder.lockHardwareCanvas() else holder.lockCanvas() }.getOrNull() ?: return
            try {
                val w = canvas.width.toFloat(); val h = canvas.height.toFloat()
                val p = ThemeState.palette
                t += .125f * SkyPrefs.motion.coerceAtLeast(.3f)
                val sh = shader
                if (sh != null && Build.VERSION.SDK_INT >= 33) {
                    val (c1, c2, c3) = nebulaColors(p.acc, p.acc2)
                    sh.setFloatUniform("R", w, h)
                    sh.setFloatUniform("T", t)
                    sh.setFloatUniform("seed", 3.7f)
                    sh.setFloatUniform("pw", 1f)
                    sh.setFloatUniform("c1", c1.red, c1.green, c1.blue); sh.setFloatUniform("c2", c2.red, c2.green, c2.blue)
                    sh.setFloatUniform("c3", c3.red, c3.green, c3.blue); sh.setFloatUniform("c4", p.acc2.red, p.acc2.green, p.acc2.blue)
                    sh.setFloatUniform("bg", p.bg.red * .7f, p.bg.green * .7f, p.bg.blue * .7f)
                    paint.shader = sh
                    canvas.drawPaint(paint)
                } else {
                    paint.shader = LinearGradient(0f, 0f, w * .4f, h, argb(p.acc.copy(alpha = .55f)), argb(p.bg), Shader.TileMode.CLAMP)
                    canvas.drawColor(argb(p.bg))
                    canvas.drawPaint(paint)
                }
                paint.shader = null
                for (s in stars) {
                    val a = (.35f + .65f * (.5f + .5f * kotlin.math.sin(s[0] * 40f + t * 1.6f * s[2])))
                    paint.color = Color.argb((a * 200).toInt(), 255, 248, 240)
                    canvas.drawCircle(s[0] * w, (s[1] * h + t * 3f * s[2]) % h, s[2] * 1.6f, paint)
                }
            } finally {
                runCatching { holder.unlockCanvasAndPost(canvas) }
            }
        }
    }
}
