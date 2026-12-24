package dev.homelab

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RubikCubeTest {
    @Test
    fun freshCubeIsSolved() {
        val cube = newCube()
        assertEquals(54, cube.size)
        assertTrue(isSolved(cube))
    }

    @Test
    fun aTurnOnlyMovesItsOwnLayerAndFourTurnsRestoreTheCube() {
        val start = newCube()
        var cube = turnFace(start, 2, true) // front layer
        assertFalse(isSolved(cube))
        val moved = cube.indices.count { i ->
            val a = start[i]; val b = cube[i]
            a.x != b.x || a.y != b.y || a.z != b.z || a.nx != b.nx || a.ny != b.ny || a.nz != b.nz
        }
        assertEquals(20, moved) // the layer's face-centre sticker is rotationally symmetric
        repeat(3) { cube = turnFace(cube, 2, true) }
        assertTrue(isSolved(cube))
        assertEquals(start, cube)
    }
}
