package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class EditTest {
    private fun near(expected: Double, actual: Double) = assertEquals(expected, actual, 1e-4)

    @Test
    fun noCropWhenFreeAndNotZoomed() {
        assertNull(Edit().crop(4000, 3000))
        assertNull(Edit(aspect = "1:1").crop(0, 0))
    }

    @Test
    fun squareCropOfALandscapePhotoIsCentered() {
        val c = Edit(aspect = "1:1").crop(4000, 3000)!!
        near(0.75, c.getDouble("w")); near(1.0, c.getDouble("h"))
        near(0.125, c.getDouble("x")); near(0.0, c.getDouble("y"))
    }

    @Test
    fun rotationSwapsTheSidesAndZoomShrinksTheBox() {
        // 4000x3000 turned 90° is 3000x4000: a 16:9 box spans the full width
        val c = Edit(aspect = "16:9", rotate = 90).crop(4000, 3000)!!
        near(1.0, c.getDouble("w")); near(3000.0 / (16.0 / 9) / 4000, c.getDouble("h"))
        val z = Edit(cropZoom = 0.5f, cropX = 0f, cropY = 1f).crop(1000, 1000)!!
        near(0.5, z.getDouble("w")); near(0.0, z.getDouble("x")); near(0.5, z.getDouble("y"))
    }

    @Test
    fun opsCarryOnlyWhatChanged() {
        val plain = Edit().toOps()
        assertEquals(setOf("quality"), plain.keys().asSequence().toSet())
        val e = Edit(exposure = 0.5f, filter = "bw", rotate = 180, flipH = true, flipV = true, width = 1920, height = 1080,
            format = "webp", quality = 80, stripMeta = true, aspect = "1:1")
        val ops = e.toOps(4000, 3000)
        near(0.5, ops.getDouble("exposure"))
        assertEquals("bw", ops.getString("filter")); assertEquals(180, ops.getInt("rotate")); assertEquals("hv", ops.getString("flip"))
        assertTrue(ops.has("crop")); assertTrue(ops.getBoolean("fit")); assertEquals("webp", ops.getString("format"))
        assertEquals(80, ops.getInt("quality")); assertTrue(ops.getBoolean("strip_meta"))
        val preview = e.toOps(4000, 3000, withOutput = false)
        assertFalse(preview.has("format")); assertFalse(preview.has("quality")); assertTrue(preview.has("crop"))
    }

    @Test
    fun changedTracksTheDefaults() {
        assertFalse(Edit().changed)
        assertTrue(Edit(blur = 1f).changed)
    }
}

class EditBoxTest {
    private fun near(e: List<Float>, a: List<Float>) = e.zip(a).forEach { (x, y) -> assertEquals(x, y, 1e-4f) }

    @Test
    fun aDraggedBoxIsTheCrop() {
        val c = Edit(box = listOf(0.1f, 0.2f, 0.5f, 0.4f)).crop(4000, 3000)!!
        assertEquals(0.1, c.getDouble("x"), 1e-6); assertEquals(0.4, c.getDouble("h"), 1e-6)
        assertNull(Edit(box = listOf(0f, 0f, 1f, 1f)).crop(4000, 3000))   // the whole picture = no crop
    }

    @Test
    fun movingStaysInsideThePicture() {
        near(listOf(0.5f, 0.6f, 0.5f, 0.4f), Edit.dragBox(listOf(0.1f, 0.2f, 0.5f, 0.4f), Edit.Handle.MOVE, 0.9f, 0.9f))
    }

    @Test
    fun aCornerResizesFromTheOppositeOne() {
        // pull the top-left corner up-left: the bottom-right corner (0.6, 0.6) stays
        near(listOf(0.0f, 0.1f, 0.6f, 0.5f), Edit.dragBox(listOf(0.2f, 0.2f, 0.4f, 0.4f), Edit.Handle.TOP_LEFT, -0.5f, -0.1f))
        // never smaller than 5 %
        near(listOf(0.2f, 0.2f, 0.05f, 0.05f), Edit.dragBox(listOf(0.2f, 0.2f, 0.4f, 0.4f), Edit.Handle.BOTTOM_RIGHT, -1f, -1f))
    }

    @Test
    fun aRatioKeepsItsShape() {
        val b = Edit.dragBox(listOf(0f, 0f, 0.4f, 0.2f), Edit.Handle.BOTTOM_RIGHT, 0.2f, 0f, lock = 0.5f)
        near(listOf(0f, 0f, 0.6f, 0.3f), b)
        // growing past the bottom edge stops there, still in shape
        near(listOf(0f, 0.5f, 1.0f, 0.5f), Edit.dragBox(listOf(0f, 0.5f, 0.4f, 0.2f), Edit.Handle.BOTTOM_RIGHT, 0.9f, 0f, lock = 0.5f))
    }

    @Test
    fun presetsKeepTheLookNotTheCrop() {
        val e = Edit(exposure = 0.3f, filter = "vivid", width = 1920, quality = 85, rotate = 90, box = listOf(0f, 0f, 0.5f, 0.5f))
        val back = Edit(rotate = 180).withPreset(org.json.JSONObject(e.toPreset().toString()))
        assertEquals(0.3f, back.exposure, 1e-6f); assertEquals("vivid", back.filter); assertEquals(1920, back.width)
        assertEquals(85, back.quality); assertEquals(180, back.rotate); assertNull(back.box)
    }
}
