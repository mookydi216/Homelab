package dev.homelab.phone

import org.junit.Assert.assertTrue
import org.junit.Test

/** The explicit permanent-delete choice must read differently from the normal trash action. */
class PermanentDeleteUiTest {
    @Test fun permanentDeleteWarningNamesTheCountAndFolderRisk() {
        val file = permanentDeleteQuestion(1, false)
        val folder = permanentDeleteQuestion(3, true)
        assertTrue(file.contains("PERMANENTLY delete 1 item"))
        assertTrue(file.contains("cannot be restored"))
        assertTrue(folder.contains("PERMANENTLY delete 3 item"))
        assertTrue(folder.contains("Folders go with everything"))
    }
}
