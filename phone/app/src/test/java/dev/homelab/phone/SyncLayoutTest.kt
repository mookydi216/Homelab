package dev.homelab.phone

import java.util.Calendar
import org.junit.Assert.assertEquals
import org.junit.Test

class SyncLayoutTest {
    private fun at(y: Int, m: Int, d: Int): Long =
        Calendar.getInstance().also { it.clear(); it.set(y, m - 1, d, 12, 0, 0) }.timeInMillis

    @Test fun originalLayoutKeepsTheFolderStructure() {
        assertEquals("Phone/Pixel/DCIM/Camera/a.jpg", photoRemotePath("device", "Pixel", "", "DCIM/Camera/", "a.jpg", at(2026, 3, 9)))
        assertEquals("Phone/Pixel/SD card/DCIM/Camera/a.jpg", photoRemotePath("device", "Pixel", "SD card/", "DCIM/Camera/", "a.jpg", at(2026, 3, 9)))
    }

    @Test fun anUnknownLayoutFallsBackToTheOriginal() {
        assertEquals("Phone/Pixel/DCIM/Camera/a.jpg", photoRemotePath("something-new", "Pixel", "", "DCIM/Camera/", "a.jpg", at(2026, 3, 9)))
    }

    @Test fun yearAndMonthLayouts() {
        assertEquals("Phone/Pixel/2026/a.jpg", photoRemotePath("device-year", "Pixel", "", "DCIM/Camera/", "a.jpg", at(2026, 3, 9)))
        assertEquals("Phone/Pixel/2026/03/a.jpg", photoRemotePath("device-year-month", "Pixel", "", "DCIM/Camera/", "a.jpg", at(2026, 3, 9)))
        assertEquals("Phone/Pixel/SD card/2025/12/a.jpg", photoRemotePath("device-year-month", "Pixel", "SD card/", "x/", "a.jpg", at(2025, 12, 31)))
    }

    @Test fun screenshotsKeepAFolderInTheYearLayouts() {
        assertEquals("Phone/Pixel/Screenshots/2026/03/s.png", photoRemotePath("device-year-month", "Pixel", "", "Pictures/Screenshots/", "s.png", at(2026, 3, 9)))
        assertEquals("Phone/Pixel/SD card/Screenshots/2026/s.png", photoRemotePath("device-year", "Pixel", "SD card/", "DCIM/Screenshots/", "s.png", at(2026, 3, 9)))
        assertEquals("Phone/Pixel/Pictures/Screenshots/s.png", photoRemotePath("device", "Pixel", "", "Pictures/Screenshots/", "s.png", at(2026, 3, 9)))
    }

    @Test fun thePhoneNameIsAlwaysInThePath() {
        for (l in listOf("device", "device-year", "device-year-month")) {
            assertEquals(true, photoRemotePath(l, "PhoneA", "", "r/", "IMG_1.jpg", at(2026, 1, 1)).startsWith("Phone/PhoneA/"))
        }
    }
}
