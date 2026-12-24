package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class StartupCropTest {
    @Test fun wholeWidthOfATallPhoto() = assertEquals(listOf(0, 1625, 3000, 2250), StartupCrop().box(3000, 5500).toList())

    @Test fun neverLeavesThePicture() {
        for ((w, h) in listOf(3000 to 4000, 4000 to 3000, 1920 to 1080, 50 to 900, 640 to 480)) {
            var c = StartupCrop()
            repeat(200) { i ->
                c = c.moved(if (i % 3 == 0) 0.7f else -0.4f, if (i % 2 == 0) 0.9f else -0.3f, if (i % 5 < 2) 1.3f else 0.85f, w, h)
                val (l, t, bw, bh) = c.box(w, h)
                assertTrue("$w x $h: $l $t $bw $bh", l >= 0 && t >= 0 && l + bw <= w && t + bh <= h && bw > 0 && bh > 0)
            }
        }
    }

    @Test fun pictureFollowsTheFinger() = assertTrue(StartupCrop(2f).moved(0.1f, 0f, 1f, 4000, 3000).x < 0.5f)
}
