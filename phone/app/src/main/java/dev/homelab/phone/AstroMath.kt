package dev.homelab.phone

import kotlin.math.abs
import kotlin.math.acos
import kotlin.math.asin
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.hypot
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * Astronomy maths for the offline Astro page. No Android classes here so every function can be unit-tested on the JVM.
 * Angles are degrees unless the name says H (hours). Azimuth is from North, increasing toward East.
 */
object AstroMath {
    data class Pos(val raH: Double, val decDeg: Double)
    data class AltAz(val altDeg: Double, val azDeg: Double)
    data class StarObs(val name: String, val raH: Double, val decDeg: Double, val altDeg: Double, val azDeg: Double,
                       val weight: Double = 1.0)
    data class Fix(val latDeg: Double, val lonDeg: Double, val errorDeg: Double, val stars: Int, val ok: Boolean,
                   val note: String = "")

    fun norm360(d: Double): Double = ((d % 360.0) + 360.0) % 360.0
    fun norm180(d: Double): Double { val x = norm360(d); return if (x > 180.0) x - 360.0 else x }
    fun rad(d: Double): Double = Math.toRadians(d)
    fun deg(r: Double): Double = Math.toDegrees(r)

    /** Unix milliseconds -> Julian date (UTC). */
    fun julianDate(epochMs: Long): Double = epochMs / 86_400_000.0 + 2_440_587.5

    /** Greenwich mean sidereal time in degrees (IAU 1982, accurate to well under an arcminute). */
    fun gmstDeg(jd: Double): Double {
        val t = (jd - 2_451_545.0) / 36_525.0
        val d = jd - 2_451_545.0
        return norm360(280.46061837 + 360.98564736629 * d + 0.000387933 * t * t - t * t * t / 38_710_000.0)
    }

    fun siderealDeg(lonDeg: Double, jd: Double): Double = norm360(gmstDeg(jd) + lonDeg)

    /** Low-precision solar position (Meeus), good to ~0.01 degree - plenty for twilight and planning. */
    fun sun(jd: Double): Pos {
        val n = jd - 2_451_545.0
        val l = norm360(280.460 + 0.9856474 * n)
        val g = rad(norm360(357.528 + 0.9856003 * n))
        val lambda = rad(l + 1.915 * sin(g) + 0.020 * sin(2 * g))
        val eps = rad(23.439 - 0.0000004 * n)
        val ra = deg(atan2(cos(eps) * sin(lambda), cos(lambda))) / 15.0
        val dec = deg(asin(sin(eps) * sin(lambda)))
        return Pos(norm360(ra * 15.0) / 15.0, dec)
    }

    /** Low-precision lunar position (Meeus' truncated series); a degree or so is fine for planning. */
    fun moon(jd: Double): Pos {
        val n = jd - 2_451_545.0
        val lp = rad(norm360(218.316 + 13.176396 * n))
        val m = rad(norm360(134.963 + 13.064993 * n))
        val f = rad(norm360(93.272 + 13.229350 * n))
        val lambda = lp + rad(6.289) * sin(m)
        val beta = rad(5.128) * sin(f)
        val eps = rad(23.439 - 0.0000004 * n)
        val ra = deg(atan2(sin(lambda) * cos(eps) - tan(beta) * sin(eps), cos(lambda))) / 15.0
        val dec = deg(asin(sin(beta) * cos(eps) + cos(beta) * sin(eps) * sin(lambda)))
        return Pos(norm360(ra * 15.0) / 15.0, dec)
    }

    /** Illuminated fraction of the Moon, 0 (new) .. 100 (full), from its synodic age. */
    fun moonIllumination(jd: Double): Double {
        val age = ((jd - 2_451_550.1) % 29.530588853 + 29.530588853) % 29.530588853
        return (1.0 - cos(2.0 * Math.PI * age / 29.530588853)) * 50.0
    }

    /** Altitude and azimuth of an object at a given place and time. */
    fun altAz(obj: Pos, latDeg: Double, lonDeg: Double, jd: Double): AltAz {
        val h = rad(norm180(siderealDeg(lonDeg, jd) - obj.raH * 15.0))
        val phi = rad(latDeg); val dec = rad(obj.decDeg)
        val sinAlt = sin(phi) * sin(dec) + cos(phi) * cos(dec) * cos(h)
        val alt = asin(sinAlt.coerceIn(-1.0, 1.0))
        val sinAz = -cos(dec) * sin(h) / cos(alt)
        val cosAz = (sin(dec) - sin(alt) * sin(phi)) / (cos(alt) * cos(phi))
        return AltAz(deg(alt), norm360(deg(atan2(sinAz, cosAz))))
    }

