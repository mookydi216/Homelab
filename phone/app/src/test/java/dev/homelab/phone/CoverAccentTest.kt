package dev.homelab.phone

import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CoverAccentTest {
    private fun argb(r: Int, g: Int, b: Int) = (255 shl 24) or (r shl 16) or (g shl 8) or b

    @Test fun aRedCoverGivesARedAccent() {
        val c = CoverAccent.pick(IntArray(100) { argb(200, 40, 50) }, dark = true)
        assertNotNull(c)
        assertTrue(c!!.red > c.green && c.red > c.blue)
    }

    @Test fun greyOrEmptyCoversKeepTheNormalAccent() {
        assertNull(CoverAccent.pick(IntArray(100) { argb(120, 120, 120) }, dark = true))
        assertNull(CoverAccent.pick(IntArray(0), dark = false))
        assertNull(CoverAccent.pick(IntArray(100) { 0 }, dark = true))            // fully transparent
    }

    @Test fun accentIsBrighterOnDarkSurfaces() {
        val px = IntArray(100) { argb(40, 90, 200) }
        val dark = CoverAccent.pick(px, true)!!
        val light = CoverAccent.pick(px, false)!!
        assertTrue(dark.green + dark.red + dark.blue > light.green + light.red + light.blue)
    }
}
