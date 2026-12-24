package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** AR sky projection (2026-11-29): what the camera looks at lands in the middle of the screen. */
class ArMathTest {
    // Phone upright in portrait, back camera facing North at the horizon: device x = East, y = Up, z = South.
    private val UPRIGHT_NORTH = doubleArrayOf(1.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 1.0, 0.0)

    @Test fun whatTheBackCameraFacesIsInTheCentre() {
        assertEquals(0.0, SkyPoseMath.backCamera(UPRIGHT_NORTH).altDeg, 1e-6)
        assertEquals(0.0, AstroMath.norm180(SkyPoseMath.backCamera(UPRIGHT_NORTH).azDeg), 1e-6)
        val p = ArMath.project(UPRIGHT_NORTH, ArMath.world(0.0, 0.0), 500f, 1000f, 800f)
        assertNotNull(p); assertEquals(500f, p!!.x, 0.5f); assertEquals(1000f, p.y, 0.5f)
    }

    @Test fun eastIsRightAndUpIsUp() {
        val east = ArMath.project(UPRIGHT_NORTH, ArMath.world(0.0, 20.0), 500f, 1000f, 800f)!!
        assertTrue(east.x > 500f)
        val up = ArMath.project(UPRIGHT_NORTH, ArMath.world(20.0, 0.0), 500f, 1000f, 800f)!!
        assertTrue(up.y < 1000f)
    }

    @Test fun behindTheCameraIsNotDrawn() {
        assertNull(ArMath.project(UPRIGHT_NORTH, ArMath.world(0.0, 180.0), 500f, 1000f, 800f))
    }

    @Test fun unprojectIsTheInverseOfProject() {
        val w = ArMath.world(12.0, 15.0)
        val p = ArMath.project(UPRIGHT_NORTH, w, 500f, 1000f, 800f)!!
        val back = ArMath.unproject(UPRIGHT_NORTH, p, 500f, 1000f, 800f)
        assertEquals(12.0, back.altDeg, 0.01); assertEquals(15.0, back.azDeg, 0.01)
    }

    @Test fun arrowPointsTowardAnObjectBehindYou() {
        val dir = ArMath.offscreenArrow(UPRIGHT_NORTH, ArMath.world(0.0, 100.0))   // east-southeast
        assertTrue(dir.x > 0.5f)
    }
}