    fun altAz(o: SkyObject, latDeg: Double, lonDeg: Double, jd: Double) = altAz(Pos(o.raH, o.decDeg), latDeg, lonDeg, jd)

    /** Unit vector in the local horizontal frame: x = North, y = East, z = Up. */
    fun horizontal(a: AltAz): DoubleArray {
        val alt = rad(a.altDeg); val az = rad(a.azDeg)
        return doubleArrayOf(cos(alt) * cos(az), cos(alt) * sin(az), sin(alt))
    }

    /** Unit vector in the equatorial frame: x -> vernal equinox, z -> north celestial pole. */
    fun equatorial(p: Pos): DoubleArray {
        val ra = rad(p.raH * 15.0); val dec = rad(p.decDeg)
        return doubleArrayOf(cos(dec) * cos(ra), cos(dec) * sin(ra), sin(dec))
    }

    fun dot(a: DoubleArray, b: DoubleArray) = a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
    fun separationDeg(a: DoubleArray, b: DoubleArray) = deg(acos(dot(a, b).coerceIn(-1.0, 1.0)))

    /**
     * Rough latitude/longitude from identified stars and where they appeared in the sky.
     *
     * For each star, sin(dec) = sin(lat) sin(alt) + cos(lat) cos(alt) cos(az). That is linear in (sin lat, cos lat),
     * so a weighted least-squares fit over two or more stars gives latitude; the hour angle of each star then gives
     * local sidereal time, and sidereal time minus GMST gives longitude. No AI model, no training data, no server.
     * Typical phone compass/level errors give a few degrees of position error, which is the intended "rough" fix.
     */
    fun solveFix(obs: List<StarObs>, jd: Double): Fix {
        if (obs.size < 2) return Fix(0.0, 0.0, 0.0, obs.size, false, "Need at least two identified stars")
        var saa = 0.0; var sab = 0.0; var sbb = 0.0; var sat = 0.0; var sbt = 0.0
        val cleaned = obs.filter { abs(cos(rad(it.decDeg))) > 1e-3 && it.weight > 0 }
        if (cleaned.size < 2) return Fix(0.0, 0.0, 0.0, obs.size, false, "The stars are too close to a pole")
        for (o in cleaned) {
            val a = sin(rad(o.altDeg)); val b = cos(rad(o.altDeg)) * cos(rad(o.azDeg)); val t = sin(rad(o.decDeg))
            val w = o.weight
            saa += w * a * a; sab += w * a * b; sbb += w * b * b; sat += w * a * t; sbt += w * b * t
        }
        val det = saa * sbb - sab * sab
        val lat: Double
        if (abs(det) > 1e-9) {
            val x = (sat * sbb - sbt * sab) / det   // sin(lat)
            val y = (sbt * saa - sat * sab) / det   // cos(lat)
            val r = hypot(x, y)
            if (r < 1e-6) return Fix(0.0, 0.0, 0.0, cleaned.size, false, "The star directions do not agree")
            lat = deg(atan2(x / r, y / r))
        } else {
            // All observations are nearly identical: use the first one directly and accept the ambiguity.
            val o = cleaned.first()
            val rr = hypot(sin(rad(o.altDeg)), cos(rad(o.altDeg)) * cos(rad(o.azDeg)))
            lat = deg(asin((sin(rad(o.decDeg)) / rr).coerceIn(-1.0, 1.0))) -
                  deg(atan2(cos(rad(o.altDeg)) * cos(rad(o.azDeg)), sin(rad(o.altDeg))))
        }
        val phi = rad(lat)
        if (abs(cos(phi)) < 1e-3) return Fix(lat, 0.0, 0.0, cleaned.size, false, "Too close to a pole for longitude")
        var sx = 0.0; var sy = 0.0; var used = 0
        for (o in cleaned) {
            val alt = rad(o.altDeg); val az = rad(o.azDeg); val dec = rad(o.decDeg)
            val sinH = -cos(alt) * sin(az) / cos(dec)
            val cosH = (sin(alt) - sin(phi) * sin(dec)) / (cos(phi) * cos(dec))
            val theta = o.raH * 15.0 + deg(atan2(sinH, cosH))
            sx += cos(rad(theta)); sy += sin(rad(theta)); used++
        }
        val lst = norm360(deg(atan2(sy, sx)))
        val lon = norm180(lst - gmstDeg(jd))
        var err = 0.0
        for (o in cleaned) {
            val p = altAz(Pos(o.raH, o.decDeg), lat, lon, jd)
            err += separationDeg(horizontal(AltAz(o.altDeg, o.azDeg)), horizontal(p))
        }
        err /= cleaned.size
        return Fix(norm180(lat), lon, err, used, err < 12.0,
                   if (err < 12.0) "Rough fix" else "Star directions disagreed by ${err.toInt()}°")
    }

