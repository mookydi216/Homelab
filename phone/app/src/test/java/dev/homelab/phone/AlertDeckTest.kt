package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Test

class AlertDeckTest {
    @Test fun realProblemsComeBeforeInformation() {
        val a = listOf(Alert("i1", "fyi", "info"), Alert("r1", "disk"), Alert("i2", "tip", "info"), Alert("r2", "backup"))
        assertEquals(listOf("r1", "r2", "i1", "i2"), deckOrder(a).map { it.id })
        assertEquals(emptyList<Alert>(), deckOrder(emptyList()))
    }
}
