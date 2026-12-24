package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.abs

/** JVM tests for the offline Astro maths - no Android, no network, no camera. */
class AstroMathTest {
    private val jd = AstroMath.julianDate(1_793_456_789_000L)   // 2026-11-28-ish

    @Test fun gmstAtJ2000Noon() {
        assertEquals(280.46061837, AstroMath.gmstDeg(2_451_545.0), 0.01)
    }

    @Test fun polarisSitsNearThePole() {
        val p = AstroMath.altAz(AstroCatalog.byName("Polaris")!!, 51.5, -0.1, jd)
        assertEquals(51.5, p.altDeg, 1.0)
        assertTrue(AstroMath.norm180(p.azDeg) < 2.0)
    }

    @Test fun solverRecoversLatitudeAndLongitudeFromStars() {
        val lat = 51.5; val lon = -0.12
        val names = listOf("Vega", "Deneb", "Altair", "Arcturus", "Capella")
        val obs = names.map { n ->
            val s = AstroCatalog.byName(n)!!
            val a = AstroMath.altAz(s, lat, lon, jd)
            AstroMath.StarObs(s.name, s.raH, s.decDeg, a.altDeg, a.azDeg)
        }
        val fix = AstroMath.solveFix(obs, jd)
        assertTrue(fix.note + " lat=${fix.latDeg} lon=${fix.lonDeg} err=${fix.errorDeg}", fix.ok)
        assertEquals(lat, fix.latDeg, 0.2)
        assertEquals(lon, fix.lonDeg, 0.3)
        assertTrue(fix.errorDeg < 0.2)
    }

    @Test fun solverWorksWithOnlyTwoStars() {
        val lat = 35.7; val lon = 139.7
        val obs = listOf("Sirius", "Betelgeuse").map { n ->
            val s = AstroCatalog.byName(n)!!
            val a = AstroMath.altAz(s, lat, lon, jd)
            AstroMath.StarObs(s.name, s.raH, s.decDeg, a.altDeg, a.azDeg)
        }
        val fix = AstroMath.solveFix(obs, jd)
        assertTrue(fix.note, fix.ok)
        assertEquals(lat, fix.latDeg, 0.5)
        assertEquals(abs(lon), abs(fix.lonDeg), 0.5)
    }

    @Test fun solverRefusesOneStar() {
        assertFalse(AstroMath.solveFix(listOf(AstroMath.StarObs("Vega", 18.6, 38.7, 40.0, 90.0)), jd).ok)
    }

    @Test fun starSeparationDoesNotDependOnPlaceOrTime() {
        val a = AstroCatalog.byName("Dubhe")!!; val b = AstroCatalog.byName("Merak")!!
        val here = StarMatch.separationDeg(AstroMath.altAz(a, 51.5, -0.1, jd), AstroMath.altAz(b, 51.5, -0.1, jd))
        val there = StarMatch.separationDeg(AstroMath.altAz(a, -33.0, 151.0, jd + 80_000_000_000L),
                                            AstroMath.altAz(b, -33.0, 151.0, jd + 80_000_000_000L))
        assertEquals(here, there, 0.05)
    }

    @Test fun darkWindowGetsDarker() {
        val t = AstroMath.nextDarkness(1_793_456_789_000L, 51.5, -0.1)
        assertTrue(t != null)
        assertTrue(AstroMath.sunAlt(t!!, 51.5, -0.1) < -17.9)
    }

    @Test fun moonPhaseRunsFromNewToFull() {
        // 2000-01-06 18:14 UT was new moon; 14.77 days later was full.
        val newMoon = 2_451_550.26
        val full = newMoon + 29.530588853 / 2
        assertTrue(AstroMath.moonIllumination(newMoon) < 2.0)
        assertTrue(AstroMath.moonIllumination(full) > 98.0)
    }

