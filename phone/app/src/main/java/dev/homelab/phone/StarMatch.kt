package dev.homelab.phone

import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * Offline star recognition. Two ways in, one solver out:
 *  - camera mode: bright blobs in a night-sight preview -> rays -> pair/triangle pattern match against the catalog;
 *  - manual mode: the user points the phone at a star and names it, which is just an identified observation.
 * Star separations do not depend on where or when you are, so matching pairs first and solving the position second is
 * both cheap and deterministic - no neural network, no download, no server round trip.
 */
object StarMatch {
    data class Blob(val x: Double, val y: Double, val brightness: Double = 1.0)  // 0..1 across the preview
    data class Matched(val blob: Int, val star: SkyObject, val errorDeg: Double)
    data class Match(val stars: List<Matched>, val fix: AstroMath.Fix, val ok: Boolean, val note: String)

    /** Convert a normalised camera blob (centre = 0, image y grows downward) into a local alt/az ray. */
    fun blobToAltAz(blob: Blob, fovDeg: Double, rotation: DoubleArray, aspect: Double = 1.0): AstroMath.AltAz {
        // fovDeg is across the image WIDTH; aspect = height / width (a portrait 4:3 frame is 4/3).
        val f = 0.5 / kotlin.math.tan(AstroMath.rad(fovDeg) / 2.0)   // focal length in image-width units
        val dx = (blob.x - 0.5) / f
        val dy = -(blob.y - 0.5) * aspect / f                         // image y is down, device y is up
        // The back camera looks out of the device back, along device -Z (+Z points at the user); image x is
        // device +X, image y is device -Y. (2026-11-29: was +Z, which put every star in the opposite sky.)
        val dev = norm(doubleArrayOf(dx, dy, -1.0))
        // SensorManager's rotation maps device (x right, y up, z out) -> world (x East, y North, z Up).
        val wx = rotation[0] * dev[0] + rotation[1] * dev[1] + rotation[2] * dev[2]
        val wy = rotation[3] * dev[0] + rotation[4] * dev[1] + rotation[5] * dev[2]
        val wz = rotation[6] * dev[0] + rotation[7] * dev[1] + rotation[8] * dev[2]
        // Our horizontal frame is x = North, y = East, z = Up.
        return AstroMath.AltAz(AstroMath.deg(kotlin.math.asin(wz.coerceIn(-1.0, 1.0))),
                               AstroMath.norm360(AstroMath.deg(atan2(wx, wy))))
    }

    /** A blob in the sensor's own (landscape) frame turned into portrait screen coordinates. */
    fun toPortrait(b: Blob, sensorOrientation: Int): Blob = when (((sensorOrientation % 360) + 360) % 360) {
        90 -> Blob(1.0 - b.y, b.x, b.brightness)
        270 -> Blob(b.y, 1.0 - b.x, b.brightness)
        180 -> Blob(1.0 - b.x, 1.0 - b.y, b.brightness)
        else -> b
    }

    /** Nearest bright blobs: drop neighbours that are closer than a star could realistically appear. */
    fun findBlobs(y: ByteArray, width: Int, height: Int, threshold: Int = 110, maxBlobs: Int = 12): List<Blob> {
        if (width < 8 || height < 8) return emptyList()
        val found = mutableListOf<Blob>()
        val stride = 2
        for (by in stride until height - stride step stride) {
            for (bx in stride until width - stride step stride) {
                val v = y[by * width + bx].toInt() and 0xFF
                if (v < threshold || v < (y[(by - stride) * width + bx].toInt() and 0xFF)) continue
                if (v < (y[(by + stride) * width + bx].toInt() and 0xFF)) continue
                if (v < (y[by * width + bx - stride].toInt() and 0xFF)) continue
                if (v < (y[by * width + bx + stride].toInt() and 0xFF)) continue
                // intensity-weighted centre, in a small neighbourhood
                var sx = 0.0; var sy = 0.0; var sw = 0.0
                for (oy in -2..2) for (ox in -2..2) {
                    val xx = bx + ox; val yy = by + oy
                    if (xx < 0 || yy < 0 || xx >= width || yy >= height) continue
                    val w = (y[yy * width + xx].toInt() and 0xFF).coerceAtLeast(0).toDouble()
                    sx += xx * w; sy += yy * w; sw += w
                }
                if (sw > 0) found.add(Blob(sx / sw / width, sy / sw / height, v.toDouble()))
            }
        }
        val out = mutableListOf<Blob>()
        for (b in found.sortedByDescending { it.brightness }) {
            if (out.none { separation(it, b) < 0.035 }) out.add(b)
            if (out.size >= maxBlobs) break
        }
        return out
    }