    /**
     * Next time the Sun goes below -18 degrees (astronomical dusk) after `fromMs`. A 10-minute scan plus a bisection
     * refinement is plenty for a planning screen and avoids pulling in a full ephemeris library.
     */
    fun nextDarkness(fromMs: Long, latDeg: Double, lonDeg: Double): Long? {
        val step = 10 * 60 * 1000L
        var a = fromMs
        var sunA = sunAlt(a, latDeg, lonDeg)
        for (i in 0 until 6 * 24 * 6) {      // six days of 10-minute steps, e.g. near the poles
            val b = a + step
            val sunB = sunAlt(b, latDeg, lonDeg)
            if (sunA >= -18.0 && sunB < -18.0) {
                var lo = a; var hi = b
                repeat(18) {
                    val mid = (lo + hi) / 2
                    if (sunAlt(mid, latDeg, lonDeg) >= -18.0) lo = mid else hi = mid
                }
                return (lo + hi) / 2
            }
            a = b; sunA = sunB
        }
        return null
    }

    fun sunAlt(epochMs: Long, latDeg: Double, lonDeg: Double): Double {
        val p = sun(julianDate(epochMs))
        return altAz(p, latDeg, lonDeg, julianDate(epochMs)).altDeg
    }

    /** Suggested broad exposure class from the sky brightness the planner knows. */
    fun exposureAdvice(moonIllum: Double, moonAltDeg: Double, targetAltDeg: Double): String = when {
        moonIllum < 25 && moonAltDeg < 0 && targetAltDeg > 45 -> "Dark sky: narrowband or broadband, long subs"
        moonIllum < 50 && targetAltDeg > 40 -> "Moderate moon: narrowband preferred, shorter subs"
        moonAltDeg > 20 && moonIllum > 60 -> "Bright moon: narrowband only, or wait for the Moon to set"
        targetAltDeg < 25 -> "Low target: short subs, expect more noise and haze"
        else -> "Typical conditions: start with moderate subs and check the histogram"
    }

    // ------------------------------------------------------------------ planets (2026-11-29)
    // JPL "Approximate Positions of the Planets" (Standish), Keplerian elements + rates per century, valid 1800-2050:
    // a (AU), e, I, L, long. perihelion, long. node (degrees). Checked against PyEphem: under 0.2 degrees.
    private val ELEMENTS: Map<String, Pair<DoubleArray, DoubleArray>> = mapOf(
        "Mercury" to (doubleArrayOf(0.38709927, 0.20563593, 7.00497902, 252.25032350, 77.45779628, 48.33076593) to
            doubleArrayOf(0.00000037, 0.00001906, -0.00594749, 149472.67411175, 0.16047689, -0.12534081)),
        "Venus" to (doubleArrayOf(0.72333566, 0.00677672, 3.39467605, 181.97909950, 131.60246718, 76.67984255) to
            doubleArrayOf(0.00000390, -0.00004107, -0.00078890, 58517.81538729, 0.00268329, -0.27769418)),
        "Earth" to (doubleArrayOf(1.00000261, 0.01671123, -0.00001531, 100.46457166, 102.93768193, 0.0) to
            doubleArrayOf(0.00000562, -0.00004392, -0.01294668, 35999.37244981, 0.32327364, 0.0)),
        "Mars" to (doubleArrayOf(1.52371034, 0.09339410, 1.84969142, -4.55343205, -23.94362959, 49.55953891) to
            doubleArrayOf(0.00001847, 0.00007882, -0.00813131, 19140.30268499, 0.44441088, -0.29257343)),
        "Jupiter" to (doubleArrayOf(5.20288700, 0.04838624, 1.30439695, 34.39644051, 14.72847983, 100.47390909) to
            doubleArrayOf(-0.00011607, -0.00013253, -0.00183714, 3034.74612775, 0.21252668, 0.20469106)),
        "Saturn" to (doubleArrayOf(9.53667594, 0.05386179, 2.48599187, 49.95424423, 92.59887831, 113.66242448) to
            doubleArrayOf(-0.00125060, -0.00050991, 0.00193609, 1222.49362201, -0.41897216, -0.28867794)),
        "Uranus" to (doubleArrayOf(19.18916464, 0.04725744, 0.77263783, 313.23810451, 170.95427630, 74.01692503) to
            doubleArrayOf(-0.00196176, -0.00004397, -0.00242939, 428.48202785, 0.40805281, 0.04240589)),
        "Neptune" to (doubleArrayOf(30.06992276, 0.00859048, 1.77004347, -55.12002969, 44.96476227, 131.78422574) to
            doubleArrayOf(0.00026291, 0.00005105, 0.00035372, 218.45945325, -0.32241464, -0.00508664)),
    )
    val PLANETS = listOf("Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune")
    private val PLANET_MAG = mapOf("Mercury" to 0.0, "Venus" to -4.2, "Mars" to 0.5, "Jupiter" to -2.4, "Saturn" to 0.6,
        "Uranus" to 5.7, "Neptune" to 7.8)