    @Test fun blobDetectorFindsBrightPoints() {
        val w = 80; val h = 60
        val y = ByteArray(w * h)
        for ((px, py) in listOf(20 to 15, 55 to 40, 70 to 12)) {
            for (dy in -2..2) for (dx in -2..2) {
                val x = px + dx; val yy = py + dy
                if (x in 0 until w && yy in 0 until h) y[yy * w + x] = (210 - 30 * (abs(dx) + abs(dy))).toByte()
            }
        }
        val blobs = StarMatch.findBlobs(y, w, h, threshold = 110)
        assertEquals(3, blobs.size)
        assertTrue(blobs.any { abs(it.x - 20.0 / w) < 0.02 && abs(it.y - 15.0 / h) < 0.02 })
    }

    // Phone held above your face, screen toward you, back camera at the sky, top edge pointing North:
    // device x = West, y = North, z = Down (row-major device -> world East/North/Up).
    private val BACK_UP_TOP_NORTH = doubleArrayOf(-1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, -1.0)

    @Test fun cameraCentreLooksAtTheZenithAndTopOfFrameIsNorth() {
        val centre = StarMatch.blobToAltAz(StarMatch.Blob(0.5, 0.5), 90.0, BACK_UP_TOP_NORTH)
        assertEquals(90.0, centre.altDeg, 0.5)
        val north = StarMatch.blobToAltAz(StarMatch.Blob(0.5, 0.0), 90.0, BACK_UP_TOP_NORTH)
        assertEquals(0.0, AstroMath.norm180(north.azDeg), 0.5)
        assertEquals(45.0, north.altDeg, 0.5)
    }

    @Test fun phoneFlatOnATableLooksAtTheGround() {
        // Identity = screen up: the back camera points straight down (this was +90 before the -Z fix).
        assertEquals(-90.0, SkyPoseMath.backCamera(SkyAttitude.IDENTITY).altDeg, 0.5)
        assertEquals(90.0, SkyPoseMath.backCamera(BACK_UP_TOP_NORTH).altDeg, 0.5)
    }

    @Test fun planetsMatchPyEphem() {
        // Reference: PyEphem 4.2.1 astrometric (J2000) positions for 2026-11-29 21:00 UTC.
        val jd = AstroMath.julianDate(java.time.Instant.parse("2026-11-29T21:00:00Z").toEpochMilli())
        val expected = mapOf("Mercury" to (15.205 to -16.14), "Venus" to (13.703 to -9.20), "Mars" to (10.267 to 13.20),
                             "Jupiter" to (9.925 to 13.48), "Saturn" to (0.537 to 0.66))
        for ((name, rd) in expected) {
            val p = AstroMath.planet(name, jd)
            val sep = AstroMath.separationDeg(AstroMath.equatorial(p), AstroMath.equatorial(AstroMath.Pos(rd.first, rd.second)))
            assertTrue("$name off by $sep deg", sep < 0.5)
        }
    }

    @Test fun catalogueStarsMatchPyEphem() {
        // Spot checks, including the two that were wrong before 2026-11-29 (Elnath RA typo, Sabik 1.7 deg off).
        val ref = mapOf("Elnath" to (5.4382 to 28.6075), "Sabik" to (17.1730 to -15.7249), "Sadr" to (20.3705 to 40.2567),
                        "Vega" to (18.6156 to 38.7837), "Gacrux" to (12.5194 to -57.1132))
        for ((name, rd) in ref) {
            val s = AstroCatalog.byName(name)!!
            val sep = AstroMath.separationDeg(AstroMath.equatorial(AstroMath.Pos(s.raH, s.decDeg)),
                                              AstroMath.equatorial(AstroMath.Pos(rd.first, rd.second)))
            assertTrue("$name off by $sep deg", sep < 0.05)
        }
    }

    @Test fun constellationLinesUseCatalogueStars() {
        for ((c, lines) in AstroCatalog.CONSTELLATIONS) for ((a, b) in lines) {
            assertTrue("$c: $a", AstroCatalog.byName(a) != null)
            assertTrue("$c: $b", AstroCatalog.byName(b) != null)
        }
    }