    private fun separation(a: Blob, b: Blob) = sqrt((a.x - b.x) * (a.x - b.x) + (a.y - b.y) * (a.y - b.y))

    fun separationDeg(a: AstroMath.AltAz, b: AstroMath.AltAz) =
        AstroMath.separationDeg(AstroMath.horizontal(a), AstroMath.horizontal(b))

    /**
     * Match observed rays against the catalog. Candidate pairs are chosen by their angular separation (a fixed
     * property of the two stars); each candidate solves a rough position, which is then checked against every other
     * ray. The result with the most agreeing stars and the smallest residual wins.
     */
    fun identify(rays: List<AstroMath.AltAz>, jd: Double, catalog: List<SkyObject> = AstroCatalog.STARS,
                 toleranceDeg: Double = 2.5): Match {
        if (rays.size < 2) return Match(emptyList(), AstroMath.Fix(0.0, 0.0, 0.0, 0, false), false,
                                        "Need at least two stars in the picture")
        var best = Match(emptyList(), AstroMath.Fix(0.0, 0.0, 0.0, 0, false), false, "No star pattern matched")
        var bestScore = -1
        val eq = catalog.map { AstroMath.equatorial(AstroMath.Pos(it.raH, it.decDeg)) }
        val apart = Array(catalog.size) { a -> DoubleArray(catalog.size) { b -> if (b > a) AstroMath.separationDeg(eq[a], eq[b]) else 0.0 } }
        val seen = rays.map { AstroMath.horizontal(it) }
        for (i in rays.indices) for (j in i + 1 until rays.size) {
            val sepObs = separationDeg(rays[i], rays[j])
            for (a in catalog.indices) for (b in a + 1 until catalog.size) {
                if (apart[a][b] !in (sepObs - toleranceDeg)..(sepObs + toleranceDeg)) continue
                val obs = listOf(
                    AstroMath.StarObs(catalog[a].name, catalog[a].raH, catalog[a].decDeg, rays[i].altDeg, rays[i].azDeg),
                    AstroMath.StarObs(catalog[b].name, catalog[b].raH, catalog[b].decDeg, rays[j].altDeg, rays[j].azDeg))
                val fix = AstroMath.solveFix(obs, jd)
                if (!fix.ok && fix.errorDeg > toleranceDeg * 3) continue
                val predicted = catalog.map { AstroMath.horizontal(AstroMath.altAz(it, fix.latDeg, fix.lonDeg, jd)) }
                val matched = mutableListOf<Matched>()
                for (k in rays.indices) {
                    var bi = -1; var bd = toleranceDeg; var bs: SkyObject? = null
                    for (c in catalog.indices) {
                        val d = AstroMath.separationDeg(seen[k], predicted[c])
                        if (d < bd) { bd = d; bi = c; bs = catalog[c] }
                    }
                    if (bi >= 0 && bs != null) matched.add(Matched(k, bs, bd))
                }
                val score = matched.size * 100 - (matched.sumOf { it.errorDeg } * 10).toInt()
                if (matched.size >= 2 && score > bestScore) {
                    bestScore = score
                    best = Match(matched, fix, fix.ok, "${matched.size} stars matched")
                }
            }
        }
        return best
    }

    private fun norm(v: DoubleArray): DoubleArray {
        val n = sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        return if (n == 0.0) doubleArrayOf(0.0, 0.0, 1.0) else doubleArrayOf(v[0] / n, v[1] / n, v[2] / n)
    }
}