    /** Galactic (l, b) -> J2000 equatorial: the Milky Way's centre line for the AR guides. */
    fun galactic(lDeg: Double, bDeg: Double): Pos {
        val raNgp = rad(192.85948); val decNgp = rad(27.12825); val lNcp = rad(122.93192)
        val l = rad(lDeg); val b = rad(bDeg)
        val sinDec = sin(decNgp) * sin(b) + cos(decNgp) * cos(b) * cos(lNcp - l)
        val dec = asin(sinDec.coerceIn(-1.0, 1.0))
        val y = cos(b) * sin(lNcp - l)
        val x = cos(decNgp) * sin(b) - sin(decNgp) * cos(b) * cos(lNcp - l)
        return Pos(norm360(deg(raNgp + atan2(y, x))) / 15.0, deg(dec))
    }

    /** Ecliptic longitude (latitude 0) -> J2000 equatorial: the Sun's and planets' path. */
    fun ecliptic(lonDeg: Double): Pos {
        val eps = rad(23.43928); val l = rad(lonDeg)
        return Pos(norm360(deg(atan2(sin(l) * cos(eps), cos(l)))) / 15.0, deg(asin(sin(eps) * sin(l))))
    }

    private fun helio(name: String, t: Double): DoubleArray {
        val (b, r) = ELEMENTS.getValue(name)
        val a = b[0] + r[0] * t; val e = b[1] + r[1] * t; val inc = rad(b[2] + r[2] * t)
        val l = b[3] + r[3] * t; val w = b[4] + r[4] * t; val node = b[5] + r[5] * t
        val m = rad(norm180(l - w)); val om = rad(w - node); val o = rad(node)
        var ea = m + e * sin(m)
        repeat(10) { ea -= (ea - e * sin(ea) - m) / (1 - e * cos(ea)) }
        val xp = a * (cos(ea) - e); val yp = a * sqrt(1 - e * e) * sin(ea)
        val x = (cos(om) * cos(o) - sin(om) * sin(o) * cos(inc)) * xp + (-sin(om) * cos(o) - cos(om) * sin(o) * cos(inc)) * yp
        val y = (cos(om) * sin(o) + sin(om) * cos(o) * cos(inc)) * xp + (-sin(om) * sin(o) + cos(om) * cos(o) * cos(inc)) * yp
        val z = sin(om) * sin(inc) * xp + cos(om) * sin(inc) * yp
        return doubleArrayOf(x, y, z)
    }

    /** Geocentric J2000 RA/Dec of a planet (light-time ignored; fine for pointing and planning). */
    fun planet(name: String, jd: Double): Pos {
        val t = (jd - 2_451_545.0) / 36_525.0
        val p = helio(name, t); val e = helio("Earth", t)
        val gx = p[0] - e[0]; val gy = p[1] - e[1]; val gz = p[2] - e[2]
        val eps = rad(23.43928)
        val ye = gy * cos(eps) - gz * sin(eps); val ze = gy * sin(eps) + gz * cos(eps)
        return Pos(norm360(deg(atan2(ye, gx))) / 15.0, deg(atan2(ze, hypot(gx, ye))))
    }

    /** Sun, Moon and the five bright planets as sky objects for this moment (kind sun / moon / planet). */
    fun solarSystem(jd: Double): List<SkyObject> {
        val out = mutableListOf<SkyObject>()
        sun(jd).let { out.add(SkyObject("Sun", it.raH, it.decDeg, -26.7, "sun", "the Sun - never point optics at it")) }
        moon(jd).let { out.add(SkyObject("Moon", it.raH, it.decDeg, -12.0, "moon", "${moonIllumination(jd).toInt()}% lit")) }
        for (n in PLANETS) planet(n, jd).let { out.add(SkyObject(n, it.raH, it.decDeg, PLANET_MAG.getValue(n), "planet", "planet")) }
        return out
    }

    data class RiseSet(val riseMs: Long?, val transitMs: Long?, val setMs: Long?, val transitAltDeg: Double,
                       val circumpolar: Boolean, val neverUp: Boolean)