    @Test fun uranusAndNeptuneMatchPyEphem() {
        val jd = AstroMath.julianDate(java.time.Instant.parse("2026-11-29T21:00:00Z").toEpochMilli())
        for ((name, rd) in mapOf("Uranus" to (4.075 to 20.63), "Neptune" to (0.115 to -0.77))) {
            val sep = AstroMath.separationDeg(AstroMath.equatorial(AstroMath.planet(name, jd)),
                                              AstroMath.equatorial(AstroMath.Pos(rd.first, rd.second)))
            assertTrue("$name off by $sep", sep < 0.2)
        }
    }

    @Test fun galacticCentreAndEclipticAreWhereTheyBelong() {
        val gc = AstroMath.galactic(0.0, 0.0)          // Sagittarius A*: RA 17h45.6m, Dec -28.94
        assertEquals(17.76, gc.raH, 0.05); assertEquals(-28.94, gc.decDeg, 0.2)
        val ngp = AstroMath.galactic(0.0, 90.0)        // north galactic pole
        assertEquals(12.857, ngp.raH, 0.05); assertEquals(27.13, ngp.decDeg, 0.1)
        assertEquals(23.44, AstroMath.ecliptic(90.0).decDeg, 0.05)
    }

    @Test fun sensorFramePointsTurnUprightAndCatalogueHasNoDuplicates() {
        val b = StarMatch.toPortrait(StarMatch.Blob(0.9, 0.1), 90)
        assertEquals(0.9, b.x, 1e-9); assertEquals(0.9, b.y, 1e-9)
        val names = AstroCatalog.ALL.map { it.name.lowercase() }
        assertEquals(names.size, names.toSet().size)
        assertTrue(AstroCatalog.STARS.size > 120 && AstroCatalog.DSO.size > 55)
    }

    @Test fun polarisClockAndExposureRules() {
        val (clock, dist) = AstroMath.polarClock(51.5, -0.1, AstroMath.julianDate(1_795_900_000_000L))
        assertTrue(clock in 0.0..12.0 && dist in 0.6..0.8)
        assertEquals(500.0 / (18 * 1.5), AstroMath.rule500(18.0, 1.5), 1e-9)
        assertTrue(AstroMath.npfRule(18.0, 3.5, 3.9) < AstroMath.rule500(18.0, 1.5))
    }

    @Test fun riseSetFindsTheSunEveryDayAtMidLatitudes() {
        val rs = AstroMath.riseSet("Sun", 0.0, 0.0, 51.5, -0.1, 1_795_900_000_000L)
        assertTrue(rs.riseMs != null && rs.setMs != null && !rs.circumpolar && !rs.neverUp)
    }

    @Test fun catalogueIsUniqueAndInRange() {
        val names = AstroCatalog.ALL.map { it.name.lowercase() }
        assertEquals(names.size, names.toSet().size)
        assertTrue(AstroCatalog.STARS.size >= 50)
        assertTrue(AstroCatalog.DSO.size >= 15)
        assertTrue(AstroCatalog.ALL.all { it.raH in 0.0..24.0 && it.decDeg in -90.0..90.0 })
    }

    @Test fun exposureAdviceGetsDarkerAndLower() {
        assertTrue(AstroMath.exposureAdvice(10.0, -10.0, 60.0).contains("Dark sky"))
        assertTrue(AstroMath.exposureAdvice(80.0, 40.0, 30.0).contains("narrowband"))
        assertTrue(AstroMath.exposureAdvice(10.0, -10.0, 15.0).contains("Low target"))
    }

    @Test fun cameraPatternRecoversTheFix() {
        val lat = 51.5; val lon = -0.1
        val rays = listOf("Vega", "Deneb", "Altair", "Arcturus").map { n ->
            val s = AstroCatalog.byName(n)!!
            AstroMath.altAz(s, lat, lon, jd)
        }
        val m = StarMatch.identify(rays, jd)
        assertTrue(m.note + " fix=${m.fix}", m.ok)
        assertEquals(lat, m.fix.latDeg, 1.0)
        assertEquals(lon, m.fix.lonDeg, 2.0)
        assertTrue(m.stars.size >= 3)
    }
}