    /** Next rise / highest point / set within 24 h of [fromMs], by a 5-minute altitude scan (positions refreshed hourly). */
    fun riseSet(name: String, raH: Double, decDeg: Double, latDeg: Double, lonDeg: Double, fromMs: Long,
                horizonDeg: Double = -0.5): RiseSet {
        val step = 5 * 60_000L
        var rise: Long? = null; var set: Long? = null; var best = -91.0; var bestAt: Long? = null
        var pos = Pos(raH, decDeg)
        var prev = Double.NaN; var minAlt = 91.0
        for (i in 0..288) {
            val t = fromMs + i * step
            val jd = julianDate(t)
            if (i % 12 == 0) pos = moving(name, jd) ?: pos
            val alt = altAz(pos, latDeg, lonDeg, jd).altDeg
            if (alt > best) { best = alt; bestAt = t }
            minAlt = minOf(minAlt, alt)
            if (!prev.isNaN()) {
                if (prev < horizonDeg && alt >= horizonDeg && rise == null) rise = t
                if (prev >= horizonDeg && alt < horizonDeg && set == null) set = t
            }
            prev = alt
        }
        return RiseSet(rise, bestAt, set, best, minAlt >= horizonDeg, best < horizonDeg)
    }

    private fun moving(name: String, jd: Double): Pos? = when (name) {
        "Sun" -> sun(jd); "Moon" -> moon(jd)
        in PLANETS -> planet(name, jd)
        else -> null
    }

    data class Twilight(val sunsetMs: Long?, val civilMs: Long?, val nauticalMs: Long?, val astroMs: Long?,
                        val astroEndMs: Long?, val sunriseMs: Long?)

    /** Tonight's twilight ladder from [fromMs]: sunset, civil (-6), nautical (-12), astronomical (-18) dusk, dawn, sunrise. */
    fun twilight(fromMs: Long, latDeg: Double, lonDeg: Double): Twilight {
        fun cross(level: Double, down: Boolean, start: Long): Long? {
            val step = 5 * 60_000L
            var a = start; var altA = sunAlt(a, latDeg, lonDeg)
            for (i in 0 until 12 * 30) {
                val b = a + step; val altB = sunAlt(b, latDeg, lonDeg)
                val hit = if (down) altA >= level && altB < level else altA < level && altB >= level
                if (hit) {
                    var lo = a; var hi = b
                    repeat(14) { val mid = (lo + hi) / 2; val m = sunAlt(mid, latDeg, lonDeg)
                        if ((m >= level) == down) lo = mid else hi = mid }
                    return (lo + hi) / 2
                }
                a = b; altA = altB
            }
            return null
        }
        val sunset = cross(-0.83, true, fromMs)
        val base = sunset ?: fromMs
        val astro = cross(-18.0, true, base)
        val astroEnd = astro?.let { cross(-18.0, false, it) }
        return Twilight(sunset, cross(-6.0, true, base), cross(-12.0, true, base), astro, astroEnd,
                        cross(-0.83, false, astroEnd ?: base))
    }

    /**
     * Where Polaris sits around the north celestial pole as seen in a polar scope: clock position (12 = up) and
     * its distance from the pole. Southern observers get sigma Octantis instead. Most polar scopes show the view
     * upside down; the caller says so in the UI.
     */
    fun polarClock(latDeg: Double, lonDeg: Double, jd: Double): Pair<Double, Double> {
        val north = latDeg >= 0
        val (raH, dec) = if (north) 2.5303 to 89.2641 else 21.1462 to -88.9564
        val ha = norm360(siderealDeg(lonDeg, jd) - raH * 15.0)
        // Seen looking at the pole: hour angle 0 puts the star directly above the pole (12 o'clock),
        // and it runs counter-clockwise in the north, clockwise in the south.
        val clock = if (north) ((360.0 - ha) / 30.0) % 12.0 else (ha / 30.0) % 12.0
        return (if (clock < 0.0) clock + 12.0 else clock) to (90.0 - abs(dec))
    }

    /** Longest untrailed exposure: the classic 500 rule and the stricter NPF rule (pixel pitch in micrometres). */
    fun rule500(focalMm: Double, crop: Double): Double = 500.0 / (focalMm * crop)
    fun npfRule(focalMm: Double, aperture: Double, pitchUm: Double, decDeg: Double = 0.0): Double =
        (35.0 * aperture + 30.0 * pitchUm) / focalMm / cos(rad(decDeg.coerceIn(-80.0, 80.0)))

    private fun tan(x: Double) = sin(x) / cos(x)
}
